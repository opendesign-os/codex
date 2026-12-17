import argparse
import asyncio
import contextlib
import functools
import hashlib
import hmac
import itertools
import json
import os
import re
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import Any, cast

from acp import RequestError
from acp.meta import AGENT_METHODS, CLIENT_METHODS, PROTOCOL_METHODS
from acp.schema import (
    CancelElicitationResponse,
    DeniedOutcome,
    McpError,
    McpErrorResponse,
    RequestPermissionResponse,
)
from acp.task import MessageSender
from acp.transports import spawn_stdio_transport
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

type Message = dict[str, Any]

LIMIT = 64 << 20
SOURCE = Path("/etc/agent/home")
SEED = Path("/opt/bridge/home")
HOME = Path.home()
STATE = HOME / ".agent-home.json"
SETUP = ".agent/setup.json"
INITIALIZE = AGENT_METHODS["initialize"]
PROMPT = AGENT_METHODS["session_prompt"]
CANCEL = AGENT_METHODS["session_cancel"]
STOP = PROTOCOL_METHODS["cancel_request"]
MCP = CLIENT_METHODS["mcp_message"]
NAME = re.compile(r"[A-Za-z0-9_-]+")
CREDENTIALS = struct.Struct("3i")
OPENERS = tuple(AGENT_METHODS[name] for name in ("session_new", "session_load", "session_resume", "session_fork"))
REUSED = (AGENT_METHODS["session_load"], AGENT_METHODS["session_resume"])
CANCELLED = RequestError.request_cancelled().to_error_obj()
REFUSALS: dict[str, Message] = {
    method: reply.model_dump(mode="json", by_alias=True, exclude_none=True)
    for method, reply in (
        (
            CLIENT_METHODS["session_request_permission"],
            RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled")),
        ),
        (CLIENT_METHODS["elicitation_create"], CancelElicitationResponse(action="cancel")),
        (CLIENT_METHODS["mcp_message"], McpErrorResponse(error=McpError.model_validate(CANCELLED))),
    )
}


@dataclass
class Call:
    number: int
    socket: ServerConnection
    id: Any
    method: str
    params: Message
    reply: Message | None = None
    dropped: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass
class Pipe:
    reader: asyncio.StreamReader
    sender: MessageSender
    process: asyncio.subprocess.Process
    stack: contextlib.AsyncExitStack


