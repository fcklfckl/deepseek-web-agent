from __future__ import annotations

import codecs
import json
import re
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from ds_agent.config import Settings
from ds_agent.errors import NetworkError, ToolError
from ds_agent.registry import ToolRegistry
from ds_agent.tools.http import request_bytes


_SPACE_RE = re.compile(r"[ \t\f\v]+")
_NEWLINES_RE = re.compile(r"\n{3,}")
_META_CHARSET_RE = re.compile(
    rb"""<meta[^>]+charset\s*=\s*["']?\s*([a-zA-Z0-9._-]+)""", re.IGNORECASE
)


class _ReadableTextParser(HTMLParser):
    _IGNORED_TAGS = {
        "script",
        "style",
        "noscript",
        "template",
        "svg",
        "canvas",
        "iframe",
        "form",
        "button",
        "nav",
        "footer",
        "header",
        "aside",
    }
    _BLOCK_TAGS = {
        "p",
        "div",
        "article",
        "section",
        "main",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "li",
        "tr",
        "pre",
        "blockquote",
        "table",
        "br",
        "hr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.og_title = ""
        self.blocks: list[str] = []
        self._in_title = False
        self._ignored_stack: list[str] = []

    @property
    def title(self) -> str:
        return _clean_text(" ".join(self.title_parts)) or _clean_text(self.og_title)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attributes = {key.lower(): value or "" for key, value in attrs}
        if tag == "meta" and attributes.get("property", "").lower() == "og:title":
            self.og_title = attributes.get("content", "")
        if self._ignored_stack:
            if tag in self._IGNORED_TAGS:
                self._ignored_stack.append(tag)
            return
        if tag in self._IGNORED_TAGS:
            self._ignored_stack.append(tag)
            return
        if tag == "title":
            self._in_title = True
        elif tag in self._BLOCK_TAGS:
            self.blocks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._ignored_stack:
            if tag == self._ignored_stack[-1]:
                self._ignored_stack.pop()
            return
        if tag == "title":
            self._in_title = False
        elif tag in self._BLOCK_TAGS:
            self.blocks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._ignored_stack:
            return
        if self._in_title:
            self.title_parts.append(data)
            return
        if data.strip():
            self.blocks.append(data)

    def text(self) -> str:
        raw = "".join(self.blocks)
        lines = [_clean_text(line) for line in raw.splitlines()]
        compact = "\n".join(line for line in lines if line)
        return _NEWLINES_RE.sub("\n\n", compact).strip()


class WebFetchTool:
    def __init__(self, settings: Settings):
        self.settings = settings

    def register(self, registry: ToolRegistry) -> None:
        @registry.register(
            name="web_fetch",
            description=(
                "Fetch a public HTTP(S) page and return its readable text plus final URL. "
                "Use this to verify search snippets or inspect a URL supplied by the user. "
                "HTML navigation, scripts, and styles are removed; private networks are blocked."
            ),
            parameters={
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Absolute public http:// or https:// URL.",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": "Maximum readable characters to return (500-50000).",
                        "minimum": 500,
                        "maximum": 50000,
                    },
                },
                "required": ["url"],
            },
        )
        def web_fetch(arguments: dict[str, Any]) -> dict[str, Any]:
            url = arguments.get("url")
            if not isinstance(url, str):
                raise ToolError("url 必须是字符串")
            return self.fetch(url, arguments.get("max_chars"))

    def fetch(self, url: str, max_chars: int | None = None) -> dict[str, Any]:
        url = normalize_url(url.strip())
        if not url:
            raise ToolError("URL 不能为空")
        limit = max_chars or self.settings.web_fetch_max_chars
        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or not 500 <= limit <= 50000
        ):
            raise ToolError("max_chars 必须是 500 到 50000 的整数")
        limit = min(limit, self.settings.web_fetch_max_chars)

        response = request_bytes(
            url,
            timeout=self.settings.http_timeout,
            max_bytes=self.settings.max_page_bytes,
            headers={
                "User-Agent": self.settings.user_agent,
                "Accept": (
                    "text/html,application/xhtml+xml,application/json,"
                    "application/xml,text/plain;q=0.9,*/*;q=0.1"
                ),
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
            retries=2,
            allow_private=self.settings.allow_private_networks,
        )
        content_type = response.headers.get("content-type", "application/octet-stream")
        mime_type = content_type.split(";", 1)[0].strip().lower()
        charset = _detect_charset(content_type, response.body)
        try:
            decoded = response.body.decode(charset, "replace")
        except LookupError:
            decoded = response.body.decode("utf-8", "replace")
            charset = "utf-8"

        title = ""
        html_like = (
            mime_type in {"text/html", "application/xhtml+xml"}
            or "html" in mime_type
            or (
                mime_type in {"application/octet-stream", ""}
                and decoded.lstrip()[:64].lower().startswith(("<!doctype html", "<html"))
            )
        )
        if html_like:
            parser = _ReadableTextParser()
            parser.feed(decoded)
            parser.close()
            title = parser.title
            text = parser.text()
        elif mime_type in {"application/json", "application/ld+json"} or mime_type.endswith("+json"):
            try:
                text = json.dumps(json.loads(decoded), ensure_ascii=False, indent=2)
            except json.JSONDecodeError:
                text = decoded
        elif mime_type.startswith("text/") or mime_type in {
            "application/xml",
            "application/rss+xml",
            "application/atom+xml",
        }:
            text = decoded
        else:
            raise ToolError(
                f"暂不支持 {mime_type or '未知'} 内容类型；当前支持 HTML、JSON 和纯文本网页"
            )

        text = _NEWLINES_RE.sub("\n\n", text).strip()
        if not text:
            raise ToolError("网页没有可提取的正文（可能需要登录或由 JavaScript 动态渲染）")
        if len(text) < 40:
            raise ToolError(
                f"网页只提取到 {len(text)} 个字符，可能被登录页、反爬验证或 "
                "JavaScript 动态渲染阻断"
            )
        truncated = len(text) > limit
        return {
            "ok": True,
            "url": response.url,
            "host": urlsplit(response.url).hostname or "",
            "title": title,
            "content": text[:limit],
            "content_type": mime_type,
            "truncated": truncated,
            "returned_chars": min(len(text), limit),
        }


def normalize_url(url: str) -> str:
    """Percent-encode Unicode URL components so urllib can send them."""
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise ToolError(f"URL 格式无效: {url}") from exc
    if parsed.scheme.lower() not in {"http", "https"}:
        return url
    if parsed.username or parsed.password:
        raise ToolError("URL 不能包含用户名或密码")
    host = parsed.hostname
    if not host:
        return url
    try:
        port = parsed.port
    except ValueError as exc:
        raise ToolError(f"URL 端口无效: {url}") from exc
    if ":" in host:
        netloc_host = f"[{host}]"
    else:
        try:
            netloc_host = host.encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise ToolError(f"URL 域名无法编码: {host}") from exc
    netloc = f"{netloc_host}:{port}" if port is not None else netloc_host
    path = quote(
        parsed.path,
        safe="/:@-._~!$&'()*+,;=%",
    )
    query = quote(
        parsed.query,
        safe="=&;%+,:/?@-._~!$'()*",
    )
    return urlunsplit((parsed.scheme.lower(), netloc, path, query, ""))


def extract_readable_html(html: str) -> tuple[str, str]:
    parser = _ReadableTextParser()
    parser.feed(html)
    parser.close()
    return parser.title, parser.text()


def _detect_charset(content_type: str, body: bytes) -> str:
    for part in content_type.split(";")[1:]:
        key, separator, value = part.strip().partition("=")
        if separator and key.lower() == "charset":
            return _validated_charset(value.strip("\"' "))
    match = _META_CHARSET_RE.search(body[:8192])
    if match:
        return _validated_charset(match.group(1).decode("ascii", "ignore"))
    return "utf-8"


def _validated_charset(value: str) -> str:
    try:
        return codecs.lookup(value).name
    except LookupError:
        return "utf-8"


def _clean_text(value: str) -> str:
    return _SPACE_RE.sub(" ", unescape(value)).strip()


def render_fetch_result(payload: str) -> str:
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return payload
    if not data.get("ok"):
        return f"抓取失败: {data.get('error', '未知错误')}\n{payload}"
    title = data.get("title") or "(无标题)"
    truncated = "，内容已截断" if data.get("truncated") else ""
    return (
        f"标题: {title}\n"
        f"地址: {data.get('url')}\n"
        f"类型: {data.get('content_type')}，返回 {data.get('returned_chars')} 字符{truncated}\n\n"
        f"{data.get('content', '')}"
    )
