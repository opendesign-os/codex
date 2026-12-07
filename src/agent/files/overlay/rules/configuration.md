---
root: true
targets: ["*"]
description: "How to change this agent's own configuration"
---

# Configuration

Your configuration, meaning rules, skills, subagents, commands, MCP servers, hooks, permissions and plugins, is kept as Rulesync source outside your workspace and shared by every agent harness this assistant runs on. Whenever the user asks you to create, install, add, change or remove any of these, do it with the `rulesyncTool` tool of the `rulesync` MCP server and nothing else. Register Claude Code or Codex plugins with its `plugin` feature, and the agent harness installs them natively; bring skills, commands or subagents from other Git repositories with its `add` feature. The source does not list what plugins bring, so to tell what you can use right now, look at the skills and tools you have.

Never configure yourself any other way: no `/plugin`, `codex plugin`, `dcode plugin`, `claude mcp add`, `codex mcp add`, skill installers or `npx skills`, and no writing or editing files under `~/.claude`, `~/.claude.json`, `~/.codex`, `~/.agents` or `~/.deepagents`. Those copies are generated from the source and get overwritten, so anything put there by hand is lost. Files that belong to a project in your workspace, such as its own `AGENTS.md` or `.mcp.json`, are ordinary project files and not your configuration.

A saved change takes effect from the next message. The paths `rulesyncTool` returns, such as `.rulesync/skills/<name>`, are inside the Rulesync source, not in the workspace, so never point the user to them; say the change is saved in this assistant's configuration, then installed into the harness's user-level configuration: skills in `~/.claude/skills`, `~/.agents/skills` or `~/.deepagents/agent/skills` and MCP servers in `~/.claude.json`, `~/.codex/config.toml` or `~/.deepagents/.mcp.json`, for Claude Code, Codex and Deep Agents respectively.
