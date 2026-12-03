import difflib
import json
import shlex
from dataclasses import dataclass, field
from typing import Any, Literal, cast

from acp.schema import (
    AgentMessageChunk,
    AgentThoughtChunk,
    ContentToolCallContent,
    FileEditToolCallContent,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
    ToolCallUpdate,
    Usage,
)
from langchain.agents.middleware.human_in_the_loop import ActionRequest
from langchain_core.messages import AIMessage, AIMessageChunk, AnyMessage, BaseMessage, ToolMessage
from langchain_core.messages.ai import UsageMetadata
from langgraph.graph.message import push_message

from agent.session.human import describe

FINISHED = ("completed", "failed")
STANDARD = ("read", "edit", "delete", "move", "search", "execute", "think", "fetch", "switch_mode")
PATHS = ("file_path", "path", "notebook_path")

type Update = ToolCallStart | ToolCallProgress | ToolCallUpdate


@dataclass
class Call:
    id: str
    kind: str = "other"
    tool: str = ""
    title: str = ""
    raw: dict[str, Any] = field(default_factory=dict[str, Any])
    paths: list[str] = field(default_factory=list[str])
    output: str = ""
    terminal: str = ""
    status: str = "pending"
    shown: dict[str, Any] | None = None
    reported: bool = False

    @property
    def name(self) -> str:
        return self.kind if self.kind in STANDARD else self.tool or self.title or "other"

    @property
    def args(self) -> dict[str, Any]:
        match self.kind:
            case "execute":
                return {"command": _command(self.raw.get("command")) or self.title}
            case "read" | "edit" | "delete" | "move" if self.paths:
                return {"path": self.paths[0]}
            case "fetch":
                return {"url": self.raw.get("url") or self.title}
            case "search":
                return {"query": self.raw.get("pattern") or self.raw.get("query") or self.title}
            case _:
                return self.raw or ({"title": self.title} if self.title else {})

    def apply(self, update: Update) -> None:
        meta = update.field_meta or {}
        raw = _args(update.raw_input)
        if meta.get("is_mcp_tool_call"):
            self.kind, raw = "other", _args(raw.get("arguments"))
        else:
            self.kind = update.kind or self.kind
        self.tool = update.name or self.tool
        self.title = update.title or self.title
        self.raw = raw or self.raw
        self.paths = list(dict.fromkeys([*self.paths, *_paths(update, self.raw)]))
        self.output = _output(update) or self.output
        delta = cast(dict[str, Any], meta.get("terminal_output_delta") or {}).get("data")
        self.terminal += delta if isinstance(delta, str) else ""
        self.status = update.status or self.status
        if cast(dict[str, Any], meta.get("terminal_exit") or {}).get("exit_code") not in (None, 0):
            self.status = "failed"

    def message(self) -> AIMessage:
        call = {"id": self.id, "name": self.name, "args": self.args, "type": "tool_call"}
        return AIMessage(id=self.id, content="", tool_calls=[call])

    def result(self) -> ToolMessage:
        status = "success" if self.status == "completed" else "error"
        content = self.terminal or self.output
        return ToolMessage(id=f"{self.id}-output", tool_call_id=self.id, content=content, status=status)


@dataclass
class Text:
    id: str
    kind: Literal["text", "thought"]
    source: str | None
    parts: list[str] = field(default_factory=list[str])

    def message(self) -> AIMessage:
        return AIMessage(id=self.id, content=_content(self.kind, "".join(self.parts)))


