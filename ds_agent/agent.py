from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

from ds_agent.client import DeepSeekClient
from ds_agent.errors import AgentError
from ds_agent.registry import ToolRegistry


@dataclass(frozen=True)
class ToolEvent:
    phase: str
    name: str
    detail: str = ""


ToolEventHandler = Callable[[ToolEvent], None]


class ChatAgent:
    def __init__(
        self,
        client: DeepSeekClient,
        registry: ToolRegistry,
        system_prompt: str,
        *,
        max_tool_rounds: int = 10,
        max_search_calls: int = 4,
    ) -> None:
        self.client = client
        self.registry = registry
        self.system_prompt = system_prompt
        self.max_tool_rounds = max_tool_rounds
        self.max_search_calls = max_search_calls
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]

    def reset(self) -> None:
        self.messages = [{"role": "system", "content": self.system_prompt}]

    def chat(self, user_text: str, on_tool_event: ToolEventHandler | None = None) -> str:
        text = user_text.strip()
        if not text:
            raise AgentError("消息不能为空")
        self.messages.append({"role": "user", "content": text})
        search_calls = 0
        search_limit_hit = False

        for _round in range(self.max_tool_rounds):
            assistant_message = self.client.complete(
                self.messages,
                self.registry.schemas(),
            )
            tool_calls = assistant_message.get("tool_calls")
            content = _message_content(assistant_message.get("content"))
            assistant_record: dict[str, Any] = {"role": "assistant", "content": content}
            if isinstance(tool_calls, list) and tool_calls:
                assistant_record["tool_calls"] = tool_calls
            self.messages.append(assistant_record)

            if not isinstance(tool_calls, list) or not tool_calls:
                if not content:
                    raise AgentError("DeepSeek 返回了空回复")
                return content

            for tool_call in tool_calls:
                call_id, name, arguments = _parse_tool_call(tool_call)
                self._emit(on_tool_event, ToolEvent("start", name, _summarize_arguments(arguments)))
                if name == "web_search":
                    search_calls += 1
                    if search_calls > self.max_search_calls:
                        search_limit_hit = True
                        result = json.dumps(
                            {
                                "ok": False,
                                "error": (
                                    f"本条消息的 web_search 已调用 {self.max_search_calls} 次。"
                                    "停止换关键词，改用已有搜索结果中的 URL 抓取正文，"
                                    "或基于现有证据直接回答。"
                                ),
                            },
                            ensure_ascii=False,
                        )
                    else:
                        result = self.registry.execute(name, arguments)
                else:
                    result = self.registry.execute(name, arguments)
                result_ok = _result_ok(result)
                self._emit(
                    on_tool_event,
                    ToolEvent(
                        "limit" if search_limit_hit and name == "web_search" else (
                            "finish" if result_ok else "error"
                        ),
                        name,
                        _summarize_tool_result(result),
                    ),
                )
                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": result,
                    }
                )
            if search_limit_hit:
                return self._finish_with_existing_evidence()

        return self._finish_with_existing_evidence()

    def _finish_with_existing_evidence(self) -> str:
        """Force a final answer instead of losing research when the tool budget ends."""
        budget_message = {
            "role": "system",
            "content": (
                "The tool-call budget is exhausted. Do not request more tools. "
                "Answer the user's original question now using the evidence already "
                "collected. Clearly mention any important information you could not "
                "verify, and cite only URLs that appeared in successful tool results."
            ),
        }
        final_messages = [*self.messages, budget_message]
        assistant_message = self.client.complete(final_messages, [])
        content = _message_content(assistant_message.get("content"))
        if not content:
            raise AgentError(
                f"工具调用超过 {self.max_tool_rounds} 轮，且模型未能基于已有资料生成回答。"
            )
        self.messages.append({"role": "assistant", "content": content})
        return content

    @staticmethod
    def _emit(handler: ToolEventHandler | None, event: ToolEvent) -> None:
        if handler is None:
            return
        try:
            handler(event)
        except Exception:
            # A terminal rendering failure must not corrupt the model/tool loop.
            pass


def _parse_tool_call(tool_call: Any) -> tuple[str, str, dict[str, Any]]:
    if not isinstance(tool_call, dict):
        raise AgentError("DeepSeek 返回了无效的 tool_call")
    call_id = str(tool_call.get("id", ""))
    function = tool_call.get("function")
    if not call_id or not isinstance(function, dict):
        raise AgentError("DeepSeek tool_call 缺少 id 或 function")
    name = str(function.get("name", ""))
    raw_arguments = function.get("arguments", "{}")
    if isinstance(raw_arguments, dict):
        arguments = raw_arguments
    elif isinstance(raw_arguments, str):
        try:
            arguments = json.loads(raw_arguments or "{}")
        except json.JSONDecodeError:
            return call_id, name, {}
    else:
        return call_id, name, {}
    if not isinstance(arguments, dict):
        return call_id, name, {}
    return call_id, name, arguments


def _message_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return str(content)


def _result_ok(result: str) -> bool:
    try:
        parsed = json.loads(result)
    except json.JSONDecodeError:
        return True
    return not isinstance(parsed, dict) or parsed.get("ok", True) is not False


def _summarize_arguments(arguments: dict[str, Any]) -> str:
    if "query" in arguments:
        return f"query={arguments['query']}"
    if "url" in arguments:
        return f"url={arguments['url']}"
    text = json.dumps(arguments, ensure_ascii=False)
    return text if len(text) <= 160 else text[:157] + "..."


def _summarize_tool_result(result: str) -> str:
    try:
        parsed = json.loads(result)
    except json.JSONDecodeError:
        return result[:160]
    if not isinstance(parsed, dict):
        return result[:160]
    if parsed.get("ok") is False:
        return str(parsed.get("error", "工具执行失败"))[:240]
    results = parsed.get("results")
    if isinstance(results, list):
        provider = parsed.get("provider", "")
        first_title = ""
        if results and isinstance(results[0], dict):
            first_title = str(results[0].get("title", ""))[:56]
        detail = f"{provider + ' · ' if provider else ''}{len(results)} 条搜索结果"
        return f"{detail} · {first_title}" if first_title else detail
    if parsed.get("url"):
        title = str(parsed.get("title", ""))[:48]
        suffix = f" · {title}" if title else f" · {parsed.get('host', '')}"
        return f"{parsed.get('returned_chars', 0)} 字符{suffix}"
    return "完成"

