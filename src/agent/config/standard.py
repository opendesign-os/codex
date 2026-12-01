import re
from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, HttpUrl, SecretStr, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)


class Permission(StrEnum):
    AUTO = "auto"
    EDIT = "edit"
    ASK = "ask"
    PLAN = "plan"


class Gateway(_Strict):
    url: HttpUrl
    key: SecretStr


class Model(_Strict):
    name: str | None = None
    effort: str | None = None


def _cpu(value: str) -> str:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)m?", value)
    if match is None or float(match[1]) <= 0:
        raise ValueError("cpu is a positive number of cores, such as 2, 0.5 or 500m")
    return value


def _memory(value: str) -> str:
    match = re.fullmatch(r"(\d+)(?:Ki|Mi|Gi|Ti|k|M|G|T)", value)
    if match is None or int(match[1]) == 0:
        raise ValueError("memory is a positive size with a unit, such as 512Mi, 4Gi or 4G")
    return value


class Sandbox(_Strict):
    model_config = ConfigDict(
        frozen=True, extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True, coerce_numbers_to_str=True
    )

    cpu: Annotated[str, AfterValidator(_cpu)] = "1"
    memory: Annotated[str, AfterValidator(_memory)] = "2Gi"
    egress: list[str] = Field(default_factory=list[str])
    resident: bool = False


class Server(_Strict):
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict[str, str])
    command: str | None = None
    args: list[str] = Field(default_factory=list[str])
    env: dict[str, str] = Field(default_factory=dict[str, str])

    @model_validator(mode="after")
    def _transport(self) -> Self:
        if (self.url is None) == (self.command is None):
            raise ValueError("an MCP server has a url or a command, not both")
        return self


class Tool(_Strict):
    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


class Assistant(_Strict):
    gateway: Gateway
    model: Model = Field(default_factory=Model)
    permission: Permission = Permission.AUTO
    instructions: str | None = None
    sandbox: Sandbox = Field(default_factory=Sandbox)
    mcp: dict[str, Server] = Field(default_factory=dict[str, Server])
    tools: list[Tool] = Field(default_factory=list[Tool])
    output: dict[str, Any] | None = None
    extensions: dict[str, dict[str, Any]] = Field(default_factory=dict[str, dict[str, Any]])
