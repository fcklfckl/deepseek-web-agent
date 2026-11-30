from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from ds_agent.config import Settings
from ds_agent.registry import ToolRegistry


@dataclass(frozen=True)
class PresetInfo:
    name: str
    description: str
    source: str


class AgentPreset(ABC):
    """A preset contributes a system prompt and a scoped set of tools."""

    name: str
    description: str

    @abstractmethod
    def register(self, registry: ToolRegistry, settings: Settings) -> None:
        raise NotImplementedError

    @abstractmethod
    def system_prompt(self, settings: Settings) -> str:
        raise NotImplementedError

    def info(self, source: str = "builtin") -> PresetInfo:
        return PresetInfo(name=self.name, description=self.description, source=source)

