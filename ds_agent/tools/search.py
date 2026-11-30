from __future__ import annotations

import base64
import codecs
import json
import re
import time
from dataclasses import asdict, dataclass
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlsplit

from ds_agent.config import Settings
from ds_agent.errors import NetworkError, ToolError
from ds_agent.registry import ToolRegistry
from ds_agent.tools.http import parse_json_response, post_json, request_bytes


_SPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str
    provider: str


class _DuckDuckGoParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._in_title = False
        self._in_snippet = False
        self._title_tag = ""
        self._snippet_tag = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key: value or "" for key, value in attrs}
        classes = set(attributes.get("class", "").split())
        if tag == "a" and ({"result__a", "result-link"} & classes):
            self._flush()
            self._current = {
                "title": "",
                "url": _unwrap_duckduckgo_url(attributes.get("href", "")),
                "snippet": "",
            }
            self._in_title = True
            self._title_tag = tag
            return
        if ({"result__snippet", "result-snippet"} & classes) and self._current is not None:
            self._in_snippet = True
            self._snippet_tag = tag

    def handle_data(self, data: str) -> None:
        if self._current is None:
            return
        if self._in_title:
            self._current["title"] += data
        elif self._in_snippet:
            self._current["snippet"] += data

    def handle_endtag(self, tag: str) -> None:
        if self._in_title and tag == self._title_tag:
            self._in_title = False
            self._title_tag = ""
            return
        if self._in_snippet and tag == self._snippet_tag:
            self._in_snippet = False
            self._snippet_tag = ""

    def close(self) -> None:
        super().close()
        self._flush()

    def _flush(self) -> None:
        if self._current is None:
            return
        title = _clean_text(self._current.get("title", ""))
        url = self._current.get("url", "").strip()
        snippet = _clean_text(self._current.get("snippet", ""))
        if title and url.startswith(("http://", "https://")):
            self.results.append({"title": title, "url": url, "snippet": snippet})
        self._current = None
        self._in_title = False
        self._in_snippet = False
        self._title_tag = ""
        self._snippet_tag = ""


class DuckDuckGoSearch:
    provider = "duckduckgo"
    _HTML_URL = "https://html.duckduckgo.com/html/?q={query}"
    _LITE_URL = "https://lite.duckduckgo.com/lite/?q={query}"

    def __init__(self, settings: Settings):
        self.settings = settings

    def search(self, query: str, max_results: int) -> list[SearchResult]:
        errors: list[str] = []
        for base_url in (self._HTML_URL, self._LITE_URL):
            url = base_url.format(query=quote_plus(query))
            try:
                response = request_bytes(
                    url,
                    timeout=self.settings.http_timeout,
                    max_bytes=self.settings.max_page_bytes,
                    headers={
                        "User-Agent": self.settings.user_agent,
                        "Accept": "text/html,application/xhtml+xml",
                        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    },
                    retries=1,
                    allow_private=self.settings.allow_private_networks,
                )
                html = _decode_html_response(response.body, response.headers)
                results = parse_duckduckgo_html(html, max_results)
                if results:
                    return results
                errors.append(f"{base_url.split('/')[2]} 返回 0 条结果")
            except (NetworkError, ToolError, UnicodeError) as exc:
                errors.append(str(exc))
        detail = "；".join(errors[-2:])
        raise ToolError(f"DuckDuckGo 搜索失败或没有结果: {detail}")


