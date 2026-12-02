import json
import re
from pathlib import Path
from typing import Any, ClassVar, cast

from agent.adapters.base import Adapter, Launch, merge, rewrite
from agent.config import REFERENCE, Assistant, Permission, Protocol

VERSION = "2.12.1"
SPECIAL = re.compile(r'["\\`]|\$(?!\{)')


class Codex(Adapter):
    name = "codex"
    target = "codexcli"
    image = f"opensandbox-codex:{VERSION}"
    config = ".codex/config.toml"
    protocols = (Protocol.OPENAI,)
    modes: ClassVar[dict[Permission, dict[str, str]]] = {
        Permission.AUTO: {"mode": "agent-full-access"},
        Permission.EDIT: {"mode": "agent"},
        Permission.ASK: {"mode": "read-only"},
        Permission.PLAN: {"mode": "read-only", "collaboration_mode": "plan"},
    }

    def env(self, assistant: Assistant, key: str) -> dict[str, str]:
        return {"OPENAI_API_KEY": key}

    def launch(self, assistant: Assistant) -> Launch:
        model, effort = assistant.model.name, assistant.model.effort
        if model:
            config: dict[str, Any] = {"model": model}
        else:
            catalog = {**_provider(assistant), "model_catalog_url": f"{_base(assistant)}/models"}
            config = {"model_providers": {"gateway": catalog}, "features": {"api_key_model_discovery": True}}
        if effort:
            config["model_reasoning_effort"] = effort
        return Launch(["codex-acp"], {"CODEX_CONFIG": json.dumps(config)})

    def render(self, assistant: Assistant, home: Path) -> None:
        gateway = {
            "model_provider": "gateway",
            "model_providers": {"gateway": _provider(assistant)},
            "shell_environment_policy": {"ignore_default_excludes": True},
        }
        extension = self.extension(assistant)
        rewrite(home / self.config, lambda current: merge(merge(_expanded(current), gateway), extension))


def _base(assistant: Assistant) -> str:
    return str(assistant.gateway.url).rstrip("/")


def _provider(assistant: Assistant) -> dict[str, str]:
    return {"name": "gateway", "base_url": _base(assistant), "env_key": "OPENAI_API_KEY"}


def _expanded(config: dict[str, Any]) -> dict[str, Any]:
    for server in cast(dict[str, dict[str, Any]], config.get("mcp_servers", {})).values():
        env = cast(dict[str, str], server.get("env", {}))
        templated = {key: value for key, value in env.items() if REFERENCE.search(value)}
        if not templated or "command" not in server:
            continue
        names = {match[1] for value in templated.values() for match in REFERENCE.finditer(value)}
        exports = " ".join(f"{key}={_quote(value)}" for key, value in templated.items())
        server["args"] = ["-c", f'export {exports}; exec "$0" "$@"', server["command"], *server.get("args", [])]
        server["command"] = "sh"
        server["env_vars"] = sorted({*server.get("env_vars", []), *names})
        server["env"] = {key: value for key, value in env.items() if key not in templated}
    return config


def _quote(value: str) -> str:
    return '"' + SPECIAL.sub(lambda found: "\\" + found[0], value) + '"'
