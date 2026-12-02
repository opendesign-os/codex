from typing import Any, Final

from acp.schema import (
    AcpMcpServer,
    AgentCapabilities,
    HttpMcpServer,
    McpError,
    McpErrorResponse,
    McpResultResponse,
    McpServerStdio,
    SseMcpServer,
)
from langchain.agents.middleware.human_in_the_loop import Decision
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

SERVER: Final = "tools"

type McpServer = HttpMcpServer | SseMcpServer | AcpMcpServer | McpServerStdio


def servers(tools: list[Tool], capabilities: AgentCapabilities | None) -> list[McpServer]:
    if not tools:
        return []
    if capabilities is None or capabilities.mcp_capabilities is None or not capabilities.mcp_capabilities.acp:
        raise ValueError("The agent cannot call the assistant's tools: it has no MCP over ACP")
    return [AcpMcpServer(type="acp", name=SERVER, server_id=SERVER)]


def answer(
    tools: list[Tool], server: str, method: str, params: dict[str, Any]
) -> McpResultResponse | McpErrorResponse | None:
    if server != SERVER:
        return McpErrorResponse(error=McpError(code=-32602, message=f"No MCP server {server}"))
    match method:
        case "initialize":
            version = str(params.get("protocolVersion", LATEST_PROTOCOL_VERSION))
            info = Implementation(name=SERVER, version="1.0.0")
            return _result(
                InitializeResult(
                    protocol_version=version, capabilities=ServerCapabilities(tools=ToolsCapability()), server_info=info
                )
            )
        case "tools/list":
            listed = [
                Definition(name=tool.name, description=tool.description, input_schema=tool.parameters) for tool in tools
            ]
            return _result(ListToolsResult(tools=listed))
        case "ping":
            return McpResultResponse(result={})
        case "tools/call" if any(tool.name == params.get("name") for tool in tools):
            return None
        case "tools/call":
            return _result(
                CallToolResult(content=[TextContent(type="text", text=f"No tool {params.get('name')}")], is_error=True)
            )
        case _:
            return McpErrorResponse(error=McpError(code=-32601, message=f"Method not found: {method}"))


def outcome(decision: Decision) -> McpResultResponse:
    match decision:
        case {"type": "respond", "message": str() as text}:
            failed = False
        case {"type": "reject", "message": str() as text}:
            failed = True
        case _:
            text, failed = "The user declined the tool call", True
    return _result(CallToolResult(content=[TextContent(type="text", text=text)], is_error=failed))


def _result(model: BaseModel) -> McpResultResponse:
    return McpResultResponse(result=model.model_dump(mode="json", by_alias=True, exclude_none=True))