@dataclass
class Transcript:
    prompt: str
    entries: list[Text | Call] = field(default_factory=list[Text | Call])
    calls: dict[str, Call] = field(default_factory=dict[str, Call])
    current: Text | None = None

    def update(self, update: Any) -> None:
        match update:
            case AgentMessageChunk(content=TextContentBlock(text=text), message_id=source):
                self.chunk("text", text, source)
            case AgentThoughtChunk(content=TextContentBlock(text=text), message_id=source):
                self.chunk("thought", text, source)
            case ToolCallStart() | ToolCallProgress():
                self.track(update)
            case _:
                pass

    def chunk(self, kind: Literal["text", "thought"], text: str, source: str | None) -> None:
        current = self.current
        if current is None or current.kind != kind or (source is not None and source != current.source):
            current = self.current = Text(f"{self.prompt}-{len(self.entries)}", kind, source)
            self.entries.append(current)
        current.parts.append(text)
        _emit(AIMessageChunk(id=current.id, content=_content(kind, text)))

    def track(self, update: ToolCallStart | ToolCallProgress) -> None:
        call = self.calls.get(update.tool_call_id)
        if call is None:
            self.current = None
            call = self.calls[update.tool_call_id] = Call(update.tool_call_id)
            self.entries.append(call)
        call.apply(update)
        if call.shown != call.args:
            call.shown = dict(call.args)
            _emit(call.message())
        if call.status in FINISHED and not call.reported:
            call.reported = True
            _emit(call.result())

    def action(self, update: ToolCallUpdate) -> ActionRequest:
        probe = Call(update.tool_call_id)
        probe.apply(update)
        matched = (call for call in reversed(self.calls.values()) if probe.raw and call.raw == probe.raw)
        call = self.calls.get(update.tool_call_id) or next(matched, probe)
        return ActionRequest(name=call.name, args=call.args, description=describe(call.name, call.args))

    def messages(self, usage: Usage | None = None) -> list[AnyMessage]:
        messages: list[AnyMessage] = []
        for entry in self.entries:
            messages.append(entry.message())
            if isinstance(entry, Call) and entry.status in FINISHED:
                messages.append(entry.result())
        if usage is not None:
            _attach(messages, usage)
        return messages


def _args(raw: object) -> dict[str, Any]:
    if isinstance(raw, dict):
        return cast(dict[str, Any], raw)
    return {} if raw is None else {"input": raw}


def _command(value: Any) -> str:
    if isinstance(value, list):
        return shlex.join(str(part) for part in cast(list[Any], value))
    return value if isinstance(value, str) else ""


def _paths(update: Update, raw: dict[str, Any]) -> list[str]:
    found = [location.path for location in update.locations or []]
    found += [item.path for item in update.content or [] if isinstance(item, FileEditToolCallContent)]
    return found + [raw[key] for key in PATHS if isinstance(raw.get(key), str)]


def _output(update: Update) -> str:
    pieces: list[str] = []
    for item in update.content or []:
        match item:
            case ContentToolCallContent(content=TextContentBlock(text=text)):
                pieces.append(text)
            case FileEditToolCallContent(path=path, old_text=old, new_text=new):
                pieces.append(
                    "\n".join(difflib.unified_diff((old or "").splitlines(), new.splitlines(), path, path, lineterm=""))
                )
            case _:
                pass
    if pieces:
        return "\n".join(pieces)
    raw = update.raw_output
    return "" if raw is None else raw if isinstance(raw, str) else json.dumps(raw)


def _attach(messages: list[AnyMessage], usage: Usage) -> None:
    spent = UsageMetadata(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        total_tokens=usage.total_tokens,
        input_token_details={
            "cache_read": usage.cached_read_tokens or 0,
            "cache_creation": usage.cached_write_tokens or 0,
        },
        output_token_details={"reasoning": usage.thought_tokens or 0},
    )
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(message := messages[index], AIMessage) and not message.tool_calls:
            messages[index] = message.model_copy(update={"usage_metadata": spent})
            return


def _content(kind: Literal["text", "thought"], text: str) -> str | list[str | dict[str, Any]]:
    return text if kind == "text" else [{"type": "reasoning", "reasoning": text, "index": 0}]


def _emit(message: BaseMessage) -> None:
    push_message(message, state_key=None)