class _BingParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._result_depth = 0
        self._h2_depth = 0
        self._in_title = False
        self._snippet_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key: value or "" for key, value in attrs}
        classes = set(attributes.get("class", "").split())
        if tag == "li" and "b_algo" in classes:
            self._flush()
            self._current = {"title": "", "url": "", "snippet": ""}
            self._result_depth = 1
            self._h2_depth = 0
            return
        if self._current is None:
            return
        if tag == "li":
            self._result_depth += 1
        elif tag == "h2":
            self._h2_depth += 1
        elif tag == "a" and self._h2_depth and not self._current["url"]:
            self._current["url"] = _unwrap_bing_url(attributes.get("href", ""))
            self._in_title = True
        elif tag == "p":
            self._snippet_depth += 1

    def handle_data(self, data: str) -> None:
        if self._current is None:
            return
        if self._in_title:
            self._current["title"] += data
        elif self._snippet_depth:
            self._current["snippet"] += data

    def handle_endtag(self, tag: str) -> None:
        if self._current is None:
            return
        if tag == "a" and self._in_title:
            self._in_title = False
        elif tag == "p" and self._snippet_depth:
            self._snippet_depth -= 1
        elif tag == "h2" and self._h2_depth:
            self._h2_depth -= 1
        elif tag == "li":
            self._result_depth -= 1
            if self._result_depth <= 0:
                self._flush()

    def close(self) -> None:
        super().close()
        self._flush()

    def _flush(self) -> None:
        if self._current is None:
            return
        title = _clean_text(self._current.get("title", ""))
        url = self._current.get("url", "").strip()
        snippet = _clean_text(self._current.get("snippet", ""))
        if title and url.startswith(("http://", "https://")):
            self.results.append({"title": title, "url": url, "snippet": snippet})
        self._current = None
        self._result_depth = 0
        self._h2_depth = 0
        self._in_title = False
        self._snippet_depth = 0


class BingSearch:
    provider = "bing"
    _ENDPOINTS = (
        "https://cn.bing.com/search?q={query}&count={count}&setlang=zh-hans",
        "https://www.bing.com/search?q={query}&count={count}&setlang=zh-hans",
    )

    def __init__(self, settings: Settings):
        self.settings = settings

    def search(self, query: str, max_results: int) -> list[SearchResult]:
        errors: list[str] = []
        for template in self._ENDPOINTS:
            url = template.format(
                query=quote_plus(query),
                count=max_results + 2,
            )
            try:
                response = request_bytes(
                    url,
                    timeout=self.settings.http_timeout,
                    max_bytes=self.settings.max_page_bytes,
                    headers={
                        "User-Agent": self.settings.user_agent,
                        "Accept": "text/html,application/xhtml+xml",
                        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    },
                    retries=1,
                    allow_private=self.settings.allow_private_networks,
                )
                html = _decode_html_response(response.body, response.headers)
                results = parse_bing_html(html, max_results)
                if results:
                    return results
                errors.append(f"{urlsplit(url).hostname} 返回 0 条结果")
            except (NetworkError, ToolError, UnicodeError) as exc:
                errors.append(str(exc))
        raise ToolError("Bing 搜索失败或没有结果: " + "；".join(errors[-2:]))


class _GenericSearchCardParser(HTMLParser):
    """Parse common Sogou/360 result cards with title, URL, and snippet."""

    _SNIPPET_CLASS_MARKERS = (
        "res-desc",
        "text-layout",
        "fz-mid",
        "space-txt",
        "str_info",
        "str-text-info",
        "summary",
        "c-abstract",
    )
    _IGNORED_TAGS = {"script", "style", "noscript"}

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.results: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._in_h3 = 0
        self._in_title = False
        self._snippet_tag = ""
        self._snippet_depth = 0
        self._ignore_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._IGNORED_TAGS:
            self._ignore_depth += 1
            return
        if self._ignore_depth:
            return
        attributes = {key.lower(): value or "" for key, value in attrs}
        classes = attributes.get("class", "").lower()
        if tag == "h3":
            self._flush()
            self._current = {"title": "", "url": "", "snippet": ""}
            self._in_h3 += 1
            self._snippet_tag = ""
            self._snippet_depth = 0
            return
        if self._current is None:
            return
        if tag == "h3":
            self._in_h3 += 1
            return
        if tag == "a" and self._in_h3 and not self._current["url"]:
            href = (
                attributes.get("data-url")
                or attributes.get("data-mdurl")
                or attributes.get("href")
            )
            self._current["url"] = urljoin(self.base_url, href)
            self._in_title = True
            return
        if self._in_h3 or self._snippet_depth:
            if self._snippet_depth and tag == self._snippet_tag:
                self._snippet_depth += 1
            return
        if tag == "p" or any(marker in classes for marker in self._SNIPPET_CLASS_MARKERS):
            self._snippet_tag = tag
            self._snippet_depth = 1

    def handle_data(self, data: str) -> None:
        if self._ignore_depth or self._current is None:
            return
        if self._in_title:
            self._current["title"] += data
        elif self._snippet_depth:
            self._current["snippet"] += data

    def handle_endtag(self, tag: str) -> None:
        if tag in self._IGNORED_TAGS:
            if self._ignore_depth:
                self._ignore_depth -= 1
            return
        if self._ignore_depth or self._current is None:
            return
        if tag == "a" and self._in_title:
            self._in_title = False
        elif tag == "h3" and self._in_h3:
            self._in_h3 -= 1
        elif self._snippet_depth and tag == self._snippet_tag:
            self._snippet_depth -= 1
            if self._snippet_depth == 0:
                self._snippet_tag = ""

    def close(self) -> None:
        super().close()
        self._flush()

    def _flush(self) -> None:
        if self._current is None:
            return
        title = _clean_text(self._current.get("title", ""))
        url = self._current.get("url", "").strip()
        snippet = _clean_text(self._current.get("snippet", ""))
        if title and url.startswith(("http://", "https://")):
            self.results.append({"title": title, "url": url, "snippet": snippet})
        self._current = None
        self._in_h3 = 0
        self._in_title = False
        self._snippet_tag = ""
        self._snippet_depth = 0


