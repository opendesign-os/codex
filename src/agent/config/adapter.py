from dataclasses import dataclass
from typing import Any, Final

from codex import CodexConfig
from codex.app_server import AppServerTurnOptions
from codex.protocol import types as protocol
from pydantic import BaseModel, ConfigDict, Field

from agent.config.standard import Assistant, Gateway, Permission, Resources, Server, Tool

SERVICE: Final = "codex"
STANDARD: Final = frozenset(
    {"model", "model_reasoning_effort", "approval_policy", "sandbox_mode", "developer_instructions", "mcp_servers"}
)
POLICIES: Final[dict[Permission, tuple[str, str, dict[str, Any]]]] = {
    Permission.AUTO: ("never", "danger-full-access", {"type": "dangerFullAccess"}),
    Permission.EDIT: ("on-request", "workspace-write", {"type": "workspaceWrite", "networkAccess": True}),
    Permission.ASK: ("on-request", "read-only", {"type": "readOnly", "networkAccess": True}),
    Permission.PLAN: ("on-request", "read-only", {"type": "readOnly", "networkAccess": True}),
}


class Extension(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    config: dict[str, Any] = Field(default_factory=dict[str, Any])
    review: protocol.ReviewTarget | None = None


@dataclass(frozen=True)
class Settings:
    gateway: Gateway
    egress: list[str]
    resources: Resources
    config: CodexConfig
    turn: AppServerTurnOptions
    plan: bool
    tools: list[protocol.DynamicToolSpec]
    review: protocol.ReviewTarget | None

    @property
    def pinned(self) -> bool:
        return self.config.model is not None

    def options(self, prompt: str, model: str | None) -> AppServerTurnOptions:
        update: dict[str, Any] = {"client_user_message_id": prompt}
        model = self.config.model or model
        if model:
            settings = {"model": model, "reasoning_effort": self.turn.effort}
            mode = {"mode": "plan" if self.plan else "default", "settings": settings}
            update["collaboration_mode"] = protocol.CollaborationMode.model_validate(mode)
        elif self.plan:
            raise ValueError("Plan mode needs a model: set model.name")
        return self.turn.model_copy(update=update)


def adapt(assistant: Assistant) -> Settings:
    extension = Extension.model_validate(assistant.extensions.get(SERVICE, {}))
    if overlap := STANDARD & extension.config.keys():
        raise ValueError(f"extensions.codex.config sets {', '.join(sorted(overlap))}: use the standard fields")
    approval, sandbox, policy = POLICIES[assistant.permission]
    config: dict[str, Any] = {**extension.config, "approval_policy": approval, "sandbox_mode": sandbox}
    turn: dict[str, Any] = {"approval_policy": approval, "sandbox_policy": policy}
    if assistant.model.name:
        config["model"] = turn["model"] = assistant.model.name
    if assistant.model.effort:
        config["model_reasoning_effort"] = turn["effort"] = assistant.model.effort
    if assistant.instructions:
        config["developer_instructions"] = assistant.instructions
    if assistant.mcp:
        config["mcp_servers"] = {name: _server(server) for name, server in assistant.mcp.items()}
    if assistant.output is not None:
        turn["output_schema"] = assistant.output
    return Settings(
        gateway=assistant.gateway,
        egress=list(assistant.egress),
        resources=assistant.resources,
        config=CodexConfig.model_validate(config),
        turn=AppServerTurnOptions.model_validate(turn),
        plan=assistant.permission is Permission.PLAN,
        tools=[_tool(tool) for tool in assistant.tools],
        review=extension.review,
    )


def _server(server: Server) -> dict[str, Any]:
    if server.url is not None:
        return {"url": server.url} | ({"http_headers": dict(server.headers)} if server.headers else {})
    return {"command": server.command, "args": list(server.args)} | ({"env": dict(server.env)} if server.env else {})


def _tool(tool: Tool) -> protocol.DynamicToolSpec:
    spec = {"type": "function", "name": tool.name, "description": tool.description, "inputSchema": tool.parameters}
    return protocol.DynamicToolSpec.model_validate(spec)
