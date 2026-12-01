from datetime import timedelta
from pathlib import Path
from typing import Final

from opensandbox import Sandbox
from opensandbox.models.execd import RunCommandOpts

ASSISTANT: Final = "/etc/codex"
# The app-server's default home ($HOME/.codex in the sandbox image). Only the sync script gets it as CODEX_HOME:
# Codex refuses to start when CODEX_HOME points to a directory that does not exist yet.
CODEX_HOME: Final = "/data/home/.codex"
SCRIPT: Final = (Path(__file__).parent / "home_sync.py").read_text(encoding="utf-8")


async def sync(sandbox: Sandbox) -> None:
    execution = await sandbox.commands.run(
        ["python3", "-I", "-c", SCRIPT, ASSISTANT],
        opts=RunCommandOpts(envs={"CODEX_HOME": CODEX_HOME}, timeout=timedelta(minutes=2)),
    )
    if execution.error is not None:
        detail = "".join(message.text for message in execution.logs.stderr).strip() or execution.error.value
        raise RuntimeError(f"Syncing the assistant directory into Codex's home failed: {detail}")
