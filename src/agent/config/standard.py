import re
from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    StringConstraints,
    model_validator,
)


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)


type Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]
REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(:-[^}]*)?\}")


class Permission(StrEnum):
    AUTO = "auto"
    EDIT = "edit"
    ASK = "ask"
    PLAN = "plan"


class Protocol(StrEnum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"


class Gateway(_Strict):
    url: HttpUrl
    key: SecretStr
    protocol: Protocol | None = None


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


class Secret(_Strict):
    value: SecretStr
    hosts: list[str] = Field(min_length=1)


class Git(_Strict):
    username: str = "x-access-token"
    token: SecretStr


class Sandbox(_Strict):
    model_config = ConfigDict(
        frozen=True, extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True, coerce_numbers_to_str=True
    )

    cpu: Annotated[str, AfterValidator(_cpu)] = "2"
    memory: Annotated[str, AfterValidator(_memory)] = "4Gi"
    egress: list[str] = Field(default_factory=list[str])
    resident: bool = False
    env: dict[Name, str] = Field(default_factory=dict[Name, str])
    secrets: dict[Name, Secret] = Field(default_factory=dict[Name, Secret])
    git: dict[str, Git] = Field(default_factory=dict[str, Git])

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if shared := sorted(self.env.keys() & self.secrets.keys()):
            raise ValueError(f"sandbox.env and sandbox.secrets both define {', '.join(shared)}")
        return self


class Tool(_Strict):
    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


class Assistant(_Strict):
    gateway: Gateway
    model: Model = Field(default_factory=Model)
    permission: Permission = Permission.AUTO
    sandbox: Sandbox = Field(default_factory=Sandbox)
    tools: list[Tool] = Field(default_factory=list[Tool])
    output: dict[str, Any] | None = None
    extensions: dict[str, dict[str, Any]] = Field(default_factory=dict[str, dict[str, Any]])
