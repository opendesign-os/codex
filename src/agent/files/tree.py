import hashlib
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from filelock import FileLock

from agent.config import env


class Invalid(ValueError):
    pass


def root(scope: str) -> Path:
    return Path(env.mount) / "assistants" / scope


def source(scope: str) -> Path:
    return root(scope) / "files"


def lock(scope: str, purpose: str) -> FileLock:
    base = root(scope)
    base.mkdir(parents=True, exist_ok=True)
    return FileLock(base / f".{purpose}.lock")


def fingerprint(tree: Path) -> str:
    hasher = hashlib.sha256()
    for path in sorted(path for path in tree.rglob("*") if path.is_file()):
        hasher.update(path.relative_to(tree).as_posix().encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return hasher.hexdigest()


def change[T](scope: str, edit: Callable[[Path], T], check: Callable[[Path], None]) -> T:
    tree = source(scope)
    with lock(scope, "change"):
        tree.mkdir(exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=".", dir=tree.parent))
        staging = work / ".rulesync"
        try:
            shutil.copytree(tree, staging)
            before = fingerprint(staging)
            result = edit(staging.resolve())
            if fingerprint(staging) != before:
                check(staging)
                with lock(scope, "source"):
                    tree.rename(work / "retired")
                    staging.rename(tree)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return result
