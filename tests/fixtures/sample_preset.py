from __future__ import annotations

from ds_agent.config import Settings
from ds_agent.presets.base import AgentPreset
from ds_agent.registry import ToolRegistry


class SamplePreset(AgentPreset):
    name = "sample"
    description = "Test-only echo preset."

    def register(self, registry: ToolRegistry, settings: Settings) -> None:
        @registry.register(
            name="echo",
            description="Echo text.",
            parameters={
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        )
        def echo(arguments: dict[str, str]) -> dict[str, object]:
            return {"ok": True, "text": arguments["text"]}

    def system_prompt(self, settings: Settings) -> str:
        return "Echo mode is active."


PRESET = SamplePreset()

