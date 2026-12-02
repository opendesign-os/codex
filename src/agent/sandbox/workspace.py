import shlex
from typing import Final

from opensandbox import Sandbox

ROOT: Final = "/data/workspace"


def path(thread: str) -> str:
    return f"{ROOT}/{thread}"


async def copy(sandbox: Sandbox, source: str, target: str) -> None:
    origin, destination = shlex.quote(source), shlex.quote(target)
    execution = await sandbox.commands.run(
        f"test ! -d {origin} || {{ mkdir -p {destination} && cp -a {origin}/. {destination}/; }}"
    )
    if execution.error is not None:
        raise RuntimeError(f"Copying workspace {source} to {target} failed: {execution.error.value}")
