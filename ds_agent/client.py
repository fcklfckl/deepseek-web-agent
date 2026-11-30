from __future__ import annotations

from typing import Any

from ds_agent.config import Settings
from ds_agent.errors import ConfigError, DeepSeekAPIError, NetworkError
from ds_agent.tools.http import parse_json_response, post_json


class DeepSeekClient:
    """Minimal DeepSeek OpenAI-compatible chat client with tool-call support."""

    def __init__(self, settings: Settings):
        if not settings.api_key:
            raise ConfigError(
                "缺少 DEEPSEEK_API_KEY。请复制 .env.example 为 .env 并填入 DeepSeek API Key。"
            )
        self.settings = settings

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.settings.model,
            "messages": messages,
            "temperature": self.settings.temperature,
            "max_tokens": self.settings.max_tokens,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        try:
            response = post_json(
                self.settings.chat_completions_url,
                payload,
                headers={
                    "Authorization": f"Bearer {self.settings.api_key}",
                    "Accept": "application/json",
                    "User-Agent": self.settings.user_agent,
                },
                timeout=self.settings.http_timeout,
                max_bytes=8_000_000,
                retries=2,
                check_security=True,
                allow_private=self.settings.allow_private_networks,
            )
        except NetworkError as exc:
            if "HTTP 401" in str(exc):
                raise DeepSeekAPIError(
                    "DeepSeek 鉴权失败（401），请检查 DEEPSEEK_API_KEY", 401
                ) from exc
            if "HTTP 402" in str(exc):
                raise DeepSeekAPIError(
                    "DeepSeek 账户余额不足（402），请检查开放平台余额", 402
                ) from exc
            raise

        result = parse_json_response(response)
        choices = result.get("choices")
        if not isinstance(choices, list) or not choices:
            raise DeepSeekAPIError("DeepSeek 响应缺少 choices")
        first = choices[0]
        if not isinstance(first, dict) or not isinstance(first.get("message"), dict):
            raise DeepSeekAPIError("DeepSeek 响应缺少 message")
        return first["message"]