class SogouSearch:
    provider = "sogou"
    _ENDPOINT = "https://www.sogou.com/web?query={query}"
    _BASE_URL = "https://www.sogou.com"

    def __init__(self, settings: Settings):
        self.settings = settings

    def search(self, query: str, max_results: int) -> list[SearchResult]:
        try:
            response = request_bytes(
                self._ENDPOINT.format(query=quote_plus(query)),
                timeout=self.settings.http_timeout,
                max_bytes=self.settings.max_page_bytes,
                headers={
                    "User-Agent": self.settings.user_agent,
                    "Accept": "text/html,application/xhtml+xml",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                },
                retries=1,
                allow_private=self.settings.allow_private_networks,
            )
            html = _decode_html_response(response.body, response.headers)
            results = parse_generic_search_html(
                html,
                self._BASE_URL,
                self.provider,
                max_results,
            )
            if results:
                return results
            raise ToolError("Sogou 返回 0 条可用结果")
        except (NetworkError, ToolError, UnicodeError) as exc:
            raise ToolError(f"Sogou 搜索失败: {exc}") from exc


class So360Search:
    provider = "360"
    _ENDPOINT = "https://www.so.com/s?q={query}"
    _BASE_URL = "https://www.so.com"

    def __init__(self, settings: Settings):
        self.settings = settings

    def search(self, query: str, max_results: int) -> list[SearchResult]:
        try:
            response = request_bytes(
                self._ENDPOINT.format(query=quote_plus(query)),
                timeout=self.settings.http_timeout,
                max_bytes=self.settings.max_page_bytes,
                headers={
                    "User-Agent": self.settings.user_agent,
                    "Accept": "text/html,application/xhtml+xml",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                },
                retries=1,
                allow_private=self.settings.allow_private_networks,
            )
            html = _decode_html_response(response.body, response.headers)
            results = parse_generic_search_html(
                html,
                self._BASE_URL,
                self.provider,
                max_results,
            )
            if results:
                return results
            raise ToolError("360 返回 0 条可用结果")
        except (NetworkError, ToolError, UnicodeError) as exc:
            raise ToolError(f"360 搜索失败: {exc}") from exc


