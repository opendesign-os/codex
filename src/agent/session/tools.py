from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final, Protocol, cast

from acp.schema import McpError, McpErrorResponse, McpResultResponse
from langchain.agents.middleware.human_in_the_loop import ActionRequest, Decision, HITLRequest
from mcp.types import (
    LATEST_PROTOCOL_VERSION,
    CallToolResult,
    Implementation,
    InitializeResult,
    ListToolsResult,
    ServerCapabilities,
    TextContent,
    ToolsCapability,
)
from mcp.types import Tool as Definition
from pydantic import BaseModel

from agent.config import Tool
from agent.session import human

SERVER: Final = "tools"


class Server(Protocol):
    async def describe(self) -> tuple[Implementation, list[Definition], str | None]: ...

    async def call(self, request: str, name: str, arguments: dict[str, Any]) -> CallToolResult: ...


@dataclass(frozen=True)
class Tools:
    tools: list[Tool]
    decide: Callable[[str, HITLRequest], Awaitable[Decision]]

    async def describe(self) -> tuple[Implementation, list[Definition], str | None]:
        listed = [
            Definition(name=tool.name, description=tool.description, input_schema=tool.parameters)
            for tool in self.tools
        ]
        return Implementation(name=SERVER, version="1.0.0"), listed, None

    async def call(self, request: str, name: str, arguments: dict[str, Any]) -> CallToolResult:
        if not any(tool.name == name for tool in self.tools):
            return text(f"No tool {name}", failed=True)
        action = ActionRequest(name=name, args=arguments, description=human.describe(name, arguments))
        decision = await self.decide(
            human.key("tool", [SERVER, request, name, arguments]), human.review(action, ["respond", "reject"])
        )
        match decision:
            case {"type": "respond", "message": str() as message}:
                return text(message)
            case {"type": "reject", "message": str() as message}:
                return text(message, failed=True)
            case _:
                return text("The user declined the tool call", failed=True)


async def answer(
    server: Server, request: str, method: str, params: dict[str, Any]
) -> McpResultResponse | McpErrorResponse:
    match method:
        case "initialize":
            info, _, instructions = await server.describe()
            version = str(params.get("protocolVersion", LATEST_PROTOCOL_VERSION))
            capabilities = ServerCapabilities(tools=ToolsCapability())
            return _result(
                InitializeResult(
                    protocol_version=version, capabilities=capabilities, server_info=info, instructions=instructions
                )
            )
        case "tools/list":
            _, listed, _ = await server.describe()
            return _result(ListToolsResult(tools=listed))
        case "tools/call":
            arguments = cast(dict[str, Any], params.get("arguments") or {})
            return _result(await server.call(request, str(params.get("name")), arguments))
        case "ping":
            return McpResultResponse(result={})
        case _:
            return McpErrorResponse(error=McpError(code=-32601, message=f"Method not found: {method}"))


def text(content: str, *, failed: bool = False) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=content)], is_error=failed)


def _result(model: BaseModel) -> McpResultResponse:
    return McpResultResponse(result=model.model_dump(mode="json", by_alias=True, exclude_none=True))
