import uuid
from dataclasses import dataclass
from typing import Annotated, Any, NotRequired, TypedDict

from codex.app_server import (
    AppServerRpcError,
    AppServerThreadForkOptions,
    AppServerThreadResumeOptions,
    AppServerThreadStartOptions,
    AppServerTurnError,
    AsyncAppServerClient,
    AsyncAppServerThread,
    AsyncTurnStream,
)
from codex.protocol import types as protocol
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.graph import END, START, StateGraph, add_messages
from langgraph.runtime import Runtime
from opensandbox import Sandbox

from agent.config.adapter import Settings, adapt
from agent.config.standard import Assistant
from agent.sandbox import home, lifecycle, workspace
from agent.session import content, human, stream


class Input(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


class State(Input):
    session: NotRequired[str]
    head: NotRequired[str | None]
    turn: NotRequired[human.Turn | None]


@dataclass(frozen=True)
class Prompt:
    id: str
    message: HumanMessage | None
    paused: human.Turn | None

    @property
    def answers(self) -> list[human.Answer]:
        return self.paused["answers"] if self.paused else []


@dataclass(frozen=True)
class Runner:
    client: AsyncAppServerClient
    sandbox: Sandbox
    settings: Settings
    cwd: str
    head: str | None

    async def open(self, session: str | None) -> AsyncAppServerThread:
        found = await self.read(session) if session else None
        if found is None:
            options = AppServerThreadStartOptions(
                cwd=self.cwd, config=self.settings.config, dynamic_tools=list(self.settings.tools)
            )
            return await self.client.start_thread(options)
        if found.cwd.root != self.cwd:
            await workspace.copy(self.sandbox, found.cwd.root, self.cwd)
            return await self.fork(found)
        if _diverged(found, self.head):
            return await self.fork(found)
        options = AppServerThreadResumeOptions(cwd=self.cwd, config=self.settings.config)
        return await self.client.resume_thread(found.id, options)

    async def read(self, session: str) -> protocol.Thread | None:
        try:
            return await self.client.read_thread(session, include_turns=True)
        except AppServerRpcError:
            return None

    async def fork(self, source: protocol.Thread) -> AsyncAppServerThread:
        origin = await self.client.resume_thread(source.id)
        options = AppServerThreadForkOptions(cwd=self.cwd, config=self.settings.config, last_turn_id=self.head)
        return await origin.fork(options)

    async def follow(self, thread: AsyncAppServerThread, prompt: Prompt) -> AsyncTurnStream | None:
        current = stream.active(thread)
        if prompt.paused and current and current.id == prompt.paused["id"]:
            return stream.attach(self.client, thread, current)
        if current:
            await stream.abandon(self.client, thread.id, current)
        if prompt.message is None:
            return None
        if self.settings.review is not None:
            return await thread.review(target=self.settings.review)
        options = self.settings.options(prompt.id, thread.snapshot.model)
        return await thread.run(content.inputs(prompt.message.content), options)


async def run(state: State, runtime: Runtime[Assistant]) -> dict[str, Any]:
    settings = adapt(runtime.context)
    thread = runtime.execution_info.thread_id if runtime.execution_info else None
    if runtime.server_info is None or thread is None:
        raise RuntimeError("A Codex run needs its thread and assistant")
    prompt = _prompt(state)
    head = state.get("head")
    waiting: human.Turn | None = None
    reason: str | None = None

    lease = await lifecycle.acquire(runtime.server_info.assistant_id, settings)
    async with lifecycle.connect(lease) as client:
        cwd = await workspace.prepare(lease.sandbox, thread)
        problems = await home.sync(lease.sandbox)
        relay = stream.Relay(client, human.Inbox(client, prompt.answers), prompt.id)
        runner = Runner(client, lease.sandbox, settings, cwd, head)
        codex = await runner.open(state.get("session"))
        turn = await runner.follow(codex, prompt)
        if turn is None:
            reason = "the turn waiting for an answer is no longer running"
        else:
            try:
                outcome = await relay.run(turn)
            except AppServerTurnError as error:
                reason = str(error)
            else:
                if isinstance(outcome, protocol.Turn):
                    reason = stream.failure(outcome)
                    head = outcome.id
                else:
                    waiting = human.Turn(id=turn.turn_id, prompt=prompt.id, request=outcome, answers=prompt.answers)

    transcript = relay.transcript
    if problems:
        notice = "\n".join(["Skipped while syncing the assistant directory:", *(f"- {item}" for item in problems)])
        transcript.insert(0, AIMessage(id=str(uuid.uuid4()), content=notice))
    if reason:
        transcript.append(AIMessage(id=str(uuid.uuid4()), content=f"Codex stopped: {reason}"))
    return {"session": codex.id, "head": head, "messages": transcript, "turn": waiting}


async def answer(state: State) -> dict[str, Any]:
    turn = state.get("turn")
    if turn is None:
        raise RuntimeError("No Codex turn is waiting for an answer")
    return {"turn": human.ask(turn)}


def route(state: State) -> str:
    turn = state.get("turn")
    return "human" if turn and turn["request"] else END


def _diverged(thread: protocol.Thread, head: str | None) -> bool:
    ids = [turn.id for turn in thread.turns]
    after = thread.turns[ids.index(head) + 1 :] if head in ids else thread.turns
    return head is not None and any(turn.status.root == "completed" for turn in after)


def _prompt(state: State) -> Prompt:
    messages, turn = state["messages"], state.get("turn")
    asked = [message.id for message in messages if isinstance(message, HumanMessage)]
    if turn and asked and asked[-1] == turn["prompt"]:
        return Prompt(id=turn["prompt"], message=None, paused=turn)
    latest = messages[-1] if messages else None
    if not isinstance(latest, HumanMessage) or latest.id is None:
        raise ValueError("Codex acts on the thread's latest message, which must be a user message")
    return Prompt(id=latest.id, message=latest, paused=None)


graph = (
    StateGraph(State, input_schema=Input, context_schema=Assistant)
    .add_node("codex", run)  # pyright: ignore[reportUnknownMemberType]
    .add_node("human", answer)  # pyright: ignore[reportUnknownMemberType]
    .add_edge(START, "codex")
    .add_conditional_edges("codex", route, ["human", END])
    .add_edge("human", "codex")
    .compile(name="codex")  # pyright: ignore[reportUnknownMemberType]
)
