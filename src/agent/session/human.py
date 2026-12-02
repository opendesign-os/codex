import hashlib
import json
from typing import Any, TypedDict

from langchain.agents.middleware.human_in_the_loop import (
    ActionRequest,
    Decision,
    DecisionType,
    HITLRequest,
    HITLResponse,
    ReviewConfig,
)
from langgraph.types import interrupt
from pydantic import BaseModel, TypeAdapter

RESPONSE: TypeAdapter[HITLResponse] = TypeAdapter(HITLResponse)


class Request(TypedDict):
    key: str
    value: HITLRequest


class Turn(TypedDict):
    prompt: str
    content: list[dict[str, Any]]
    request: Request | None
    answers: dict[str, Decision]


def key(kind: str, payload: Any) -> str:
    text = json.dumps(payload, sort_keys=True, default=_plain)
    return hashlib.sha256(f"{kind}\0{text}".encode()).hexdigest()[:32]


def describe(name: str, args: dict[str, Any]) -> str:
    return f"Tool execution requires approval\n\nTool: {name}\nArgs: {args}"


def review(action: ActionRequest, allowed: list[DecisionType], schema: dict[str, Any] | None = None) -> HITLRequest:
    config = ReviewConfig(action_name=action["name"], allowed_decisions=allowed)
    if schema is not None:
        config["args_schema"] = schema
    return HITLRequest(action_requests=[action], review_configs=[config])


def ask(turn: Turn) -> Turn:
    request = turn["request"]
    if request is None:
        raise ValueError("No request is waiting for an answer")
    decisions = RESPONSE.validate_python(interrupt(request["value"]))["decisions"]
    allowed = request["value"]["review_configs"][0]["allowed_decisions"]
    if len(decisions) != 1 or decisions[0]["type"] not in allowed:
        raise ValueError(f"Answer with one decision of type {' or '.join(allowed)}")
    answers = {**turn["answers"], request["key"]: decisions[0]}
    return Turn(prompt=turn["prompt"], content=turn["content"], request=None, answers=answers)


def _plain(value: Any) -> Any:
    return (
        value.model_dump(mode="json", by_alias=True, exclude_none=True) if isinstance(value, BaseModel) else str(value)
    )
