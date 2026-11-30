# DeepSeek Web Agent

一个可直接运行的终端聊天程序：DeepSeek 通过 OpenAI 兼容的
function calling 选择并调用 `web_search`、`web_fetch`，完成联网检索、网页正文核验和带来源回答。

项目只依赖 Python 3.10+ 标准库，不需要安装第三方包。

## 快速运行

在项目目录打开 PowerShell：

```powershell
Copy-Item .env.example .env
notepad .env
python -m ds_agent
```

至少把 `.env` 中的这一行改成自己的 Key：

```dotenv
DEEPSEEK_API_KEY=sk-your-real-key
```

默认模型是 `deepseek-chat`，默认搜索不需要 Key。若没有 Tavily Key：

- `SEARCH_PROVIDER=auto` 对中文查询优先使用 Sogou 和 360，再回退 Bing 与
  DuckDuckGo；英文查询优先 Bing。
- 搜索内容经常被 DuckDuckGo 限流时，可注册 Tavily，并将其 Key 填入 `TAVILY_API_KEY`；
  auto 模式会优先 Tavily，再回退 Bing 和 DuckDuckGo。

也可以不创建 `.env`，直接设置当前终端的环境变量：

```powershell
$env:DEEPSEEK_API_KEY = "sk-your-real-key"
python -m ds_agent
```

## 命令行聊天演示

```text
◆ DeepSeek Web Agent 1.0.0
──────────────────────────────────────────────────────────
  模型     deepseek-chat
  搜索     duckduckgo
  预设     research
  工具     web_fetch, web_search
  API Key  已配置
──────────────────────────────────────────────────────────

你 › 查询 DeepSeek API 当前支持的工具调用方式，并给出官方文档来源。
  DeepSeek 正在思考…
  ↳ 调用 web_search query=DeepSeek API function calling official docs
  ✓ web_search 返回 5 条搜索结果
  ↳ 调用 web_fetch url=https://api-docs.deepseek.com/...
  ✓ web_fetch 1842 字符，来自 api-docs.deepseek.com
DeepSeek › 结论...

来源:
- [DeepSeek API Docs](https://api-docs.deepseek.com/)
```

内置命令：

| 命令 | 作用 |
| --- | --- |
| `/search <关键词>` | 不经过模型，直接测试 `web_search` |
| `/fetch <URL>` | 不经过模型，直接测试 `web_fetch` |
| `/tools` | 查看当前 preset 注册的工具和参数 |
| `/presets` | 查看可用与已启用预设 |
| `/history` | 查看当前消息数 |
| `/clear` | 清空当前对话 |
| `/config` | 查看脱敏后的配置 |
| `/help` | 查看帮助 |
| `/quit` | 退出 |

即使暂时没有 DeepSeek Key，也可运行 `/search` 和 `/fetch` 验证工具：

```powershell
python -m ds_agent
你 › /search DeepSeek API 文档
你 › /fetch https://api-docs.deepseek.com/
```

单轮调用：

```powershell
python -m ds_agent --message "搜索 DeepSeek 最新模型，并附上官方来源"
```

## Preset 插件管理

这是本项目对 dsh 类 preset 管理的核心思想落地，不是把工具直接硬编码进 Agent：

1. **工具声明**：每个工具通过 `ToolRegistry.register(...)` 提供名称、描述和 JSON Schema。
2. **预设隔离**：`AgentPreset` 决定启用哪些工具以及追加哪段 system prompt。
3. **发现与激活分离**：`PresetManager` 会扫描内置 preset 和 `PLUGIN_DIRS`，
   但只有 `PRESETS=...` 明确列出的 preset 才会注册工具、进入模型上下文。
4. **协议统一**：Agent 只读取当前注册表的 schema；模型返回 tool call 后按名称分发。
5. **冲突检查**：工具名或预设名重复会立即报错，避免插件静默覆盖。
6. **插件可卸载**：从 `PRESETS` 中移除预设即可同时撤销其工具和提示词。

内置的 `research` 预设位于
`ds_agent/presets/research.py`，只负责组合 `web_search` 与 `web_fetch`。

外部插件在 `PLUGIN_DIRS`（Windows 多个目录用分号分隔）中自动发现。一个插件必须导出
`AgentPreset` 实例、子类，或 `get_preset()`：

```python
# plugins/my_preset.py
from ds_agent.config import Settings
from ds_agent.presets.base import AgentPreset
from ds_agent.registry import ToolRegistry


class MyPreset(AgentPreset):
    name = "my-preset"
    description = "My custom tools."

    def register(self, registry: ToolRegistry, settings: Settings) -> None:
        @registry.register(
            name="echo",
            description="Echo input text.",
            parameters={
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        )
        def echo(arguments: dict) -> dict:
            return {"ok": True, "text": arguments["text"]}

    def system_prompt(self, settings: Settings) -> str:
        return "Use echo when appropriate."


PRESET = MyPreset()
```

