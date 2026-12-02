import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any, cast

from acp import CreateElicitationResponse, MessageMcpResponse, RequestError
from acp.client.connection import ClientSideConnection
from acp.schema import (
    AcceptElicitationResponse,
    AllowedOutcome,
    DeclineElicitationResponse,
    DeniedOutcome,
    ElicitationMode,
    ForkSessionResponse,
    InitializeResponse,
    LoadSessionResponse,
    NewSessionResponse,
    PermissionOption,
    PromptRequest,
    PromptResponse,
    RequestPermissionResponse,
    ResumeSessionResponse,
    SessionConfigOptionBoolean,
    SessionConfigOptionSelect,
    SessionConfigSelectGroup,
    SessionModeState,
    ToolCallUpdate,
)
from langchain.agents.middleware.human_in_the_loop import ActionRequest, Decision, HITLRequest
from langgraph.config import get_stream_writer
from pydantic import BaseModel

from agent.config import Tool
from agent.session import human, tools
from agent.session.human import Request
from agent.session.tools import McpServer
from agent.session.transcript import Transcript

type Opened = NewSessionResponse | LoadSessionResponse | ResumeSessionResponse | ForkSessionResponse


class Client:
    def __init__(self, transcript: Transcript, answers: dict[str, Decision], tools: list[Tool]) -> None:
        self.transcript = transcript
        self.answers = answers
        self.tools = tools
        self.session = ""
        self.write = get_stream_writer()
        self.waiting: asyncio.Future[Request] = asyncio.get_running_loop().create_future()

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        self.write(
            {"sessionId": session_id, "update": update.model_dump(mode="json", by_alias=True, exclude_none=True)}
        )
        if session_id == self.session:
            self.transcript.update(update)

    async def auth_status_update(self, **kwargs: Any) -> None:
        return None

    async def request_permission(
        self, session_id: str, tool_call: ToolCallUpdate, options: list[PermissionOption], **kwargs: Any
    ) -> RequestPermissionResponse:
        value = human.review(self.transcript.action(tool_call), ["approve", "reject"])
        decision = await self._decide(human.key("permission", [session_id, tool_call, options]), value)
        kinds = ("allow_once", "allow_always") if decision["type"] == "approve" else ("reject_once", "reject_always")
        chosen = next((option.option_id for kind in kinds for option in options if option.kind == kind), None)
        outcome = AllowedOutcome(outcome="selected", option_id=chosen) if chosen else DeniedOutcome(outcome="cancelled")
        return RequestPermissionResponse(outcome=outcome)

    async def create_elicitation(self, message: str, mode: ElicitationMode, **kwargs: Any) -> CreateElicitationResponse:
        schema = kwargs.get("requested_schema")
        shape = (
            schema.model_dump(mode="json", by_alias=True, exclude_none=True) if isinstance(schema, BaseModel) else None
        )
        value = human.review(ActionRequest(name="elicitation", args={}, description=message), ["edit", "reject"], shape)
        decision = await self._decide(human.key("elicitation", [message, mode, kwargs]), value)
        if decision["type"] == "edit":
            accepted = {"action": "accept", "content": decision["edited_action"]["args"]}
            return AcceptElicitationResponse.model_validate(accepted)
        return DeclineElicitationResponse(action="decline")

    async def mcp_message(
        self,
        server_id: str,
        request_id: str,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
        tool_call_id: str | None = None,
        **kwargs: Any,
    ) -> MessageMcpResponse:
        call = params or {}
        if (reply := tools.answer(self.tools, server_id, method, call)) is not None:
            return reply
        name = str(call.get("name"))
        args = cast(dict[str, Any], call.get("arguments") or {})
        action = ActionRequest(name=name, args=args, description=human.describe(name, args))
        decision = await self._decide(
            human.key("tool", [server_id, request_id, call]), human.review(action, ["respond", "reject"])
        )
        return tools.outcome(decision)

    async def _decide(self, key: str, value: HITLRequest) -> Decision:
        if (decision := self.answers.get(key)) is not None:
            return decision
        if not self.waiting.done():
            self.waiting.set_result(Request(key=key, value=value))
        pending: asyncio.Future[Decision] = asyncio.get_running_loop().create_future()
        return await pending


@dataclass
class Session:
    connection: ClientSideConnection
    agent: InitializeResponse
    cwd: str
    servers: list[McpServer]
    id: str = ""
    options: list[SessionConfigOptionSelect | SessionConfigOptionBoolean] = field(
        default_factory=list[SessionConfigOptionSelect | SessionConfigOptionBoolean]
    )
    modes: SessionModeState | None = None

    async def open(self, source: str | None, *, fork: bool) -> bool:
        if source is not None and (proceed := self._continuation(fork)) is not None:
            try:
                opened = await proceed(session_id=source, cwd=self.cwd, mcp_servers=self.servers)
            except RequestError:
                pass
            else:
                self._take(getattr(opened, "session_id", None) or source, opened)
                return False
        opened = await self.connection.new_session(cwd=self.cwd, mcp_servers=self.servers)
        self._take(opened.session_id, opened)
        return True

    async def configure(self, wanted: dict[str, str]) -> None:
        for key, value in wanted.items():
            option = next((item for item in self.options if item.id == key), None) or next(
                (item for item in self.options if item.category == key), None
            )
            if (
                option is None
                and key == "mode"
                and self.modes
                and any(mode.id == value for mode in self.modes.available_modes)
            ):
                await self.connection.set_session_mode(session_id=self.id, mode_id=value)
                continue
            if not isinstance(option, SessionConfigOptionSelect):
                raise ValueError(f"The agent has no {key} setting")
            allowed = [
                choice.value
                for item in option.options
                for choice in (item.options if isinstance(item, SessionConfigSelectGroup) else [item])
            ]
            if value not in allowed:
                raise ValueError(f"The agent's {option.id} is one of {', '.join(allowed)}, not {value}")
            changed = await self.connection.set_config_option(config_id=option.id, session_id=self.id, value=value)
            self.options = changed.config_options or self.options

    async def prompt(self, content: list[dict[str, Any]], client: Client) -> PromptResponse | Request:
        blocks = PromptRequest.model_validate({"sessionId": self.id, "prompt": content}).prompt
        reply = asyncio.ensure_future(self.connection.prompt(session_id=self.id, prompt=blocks))
        try:
            await asyncio.wait((reply, client.waiting), return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            reply.cancel()
            with suppress(Exception):
                await asyncio.wait_for(self.connection.cancel(session_id=self.id), 5)
            raise
        if reply.done():
            return reply.result()
        await self.connection.close()
        with suppress(ConnectionError):
            await reply
        return client.waiting.result()

    def _continuation(self, fork: bool) -> Callable[..., Awaitable[Opened]] | None:
        capabilities = self.agent.agent_capabilities
        sessions = capabilities.session_capabilities if capabilities else None
        if fork:
            return self.connection.fork_session if sessions and sessions.fork else None
        if sessions and sessions.resume:
            return self.connection.resume_session
        return self.connection.load_session if capabilities and capabilities.load_session else None

    def _take(self, session: str, opened: Opened) -> None:
        self.id = session
        self.options = list(opened.config_options or [])
        self.modes = opened.modes
