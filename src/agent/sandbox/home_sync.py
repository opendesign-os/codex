"""Runs inside the sandbox before each turn, with the standard library only: syncs the assistant directory into Codex's home.

Codex reads AGENTS.md only from its home, so the home's AGENTS.md links to the assistant's; a dangling link is ignored.
Plugins load only once installed into the home, so the plugins listed in the assistant's marketplace are installed,
reinstalled when their version changes and removed when dropped from the list.

Codex can write the assistant directory itself, so a broken part must not stop the run: it is skipped and printed, one
problem per line. An unreadable marketplace leaves the plugins as they are, and a listed plugin whose manifest cannot be
read stays installed.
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
PROBLEMS: list[str] = []


def main() -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    with (HOME / ".assistant.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
        for step in (link_agents, sync_plugins):
            try:
                step()
            except Exception as error:
                PROBLEMS.append(f"{step.__name__} failed: {error!r}")
    print("\n".join(PROBLEMS))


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
    market: dict[str, Any] | None = _json(MARKETPLACE) if MARKETPLACE.exists() else {}
    if market is None:
        return
    name = market.get("name")
    listed: dict[str, str | None] = {}
    if name:
        if name not in ours and not codex("plugin", "marketplace", "add", str(ROOT)):
            return
        listed = {f"{plugin['name']}@{name}": _version(plugin) for plugin in market.get("plugins", [])}
    for key in sorted(installed - listed.keys()):
        codex("plugin", "remove", key)
    for key, version in listed.items():
        plugin, _, source = key.partition("@")
        stale = bool(version) and not (HOME / "plugins" / "cache" / source / plugin / str(version)).is_dir()
        if version is not None and (key not in installed or stale):
            codex("plugin", "add", key)
    for stale_market in sorted(ours - {name}):
        codex("plugin", "marketplace", "remove", stale_market)


def codex(*args: str) -> bool:
    result = subprocess.run(["codex", *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        PROBLEMS.append(f"codex {' '.join(args)} failed: {(result.stderr or result.stdout).strip()}")
    return result.returncode == 0


def _version(plugin: dict[str, Any]) -> str | None:
    path = plugin.get("source", {}).get("path")
    if not path:
        return ""
    manifest = _json(ROOT / path / ".codex-plugin" / "plugin.json")
    return None if manifest is None else str(manifest.get("version", ""))


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as error:
        PROBLEMS.append(f"{path}: {error}")
        return None


if __name__ == "__main__":
    main()
