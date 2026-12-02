from typing import ClassVar

from agent.adapters.base import Adapter, Launch
from agent.config import Assistant, Permission, Protocol

VERSION = "0.114.0"


class Claude(Adapter):
    name = "claude"
    target = "claudecode"
    image = f"opensandbox-claude:{VERSION}"
    config = ".claude/settings.json"
    protocols = (Protocol.ANTHROPIC,)
    modes: ClassVar[dict[Permission, dict[str, str]]] = {
        Permission.AUTO: {"mode": "bypassPermissions"},
        Permission.EDIT: {"mode": "acceptEdits"},
        Permission.ASK: {"mode": "default"},
        Permission.PLAN: {"mode": "plan"},
    }

    def env(self, assistant: Assistant, key: str) -> dict[str, str]:
        return {
            "ANTHROPIC_BASE_URL": str(assistant.gateway.url).rstrip("/"),
            "ANTHROPIC_AUTH_TOKEN": key,
            "IS_SANDBOX": "1",
        }

    def launch(self, assistant: Assistant) -> Launch:
        model = assistant.model.name
        return Launch(["claude-agent-acp"], {"ANTHROPIC_MODEL": model} if model else {})

    def options(self, assistant: Assistant) -> dict[str, str]:
        effort = assistant.model.effort
        return {**super().options(assistant), **({"thought_level": effort} if effort else {})}
