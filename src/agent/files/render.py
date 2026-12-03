import hashlib
import json
import secrets
import shutil
import tempfile
from collections.abc import Collection, Sequence
from functools import cache
from pathlib import Path, PurePosixPath

from pydantic import ValidationError

from agent.adapters import ADAPTERS, Adapter
from agent.config import REFERENCE, Assistant, Plugins
from agent.files import rulesync
from agent.files.tree import Invalid, fingerprint, root, source

OVERLAY = Path(__file__).with_name("overlay")
PACKAGE = Path(__file__).resolve().parents[1]
PLUGINS = "plugins.json"
SETUP = ".agent/setup.json"


def plugins(tree: Path) -> Plugins:
    path = tree / PLUGINS
    if not path.is_file():
        return Plugins()
    try:
        return Plugins.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as error:
        raise Invalid(f"{PLUGINS} is not valid: {error}") from None


def check(tree: Path, names: Collection[str]) -> None:
    _validate(tree, names)
    with tempfile.TemporaryDirectory() as scratch:
        rulesync.generate([adapter.target for adapter in ADAPTERS.values()], [tree], Path(scratch))


def render(adapter: Adapter, assistant: Assistant, scope: str, servers: dict[str, list[str]]) -> str:
    tree = source(scope)
    tree.mkdir(parents=True, exist_ok=True)
    target = root(scope) / adapter.name
    with tempfile.TemporaryDirectory() as scratch:
        roots = [tree, _overlay(Path(scratch), servers)]
        digest = _digest(adapter, assistant, roots)
        version = target / digest
        if not version.is_dir():
            staging = target / f".{digest}.{secrets.token_hex(4)}"
            try:
                _generate(adapter, assistant, roots, staging)
                staging.rename(version)
            except OSError:
                if not version.is_dir():
                    raise
            finally:
                shutil.rmtree(staging, ignore_errors=True)
    _point(target, digest)
    return digest


def _overlay(path: Path, servers: dict[str, list[str]]) -> Path:
    shutil.copytree(OVERLAY, path, dirs_exist_ok=True)
    listed = {name: {"type": "stdio", "command": command, "args": args} for name, (command, *args) in servers.items()}
    (path / "mcp.jsonc").write_text(json.dumps({"mcpServers": listed}), encoding="utf-8")
    return path


def _generate(adapter: Adapter, assistant: Assistant, roots: Sequence[Path], target: Path) -> None:
    _validate(roots[0], assistant.sandbox.variables)
    registry = plugins(roots[0])
    target.mkdir(parents=True)
    rulesync.generate([adapter.target], roots, target)
    try:
        adapter.render(assistant, registry, target)
    except ValueError as error:
        raise Invalid(str(error)) from error
    (target / SETUP).parent.mkdir(parents=True, exist_ok=True)
    (target / SETUP).write_text(json.dumps(adapter.setup(registry)), encoding="utf-8")


def _validate(tree: Path, names: Collection[str]) -> None:
    paths = [PurePosixPath(path.relative_to(tree).as_posix()) for path in tree.rglob("*") if path.is_file()]
    if refused := sorted(str(path) for path in paths if not _accepted(path)):
        raise Invalid(
            "Only Markdown under rules/, subagents/ and commands/, skills/<skill>/... where <skill> is a directory "
            f"named after the skill, mcp.jsonc, hooks.jsonc, permissions.jsonc and {PLUGINS} are accepted, not "
            f"{', '.join(refused)}"
        )
    plugins(tree)
    skills = {skill for path in paths if (skill := _skill(path)) is not None}
    if empty := sorted(str(skill) for skill in skills if not (tree / skill / "SKILL.md").is_file()):
        raise Invalid(f"A skill is a directory with SKILL.md at its root, which {', '.join(empty)} lacks")
    mcp = tree / "mcp.jsonc"
    if mcp.is_file():
        used = {match[1] for match in REFERENCE.finditer(mcp.read_text(encoding="utf-8")) if not match[2]}
        if missing := sorted(used - set(names)):
            raise Invalid(f"mcp.jsonc uses {', '.join(missing)}, which neither sandbox.secrets nor sandbox.env defines")


def _accepted(path: PurePosixPath) -> bool:
    match path.parts:
        case ("mcp.jsonc" | "hooks.jsonc" | "permissions.jsonc" | "plugins.json",):
            return True
        case ("rules" | "subagents" | "commands", *_, name):
            return name.endswith(".md")
        case ("skills", directory, _, *_):
            return not directory.endswith(".md")
        case _:
            return False


def _skill(path: PurePosixPath) -> PurePosixPath | None:
    match path.parts:
        case ("skills", ".curated", name, _, *_):
            return PurePosixPath("skills", ".curated", name)
        case ("skills", name, _, *_):
            return PurePosixPath("skills", name)
        case _:
            return None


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


def _digest(adapter: Adapter, assistant: Assistant, roots: Sequence[Path]) -> str:
    inputs = {
        "rulesync": rulesync.version(),
        "code": _code(),
        "harness": adapter.name,
        "image": adapter.image,
        "gateway": [str(assistant.gateway.url), adapter.protocol(assistant)],
        "model": assistant.model.model_dump(),
        "extension": adapter.extension(assistant),
    }
    hasher = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode())
    for tree in roots:
        hasher.update(fingerprint(tree).encode())
    return hasher.hexdigest()[:32]


@cache
def _code() -> str:
    hasher = hashlib.sha256()
    for path in sorted([*(PACKAGE / "adapters").glob("*.py"), *(PACKAGE / "files").glob("*.py")]):
        hasher.update(path.read_bytes())
    return hasher.hexdigest()
