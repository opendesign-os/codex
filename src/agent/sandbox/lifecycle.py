import asyncio
import base64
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
    Credential,
    CredentialAuth,
    CredentialBinding,
    CredentialMatch,
    CredentialProxyConfig,
    CredentialSubstitution,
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
from agent.sandbox import home, server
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
    idle: timedelta | None


async def acquire(scope: str, settings: Settings) -> Lease:
    labels = {"agentos.project": PROJECT, "agentos.scope": scope}
    idle = _idle(settings)
    fingerprint = _fingerprint(settings)
    found = await _prune(labels, fingerprint)
    if found is None:
        nonce = secrets.token_hex(16)
        sandbox = await _create(settings, {**labels, "agentos.nonce": nonce, "agentos.fingerprint": fingerprint})
    else:
        nonce = (found.metadata or {})["agentos.nonce"]
        sandbox = await Sandbox.connect(found.id, connection_config=CONNECTION)
        if idle:
            await sandbox.renew(idle)
    return Lease(sandbox, await server.url(sandbox), server.token(scope, nonce), idle)


@asynccontextmanager
async def connect(lease: Lease) -> AsyncGenerator[AsyncAppServerClient]:
    client = AsyncAppServerClient(
        AsyncWebSocketTransport(lease.url, AppServerWebSocketOptions(bearer_token=lease.token)),
        AppServerInitializeOptions(experimental_api=True),
    )
    try:
        async with keepalive(lease), client:
            yield client
    finally:
        await lease.sandbox.close()


@asynccontextmanager
async def keepalive(lease: Lease) -> AsyncGenerator[None]:
    idle = lease.idle
    if idle is None:
        yield
        return

    async def renew() -> None:
        while True:
            await asyncio.sleep(idle.total_seconds() / 3)
            try:
                await lease.sandbox.renew(idle)
            except Exception:
                logger.exception("Failed to renew sandbox %s", lease.sandbox.id)

    task = asyncio.create_task(renew())
    try:
        yield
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
    placeholders = {name: f"{PLACEHOLDER}-{secrets.token_hex(8)}" for name in settings.sandbox.secrets}
    hosts = [target for secret in settings.sandbox.secrets.values() for target in secret.hosts]
    assistant = Volume(name="assistant", host=Host(path=home.directory(env.host, scope)), mountPath=home.ASSISTANT)
    sandbox = await Sandbox.create(
        IMAGE,
        timeout=_idle(settings),
        ready_timeout=timedelta(minutes=2),
        health_check=server.ready,
        env={**placeholders, server.CREDENTIAL: PLACEHOLDER},
        metadata=metadata,
        resource=settings.sandbox.model_dump(include={"cpu", "memory"}),
        volumes=[assistant],
        entrypoint=server.command(settings, server.token(scope, metadata["agentos.nonce"])),
        network_policy=NetworkPolicy(
            defaultAction="deny",
            egress=[
                NetworkRule(action="allow", target=target)
                for target in dict.fromkeys((host, *settings.sandbox.egress, *hosts, *settings.sandbox.git))
            ],
        ),
        credential_proxy=CredentialProxyConfig(enabled=True),
        connection_config=CONNECTION,
    )
    try:
        await sandbox.credential_vault.create(
            credentials=[
                Credential(
                    name="gateway", source=InlineCredentialSource(value=settings.gateway.key.get_secret_value())
                ),
                *(
                    Credential(name=name, source=InlineCredentialSource(value=secret.value.get_secret_value()))
                    for name, secret in settings.sandbox.secrets.items()
                ),
                *(
                    Credential(name=target, source=InlineCredentialSource(value=login))
                    for target, login in _logins(settings).items()
                ),
            ],
            bindings=[
                CredentialBinding(
                    name="gateway",
                    match=CredentialMatch(schemes=[scheme], hosts=[host]),
                    auth=CredentialAuth(type="bearer", credential="gateway"),
                ),
                *(
                    CredentialBinding(
                        name=target,
                        match=CredentialMatch(hosts=[target]),
                        auth=CredentialAuth(type="basic", credential=target),
                    )
                    for target in settings.sandbox.git
                ),
                *_substitutions(settings, placeholders),
            ],
        )
    except BaseException:
        await sandbox.kill()
        await sandbox.close()
        raise
    logger.info("Created sandbox %s for scope %s", sandbox.id, scope)
    return sandbox


def _substitutions(settings: Settings, placeholders: dict[str, str]) -> list[CredentialBinding]:
    names: dict[str, list[str]] = {}
    for name, secret in settings.sandbox.secrets.items():
        for host in dict.fromkeys(secret.hosts):
            names.setdefault(host, []).append(name)
    return [
        CredentialBinding(
            name=f"secrets:{host}",
            match=CredentialMatch(hosts=[host]),
            auth=CredentialAuth(
                type="passthrough",
                substitutions=[
                    CredentialSubstitution.model_validate(
                        {"credential": name, "placeholder": placeholders[name], "in": ["header"]}
                    )
                    for name in listed
                ],
            ),
        )
        for host, listed in names.items()
    ]


def _logins(settings: Settings) -> dict[str, str]:
    return {
        host: base64.b64encode(f"{git.username}:{git.token.get_secret_value()}".encode()).decode()
        for host, git in settings.sandbox.git.items()
    }


def _matches(info: SandboxInfo, fingerprint: str) -> bool:
    image = info.image.image if info.image else None
    return image == IMAGE and (info.metadata or {}).get("agentos.fingerprint") == fingerprint


def _idle(settings: Settings) -> timedelta | None:
    return None if settings.sandbox.resident else env.idle


def _fingerprint(settings: Settings) -> str:
    shape = {
        "gateway": str(settings.gateway.url),
        "key": settings.gateway.key.get_secret_value(),
        "provider": server.PROVIDER,
        "sandbox": {
            **settings.sandbox.model_dump(exclude={"secrets", "git"}),
            "egress": sorted(set(settings.sandbox.egress)),
            "secrets": {
                name: [secret.value.get_secret_value(), sorted(set(secret.hosts))]
                for name, secret in settings.sandbox.secrets.items()
            },
            **({"git": _logins(settings)} if settings.sandbox.git else {}),
        },
        "pinned": settings.pinned,
        "mount": env.host,
        "assistant": home.ASSISTANT,
    }
    return sign(json.dumps(shape, sort_keys=True))[:32]
