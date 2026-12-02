import argparse
import asyncio
import contextlib
import hashlib
import hmac
import itertools
import json
import os
import shutil
import sys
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
HOME = Path.home()
STATE = HOME / ".agent-home.json"
INITIALIZE = AGENT_METHODS["initialize"]
PROMPT = AGENT_METHODS["session_prompt"]
CANCEL = AGENT_METHODS["session_cancel"]
STOP = PROTOCOL_METHODS["cancel_request"]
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
        self.asks: dict[Any, Message] = {}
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
                await self.pipe.sender.send(message)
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
        for key, ask in list(self.asks.items()):
            del self.asks[key]
            refusal = REFUSALS.get(ask["method"])
            outcome = {"result": refusal} if refusal is not None else {"error": CANCELLED}
            await self.pipe.sender.send({"jsonrpc": "2.0", "id": key, **outcome})
        for call in stale:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(call.done.wait(), 30)
            self.calls.pop(call.number, None)

    async def pump(self) -> None:
        try:
            while line := await self.pipe.reader.readline():
                try:
                    message = json.loads(line)
                except ValueError:
                    print(f"[{self.thread}] not JSON-RPC: {line[:200]!r}", file=sys.stderr, flush=True)
                    continue
                if isinstance(message, dict):
                    async with self.lock:
                        await self.route(cast(Message, message))
        finally:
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
                self.asks[message["id"]] = message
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


async def send(socket: ServerConnection, message: Message) -> bool:
    try:
        await socket.send(json.dumps(message))
    except ConnectionClosed:
        return False
    return True


def sync() -> str:
    pointer = SOURCE / "current"
    if not pointer.is_file():
        return ""
    version = pointer.read_text().strip()
    state = cast(Message, json.loads(STATE.read_text())) if STATE.is_file() else {}
    if state.get("version") == version:
        return version
    origin = SOURCE / version
    files = sorted(path.relative_to(origin).as_posix() for path in origin.rglob("*") if path.is_file())
    for stale in set(state.get("files", [])) - set(files):
        (HOME / stale).unlink(missing_ok=True)
    for name in files:
        target = HOME / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(origin / name, target)
    HOME.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({"version": version, "files": files}))
    return version


async def acquire(thread: str, spec: Message) -> Agent:
    async with locks[thread]:
        version = await asyncio.to_thread(sync)
        agent = agents.get(thread)
        if agent is not None and agent.alive and agent.spec == spec and (agent.version == version or agent.busy):
            return agent
        if agent is not None:
            await agent.stop()
        agents[thread] = agent = await Agent.start(thread, spec, version)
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
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if isinstance(message, dict):
                await agent.receive(socket, cast(Message, message))
    except ConnectionClosed:
        pass
    finally:
        if agent.socket is socket:
            agent.socket = None
            agent.seen = time.monotonic()


def parse(header: str) -> Message | None:
    try:
        spec = json.loads(header)
    except ValueError:
        return None
    if not isinstance(spec, dict):
        return None
    spec = cast(Message, spec)
    command, env, cwd = spec.get("command"), spec.get("env"), spec.get("cwd")
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(part, str) for part in cast(list[Any], command))
    ):
        return None
    if not isinstance(env, dict) or not all(isinstance(value, str) for value in cast(Message, env).values()):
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
            return connection.respond(HTTPStatus.BAD_REQUEST, "X-Agent needs command, env and an absolute cwd\n")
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
    async with serve(handle, "0.0.0.0", args.port, process_request=guard(args.digest), max_size=None):
        await reap(args.idle)


if __name__ == "__main__":
    asyncio.run(main())