随后配置：

```dotenv
PRESETS=research,my-preset
PLUGIN_DIRS=plugins
```

插件是本地 Python 代码，拥有当前进程权限；只加载可信插件。

## 实现细节

### `web_search`

- 支持 Sogou、360、Bing 与 DuckDuckGo 搜索，不需要 API Key。
- 支持 Tavily；配置 Key 后 auto 模式优先使用，失败自动回退 Bing 和 DuckDuckGo。
- 解析搜索跳转链接、去重、清理 HTML 标签和实体。
- 输入限制为 1-10 条结果，90 秒内存缓存，HTTP 429/5xx 自动退避重试。

### `web_fetch`

- 仅允许公开的 HTTP/HTTPS 页面。
- 在执行请求和每次重定向前检查 URL，阻止 localhost、内网 IP、保留地址和非 80/443 端口，
  降低 SSRF 风险。
- 限制下载大小和解压后大小，避免超大响应耗尽内存。
- 自动识别 HTTP/meta charset，支持 gzip/deflate。
- 从 HTML 中移除 `script`、`style`、导航、页脚、表单等噪声，提取可读正文。
- 支持 HTML、JSON、XML 和纯文本；PDF/图片等二进制内容会返回明确错误。

### DeepSeek 调用循环

`ds_agent/agent.py` 实现标准工具调用协议：

1. 发送用户消息和当前 tools schema。
2. 若返回 `tool_calls`，逐个执行工具。
3. 将 `assistant(tool_calls)` 和带 `tool_call_id` 的 `tool` 消息追加回上下文。
4. 再次请求 DeepSeek，直到返回最终文本。
5. 限制最大工具轮数；预算耗尽时会禁用工具，强制模型基于已收集的资料作答，
   不会丢掉已经完成的搜索结果。
6. 工具异常会作为结构化结果返回模型，而不是让程序崩溃。
7. 单次提问默认最多调用 4 次 `web_search`，超过后要求模型使用已有结果，
   防止反复改写关键词而没有时间总结答案。

## 配置项

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 无 | DeepSeek 开放平台 Key，AI 对话必需 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | OpenAI 兼容 API 地址 |
| `DEEPSEEK_MODEL` | `deepseek-chat` | 模型名 |
| `SEARCH_PROVIDER` | `auto` | `auto` / `bing` / `sogou` / `360` / `duckduckgo` / `tavily` |
| `TAVILY_API_KEY` | 空 | 可选搜索 Key |
| `PRESETS` | `research` | 已激活预设，逗号分隔 |
| `PLUGIN_DIRS` | `plugins` | 外部预设目录，分号分隔 |
| `WEB_SEARCH_MAX_RESULTS` | `5` | 搜索条数上限，模型请求更多也会被限制到该值 |
| `WEB_FETCH_MAX_CHARS` | `18000` | 单次给模型的正文上限 |
| `MAX_TOOL_ROUNDS` | `10` | 最大工具调用轮次 |
| `MAX_SEARCH_CALLS` | `4` | 单次用户提问的搜索次数上限 |
| `HTTP_TIMEOUT` | `45` | HTTP 超时秒数 |

## 测试与检查

```powershell
python -m ds_agent --check
python -m unittest discover -v
```

测试不访问外网，使用本地 HTTP 服务、固定搜索 HTML 和模拟 DeepSeek response 验证：

- DeepSeek tool call → 工具执行 → tool message → 最终回答的完整链路
- Bing/DuckDuckGo HTML 解析、跳转链接还原、缓存及 Tavily 回退
- HTML 正文提取、私有地址拦截、真实本地 HTTP 抓取
- preset 插件发现、显式激活、配置解析与 Key 脱敏

## 目录结构

```text
ds_agent/
  agent.py             # DeepSeek 工具调用循环
  client.py            # DeepSeek OpenAI 兼容客户端
  cli.py               # 交互式命令行入口
  config.py            # .env / 环境变量
  registry.py          # 工具注册表与 schema
  presets/             # preset 基类、research、插件管理器
  tools/
    search.py          # Sogou / 360 / Bing / DuckDuckGo / Tavily 和 web_search
    fetch.py           # 网页正文抽取和 web_fetch
    security.py        # SSRF 防护
    http.py            # HTTP、重试、压缩和大小限制
tests/                 # 无外网自动化测试
```

## 常见问题

- **401**：Key 错误或复制时带了多余空格。
- **402**：DeepSeek 账户余额不足。
- **Bing/DuckDuckGo 返回 0 条**：搜索引擎可能限流；auto 会自动尝试下一提供方，
  也可配置 `TAVILY_API_KEY`。
- **网页只有少量文字**：目标站点可能完全依赖 JavaScript 渲染；当前版本不会执行页面脚本。
- **公司代理环境无法联网**：Python `urllib` 会读取系统/终端代理环境变量，请确认代理配置。
