import asyncio
import logging
from typing import Annotated, Any, Final, NotRequired, TypedDict, cast

import acp
from acp.schema import (
    ClientCapabilities,
    ElicitationCapabilities,
    ElicitationFormCapabilities,
    FileSystemCapabilities,
    Implementation,
    PromptResponse,
)
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.graph import END, START, StateGraph, add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.store.base import BaseStore

from agent import files, sandbox
from agent.adapters import ADAPTERS, Adapter
from agent.config import Assistant
from agent.session import Client, Session, Transcript, Turn, ask, blocks, history, instruction

CAPABILITIES: Final = ClientCapabilities(
    fs=FileSystemCapabilities(read_text_file=False, write_text_file=False),
    terminal=False,
    elicitation=ElicitationCapabilities(form=ElicitationFormCapabilities()),
)
INFO: Final = Implementation(name="agent", version="0.1.0")
SESSIONS: Final = ("sessions",)

logger = logging.getLogger(__name__)


class Unavailable(RuntimeError):
    pass


class Input(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


class State(Input):
    session: NotRequired[str]
    workspace: NotRequired[str]
    head: NotRequired[str | None]
    turn: NotRequired[Turn | None]


async def run(adapter: Adapter, state: State, runtime: Runtime[Assistant]) -> dict[str, Any]:
    assistant = runtime.context
    adapter.check(assistant)
    info, server = runtime.execution_info, runtime.server_info
    if server is None or info is None or info.thread_id is None:
        raise RuntimeError(f"A {adapter.name} run needs its thread and assistant")
    thread, scope = info.thread_id, server.assistant_id
    turn = _turn(state)
    prompt = turn["prompt"]
    cwd = sandbox.path(thread)
    source, workspace = state.get("session"), state.get("workspace", cwd)

    transcript = Transcript(prompt)
    client = Client(transcript, turn["answers"], assistant.tools, {files.SERVER: files.Server(scope, assistant)})
    relays = {name: sandbox.relay(name) for name in client.servers}
    version = await asyncio.to_thread(files.render, adapter, assistant, scope, relays)
    lease = await sandbox.acquire(scope, adapter, assistant)
    copied = workspace != cwd
    if copied:
        await sandbox.copy(lease.sandbox, workspace, cwd)
    if source is not None and await _diverged(runtime.store, source, state.get("head")):
        source = None
    async with (
        sandbox.connect(lease, thread, adapter.launch(assistant), relays, version) as socket,
        acp.connect_to_agent(cast(acp.Client, client), socket, use_unstable_protocol=True) as connection,
    ):
        try:
            agent = await connection.initialize(
                protocol_version=acp.PROTOCOL_VERSION, client_capabilities=CAPABILITIES, client_info=INFO
            )
            current = Session(connection, agent, cwd)
            fresh = await current.open(source, fork=copied)
            client.session = current.id
            content = turn["content"]
            if fresh or not content:
                await current.configure(adapter.options(assistant))
                content = _content(state, prompt, assistant, seeded=fresh and "session" in state)
            try:
                outcome = await current.prompt(content, client)
            except acp.RequestError as error:
                outcome = error
        except ConnectionError as error:
            reason = socket.reason or str(error)
            logger.warning("The agent of thread %s stopped: %s", thread, reason)
            raise Unavailable(f"{reason.partition(':')[0]}; retry the run") from error

    update: dict[str, Any] = {"session": current.id, "workspace": cwd}
    if isinstance(outcome, dict):
        waiting = Turn(prompt=prompt, content=content, request=outcome, answers=turn["answers"])
        return {**update, "messages": transcript.messages(), "turn": waiting}
    if isinstance(outcome, PromptResponse):
        messages, reason = transcript.messages(outcome.usage), outcome.stop_reason
    else:
        messages, reason = transcript.messages(), str(outcome)
    if reason != "end_turn":
        messages.append(AIMessage(id=f"{prompt}-stop", content=f"The agent stopped: {reason}"))
    if runtime.store is not None:
        await runtime.store.aput(SESSIONS, current.id, {"head": prompt})
    return {**update, "head": prompt, "messages": messages, "turn": None}


async def answer(state: State) -> dict[str, Any]:
    turn = state.get("turn")
    if turn is None:
        raise RuntimeError("No turn is waiting for an answer")
    return {"turn": ask(turn)}


def route(state: State) -> str:
    turn = state.get("turn")
    return "human" if turn and turn["request"] else END


def build(adapter: Adapter) -> CompiledStateGraph[State, Assistant, Input, State]:
    async def agent(state: State, runtime: Runtime[Assistant]) -> dict[str, Any]:
        return await run(adapter, state, runtime)

    return (
        StateGraph(State, input_schema=Input, context_schema=Assistant)
        .add_node(adapter.name, agent)  # pyright: ignore[reportUnknownMemberType]
        .add_node("human", answer)  # pyright: ignore[reportUnknownMemberType]
        .add_edge(START, adapter.name)
        .add_conditional_edges(adapter.name, route, ["human", END])
        .add_edge("human", adapter.name)
        .compile(name=adapter.name)  # pyright: ignore[reportUnknownMemberType]
    )


async def _diverged(store: BaseStore | None, source: str, head: str | None) -> bool:
    item = await store.aget(SESSIONS, source) if store is not None else None
    return item is not None and item.value.get("head") != head


def _turn(state: State) -> Turn:
    turn = state.get("turn")
    asked = [message.id for message in state["messages"] if isinstance(message, HumanMessage)]
    if turn and asked and asked[-1] == turn["prompt"]:
        return turn
    latest = state["messages"][-1] if state["messages"] else None
    if not isinstance(latest, HumanMessage) or latest.id is None:
        raise ValueError("A run acts on the thread's latest message, which must be a user message")
    return Turn(prompt=latest.id, content=[], request=None, answers={})


def _content(state: State, prompt: str, assistant: Assistant, *, seeded: bool) -> list[dict[str, Any]]:
    messages = state["messages"]
    index = next(index for index, message in enumerate(messages) if message.id == prompt)
    parts = blocks(messages[index])
    if seeded and index:
        parts.insert(0, history(messages[:index]))
    if assistant.output is not None:
        parts.append(instruction(assistant.output))
    return [part.model_dump(mode="json", by_alias=True, exclude_none=True) for part in parts]


codex = build(ADAPTERS["codex"])
claude = build(ADAPTERS["claude"])
deepagents = build(ADAPTERS["deepagents"])
