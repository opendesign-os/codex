import secrets
import shutil
from collections.abc import Callable
from pathlib import Path

from agent.config import env


class Invalid(ValueError):
    pass


def root(scope: str) -> Path:
    return Path(env.mount) / "assistants" / scope


def source(scope: str) -> Path:
    return root(scope) / "files"


def change(scope: str, edit: Callable[[Path], list[str]], check: Callable[[Path], None]) -> list[str]:
    tree = source(scope)
    tree.mkdir(parents=True, exist_ok=True)
    staging = tree.with_name(f".files.{secrets.token_hex(4)}")
    retired = tree.with_name(f".retired.{secrets.token_hex(4)}")
    shutil.copytree(tree, staging)
    try:
        changed = edit(staging.resolve())
        check(staging)
        tree.rename(retired)
        staging.rename(tree)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(retired, ignore_errors=True)
    return changed