class Agent:
    def __init__(self, thread: str, spec: Message, version: str, pipe: Pipe) -> None:
        self.thread = thread
        self.spec = spec
        self.version = version
        self.pipe = pipe
        self.socket: ServerConnection | None = None
        self.calls: dict[int, Call] = {}
        self.asks: dict[Any, tuple[Message, ServerConnection | None]] = {}
        self.relays: dict[str, asyncio.Future[Message]] = {}
        self.journal: list[Message] = []
        self.initialized: Message | None = None
        self.sessions: dict[str, Message] = {}
        self.numbers = itertools.count(1)
        self.lock = asyncio.Lock()
        self.errors: deque[str] = deque(maxlen=20)
        self.seen = time.monotonic()
        self.tasks = [asyncio.create_task(self.pump()), asyncio.create_task(self.log())]

    @classmethod
    async def start(cls, thread: str, spec: Message, version: str) -> "Agent":
        stack = contextlib.AsyncExitStack()
        command, *args = cast(list[str], spec["command"])
        cwd = Path(spec["cwd"])
        cwd.mkdir(parents=True, exist_ok=True)
        environment = {**os.environ, **cast(dict[str, str], spec["env"])}
        reader, writer, process = await stack.enter_async_context(
            spawn_stdio_transport(command, *args, env=environment, cwd=cwd, limit=LIMIT)
        )
        return cls(thread, spec, version, Pipe(reader, MessageSender(writer), process, stack))

    @property
    def busy(self) -> bool:
        return bool(self.asks) or any(not call.done.is_set() for call in self.calls.values())

    @property
    def alive(self) -> bool:
        return self.pipe.process.returncode is None

    async def receive(self, socket: ServerConnection, message: Message) -> None:
        method, key = message.get("method"), message.get("id")
        params = cast(Message, message.get("params") or {})
        if method is None:
            if self.asks.pop(key, None) is not None:
                await self.reply(message)
            return
        if key is None:
            await self.notify(socket, message)
            return
        cached = self.initialized if method == INITIALIZE else None
        if method in REUSED:
            cached = self.sessions.get(params.get("sessionId", ""))
        if cached is not None:
            await send(socket, {"jsonrpc": "2.0", "id": key, "result": cached})
            return
        if method == PROMPT:
            if (orphan := self.orphan(params)) is not None:
                await self.adopt(orphan, socket, key)
                return
            await self.settle()
            self.journal = []
        number = next(self.numbers)
        self.calls[number] = Call(number, socket, key, method, params)
        await self.pipe.sender.send({**message, "id": number})

    async def notify(self, socket: ServerConnection, message: Message) -> None:
        params = cast(Message, message.get("params") or {})
        if message["method"] == CANCEL:
            self.drop(lambda call: call.params.get("sessionId") == params.get("sessionId"))
        if message["method"] == STOP:
            call = next(
                (call for call in self.calls.values() if call.socket is socket and call.id == params.get("requestId")),
                None,
            )
            if call is None:
                return
            self.drop(lambda candidate: candidate is call)
            message = {**message, "params": {**params, "requestId": call.number}}
        await self.pipe.sender.send(message)

    async def forward(self, server: str, message: Message) -> Message:
        key = f"relay-{next(self.numbers)}"
        inner = {"serverId": server, "requestId": str(message["id"]), "method": message["method"]}
        if "params" in message:
            inner["params"] = message["params"]
        waiter = self.relays[key] = asyncio.get_running_loop().create_future()
        try:
            async with self.lock:
                await self.route({"jsonrpc": "2.0", "id": key, "method": MCP, "params": inner})
            outcome = await waiter
        finally:
            self.relays.pop(key, None)
            self.asks.pop(key, None)
        result = cast(Message, outcome.get("result") or {})
        error = outcome.get("error") or result.get("error")
        body = {"error": error} if error is not None else {"result": result.get("result", {})}
        return {"jsonrpc": "2.0", "id": message["id"], **body}

    async def reply(self, message: Message) -> None:
        waiter = self.relays.get(message["id"])
        if waiter is None:
            await self.pipe.sender.send(message)
        elif not waiter.done():
            waiter.set_result(message)

    def orphan(self, params: Message) -> Call | None:
        return next(
            (
                call
                for call in self.calls.values()
                if call.method == PROMPT
                and call.socket is not self.socket
                and not call.dropped
                and call.params == params
            ),
            None,
        )

    async def adopt(self, call: Call, socket: ServerConnection, key: Any) -> None:
        async with self.lock:
            call.socket, call.id = socket, key
            for message in self.journal:
                if "id" not in message or message["id"] in self.asks:
                    await send(socket, message)
                if message.get("id") in self.asks:
                    self.asks[message["id"]] = (message, socket)
            if call.reply is not None:
                await send(socket, {**call.reply, "id": key})
                self.calls.pop(call.number, None)

    def drop(self, chosen: Callable[[Call], bool]) -> None:
        for call in self.calls.values():
            if call.method == PROMPT and chosen(call):
                call.dropped = True

    async def settle(self) -> None:
        stale = [call for call in self.calls.values() if call.method == PROMPT and call.socket is not self.socket]
        for call in stale:
            call.dropped = True
        for session in dict.fromkeys(call.params.get("sessionId") for call in stale):
            await self.pipe.sender.send({"jsonrpc": "2.0", "method": CANCEL, "params": {"sessionId": session}})
        for key, (ask, target) in list(self.asks.items()):
            if target is not None and target is self.socket:
                continue
            del self.asks[key]
            refusal = REFUSALS.get(ask["method"])
            outcome = {"result": refusal} if refusal is not None else {"error": CANCELLED}
            await self.reply({"jsonrpc": "2.0", "id": key, **outcome})
        for call in stale:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(call.done.wait(), 30)
            self.calls.pop(call.number, None)

    async def pump(self) -> None:
        try:
            while line := await self.pipe.reader.readline():
                if (message := load(line)) is None:
                    print(f"[{self.thread}] not JSON-RPC: {line[:200]!r}", file=sys.stderr, flush=True)
                    continue
                async with self.lock:
                    await self.route(message)
        finally:
            for waiter in self.relays.values():
                waiter.cancel()
            code = await self.pipe.process.wait()
            tail = next((line for line in reversed(self.errors) if line.strip()), "")
            reason = f"The agent exited with {code}: {tail}".encode()[:120].decode(errors="ignore")
            if self.socket is not None:
                await self.socket.close(1011, reason)
            if agents.get(self.thread) is self:
                del agents[self.thread]

    async def route(self, message: Message) -> None:
        if "method" in message:
            if "id" in message:
                self.asks[message["id"]] = (message, self.socket)
            self.journal.append(message)
            if self.socket is not None:
                await send(self.socket, message)
            return
        call = self.calls.get(message.get("id", -1))
        if call is None:
            return
        self.remember(call, message)
        call.reply = message
        call.done.set()
        delivered = call.socket is self.socket and await send(call.socket, {**message, "id": call.id})
        if delivered or call.dropped or call.method != PROMPT:
            self.calls.pop(call.number, None)

    def remember(self, call: Call, message: Message) -> None:
        result = message.get("result")
        if not isinstance(result, dict):
            return
        reply = cast(Message, result)
        if call.method == INITIALIZE:
            self.initialized = reply
        elif call.method in OPENERS and (session := reply.get("sessionId") or call.params.get("sessionId")):
            self.sessions[session] = reply

    async def log(self) -> None:
        stderr = self.pipe.process.stderr
        if stderr is None:
            return
        while line := await stderr.readline():
            text = line.decode(errors="replace").rstrip()
            self.errors.append(text)
            print(f"[{self.thread}] {text}", file=sys.stderr, flush=True)

    async def stop(self) -> None:
        await self.pipe.stack.aclose()


