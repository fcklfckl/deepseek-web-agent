from __future__ import annotations

import inspect
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from ds_agent.errors import AgentError, ToolError


ToolHandler = Callable[[dict[str, Any]], str | Mapping[str, Any]]


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    parameters: Mapping[str, Any]
    handler: ToolHandler = field(compare=False, repr=False)

    def openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": dict(self.parameters),
            },
        }


class ToolRegistry:
    """A small preset-scoped registry matching OpenAI/DeepSeek tool schemas."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}

    def register(
        self,
        *,
        name: str,
        description: str,
        parameters: Mapping[str, Any],
    ) -> Callable[[ToolHandler], ToolHandler]:
        if not name or not name.replace("_", "").isalnum():
            raise ValueError(f"非法工具名: {name!r}")
        if name in self._tools:
            raise ValueError(f"工具名重复注册: {name}")
        function_schema = {
            "type": "object",
            "properties": dict(parameters.get("properties", {})),
            "required": list(parameters.get("required", [])),
            "additionalProperties": False,
        }

        def decorator(handler: ToolHandler) -> ToolHandler:
            self._tools[name] = ToolDefinition(
                name=name,
                description=description,
                parameters=function_schema,
                handler=handler,
            )
            return handler

        return decorator

    def add(self, definition: ToolDefinition) -> None:
        if definition.name in self._tools:
            raise ValueError(f"工具名重复注册: {definition.name}")
        self._tools[definition.name] = definition

    def get(self, name: str) -> ToolDefinition | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def definitions(self) -> list[ToolDefinition]:
        return [self._tools[name] for name in self.names()]

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.openai_schema() for tool in self.definitions()]

    def execute(self, name: str, arguments: dict[str, Any]) -> str:
        tool = self.get(name)
        if tool is None:
            return _json_error(f"未知工具 {name!r}")
        try:
            self._validate_arguments(tool, arguments)
            result = tool.handler(arguments)
            if inspect.isawaitable(result):
                return _json_error(f"工具 {name!r} 返回了异步结果，但当前运行器仅支持同步工具")
            if isinstance(result, str):
                return result
            return json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        except (AgentError, ToolError) as exc:
            return _json_error(str(exc))
        except Exception as exc:
            return _json_error(f"{type(exc).__name__}: {exc}")

    @staticmethod
    def _validate_arguments(tool: ToolDefinition, arguments: dict[str, Any]) -> None:
        if not isinstance(arguments, dict):
            raise ToolError("工具参数必须是 JSON 对象")
        properties = tool.parameters.get("properties", {})
        required = tool.parameters.get("required", [])
        missing = [name for name in required if name not in arguments]
        if missing:
            raise ToolError(f"缺少参数: {', '.join(missing)}")
        unknown = sorted(set(arguments) - set(properties))
        if unknown:
            raise ToolError(f"不支持的参数: {', '.join(unknown)}")


def _json_error(message: str) -> str:
    return json.dumps({"ok": False, "error": message}, ensure_ascii=False)

