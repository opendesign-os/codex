import hmac
from typing import Any, Final

from langgraph_sdk import Auth

from agent.config import env

FIXED: Final = ("gateway", "sandbox", "extensions")

auth = Auth()


@auth.authenticate
async def authenticate(headers: dict[bytes, bytes]) -> str:
    if not hmac.compare_digest(headers.get(b"x-api-key", b""), env.token.get_secret_value().encode()):
        raise Auth.exceptions.HTTPException(status_code=401, detail="Missing or invalid x-api-key header")
    return "anonymous"


@auth.on.threads.create_run
async def run(ctx: Auth.types.AuthContext, value: Auth.types.on.threads.create_run.value) -> None:
    _guard(value.get("kwargs", {}).get("context"))


@auth.on.crons.create
async def schedule(ctx: Auth.types.AuthContext, value: Auth.types.on.crons.create.value) -> None:
    _guard(value.get("payload", {}).get("context"))


@auth.on.crons.update
async def reschedule(ctx: Auth.types.AuthContext, value: Auth.types.on.crons.update.value) -> None:
    _guard((value.get("payload") or {}).get("context"))


def _guard(context: Any) -> None:
    if isinstance(context, dict) and (fixed := [key for key in FIXED if key in context]):
        raise Auth.exceptions.HTTPException(
            status_code=403, detail=f"Set {', '.join(fixed)} on the assistant, not on a run"
        )
