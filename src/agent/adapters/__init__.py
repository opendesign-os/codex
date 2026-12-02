from agent.adapters.base import Adapter, Launch
from agent.adapters.claude import Claude
from agent.adapters.codex import Codex
from agent.adapters.deepagents import Deepagents

ADAPTERS: dict[str, Adapter] = {adapter.name: adapter for adapter in (Codex(), Claude(), Deepagents())}

__all__ = ["ADAPTERS", "Adapter", "Launch"]
