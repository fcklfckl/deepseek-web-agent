from __future__ import annotations

import ctypes
import os
import sys
import textwrap
from dataclasses import dataclass

from ds_agent.agent import ToolEvent


@dataclass(frozen=True)
class Palette:
    reset: str = "\033[0m"
    bold: str = "\033[1m"
    dim: str = "\033[2m"
    cyan: str = "\033[36m"
    green: str = "\033[32m"
    yellow: str = "\033[33m"
    red: str = "\033[31m"
    magenta: str = "\033[35m"


PLAIN = Palette(reset="", bold="", dim="", cyan="", green="", yellow="", red="", magenta="")


class TerminalUI:
    def __init__(self, *, color: bool = True):
        configure_terminal_encoding()
        self.color_enabled = color and _supports_color()
        self.p = Palette() if self.color_enabled else PLAIN

    def banner(
        self,
        *,
        version: str,
        model: str,
        provider: str,
        presets: tuple[str, ...],
        tools: list[str],
        has_api_key: bool,
    ) -> None:
        p = self.p
        print(f"\n{p.cyan}{p.bold}◆ DeepSeek Web Agent {version}{p.reset}")
        print(f"{p.dim}{'─' * 58}{p.reset}")
        print(f"  模型     {model}")
        print(f"  搜索     {provider}")
        print(f"  预设     {', '.join(presets)}")
        print(f"  工具     {', '.join(tools) or '(无)'}")
        key_status = (
            f"{p.green}已配置{p.reset}" if has_api_key else f"{p.yellow}未配置{p.reset}"
        )
        print(f"  API Key  {key_status}")
        print(f"{p.dim}{'─' * 58}{p.reset}")
        print(f"{p.dim}输入 /help 查看命令，/quit 退出。{p.reset}\n")

    def user_prompt(self) -> str:
        return f"{self.p.green}{self.p.bold}你 ›{self.p.reset} "

    def info(self, message: str) -> None:
        print(f"{self.p.cyan}·{self.p.reset} {message}")

    def warning(self, message: str) -> None:
        print(f"{self.p.yellow}!{self.p.reset} {message}")

    def error(self, message: str) -> None:
        print(f"{self.p.red}✖ {message}{self.p.reset}")

    def success(self, message: str) -> None:
        print(f"{self.p.green}✓{self.p.reset} {message}")

    def thinking(self) -> None:
        print(f"{self.p.dim}  DeepSeek 正在思考…{self.p.reset}")

    def tool_event(self, event: ToolEvent) -> None:
        p = self.p
        if event.phase == "start":
            print(f"{p.magenta}  ↳ 调用 {event.name}{p.reset} {p.dim}{event.detail}{p.reset}")
        elif event.phase == "finish":
            print(f"{p.green}  ✓ {event.name}{p.reset} {p.dim}{event.detail}{p.reset}")
        elif event.phase == "limit":
            print(f"{p.yellow}  ! {event.name} 搜索额度已用完{p.reset} {event.detail}")
        else:
            print(f"{p.red}  ✖ {event.name}{p.reset} {event.detail}")

    def assistant(self, text: str) -> None:
        prefix = f"{self.p.cyan}{self.p.bold}DeepSeek ›{self.p.reset} "
        continuation = " " * (len("DeepSeek ›") + 1)
        lines = text.strip().splitlines() or [""]
        print(prefix + lines[0])
        for line in lines[1:]:
            print(continuation + line)
        print()

    def raw_block(self, text: str) -> None:
        print(textwrap.indent(text.strip(), "  "))
        print()

    def help(self, preset_names: tuple[str, ...]) -> None:
        print(
            f"""
{self.p.bold}命令{self.p.reset}
  /search <关键词>   直接测试 web_search
  /fetch <URL>       直接测试 web_fetch
  /tools             查看当前预设注册的工具
  /presets           查看可用与已启用预设
  /history           查看当前对话消息数
  /clear             清空对话历史
  /config            显示非敏感配置
  /help              显示帮助
  /quit              退出

当前预设: {", ".join(preset_names)}
""".rstrip()
        )

    def direct_search(self, rendered: str) -> None:
        print(f"\n{self.p.bold}搜索结果{self.p.reset}")
        self.raw_block(rendered)

    def direct_fetch(self, rendered: str) -> None:
        print(f"\n{self.p.bold}网页正文{self.p.reset}")
        self.raw_block(rendered)


def configure_terminal_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass
    if os.name == "nt":
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        except Exception:
            pass


def _supports_color() -> bool:
    return (
        bool(getattr(sys.stdout, "isatty", lambda: False)())
        and "NO_COLOR" not in os.environ
    )

