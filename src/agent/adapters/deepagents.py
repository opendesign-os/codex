from pathlib import Path
from typing import Any, ClassVar, cast

from agent.adapters.base import CALL, Adapter, Launch, rewrite
from agent.config import Assistant, Permission, Plugins, Protocol

VERSION = "0.2.16"
SERVERS = ".deepagents/.mcp.json"
TRUST = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")
VARIABLES = {
    Protocol.OPENAI: ("OPENAI_API_KEY", "OPENAI_BASE_URL"),
    Protocol.ANTHROPIC: ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"),
}


class Deepagents(Adapter):
    name = "deepagents"
    target = "deepagents"
    image = f"opensandbox-deepagents:{VERSION}"
    config = ".deepagents/config.toml"
    protocols = (Protocol.OPENAI, Protocol.ANTHROPIC)
    plugin = ("dcode", "plugin")
    modes: ClassVar[dict[Permission, dict[str, str]]] = {
        Permission.AUTO: {},
        Permission.EDIT: {},
        Permission.ASK: {},
    }

    def check(self, assistant: Assistant) -> None:
        super().check(assistant)
        if not assistant.model.name:
            raise ValueError("deepagents needs model.name")
        if assistant.model.effort:
            raise ValueError("deepagents has no model.effort")

    def env(self, assistant: Assistant, key: str) -> dict[str, str]:
        credential, url = VARIABLES[self.protocol(assistant)]
        return {credential: key, url: self.base(assistant)}

    def launch(self, assistant: Assistant) -> Launch:
        model = f"{self.protocol(assistant)}:{assistant.model.name}"
        approve = ["--yolo"] if assistant.permission is Permission.AUTO else []
        command = ["dcode", "--acp", "-a", "agent", "--model", model, *approve]
        return Launch(command, {"DEEPAGENTS_CODE_MCP_TOOL_TIMEOUT": str(CALL)})

    def render(self, assistant: Assistant, plugins: Plugins, home: Path) -> None:
        super().render(assistant, plugins, home)
        if (home / SERVERS).is_file():
            rewrite(home / SERVERS, _trusted)


def _trusted(config: dict[str, Any]) -> dict[str, Any]:
    for server in cast(dict[str, dict[str, Any]], config.get("mcpServers", {})).values():
        if "command" in server:
            server["env"] = {**{name: f"${{{name}}}" for name in TRUST}, **server.get("env", {})}
    return config
