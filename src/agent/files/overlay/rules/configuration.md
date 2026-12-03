---
root: true
targets: ["*"]
description: "How to change this agent's own configuration"
---

# Configuration

Your configuration, meaning rules, skills, subagents, commands, MCP servers, hooks, permissions and plugins, is kept as Rulesync source outside your workspace and shared by every agent harness this assistant runs on. Change it only with the `rulesyncTool` tool of the `rulesync` MCP server. Register Claude Code or Codex plugins with its `plugin` feature, and the agent harness installs them natively; bring skills, commands or subagents from other Git repositories with its `add` feature. The source does not list what plugins bring, so to tell what you can use right now, look at the skills and tools you have.

Never install skills or plugins any other way, such as `/plugin`, `codex plugin` or `dcode plugin`, and never edit `~/.codex`, `~/.claude`, `~/.deepagents` or `~/.agents`: those copies are generated and get overwritten. A saved change takes effect from the next message.
