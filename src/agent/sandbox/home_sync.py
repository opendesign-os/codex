"""Runs inside the sandbox before each turn, with the standard library only: syncs the assistant directory into Codex's home.

Codex reads AGENTS.md only from its home, so the home's AGENTS.md links to the assistant's; a dangling link is ignored.
Plugins load only once installed into the home, so the plugins listed in the assistant's marketplace are installed,
reinstalled when their version changes and removed when dropped from the list.
"""

import fcntl
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(sys.argv[1])
HOME = Path(os.environ["CODEX_HOME"])
MARKETPLACE = ROOT / ".agents" / "plugins" / "marketplace.json"


def main() -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    with (HOME / ".assistant.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
        link_agents()
        sync_plugins()


def link_agents() -> None:
    link = HOME / ".AGENTS.md.link"
    link.unlink(missing_ok=True)
    link.symlink_to(ROOT / "AGENTS.md")
    link.replace(HOME / "AGENTS.md")


def sync_plugins() -> None:
    path = HOME / "config.toml"
    config: dict[str, Any] = tomllib.loads(path.read_text()) if path.exists() else {}
    ours = {name for name, source in config.get("marketplaces", {}).items() if source.get("source") == str(ROOT)}
    installed = {key for key in config.get("plugins", {}) if key.rpartition("@")[2] in ours}
    market: dict[str, Any] | None = _json(MARKETPLACE) if MARKETPLACE.exists() else None
    wanted: dict[str, str] = {}
    if market is not None:
        if market["name"] not in ours:
            codex("plugin", "marketplace", "add", str(ROOT))
        wanted = {f"{plugin['name']}@{market['name']}": _version(plugin) for plugin in market.get("plugins", [])}
    for key in sorted(installed - wanted.keys()):
        codex("plugin", "remove", key)
    for key, version in wanted.items():
        name, _, source = key.partition("@")
        if key not in installed or (version and not (HOME / "plugins" / "cache" / source / name / version).is_dir()):
            codex("plugin", "add", key)
    for name in sorted(ours - ({market["name"]} if market else set())):
        codex("plugin", "marketplace", "remove", name)


def codex(*args: str) -> None:
    result = subprocess.run(["codex", *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        sys.exit(f"codex {' '.join(args)} failed: {(result.stderr or result.stdout).strip()}")


def _version(plugin: dict[str, Any]) -> str:
    path = plugin.get("source", {}).get("path")
    if not path:
        return ""
    return str(_json(ROOT / path / ".codex-plugin" / "plugin.json").get("version", ""))


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as error:
        sys.exit(f"{path}: {error}")


if __name__ == "__main__":
    main()
