import hashlib
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, Final, cast

import httpx
from opensandbox import Sandbox
from websockets.asyncio.client import ClientConnection
from websockets.asyncio.client import connect as dial
from websockets.exceptions import ConnectionClosed

PROTOCOL: Final = 2
PORT: Final = 8080
SCRIPT: Final = "/opt/bridge/bridge.py"
SOURCE: Final = "/etc/agent/home"
HOME: Final = "/data/home"
RELAYS: Final = "/run/agent"


class Socket:
    def __init__(self, connection: ClientConnection) -> None:
        self._connection = connection

    async def send(self, message: dict[str, Any]) -> None:
        try:
            await self._connection.send(json.dumps(message))
        except ConnectionClosed as error:
            raise ConnectionError(str(error)) from error

    async def receive(self) -> dict[str, Any] | None:
        try:
            return cast(dict[str, Any], json.loads(await self._connection.recv()))
        except ConnectionClosed:
            return None

    async def close(self) -> None:
        await self._connection.close()

    @property
    def reason(self) -> str:
        return self._connection.close_reason or ""


def entrypoint(token: str) -> list[str]:
    return ["python3", "-I", SCRIPT, "--port", str(PORT), "--digest", hashlib.sha256(token.encode()).hexdigest()]


def address(server: str) -> str:
    return f"{RELAYS}/{server}.sock"


def relay(server: str) -> list[str]:
    return ["socat", "STDIO", f"UNIX-CONNECT:{address(server)}"]


async def ready(sandbox: Sandbox) -> bool:
    endpoint = await sandbox.get_endpoint(PORT)
    async with httpx.AsyncClient(timeout=5.0, headers=endpoint.headers) as http:
        try:
            response = await http.get(f"{_scheme(sandbox, 'http')}://{endpoint.endpoint}/readyz")
        except httpx.HTTPError:
            return False
    return response.status_code == 200


@asynccontextmanager
async def connect(sandbox: Sandbox, token: str, thread: str, spec: dict[str, Any]) -> AsyncGenerator[Socket]:
    endpoint = await sandbox.get_endpoint(PORT)
    headers = {**endpoint.headers, "Authorization": f"Bearer {token}", "X-Agent": json.dumps(spec)}
    url = f"{_scheme(sandbox, 'ws')}://{endpoint.endpoint}/threads/{thread}"
    async with dial(url, additional_headers=headers, max_size=None, open_timeout=60, ping_timeout=60) as connection:
        yield Socket(connection)


def _scheme(sandbox: Sandbox, plain: str) -> str:
    return f"{plain}s" if sandbox.connection_config.protocol == "https" else plain
