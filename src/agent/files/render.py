import hashlib
import json
import os
import secrets
import shutil
import subprocess
import tempfile
from collections.abc import Collection
from functools import cache
from pathlib import Path, PurePosixPath

from agent.adapters import ADAPTERS, Adapter
from agent.config import REFERENCE, Assistant
from agent.files.tree import Invalid, root, source

FEATURES = "rules,mcp,subagents,skills,commands,hooks,permissions"
HOMES = ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "DEEPAGENTS_HOME", "XDG_CONFIG_HOME")
MODULES = Path(__file__).resolve().parents[3] / "node_modules"


def check(tree: Path, names: Collection[str]) -> None:
    _validate(tree, names)
    with tempfile.TemporaryDirectory() as scratch:
        _convert(",".join(adapter.target for adapter in ADAPTERS.values()), tree, Path(scratch))


def render(adapter: Adapter, assistant: Assistant, scope: str) -> str:
    tree = source(scope)
    tree.mkdir(parents=True, exist_ok=True)
    digest = _digest(adapter, assistant, tree)
    target = root(scope) / adapter.name
    version = target / digest
    if not version.is_dir():
        staging = target / f".{digest}.{secrets.token_hex(4)}"
        try:
            _generate(adapter, assistant, tree, staging)
            staging.rename(version)
        except OSError:
            if not version.is_dir():
                raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    _point(target, digest)
    return digest


def _generate(adapter: Adapter, assistant: Assistant, tree: Path, target: Path) -> None:
    _validate(tree, assistant.sandbox.secrets.keys() | assistant.sandbox.env.keys())
    target.mkdir(parents=True)
    _convert(adapter.target, tree, target)
    try:
        adapter.render(assistant, target)
    except ValueError as error:
        raise Invalid(str(error)) from error


def _convert(targets: str, tree: Path, target: Path) -> None:
    if not any(tree.iterdir()):
        return
    variables = {key: value for key, value in os.environ.items() if key not in HOMES}
    result = subprocess.run(
        [_rulesync(), "generate", "--global", "--targets", targets, "--features", FEATURES]
        + ["--input-roots", str(tree.resolve())],
        cwd=target,
        env={**variables, "HOME": str(target), "USERPROFILE": str(target)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        raise Invalid(f"rulesync failed: {(result.stderr or result.stdout).strip()}")


def _validate(tree: Path, names: Collection[str]) -> None:
    paths = [PurePosixPath(path.relative_to(tree).as_posix()) for path in tree.rglob("*") if path.is_file()]
    if refused := sorted(str(path) for path in paths if not _accepted(path)):
        raise Invalid(
            "Only rules/*.md, skills/<skill>/..., subagents/*.md, commands/*.md, mcp.jsonc, hooks.jsonc and "
            f"permissions.jsonc are accepted, not {', '.join(refused)}"
        )
    mcp = tree / "mcp.jsonc"
    if mcp.is_file():
        used = {match[1] for match in REFERENCE.finditer(mcp.read_text(encoding="utf-8")) if not match[2]}
        if missing := sorted(used - set(names)):
            raise Invalid(f"mcp.jsonc uses {', '.join(missing)}, which neither sandbox.secrets nor sandbox.env defines")


def _accepted(path: PurePosixPath) -> bool:
    match path.parts:
        case ("mcp.jsonc" | "hooks.jsonc" | "permissions.jsonc",):
            return True
        case ("rules" | "subagents" | "commands", name):
            return name.endswith(".md")
        case ("skills", _, _, *_):
            return True
        case _:
            return False


def _point(target: Path, digest: str) -> None:
    pointer = target / "current"
    previous = pointer.read_text(encoding="utf-8").strip() if pointer.exists() else None
    if previous == digest:
        return
    staged = target / f".current.{secrets.token_hex(4)}"
    staged.write_text(digest, encoding="utf-8")
    staged.replace(pointer)
    for path in target.iterdir():
        if path.is_dir() and not path.name.startswith(".") and path.name not in (digest, previous):
            shutil.rmtree(path, ignore_errors=True)


def _digest(adapter: Adapter, assistant: Assistant, tree: Path) -> str:
    inputs = {"rulesync": _version(), "harness": adapter.name, **adapter.settings(assistant)}
    hasher = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode())
    for path in sorted(path for path in tree.rglob("*") if path.is_file()):
        hasher.update(path.relative_to(tree).as_posix().encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return hasher.hexdigest()[:32]


def _rulesync() -> str:
    found = shutil.which("rulesync", path=MODULES / ".bin")
    if found is None:
        raise RuntimeError(f"rulesync is missing from {MODULES}: run npm ci")
    return found


@cache
def _version() -> str:
    return json.loads((MODULES / "rulesync" / "package.json").read_text(encoding="utf-8"))["version"]
