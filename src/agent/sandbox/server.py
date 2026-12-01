import hashlib
import json
from typing import Final

import httpx
from opensandbox import Sandbox

from agent.config.adapter import Settings
from agent.sandbox.crypto import sign

PORT: Final = 8080
PROVIDER: Final = "gateway"
CREDENTIAL: Final = "OPENAI_API_KEY"


def token(scope: str, nonce: str) -> str:
    return sign(f"codex-app-server:{scope}:{nonce}")


def command(settings: Settings, secret: str) -> list[str]:
    digest = hashlib.sha256(secret.encode()).hexdigest()
    listen = ["app-server", "--listen", f"ws://0.0.0.0:{PORT}"]
    auth = ["--ws-auth", "capability-token", "--ws-token-sha256", digest]
    return ["codex", *_overrides(settings), *listen, *auth]


async def url(sandbox: Sandbox) -> str:
    endpoint = await sandbox.get_endpoint(PORT)
    return f"{_scheme(sandbox, 'ws')}://{endpoint.endpoint}"


async def ready(sandbox: Sandbox) -> bool:
    endpoint = await sandbox.get_endpoint(PORT)
    async with httpx.AsyncClient(timeout=5.0, headers=endpoint.headers) as http:
        try:
            response = await http.get(f"{_scheme(sandbox, 'http')}://{endpoint.endpoint}/readyz")
        except httpx.HTTPError:
            return False
    return response.status_code == 200


def _scheme(sandbox: Sandbox, plain: str) -> str:
    return f"{plain}s" if sandbox.connection_config.protocol == "https" else plain


def _overrides(settings: Settings) -> list[str]:
    base = str(settings.gateway.url).rstrip("/")
    provider = f"model_providers.{PROVIDER}"
    config: dict[str, object] = {
        "model_provider": PROVIDER,
        f"{provider}.name": PROVIDER,
        f"{provider}.base_url": base,
        f"{provider}.env_key": CREDENTIAL,
    }
    if settings.pinned:
        config["model"] = settings.config.model
    else:
        config[f"{provider}.model_catalog_url"] = f"{base}/models"
        config["features.api_key_model_discovery"] = True
    return [arg for key, value in config.items() for arg in ("--config", f"{key}={json.dumps(value)}")]
