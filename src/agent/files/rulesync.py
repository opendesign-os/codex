import json
import logging
import shutil
import subprocess
from collections.abc import AsyncGenerator, Iterable, Sequence
from contextlib import asynccontextmanager
from functools import cache
from pathlib import Path
from typing import Final

from mcp import Client, StdioServerParameters
from mcp.client.stdio import get_default_environment

from agent.files.tree import Invalid

FEATURES: Final = ("rules", "mcp", "subagents", "skills", "commands", "hooks", "permissions")
MODULES: Final = Path(__file__).resolve().parents[3] / "node_modules"
BANNER: Final = "Rulesync MCP server started via stdio"

logging.getLogger("mcp.client.stdio").addFilter(
    lambda record: not record.exc_info or BANNER not in str(record.exc_info[1])
)


def generate(targets: Iterable[str], roots: Sequence[Path], output: Path) -> None:
    result = subprocess.run(
        [_executable(), "generate", "--global", "--targets", ",".join(targets), "--features", ",".join(FEATURES)]
        + ["--input-roots", *(str(root.resolve()) for root in roots)],
        cwd=output,
        env=get_default_environment() | _home(output),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        raise Invalid(f"rulesync failed: {(result.stderr or result.stdout).strip()}")


@asynccontextmanager
async def connect(work: Path, variables: dict[str, str]) -> AsyncGenerator[Client]:
    parameters = StdioServerParameters(command=_executable(), args=["mcp"], cwd=work, env=_home(work) | variables)
    async with Client(parameters) as client:
        yield client


@cache
def version() -> str:
    return json.loads((MODULES / "rulesync" / "package.json").read_text(encoding="utf-8"))["version"]


def _home(path: Path) -> dict[str, str]:
    return {"HOME": str(path), "USERPROFILE": str(path)}


def _executable() -> str:
    found = shutil.which("rulesync", path=MODULES / ".bin")
    if found is None:
        raise RuntimeError(f"rulesync is missing from {MODULES}: run npm ci")
    return found
