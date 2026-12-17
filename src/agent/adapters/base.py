import json
import tomllib
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Final, TypedDict, cast

import tomli_w

from agent.config import Assistant, Permission, Plugins, Protocol

STARTUP: Final = 120
CALL: Final = 600


@dataclass(frozen=True)
class Launch:
    command: list[str]
    env: dict[str, str]


class Setup(TypedDict):
    install: list[list[str]]
    uninstall: dict[str, list[str]]


class Adapter(ABC):
    name: ClassVar[str]
    target: ClassVar[str]
    image: ClassVar[str]
    config: ClassVar[str]
    protocols: ClassVar[tuple[Protocol, ...]]
    modes: ClassVar[dict[Permission, dict[str, str]]]
    plugin: ClassVar[tuple[str, ...]]
    sessions: ClassVar[tuple[str, ...]]
    install: ClassVar[str] = "install"
    uninstall: ClassVar[str] = "uninstall"

    def protocol(self, assistant: Assistant) -> Protocol:
        chosen = assistant.gateway.protocol or self.protocols[0]
        if chosen not in self.protocols:
            raise ValueError(f"{self.name} reaches its gateway over {' or '.join(self.protocols)}, not {chosen}")
        return chosen

    def base(self, assistant: Assistant) -> str:
        url = str(assistant.gateway.url).rstrip("/")
        return url.removesuffix("/v1") if self.protocol(assistant) is Protocol.ANTHROPIC else url

    def check(self, assistant: Assistant) -> None:
        self.protocol(assistant)
        if assistant.permission not in self.modes:
            raise ValueError(f"{self.name} has no {assistant.permission} permission")

    @abstractmethod
    def env(self, assistant: Assistant, key: str) -> dict[str, str]: ...

    @abstractmethod
    def launch(self, assistant: Assistant) -> Launch: ...

    def options(self, assistant: Assistant) -> dict[str, str]:
        return dict(self.modes[assistant.permission])

    def setup(self, plugins: Plugins) -> Setup:
        markets = [[*self.plugin, "marketplace", "add", source] for source in plugins.marketplaces.values()]
        return Setup(
            install=markets + [[*self.plugin, self.install, name] for name in plugins.plugins],
            uninstall={name: [*self.plugin, self.uninstall, name] for name in plugins.plugins},
        )

    def extension(self, assistant: Assistant) -> dict[str, Any]:
        return assistant.extensions.get(self.name, {})

    def render(self, assistant: Assistant, plugins: Plugins, home: Path) -> None:
        if extension := self.extension(assistant):
            rewrite(home / self.config, lambda current: merge(current, extension))


def merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in extra.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = merge(cast(dict[str, Any], current), cast(dict[str, Any], value))
        else:
            merged[key] = value
    return merged


def rewrite(path: Path, update: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    toml = path.suffix == ".toml"
    current: dict[str, Any] = tomllib.loads(text) if toml else json.loads(text or "{}")
    data = update(current)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tomli_w.dumps(data) if toml else json.dumps(data, indent=2), encoding="utf-8")
