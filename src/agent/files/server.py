import asyncio
import copy
import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, Final, cast

from mcp.types import CallToolResult, Implementation
from mcp.types import Tool as Definition

from agent.config import Assistant
from agent.files import rulesync
from agent.files.render import PLUGINS, check, plugins
from agent.files.tree import Invalid, change
from agent.session.tools import text

SERVER: Final = "rulesync"
GITHUB: Final = "github.com"
PLUGIN: Final = "plugin"
OFFERED: Final = ("rule", "command", "subagent", "skill", "mcp", "permissions", "hooks", PLUGIN, "add", "fetch", "docs")
GUIDE: Final = (
    f"Only the features {', '.join(OFFERED)} are available: every saved change is generated automatically into the "
    "user-level configuration of whichever agent harness this assistant runs on (Claude Code, Codex CLI or Deep Agents "
    "Code) and applies to every thread, so never generate, import or init. Use this tool for every rule, skill, "
    "subagent, command, MCP server, hook, permission or plugin the user asks for, never a harness's own installer or "
    "a hand-written file. Paths in results are inside the Rulesync source, not the workspace, so never show them to "
    "the user as file locations. Leave targets out of the frontmatter, "
    "which keeps it working on every harness, unless the user asks for a specific harness. "
    "Rules: targetPathFromCwd is .rulesync/rules/<name>.md. Skills: targetPathFromCwd is the skill directory "
    ".rulesync/skills/<name>, never its SKILL.md; body is the SKILL.md text and otherFiles holds the rest. "
    "Plugins: a Claude Code or Codex plugin is installed by the agent harness itself from its marketplace. Register it "
    f"with the {PLUGIN} feature, which gets, puts and deletes a JSON content of marketplaces, mapping each "
    "marketplace name (the name field of its .claude-plugin/marketplace.json) to its https git URL ending in .git, "
    'and plugins as "<plugin>@<marketplace name>", for example '
    f'{{"feature": "{PLUGIN}", "operation": "put", "content": "{{\\"marketplaces\\": '
    '{\\"acme-tools\\": \\"https://github.com/acme/tools.git\\"}, \\"plugins\\": [\\"review@acme-tools\\"]}"}. '
    "Get it first and put back the whole registry: plugins left out are uninstalled. Changes apply from the next "
    "message. "
    'Skills, commands and subagents from a Git repository that is not a marketplace: add with transport "git", for '
    'example {"feature": "add", "operation": "run", "addOptions": {"source": "https://github.com/acme/tools.git", '
    '"transport": "git", "path": "skills", "skills": ["*"]}}.'
)


@dataclass(frozen=True)
class Server:
    scope: str
    assistant: Assistant

    async def describe(self) -> tuple[Implementation, list[Definition], str | None]:
        return await asyncio.to_thread(_describe)

    async def call(self, request: str, name: str, arguments: dict[str, Any]) -> CallToolResult:
        if (feature := arguments.get("feature")) not in OFFERED:
            return text(f"{feature} is not available here; use one of {', '.join(OFFERED)}", failed=True)
        names = self.assistant.sandbox.variables
        edit = _registry(arguments) if feature == PLUGIN else _forward(_credentials(self.assistant), name, arguments)
        try:
            return await asyncio.to_thread(change, self.scope, edit, lambda tree: check(tree, names))
        except Invalid as error:
            return text(f"Nothing was saved: {error}", failed=True)


def _forward(variables: dict[str, str], name: str, arguments: dict[str, Any]) -> Callable[[Path], CallToolResult]:
    def edit(tree: Path) -> CallToolResult:
        return asyncio.run(_call(tree.parent, variables, name, arguments))

    return edit


def _registry(arguments: dict[str, Any]) -> Callable[[Path], CallToolResult]:
    operation, content = arguments.get("operation"), arguments.get("content")

    def edit(tree: Path) -> CallToolResult:
        path = tree / PLUGINS
        match operation:
            case "get":
                pass
            case "put" if isinstance(content, str):
                path.write_text(content, encoding="utf-8")
            case "delete":
                path.unlink(missing_ok=True)
            case _:
                return text(f"The {PLUGIN} feature takes get, delete, or put with a JSON content", failed=True)
        saved = plugins(tree).model_dump_json(indent=2)
        return text(json.dumps({"relativePathFromCwd": f".rulesync/{PLUGINS}", "content": saved}, indent=2))

    return edit


def _credentials(assistant: Assistant) -> dict[str, str]:
    logins = assistant.sandbox.git
    headers = [
        (f"http.https://{host}/.extraheader", f"Authorization: Basic {git.basic()}") for host, git in logins.items()
    ]
    config = {"GIT_CONFIG_COUNT": str(len(headers))}
    for index, (key, value) in enumerate(headers):
        config |= {f"GIT_CONFIG_KEY_{index}": key, f"GIT_CONFIG_VALUE_{index}": value}
    github = logins.get(GITHUB)
    return config | ({"GITHUB_TOKEN": github.token.get_secret_value()} if github else {})


@cache
def _describe() -> tuple[Implementation, list[Definition], str | None]:
    return asyncio.run(_probe())


async def _probe() -> tuple[Implementation, list[Definition], str | None]:
    with tempfile.TemporaryDirectory() as scratch:
        async with rulesync.connect(Path(scratch), {}) as client:
            listed = await client.list_tools()
            return (
                Implementation(name=SERVER, version=rulesync.version()),
                [*map(_narrow, listed.tools)],
                client.instructions,
            )


def _narrow(tool: Definition) -> Definition:
    schema = copy.deepcopy(tool.input_schema)
    feature = cast(dict[str, Any], schema.get("properties", {}).get("feature", {}))
    if "enum" in feature:
        feature["enum"] = [name for name in [*feature["enum"], PLUGIN] if name in OFFERED]
    return tool.model_copy(update={"description": f"{tool.description}\n\n{GUIDE}", "input_schema": schema})


async def _call(work: Path, variables: dict[str, str], name: str, arguments: dict[str, Any]) -> CallToolResult:
    (work / "rulesync.jsonc").write_text("{}", encoding="utf-8")
    async with rulesync.connect(work, variables) as client:
        return await client.call_tool(name, arguments)
