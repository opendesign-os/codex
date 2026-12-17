import asyncio
import hashlib
import hmac
import json
import logging
import secrets
from collections.abc import AsyncGenerator, Collection
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Final

from opensandbox import Sandbox, SandboxManager
from opensandbox.config import ConnectionConfig
from opensandbox.models.sandboxes import (
    CredentialProxyConfig,
    Host,
    NetworkPolicy,
    NetworkRule,
    SandboxFilter,
    SandboxInfo,
    Volume,
)

from agent.adapters import Adapter, Launch
from agent.config import Assistant, env
from agent.sandbox import bridge, vault, workspace
from agent.sandbox.bridge import Socket

logger = logging.getLogger(__name__)

PROJECT: Final = "codex"
CONNECTION: Final = ConnectionConfig()


@dataclass(frozen=True)
class Lease:
    sandbox: Sandbox
    token: str
    ttl: timedelta | None


async def acquire(scope: str, adapter: Adapter, assistant: Assistant) -> Lease:
    labels = {"agentos.project": PROJECT, "agentos.scope": scope}
    ttl = assistant.sandbox.ttl
    fingerprint = _fingerprint(adapter, assistant)
    found = await _prune(labels, _image(adapter, assistant), fingerprint)
    if found is None:
        nonce = secrets.token_hex(16)
        token = _sign(f"bridge:{scope}:{nonce}")
        metadata = {**labels, "agentos.nonce": nonce, "agentos.fingerprint": fingerprint}
        sandbox = await _create(adapter, assistant, metadata, token)
    else:
        token = _sign(f"bridge:{scope}:{(found.metadata or {})['agentos.nonce']}")
        sandbox = await Sandbox.connect(found.id, connection_config=CONNECTION)
        if ttl:
            await sandbox.renew(ttl)
    return Lease(sandbox, token, ttl)


@asynccontextmanager
async def connect(
    lease: Lease, thread: str, launch: Launch, servers: Collection[str], version: str
) -> AsyncGenerator[Socket]:
    spec = {
        "command": launch.command,
        "env": launch.env,
        "cwd": workspace.path(thread),
        "servers": {server: bridge.address(server) for server in servers},
        "version": version,
    }
    try:
        async with _keepalive(lease), bridge.connect(lease.sandbox, lease.token, thread, spec) as socket:
            yield socket
    finally:
        await lease.sandbox.close()


@asynccontextmanager
async def _keepalive(lease: Lease) -> AsyncGenerator[None]:
    ttl = lease.ttl
    if ttl is None:
        yield
        return

    async def renew() -> None:
        while True:
            await asyncio.sleep(ttl.total_seconds() / 3)
            try:
                await lease.sandbox.renew(ttl)
            except Exception:
                logger.exception("Failed to renew sandbox %s", lease.sandbox.id)

    task = asyncio.create_task(renew())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def _prune(labels: dict[str, str], image: str, fingerprint: str) -> SandboxInfo | None:
    manager = await SandboxManager.create(CONNECTION)
    try:
        page = await manager.list_sandbox_infos(SandboxFilter(states=["Running"], metadata=labels))
        current = [
            info
            for info in page.sandbox_infos
            if info.image is not None
            and info.image.image == image
            and (info.metadata or {}).get("agentos.fingerprint") == fingerprint
        ]
        keep = max(current, key=lambda info: info.created_at, default=None)
        for info in page.sandbox_infos:
            if info is not keep:
                await manager.kill_sandbox(info.id)
        return keep
    finally:
        await manager.close()


async def _create(adapter: Adapter, assistant: Assistant, metadata: dict[str, str], token: str) -> Sandbox:
    scope = metadata["agentos.scope"]
    placeholders = vault.issue(assistant)
    sandbox = await Sandbox.create(
        _image(adapter, assistant),
        timeout=assistant.sandbox.ttl,
        ready_timeout=timedelta(minutes=2),
        health_check=bridge.ready,
        env={
            **assistant.sandbox.env,
            **{name: placeholders[name] for name in assistant.sandbox.secrets},
            **adapter.env(assistant, placeholders[vault.GATEWAY]),
        },
        metadata=metadata,
        resource=assistant.sandbox.model_dump(include={"cpu", "memory"}),
        volumes=_volumes(adapter, scope),
        entrypoint=bridge.entrypoint(token),
        network_policy=_network(assistant),
        credential_proxy=CredentialProxyConfig(enabled=True),
        connection_config=CONNECTION,
    )
    try:
        await vault.install(sandbox, assistant, placeholders)
    except BaseException:
        await sandbox.kill()
        await sandbox.close()
        raise
    logger.info("Created %s sandbox %s for assistant %s", adapter.name, sandbox.id, scope)
    return sandbox


def _volumes(adapter: Adapter, scope: str) -> list[Volume]:
    base = f"assistants/{scope}"
    volumes = [
        Volume(
            name="config", host=Host(path=f"{env.host}/{base}/{adapter.name}"), mountPath=bridge.SOURCE, readOnly=True
        )
    ]
    for index, path in enumerate(adapter.sessions):
        kept = f"{base}/sessions/{adapter.name}/{path}"
        (Path(env.mount) / kept).mkdir(parents=True, exist_ok=True)
        volumes.append(
            Volume(name=f"session-{index}", host=Host(path=f"{env.host}/{kept}"), mountPath=f"{bridge.HOME}/{path}")
        )
    return volumes


def _network(assistant: Assistant) -> NetworkPolicy:
    sandbox = assistant.sandbox
    if not sandbox.egress:
        return NetworkPolicy(defaultAction="allow")
    hosts = [host for secret in sandbox.secrets.values() for host in secret.hosts]
    allowed = dict.fromkeys((assistant.gateway.url.host or "", *sandbox.egress, *hosts, *sandbox.git))
    return NetworkPolicy(defaultAction="deny", egress=[NetworkRule(action="allow", target=host) for host in allowed])


def _image(adapter: Adapter, assistant: Assistant) -> str:
    return f"{adapter.image}-{assistant.sandbox.image}"


def _fingerprint(adapter: Adapter, assistant: Assistant) -> str:
    sandbox = assistant.sandbox
    shape = {
        "image": _image(adapter, assistant),
        "gateway": [str(assistant.gateway.url), adapter.protocol(assistant), assistant.gateway.key.get_secret_value()],
        "sandbox": {
            **sandbox.model_dump(exclude={"image", "secrets", "git", "egress", "ttl"}),
            "resident": sandbox.ttl is None,
            "network": _network(assistant).model_dump(by_alias=True, exclude_none=True),
            "secrets": {
                name: [secret.value.get_secret_value(), sorted(set(secret.hosts))]
                for name, secret in sandbox.secrets.items()
            },
            "git": vault.logins(assistant),
        },
        "mount": env.host,
        "bridge": [bridge.PROTOCOL, bridge.PORT, bridge.SOURCE],
        "sessions": adapter.sessions,
    }
    return _sign(json.dumps(shape, sort_keys=True))[:32]


def _sign(message: str) -> str:
    return hmac.new(env.key.get_secret_value().encode(), message.encode(), hashlib.sha256).hexdigest()
