from __future__ import annotations

from ds_agent.config import Settings
from ds_agent.presets.base import AgentPreset
from ds_agent.registry import ToolRegistry
from ds_agent.tools.fetch import WebFetchTool
from ds_agent.tools.search import SearchService, WebSearchTool


class ResearchPreset(AgentPreset):
    name = "research"
    description = "启用 web_search 与 web_fetch，用于联网检索和网页正文核验。"

    def register(self, registry: ToolRegistry, settings: Settings) -> None:
        search_service = SearchService(settings)
        WebSearchTool(settings, search_service).register(registry)
        WebFetchTool(settings).register(registry)

    def system_prompt(self, settings: Settings) -> str:
        return (
            "Research mode is enabled. Put factual claims in a clear structure, "
            "prefer primary sources, compare dates when freshness matters, and include "
            "inline source links with a short sources list at the end."
        )

