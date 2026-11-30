from __future__ import annotations

import argparse
import sys
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Any

from ds_agent import __version__
from ds_agent.agent import ChatAgent
from ds_agent.client import DeepSeekClient
from ds_agent.config import Settings
from ds_agent.errors import AgentError, ConfigError
from ds_agent.presets.manager import PresetManager
from ds_agent.tools.fetch import render_fetch_result
from ds_agent.tools.search import render_search_results
from ds_agent.ui import TerminalUI, configure_terminal_encoding


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deepseek-agent",
        description="DeepSeek function-calling terminal web research agent",
    )
    parser.add_argument("-m", "--message", help="发送一条消息后退出（非交互模式）")
    parser.add_argument("-p", "--preset", action="append", help="覆盖启用的预设，可重复")
    parser.add_argument("--env-file", type=Path, help="指定 .env 路径")
    parser.add_argument("--no-color", action="store_true", help="禁用 ANSI 颜色")
    parser.add_argument("--check", action="store_true", help="只检查配置、预设和工具注册")
    parser.add_argument("--debug", action="store_true", help="显示异常堆栈")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_terminal_encoding()
    args = build_parser().parse_args(argv)
    ui = TerminalUI(color=not args.no_color)
    try:
        dotenv_path = args.env_file.resolve() if args.env_file else Path.cwd() / ".env"
        settings = Settings.from_env(dotenv_path=dotenv_path, project_root=Path.cwd())
        if args.preset:
            settings = replace(settings, presets=tuple(args.preset))
        manager = PresetManager(settings)
        registry, system_prompt = manager.build()
    except ConfigError as exc:
        ui.error(str(exc))
        return 2

    provider = _provider_label(settings)
    if args.check:
        ui.success("配置与预设加载成功")
        print(f"model={settings.model}")
        print(f"provider={provider}")
        print(f"presets={','.join(manager.active_names)}")
        print(f"tools={','.join(registry.names())}")
        print(f"deepseek_api_key={'configured' if settings.api_key else 'missing'}")
        return 0

    if args.message:
        return _run_one_shot(
            args.message,
            settings,
            registry,
            system_prompt,
            ui,
            debug=args.debug,
        )

    ui.banner(
        version=__version__,
        model=settings.model,
        provider=provider,
        presets=manager.active_names,
        tools=registry.names(),
        has_api_key=bool(settings.api_key),
    )
    agent: ChatAgent | None = None
    if settings.api_key:
        try:
            agent = ChatAgent(
                DeepSeekClient(settings),
                registry,
                system_prompt,
                max_tool_rounds=settings.max_tool_rounds,
                max_search_calls=settings.max_search_calls,
            )
        except AgentError as exc:
            ui.error(str(exc))
    else:
        ui.warning(
            "未配置 DEEPSEEK_API_KEY：仍可使用 /search 与 /fetch 测试工具，"
            "配置后才能进行 AI 对话。"
        )

    while True:
        try:
            line = input(ui.user_prompt()).strip()
        except EOFError:
            print()
            break
        except KeyboardInterrupt:
            print()
            continue
        if not line:
            continue
        if line.startswith("/"):
            should_exit = _handle_command(
                line,
                settings,
                manager,
                registry,
                agent,
                ui,
            )
            if should_exit:
                break
            continue
        if agent is None:
            ui.error(
                "当前没有可用的 DeepSeek 客户端。请将 .env.example 复制为 .env，"
                "填写 DEEPSEEK_API_KEY 后重启。"
            )
            continue
        try:
            ui.thinking()
            answer = agent.chat(line, on_tool_event=ui.tool_event)
            ui.assistant(answer)
        except AgentError as exc:
            ui.error(str(exc))
            if args.debug:
                traceback.print_exc()
        except KeyboardInterrupt:
            print()
            ui.warning("请求已中断。")
        except Exception as exc:
            ui.error(f"{type(exc).__name__}: {exc}")
            if args.debug:
                traceback.print_exc()

    ui.info("会话结束。")
    return 0


def _run_one_shot(
    message: str,
    settings: Settings,
    registry: Any,
    system_prompt: str,
    ui: TerminalUI,
    *,
    debug: bool,
) -> int:
    if not settings.api_key:
        ui.error("非交互模式需要 DEEPSEEK_API_KEY。")
        return 2
    try:
        agent = ChatAgent(
            DeepSeekClient(settings),
            registry,
            system_prompt,
            max_tool_rounds=settings.max_tool_rounds,
            max_search_calls=settings.max_search_calls,
        )
        answer = agent.chat(message, on_tool_event=ui.tool_event)
        ui.assistant(answer)
        return 0
    except AgentError as exc:
        ui.error(str(exc))
        if debug:
            traceback.print_exc()
        return 1
    except Exception as exc:
        ui.error(f"{type(exc).__name__}: {exc}")
        if debug:
            traceback.print_exc()
        return 1


def _handle_command(
    line: str,
    settings: Settings,
    manager: PresetManager,
    registry: Any,
    agent: ChatAgent | None,
    ui: TerminalUI,
) -> bool:
    command, _, argument = line.partition(" ")
    command = command.lower()
    argument = argument.strip()
    aliases = {"/退出": "/quit", "/帮助": "/help", "/搜索": "/search", "/抓取": "/fetch"}
    command = aliases.get(command, command)

    if command in {"/quit", "/exit"}:
        return True
    if command == "/help":
        ui.help(manager.active_names)
        return False
    if command == "/tools":
        for tool in registry.definitions():
            required = ", ".join(tool.parameters.get("required", [])) or "无"
            print(f"  {tool.name}: {tool.description}")
            print(f"    必填参数: {required}")
        return False
    if command == "/presets":
        print("可用预设:")
        for info in manager.available():
            marker = "*" if info.name in manager.active_names else " "
            print(f"  {marker} {info.name:<16} {info.description}")
            print(f"    source: {info.source}")
        return False
    if command == "/history":
        count = max(0, len(agent.messages) - 1) if agent else 0
        ui.info(f"当前对话含 {count} 条消息（不含 system prompt）")
        return False
    if command in {"/clear", "/reset"}:
        if agent:
            agent.reset()
            ui.success("对话历史已清空")
        else:
            ui.warning("当前没有对话可清空")
        return False
    if command == "/config":
        print(f"  model: {settings.model}")
        print(f"  base_url: {settings.base_url}")
        print(f"  provider: {_provider_label(settings)}")
        print(f"  presets: {','.join(manager.active_names)}")
        print(f"  timeout: {settings.http_timeout:g}s")
        print(f"  max_tool_rounds: {settings.max_tool_rounds}")
        print(f"  max_search_calls: {settings.max_search_calls}")
        print(f"  private_networks: {settings.allow_private_networks}")
        return False
    if command == "/search":
        if not argument:
            ui.error("用法: /search <关键词>")
            return False
        result = registry.execute(
            "web_search",
            {"query": argument, "max_results": settings.web_search_max_results},
        )
        ui.direct_search(render_search_results(result))
        return False
    if command == "/fetch":
        if not argument:
            ui.error("用法: /fetch <URL>")
            return False
        result = registry.execute("web_fetch", {"url": argument})
        ui.direct_fetch(render_fetch_result(result))
        return False

    ui.error(f"未知命令 {command}，输入 /help 查看帮助。")
    return False


def _provider_label(settings: Settings) -> str:
    if settings.search_provider == "auto":
        return (
            "tavily→sogou/360→bing→duckduckgo"
            if settings.tavily_api_key
            else "sogou/360→bing→duckduckgo"
        )
    return settings.search_provider


if __name__ == "__main__":
    raise SystemExit(main())
