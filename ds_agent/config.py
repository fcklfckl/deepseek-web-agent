from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from ds_agent.errors import ConfigError


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value: str | None, default: int, name: str, minimum: int, maximum: int) -> int:
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是整数，当前值为 {value!r}") from exc
    if not minimum <= parsed <= maximum:
        raise ConfigError(f"{name} 必须在 {minimum} 到 {maximum} 之间")
    return parsed


def _as_float(value: str | None, default: float, name: str, minimum: float, maximum: float) -> float:
    if value is None or not value.strip():
        return default
    try:
        parsed = float(value)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是数字，当前值为 {value!r}") from exc
    if not minimum <= parsed <= maximum:
        raise ConfigError(f"{name} 必须在 {minimum} 到 {maximum} 之间")
    return parsed


def load_dotenv(path: Path) -> dict[str, str]:
    """Load a small, predictable subset of dotenv syntax without changing os.environ."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError as exc:
        raise ConfigError(f"无法读取配置文件 {path}: {exc}") from exc

    for line_number, raw_line in enumerate(lines, 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise ConfigError(f"{path}:{line_number} 不是 KEY=VALUE 格式")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            raise ConfigError(f"{path}:{line_number} 缺少变量名")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values


@dataclass(frozen=True)
class Settings:
    api_key: str = field(default="", repr=False)
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    tavily_api_key: str = field(default="", repr=False)
    search_provider: str = "auto"
    presets: tuple[str, ...] = ("research",)
    plugin_dirs: tuple[Path, ...] = ()
    web_search_max_results: int = 5
    web_fetch_max_chars: int = 18000
    max_page_bytes: int = 2_000_000
    max_tool_rounds: int = 10
    max_search_calls: int = 4
    http_timeout: float = 45.0
    temperature: float = 0.2
    max_tokens: int = 4096
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36 DeepSeekWebAgent/1.0"
    )
    allow_private_networks: bool = False

    @property
    def chat_completions_url(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        dotenv_path: Path | None = None,
        project_root: Path | None = None,
    ) -> "Settings":
        root = project_root or Path.cwd()
        file_values = load_dotenv(dotenv_path or root / ".env")
        process_env = dict(os.environ if env is None else env)
        values = {**file_values, **process_env}

        provider = values.get("SEARCH_PROVIDER", "auto").strip().lower()
        if provider not in {"auto", "bing", "sogou", "360", "duckduckgo", "tavily"}:
            raise ConfigError(
                "SEARCH_PROVIDER 只能是 auto、bing、sogou、360、duckduckgo 或 tavily"
            )

        raw_presets = values.get("PRESETS", "research")
        presets = tuple(item.strip() for item in raw_presets.split(",") if item.strip())
        if not presets:
            raise ConfigError("PRESETS 不能为空")

        raw_plugin_dirs = values.get("PLUGIN_DIRS", "plugins")
        plugin_dirs = tuple(
            (root / item.strip()).resolve()
            for item in raw_plugin_dirs.split(";")
            if item.strip()
        )

        base_url = values.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip()
        if not base_url.startswith(("https://", "http://")):
            raise ConfigError("DEEPSEEK_BASE_URL 必须以 https:// 或 http:// 开头")

        return cls(
            api_key=values.get("DEEPSEEK_API_KEY", "").strip(),
            base_url=base_url,
            model=values.get("DEEPSEEK_MODEL", "deepseek-chat").strip() or "deepseek-chat",
            tavily_api_key=values.get("TAVILY_API_KEY", "").strip(),
            search_provider=provider,
            presets=presets,
            plugin_dirs=plugin_dirs,
            web_search_max_results=_as_int(
                values.get("WEB_SEARCH_MAX_RESULTS"), 5, "WEB_SEARCH_MAX_RESULTS", 1, 10
            ),
            web_fetch_max_chars=_as_int(
                values.get("WEB_FETCH_MAX_CHARS"), 18000, "WEB_FETCH_MAX_CHARS", 1000, 50000
            ),
            max_page_bytes=_as_int(
                values.get("MAX_PAGE_BYTES"), 2_000_000, "MAX_PAGE_BYTES", 10000, 10_000_000
            ),
            max_tool_rounds=_as_int(
                values.get("MAX_TOOL_ROUNDS"), 10, "MAX_TOOL_ROUNDS", 1, 20
            ),
            max_search_calls=_as_int(
                values.get("MAX_SEARCH_CALLS"), 4, "MAX_SEARCH_CALLS", 1, 10
            ),
            http_timeout=_as_float(
                values.get("HTTP_TIMEOUT"), 45.0, "HTTP_TIMEOUT", 3.0, 180.0
            ),
            temperature=_as_float(
                values.get("MODEL_TEMPERATURE"), 0.2, "MODEL_TEMPERATURE", 0.0, 2.0
            ),
            max_tokens=_as_int(
                values.get("MODEL_MAX_TOKENS"), 4096, "MODEL_MAX_TOKENS", 256, 32768
            ),
            allow_private_networks=_as_bool(values.get("WEB_ALLOW_PRIVATE"), False),
        )


def parse_plugin_dirs(value: str, root: Path) -> tuple[Path, ...]:
    return tuple((root / item.strip()).resolve() for item in value.split(";") if item.strip())