class TavilySearch:
    provider = "tavily"
    _ENDPOINT = "https://api.tavily.com/search"

    def __init__(self, settings: Settings):
        self.settings = settings

    def search(self, query: str, max_results: int) -> list[SearchResult]:
        if not self.settings.tavily_api_key:
            raise ToolError("未配置 TAVILY_API_KEY，无法使用 Tavily 搜索")
        response = post_json(
            self._ENDPOINT,
            {
                "api_key": self.settings.tavily_api_key,
                "query": query,
                "max_results": max_results,
                "search_depth": "basic",
                "include_answer": False,
                "include_raw_content": False,
            },
            headers={
                "Authorization": f"Bearer {self.settings.tavily_api_key}",
                "User-Agent": self.settings.user_agent,
                "Accept": "application/json",
            },
            timeout=self.settings.http_timeout,
            retries=2,
            check_security=True,
        )
        payload = parse_json_response(response)
        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            raise ToolError("Tavily 响应缺少 results 数组")
        results: list[SearchResult] = []
        for item in raw_results[:max_results]:
            if not isinstance(item, dict):
                continue
            title = _clean_text(str(item.get("title", "")))
            url = str(item.get("url", "")).strip()
            snippet = _clean_text(str(item.get("content", item.get("snippet", ""))))
            if title and url.startswith(("http://", "https://")):
                results.append(SearchResult(title=title, url=url, snippet=snippet, provider=self.provider))
        return results


class SearchService:
    def __init__(
        self,
        settings: Settings,
        *,
        bing: BingSearch | None = None,
        sogou: SogouSearch | None = None,
        so360: So360Search | None = None,
        duckduckgo: DuckDuckGoSearch | None = None,
        tavily: TavilySearch | None = None,
    ) -> None:
        self.settings = settings
        self._bing = bing or BingSearch(settings)
        self._sogou = sogou or SogouSearch(settings)
        self._so360 = so360 or So360Search(settings)
        self._duckduckgo = duckduckgo or DuckDuckGoSearch(settings)
        self._tavily = tavily or TavilySearch(settings)
        self._cache: dict[tuple[str, int, str], tuple[float, list[SearchResult]]] = {}

    def search(self, query: str, max_results: int | None = None) -> list[SearchResult]:
        clean_query = _clean_text(query)
        if not clean_query:
            raise ToolError("搜索关键词不能为空")
        limit = max_results or self.settings.web_search_max_results
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 10:
            raise ToolError("max_results 必须是 1 到 10 的整数")
        limit = min(limit, self.settings.web_search_max_results)

        cache_key = (clean_query.casefold(), limit, self.settings.search_provider)
        cached = self._cache.get(cache_key)
        if cached and time.monotonic() - cached[0] < 90:
            return cached[1]

        providers = self._provider_chain(clean_query)
        errors: list[str] = []
        for provider in providers:
            try:
                results = provider.search(clean_query, limit)
                if results:
                    self._cache[cache_key] = (time.monotonic(), results)
                    return results
                errors.append(f"{provider.provider} 没有结果")
            except (NetworkError, ToolError) as exc:
                errors.append(f"{provider.provider}: {exc}")
        raise ToolError("搜索失败：" + "；".join(errors))

    def _provider_chain(self, query: str) -> list[Any]:
        if self.settings.search_provider == "tavily":
            return [self._tavily]
        if self.settings.search_provider == "duckduckgo":
            return [self._duckduckgo]
        if self.settings.search_provider == "bing":
            return [self._bing]
        if self.settings.search_provider == "sogou":
            return [self._sogou]
        if self.settings.search_provider == "360":
            return [self._so360]
        providers: list[Any] = []
        if self.settings.tavily_api_key:
            providers.append(self._tavily)
        if _contains_cjk(query):
            providers.extend([self._sogou, self._so360, self._bing, self._duckduckgo])
        else:
            providers.extend([self._bing, self._duckduckgo, self._sogou, self._so360])
        return providers


class WebSearchTool:
    def __init__(self, settings: Settings, service: SearchService | None = None):
        self.settings = settings
        self.service = service or SearchService(settings)

    def register(self, registry: ToolRegistry) -> None:
        @registry.register(
            name="web_search",
            description=(
                "Search the public web for current information. Returns ranked title, URL, "
                "and snippet objects. Use web_fetch to inspect promising pages in detail. "
                "Always cite source URLs used in the final answer."
            ),
            parameters={
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Specific search query, preserving important names and dates.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Number of results to return (1-10).",
                        "minimum": 1,
                        "maximum": 10,
                    },
                },
                "required": ["query"],
            },
        )
        def web_search(arguments: dict[str, Any]) -> dict[str, Any]:
            query = arguments.get("query")
            if not isinstance(query, str):
                raise ToolError("query 必须是字符串")
            results = self.service.search(query, arguments.get("max_results"))
            return {
                "ok": True,
                "query": query,
                "provider": results[0].provider,
                "results": [asdict(result) for result in results],
            }


