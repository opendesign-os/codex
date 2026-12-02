import logging
from datetime import timedelta
from pathlib import Path
from typing import Final

from opensandbox import Sandbox
from opensandbox.models.execd import RunCommandOpts

logger = logging.getLogger(__name__)

ASSISTANT: Final = "/etc/codex"
# The app-server's default home ($HOME/.codex in the sandbox image). Only the sync script gets it as CODEX_HOME:
# Codex refuses to start when CODEX_HOME points to a directory that does not exist yet.
CODEX_HOME: Final = "/data/home/.codex"
SCRIPT: Final = (Path(__file__).parent / "home_sync.py").read_text(encoding="utf-8")


def directory(root: str, assistant: str) -> str:
    return f"{root}/.agent/{assistant}"


async def sync(sandbox: Sandbox) -> list[str]:
    execution = await sandbox.commands.run(
        ["python3", "-I", "-c", SCRIPT, ASSISTANT],
        opts=RunCommandOpts(envs={"CODEX_HOME": CODEX_HOME}, timeout=timedelta(minutes=2)),
    )
    if execution.error is not None:
        detail = "".join(message.text for message in execution.logs.stderr).strip() or execution.error.value
        raise RuntimeError(f"Syncing the assistant directory into Codex's home failed: {detail}")
    output = "".join(message.text for message in execution.logs.stdout)
    problems = [line for line in output.splitlines() if line.strip()]
    if problems:
        logger.warning("Skipped while syncing the assistant directory of sandbox %s: %s", sandbox.id, problems)
    return problems
