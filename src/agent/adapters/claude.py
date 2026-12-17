from pathlib import Path
from typing import ClassVar

from agent.adapters.base import CALL, STARTUP, Adapter, Launch, merge, rewrite
from agent.config import Assistant, Permission, Plugins, Protocol

VERSION = "0.114.0"
MODELS = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL",
)


class Claude(Adapter):
    name = "claude"
    target = "claudecode"
    image = f"opensandbox-claude:{VERSION}"
    config = ".claude/settings.json"
    protocols = (Protocol.ANTHROPIC,)
    plugin = ("claude", "plugin")
    sessions = (".claude/projects",)
    modes: ClassVar[dict[Permission, dict[str, str]]] = {
        Permission.AUTO: {"mode": "bypassPermissions"},
        Permission.EDIT: {"mode": "acceptEdits"},
        Permission.ASK: {"mode": "default"},
        Permission.PLAN: {"mode": "plan"},
    }

    def env(self, assistant: Assistant, key: str) -> dict[str, str]:
        return {"ANTHROPIC_BASE_URL": self.base(assistant), "ANTHROPIC_AUTH_TOKEN": key, "IS_SANDBOX": "1"}

    def launch(self, assistant: Assistant) -> Launch:
        settings = {
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "MCP_TIMEOUT": str(STARTUP * 1000),
            "MCP_TOOL_TIMEOUT": str(CALL * 1000),
        }
        return Launch(["claude-agent-acp"], settings)

    def options(self, assistant: Assistant) -> dict[str, str]:
        effort = assistant.model.effort
        return {**super().options(assistant), **({"thought_level": effort} if effort else {})}

    def render(self, assistant: Assistant, plugins: Plugins, home: Path) -> None:
        if model := assistant.model.name:
            rewrite(home / self.config, lambda current: merge(current, {"env": dict.fromkeys(MODELS, model)}))
        super().render(assistant, plugins, home)