def parse_duckduckgo_html(html: str, max_results: int = 5) -> list[SearchResult]:
    parser = _DuckDuckGoParser()
    parser.feed(html)
    parser.close()
    results: list[SearchResult] = []
    seen: set[str] = set()
    for item in parser.results:
        if item["url"] in seen:
            continue
        seen.add(item["url"])
        results.append(
            SearchResult(
                title=item["title"],
                url=item["url"],
                snippet=item["snippet"],
                provider="duckduckgo",
            )
        )
        if len(results) >= max_results:
            break
    return results


def parse_bing_html(html: str, max_results: int = 5) -> list[SearchResult]:
    parser = _BingParser()
    parser.feed(html)
    parser.close()
    results: list[SearchResult] = []
    seen: set[str] = set()
    for item in parser.results:
        if item["url"] in seen:
            continue
        seen.add(item["url"])
        results.append(
            SearchResult(
                title=item["title"],
                url=item["url"],
                snippet=item["snippet"],
                provider="bing",
            )
        )
        if len(results) >= max_results:
            break
    return results


def parse_generic_search_html(
    html: str,
    base_url: str,
    provider: str,
    max_results: int = 5,
) -> list[SearchResult]:
    parser = _GenericSearchCardParser(base_url)
    parser.feed(html)
    parser.close()
    results: list[SearchResult] = []
    seen: set[str] = set()
    for item in parser.results:
        if item["url"] in seen:
            continue
        seen.add(item["url"])
        results.append(
            SearchResult(
                title=item["title"],
                url=item["url"],
                snippet=item["snippet"],
                provider=provider,
            )
        )
        if len(results) >= max_results:
            break
    return results


def _unwrap_duckduckgo_url(href: str) -> str:
    href = unescape(href.strip())
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlsplit(urljoin("https://duckduckgo.com", href))
    if parsed.hostname and parsed.hostname.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        query = parse_qs(parsed.query)
        redirect = query.get("uddg", [""])[0]
        if redirect:
            return unquote(redirect)
    return href


def _unwrap_bing_url(href: str) -> str:
    href = unescape(href.strip())
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlsplit(urljoin("https://www.bing.com", href))
    if parsed.hostname and parsed.hostname.endswith("bing.com") and parsed.path.startswith("/ck/a"):
        target = parse_qs(parsed.query).get("u", [""])[0]
        if target.startswith("a1"):
            encoded = target[2:]
            encoded += "=" * (-len(encoded) % 4)
            try:
                decoded = base64.urlsafe_b64decode(encoded).decode("utf-8", "replace")
            except (ValueError, UnicodeError):
                decoded = ""
            if decoded.startswith(("http://", "https://")):
                return decoded
    return href


def _clean_text(value: str) -> str:
    return _SPACE_RE.sub(" ", unescape(value)).strip()


def _contains_cjk(value: str) -> bool:
    return any("\u3400" <= character <= "\u9fff" for character in value)


def _charset_from_header(content_type: str, default: str) -> str:
    for part in content_type.split(";")[1:]:
        key, separator, value = part.strip().partition("=")
        if separator and key.lower() == "charset":
            return value.strip("\"' ")
    return default


def _decode_html_response(body: bytes, headers: dict[str, str]) -> str:
    charset = _charset_from_header(headers.get("content-type", ""), "utf-8")
    try:
        charset = codecs.lookup(charset).name
    except LookupError:
        charset = "utf-8"
    return body.decode(charset, "replace")


def render_search_results(payload: str) -> str:
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return payload
    if not data.get("ok"):
        return f"搜索失败: {data.get('error', '未知错误')}"
    lines = [f"搜索提供方: {data.get('provider')}"]
    for index, item in enumerate(data.get("results", []), 1):
        lines.append(f"{index}. {item['title']}")
        lines.append(f"   {item['url']}")
        if item.get("snippet"):
            lines.append(f"   {item['snippet']}")
    return "\n".join(lines)
