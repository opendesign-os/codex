from typing import ClassVar

from agent.adapters.base import Adapter, Launch
from agent.config import Assistant, Permission, Protocol

VERSION = "0.2.16"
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
        return {credential: key, url: str(assistant.gateway.url).rstrip("/")}

    def launch(self, assistant: Assistant) -> Launch:
        model = f"{self.protocol(assistant)}:{assistant.model.name}"
        approve = ["--yolo"] if assistant.permission is Permission.AUTO else []
        return Launch(["dcode", "--acp", "-a", "agent", "--model", model, *approve], {})
