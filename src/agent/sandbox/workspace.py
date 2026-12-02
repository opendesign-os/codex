import shlex
from typing import Final

from opensandbox import Sandbox
from opensandbox.models.filesystem import WriteEntry

ROOT: Final = "/data/workspace"


async def prepare(sandbox: Sandbox, thread: str) -> str:
    cwd = path(thread)
    await sandbox.files.create_directories([WriteEntry(path=cwd)])
    return cwd


async def copy(sandbox: Sandbox, source: str, target: str) -> None:
    origin, destination = shlex.quote(source), shlex.quote(target)
    execution = await sandbox.commands.run(f"test ! -d {origin} || cp -a {origin}/. {destination}/")
    if execution.error is not None:
        raise RuntimeError(f"Copying workspace {source} to {target} failed: {execution.error.value}")


def path(thread: str) -> str:
    return f"{ROOT}/{thread}"