agents: dict[str, Agent] = {}
locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
listeners: dict[str, asyncio.Future[asyncio.Server]] = {}
syncing = threading.Lock()


async def send(socket: ServerConnection, message: Message) -> bool:
    try:
        await socket.send(json.dumps(message))
    except ConnectionClosed:
        return False
    return True


def load(raw: str | bytes) -> Message | None:
    try:
        message = json.loads(raw)
    except ValueError:
        return None
    return cast(Message, message) if isinstance(message, dict) else None


async def listen(server: str, path: str) -> None:
    if path not in listeners:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        serving = asyncio.start_unix_server(functools.partial(relay, server), path=path, limit=LIMIT)
        listeners[path] = asyncio.ensure_future(serving)
    await listeners[path]


async def relay(server: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    agent = owner(writer.get_extra_info("socket"))
    try:
        while agent is not None and (line := await reader.readline()):
            message = load(line)
            if message is not None and "method" in message and "id" in message:
                writer.write(json.dumps(await agent.forward(server, message)).encode() + b"\n")
                await writer.drain()
    finally:
        writer.close()


def owner(connection: socket.socket) -> Agent | None:
    pid, _, _ = CREDENTIALS.unpack(connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, CREDENTIALS.size))
    owners = {agent.pipe.process.pid: agent for agent in agents.values()}
    while pid > 1 and pid not in owners:
        pid = parent(pid)
    return owners.get(pid)


def parent(pid: int) -> int:
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def seed() -> None:
    for origin in SEED.rglob("*"):
        target = HOME / origin.relative_to(SEED)
        if origin.is_file() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(origin, target)


def sync(version: str) -> None:
    with syncing:
        state = cast(Message, json.loads(STATE.read_text())) if STATE.is_file() else {}
        if state.get("version") == version:
            return
        origin = SOURCE / version
        if not origin.is_dir():
            raise FileNotFoundError(f"configuration {version} is gone")
        setup = cast(Message, json.loads((origin / SETUP).read_text()))
        installed = cast(dict[str, list[str]], state.get("uninstall", {}))
        wanted = cast(dict[str, list[str]], setup["uninstall"])
        for name in installed.keys() - wanted.keys():
            execute(installed[name])
        files = sorted(path.relative_to(origin).as_posix() for path in origin.rglob("*") if path.is_file())
        for stale in set(state.get("files", [])) - set(files):
            (HOME / stale).unlink(missing_ok=True)
        for name in files:
            target = HOME / name
            staged = target.with_name(f".{target.name}.sync")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(origin / name, staged)
            staged.replace(target)
        for command in cast(list[list[str]], setup["install"]):
            execute(command)
        STATE.write_text(json.dumps({"version": version, "files": files, "uninstall": wanted}))


