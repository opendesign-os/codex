import asyncio
import json
import logging
import secrets
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from importlib.metadata import version
from typing import Final, Literal

from codex.app_server import AppServerInitializeOptions, AppServerWebSocketOptions, AsyncAppServerClient
from codex.app_server.transports import AsyncWebSocketTransport
from opensandbox import Sandbox, SandboxManager
from opensandbox.config import ConnectionConfig
from opensandbox.models.sandboxes import (
    PVC,
    Credential,
    CredentialAuth,
    CredentialBinding,
    CredentialMatch,
    CredentialProxyConfig,
    Host,
    InlineCredentialSource,
    NetworkPolicy,
    NetworkRule,
    SandboxFilter,
    SandboxInfo,
    Volume,
)

from agent.config.adapter import Settings
from agent.config.env import env
from agent.sandbox import server
from agent.sandbox.crypto import sign

logger = logging.getLogger(__name__)

PROJECT: Final = "codex"
IMAGE: Final = f"opensandbox-codex:{version('openai-codex-cli-bin')}"
PLACEHOLDER: Final = "injected-by-credential-vault"
CONNECTION: Final = ConnectionConfig()


@dataclass(frozen=True)
class Lease:
    sandbox: Sandbox
    url: str
    token: str


async def acquire(scope: str, settings: Settings) -> Lease:
    labels = {"agentos.project": PROJECT, "agentos.scope": scope}
    fingerprint = _fingerprint(settings)
    found = await _prune(labels, fingerprint)
    if found is None:
        nonce = secrets.token_hex(16)
        sandbox = await _create(settings, {**labels, "agentos.nonce": nonce, "agentos.fingerprint": fingerprint})
    else:
        nonce = (found.metadata or {})["agentos.nonce"]
        sandbox = await Sandbox.connect(found.id, connection_config=CONNECTION)
        await sandbox.renew(env.idle)
    return Lease(sandbox, await server.url(sandbox), server.token(scope, nonce))


@asynccontextmanager
async def connect(lease: Lease) -> AsyncGenerator[AsyncAppServerClient]:
    client = AsyncAppServerClient(
        AsyncWebSocketTransport(lease.url, AppServerWebSocketOptions(bearer_token=lease.token)),
        AppServerInitializeOptions(experimental_api=True),
    )
    try:
        async with keepalive(lease.sandbox), client:
            yield client
    finally:
        await lease.sandbox.close()


@asynccontextmanager
async def keepalive(sandbox: Sandbox) -> AsyncGenerator[Sandbox]:
    async def renew() -> None:
        while True:
            await asyncio.sleep(env.idle.total_seconds() / 3)
            try:
                await sandbox.renew(env.idle)
            except Exception:
                logger.exception("Failed to renew sandbox %s", sandbox.id)

    task = asyncio.create_task(renew())
    try:
        yield sandbox
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def _prune(labels: dict[str, str], fingerprint: str) -> SandboxInfo | None:
    manager = await SandboxManager.create(CONNECTION)
    try:
        page = await manager.list_sandbox_infos(SandboxFilter(states=["Running"], metadata=labels))
        current = [info for info in page.sandbox_infos if _matches(info, fingerprint)]
        keep = max(current, key=lambda info: info.created_at, default=None)
        for info in page.sandbox_infos:
            if info is not keep:
                await manager.kill_sandbox(info.id)
        return keep
    finally:
        await manager.close()


async def _create(settings: Settings, metadata: dict[str, str]) -> Sandbox:
    scope = metadata["agentos.scope"]
    gateway = settings.gateway.url
    host = gateway.host
    if host is None:
        raise ValueError(f"gateway.url has no host: {gateway}")
    scheme: Literal["http", "https"] = "https" if gateway.scheme == "https" else "http"
    data = Volume(
        name="data", pvc=PVC(claimName=f"agentos-{PROJECT}-{scope}", createIfNotExists=True), mountPath="/data"
    )
    skills = Volume(
        name="skills",
        host=Host(path=f"{env.mount}/.agent/skills/{scope}"),
        mountPath="/etc/codex/skills",
        readOnly=True,
    )
    sandbox = await Sandbox.create(
        IMAGE,
        timeout=env.idle,
        ready_timeout=timedelta(minutes=2),
        health_check=server.ready,
        env={server.CREDENTIAL: PLACEHOLDER},
        metadata=metadata,
        resource=settings.resources.model_dump(),
        volumes=[data, skills],
        entrypoint=server.command(settings, server.token(scope, metadata["agentos.nonce"])),
        network_policy=NetworkPolicy(
            defaultAction="deny",
            egress=[NetworkRule(action="allow", target=target) for target in (host, *settings.egress)],
        ),
        credential_proxy=CredentialProxyConfig(enabled=True),
        connection_config=CONNECTION,
    )
    try:
        await sandbox.credential_vault.create(
            credentials=[
                Credential(name="gateway", source=InlineCredentialSource(value=settings.gateway.key.get_secret_value()))
            ],
            bindings=[
                CredentialBinding(
                    name="gateway",
                    match=CredentialMatch(schemes=[scheme], hosts=[host]),
                    auth=CredentialAuth(type="bearer", credential="gateway"),
                )
            ],
        )
    except BaseException:
        await sandbox.kill()
        await sandbox.close()
        raise
    logger.info("Created sandbox %s for scope %s", sandbox.id, scope)
    return sandbox


def _matches(info: SandboxInfo, fingerprint: str) -> bool:
    image = info.image.image if info.image else None
    return image == IMAGE and (info.metadata or {}).get("agentos.fingerprint") == fingerprint


def _fingerprint(settings: Settings) -> str:
    shape = {
        "gateway": str(settings.gateway.url),
        "key": settings.gateway.key.get_secret_value(),
        "provider": server.PROVIDER,
        "egress": sorted(set(settings.egress)),
        "pinned": settings.pinned,
        "resources": settings.resources.model_dump(),
        "mount": env.mount,
    }
    return sign(json.dumps(shape, sort_keys=True))[:32]
