from __future__ import annotations

import copy
import json
import unittest
from typing import Any

from ds_agent.agent import ChatAgent, ToolEvent
from ds_agent.config import Settings
from ds_agent.registry import ToolRegistry
from ds_agent.tools.search import SearchResult, WebSearchTool


class FakeClient:
    def __init__(self, responses: list[dict[str, Any]]):
        self.responses = responses
        self.requests: list[list[dict[str, Any]]] = []

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        self.requests.append(copy.deepcopy(messages))
        return self.responses.pop(0)


def make_registry() -> ToolRegistry:
    registry = ToolRegistry()

    @registry.register(
        name="echo",
        description="Echo text.",
        parameters={
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    )
    def echo(arguments: dict[str, str]) -> dict[str, Any]:
        return {"ok": True, "text": arguments["text"]}

    return registry


class ChatAgentTests(unittest.TestCase):
    def test_tool_budget_forces_answer_from_existing_evidence(self) -> None:
        class BudgetClient:
            def __init__(self) -> None:
                self.message_requests: list[list[dict[str, Any]]] = []
                self.tool_requests: list[list[dict[str, Any]]] = []

            def complete(
                self,
                messages: list[dict[str, Any]],
                tools: list[dict[str, Any]],
            ) -> dict[str, Any]:
                self.message_requests.append(copy.deepcopy(messages))
                self.tool_requests.append(tools)
                if len(self.tool_requests) <= 2:
                    return {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": f"call_{len(self.tool_requests)}",
                                "type": "function",
                                "function": {
                                    "name": "echo",
                                    "arguments": json.dumps({"text": "evidence"}),
                                },
                            }
                        ],
                    }
                return {
                    "role": "assistant",
                    "content": "根据已获取的资料作答。",
                }

        client = BudgetClient()
        agent = ChatAgent(client, make_registry(), "system", max_tool_rounds=2)

        answer = agent.chat("research question")

        self.assertEqual(answer, "根据已获取的资料作答。")
        self.assertEqual(len(client.tool_requests), 3)
        self.assertTrue(client.tool_requests[0])
        self.assertEqual(client.tool_requests[-1], [])
        final_prompt = client.message_requests[-1][-1]["content"]
        self.assertIn("budget is exhausted", final_prompt)

    def test_search_call_limit_blocks_endless_query_rewrites(self) -> None:
        class SearchClient:
            def __init__(self) -> None:
                self.calls = 0

            def complete(
                self,
                messages: list[dict[str, Any]],
                tools: list[dict[str, Any]],
            ) -> dict[str, Any]:
                self.calls += 1
                if self.calls <= 5:
                    return {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": f"search_{self.calls}",
                                "type": "function",
                                "function": {
                                    "name": "web_search",
                                    "arguments": json.dumps(
                                        {"query": f"query variant {self.calls}"}
                                    ),
                                },
                            }
                        ],
                    }
                return {"role": "assistant", "content": "基于已返回的五组结果作答。"}

        class CountingSearchService:
            def __init__(self) -> None:
                self.calls = 0

            def search(self, query: str, max_results: int | None = None):
                self.calls += 1
                return [
                    SearchResult(
                        title=f"Result {self.calls}",
                        url=f"https://example.com/{self.calls}",
                        snippet="evidence",
                        provider="bing",
                    )
                ]

        settings = Settings(plugin_dirs=())
        search_service = CountingSearchService()
        registry = ToolRegistry()
        WebSearchTool(settings, service=search_service).register(registry)
        events: list[ToolEvent] = []
        agent = ChatAgent(
            SearchClient(),
            registry,
            "system",
            max_tool_rounds=5,
            max_search_calls=4,
        )

        answer = agent.chat("ambiguous question", on_tool_event=events.append)

        self.assertIn("作答", answer)
        self.assertEqual(search_service.calls, 4)
        self.assertTrue(any(event.phase == "limit" for event in events))

    def test_deepseek_tool_call_starts_web_search(self) -> None:
        client = FakeClient(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_search",
                            "type": "function",
                            "function": {
                                "name": "web_search",
                                "arguments": json.dumps(
                                    {"query": "DeepSeek API docs", "max_results": 2}
                                ),
                            },
                        }
                    ],
                },
                {
                    "role": "assistant",
                    "content": "官方文档：[DeepSeek API](https://api-docs.deepseek.com/)",
                },
            ]
        )

        class FakeSearchService:
            def search(self, query: str, max_results: int | None = None):
                return [
                    SearchResult(
                        title="DeepSeek API Docs",
                        url="https://api-docs.deepseek.com/",
                        snippet="Official documentation",
                        provider="duckduckgo",
                    )
                ]

        settings = Settings(plugin_dirs=())
        registry = ToolRegistry()
        WebSearchTool(settings, service=FakeSearchService()).register(registry)
        events: list[ToolEvent] = []
        agent = ChatAgent(client, registry, "system")

        answer = agent.chat("搜索官方文档", on_tool_event=events.append)

        self.assertIn("api-docs.deepseek.com", answer)
        self.assertEqual(events[0].name, "web_search")
        self.assertEqual(events[0].phase, "start")
        tool_payload = json.loads(client.requests[1][-1]["content"])
        self.assertEqual(
            tool_payload["results"][0]["url"], "https://api-docs.deepseek.com/"
        )

    def test_tool_round_trip_preserves_protocol_messages(self) -> None:
        client = FakeClient(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "echo",
                                "arguments": json.dumps({"text": "hello"}),
                            },
                        }
                    ],
                },
                {
                    "role": "assistant",
                    "content": "工具结果：hello [来源](https://example.com)",
                },
            ]
        )
        events: list[ToolEvent] = []
        agent = ChatAgent(client, make_registry(), "system", max_tool_rounds=3)

        answer = agent.chat("请调用工具", on_tool_event=events.append)

        self.assertIn("hello", answer)
        self.assertEqual([event.phase for event in events], ["start", "finish"])
        second_request = client.requests[1]
        tool_message = second_request[-1]
        self.assertEqual(tool_message["role"], "tool")
        self.assertEqual(tool_message["tool_call_id"], "call_1")
        self.assertEqual(json.loads(tool_message["content"])["text"], "hello")
        self.assertEqual(agent.messages[-1]["role"], "assistant")

    def test_tool_error_is_shown_to_model_instead_of_crashing_loop(self) -> None:
        client = FakeClient(
            [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_bad",
                            "type": "function",
                            "function": {
                                "name": "echo",
                                "arguments": json.dumps({"wrong": "arg"}),
                            },
                        }
                    ],
                },
                {"role": "assistant", "content": "工具参数有误。"},
            ]
        )
        events: list[ToolEvent] = []
        agent = ChatAgent(client, make_registry(), "system")

        answer = agent.chat("test", on_tool_event=events.append)

        self.assertEqual(answer, "工具参数有误。")
        self.assertEqual(events[-1].phase, "error")
        tool_result = json.loads(client.requests[1][-1]["content"])
        self.assertFalse(tool_result["ok"])
        self.assertIn("缺少参数", tool_result["error"])

    def test_reset_keeps_only_system_prompt(self) -> None:
        client = FakeClient([{"role": "assistant", "content": "ok"}])
        agent = ChatAgent(client, make_registry(), "system")
        agent.chat("hello")
        agent.reset()
        self.assertEqual(agent.messages, [{"role": "system", "content": "system"}])


if __name__ == "__main__":
    unittest.main()