def execute(command: list[str]) -> None:
    for attempt in range(3):
        time.sleep(5 * attempt)
        try:
            done = subprocess.run(command, cwd=HOME, capture_output=True, text=True, timeout=600, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            code, output = None, str(error)
        else:
            code, output = done.returncode, (done.stdout + done.stderr).strip()[-400:]
        print(
            f"[setup] {shlex.join(command)} attempt {attempt + 1} exited {code}: {output}", file=sys.stderr, flush=True
        )
        if code == 0:
            return


async def acquire(thread: str, spec: Message) -> Agent:
    for server, path in cast(dict[str, str], spec["servers"]).items():
        await listen(server, path)
    launch = {key: value for key, value in spec.items() if key != "version"}
    version = cast(str, spec["version"])
    async with locks[thread]:
        await asyncio.to_thread(sync, version)
        agent = agents.get(thread)
        if agent is not None and agent.alive and agent.spec == launch and (agent.version == version or agent.busy):
            return agent
        if agent is not None:
            await agent.stop()
        agents[thread] = agent = await Agent.start(thread, launch, version)
        return agent


async def handle(socket: ServerConnection) -> None:
    request = socket.request
    if request is None:
        return
    thread = request.path.removeprefix("/threads/")
    try:
        agent = await acquire(thread, cast(Message, parse(request.headers.get("X-Agent", ""))))
    except Exception as error:
        await socket.close(1011, f"Starting the agent failed: {error}".encode()[:120].decode(errors="ignore"))
        return
    previous, agent.socket = agent.socket, socket
    if previous is not None:
        await previous.close(4000, "Superseded by a newer connection")
    try:
        async for raw in socket:
            if (message := load(raw)) is not None:
                await agent.receive(socket, message)
    except ConnectionClosed:
        pass
    finally:
        if agent.socket is socket:
            agent.socket = None
            agent.seen = time.monotonic()


def parse(header: str) -> Message | None:
    spec = load(header)
    if spec is None:
        return None
    command, env, cwd, servers = spec.get("command"), spec.get("env"), spec.get("cwd"), spec.get("servers")
    version = spec.get("version")
    if not isinstance(version, str) or not NAME.fullmatch(version):
        return None
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(part, str) for part in cast(list[Any], command))
    ):
        return None
    if not isinstance(env, dict) or not all(isinstance(value, str) for value in cast(Message, env).values()):
        return None
    if not isinstance(servers, dict) or not all(
        isinstance(path, str) and path.startswith("/") and NAME.fullmatch(name)
        for name, path in cast(dict[str, Any], servers).items()
    ):
        return None
    return spec if isinstance(cwd, str) and cwd.startswith("/") else None


def guard(digest: str) -> Callable[[ServerConnection, Request], Response | None]:
    def check(connection: ServerConnection, request: Request) -> Response | None:
        if request.path == "/readyz":
            return connection.respond(HTTPStatus.OK, "ok\n")
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), digest):
            return connection.respond(HTTPStatus.UNAUTHORIZED, "Missing or invalid bearer token\n")
        if not request.path.startswith("/threads/") or request.path == "/threads/":
            return connection.respond(HTTPStatus.NOT_FOUND, "Connect to /threads/<thread_id>\n")
        if parse(request.headers.get("X-Agent", "")) is None:
            return connection.respond(
                HTTPStatus.BAD_REQUEST, "X-Agent needs command, env, an absolute cwd, servers and version\n"
            )
        return None

    return check


async def reap(idle: float) -> None:
    while True:
        await asyncio.sleep(60)
        for thread, agent in list(agents.items()):
            if agent.socket is None and not agent.busy and time.monotonic() - agent.seen > idle:
                async with locks[thread]:
                    if agents.get(thread) is agent and agent.socket is None and not agent.busy:
                        del agents[thread]
                        await agent.stop()


async def main() -> None:
    parser = argparse.ArgumentParser(description="Serves an ACP agent per thread over WebSocket")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--digest", required=True, help="SHA-256 of the bearer token, in hex")
    parser.add_argument("--idle", type=float, default=900, help="Seconds an unused agent lives")
    args = parser.parse_args()
    seed()
    async with contextlib.AsyncExitStack() as stack:
        if shutil.which("crond"):
            cron = await asyncio.create_subprocess_exec("crond", "-f", "-L", "/dev/stderr")
            stack.callback(cron.terminate)
        async with serve(handle, "0.0.0.0", args.port, process_request=guard(args.digest), max_size=None):
            await reap(args.idle)


if __name__ == "__main__":
    asyncio.run(main())
