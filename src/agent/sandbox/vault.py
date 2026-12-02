import base64
import secrets
from typing import Final, Literal

from opensandbox import Sandbox
from opensandbox.models.sandboxes import (
    Credential,
    CredentialAuth,
    CredentialBinding,
    CredentialMatch,
    CredentialSubstitution,
    InlineCredentialSource,
)

from agent.config import Assistant

GATEWAY: Final = "agent:gateway"


def issue(assistant: Assistant) -> dict[str, str]:
    return {
        name: f"injected-by-credential-vault-{secrets.token_hex(8)}" for name in (GATEWAY, *assistant.sandbox.secrets)
    }


def logins(assistant: Assistant) -> dict[str, str]:
    return {
        host: base64.b64encode(f"{git.username}:{git.token.get_secret_value()}".encode()).decode()
        for host, git in assistant.sandbox.git.items()
    }


async def install(sandbox: Sandbox, assistant: Assistant, placeholders: dict[str, str]) -> None:
    values = {
        GATEWAY: assistant.gateway.key,
        **{name: secret.value for name, secret in assistant.sandbox.secrets.items()},
    }
    credentials = {name: value.get_secret_value() for name, value in values.items()} | logins(assistant)
    await sandbox.credential_vault.create(
        credentials=[
            Credential(name=name, source=InlineCredentialSource(value=value)) for name, value in credentials.items()
        ],
        bindings=[
            *_substitutions(assistant, placeholders),
            *(
                CredentialBinding(
                    name=host, match=CredentialMatch(hosts=[host]), auth=CredentialAuth(type="basic", credential=host)
                )
                for host in assistant.sandbox.git
            ),
        ],
    )


def _substitutions(assistant: Assistant, placeholders: dict[str, str]) -> list[CredentialBinding]:
    gateway = assistant.gateway.url.host or ""
    listed: dict[str, list[str]] = {gateway: [GATEWAY]}
    for name, secret in assistant.sandbox.secrets.items():
        for host in dict.fromkeys(secret.hosts):
            listed.setdefault(host, []).append(name)
    schemes: dict[str, list[Literal["http", "https"]]] = {host: ["https"] for host in listed}
    if assistant.gateway.url.scheme == "http":
        schemes[gateway] = ["http", "https"]
    return [
        CredentialBinding(
            name=f"host:{host}",
            match=CredentialMatch(schemes=schemes[host], hosts=[host]),
            auth=CredentialAuth(
                type="passthrough",
                substitutions=[
                    CredentialSubstitution.model_validate(
                        {"credential": name, "placeholder": placeholders[name], "in": ["header"]}
                    )
                    for name in names
                ],
            ),
        )
        for host, names in listed.items()
    ]
