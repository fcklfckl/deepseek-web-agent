from __future__ import annotations

import unittest

from ds_agent.config import Settings
from ds_agent.errors import ToolError
from ds_agent.tools.search import (
    BingSearch,
    DuckDuckGoSearch,
    SearchService,
    TavilySearch,
    parse_bing_html,
    parse_duckduckgo_html,
    parse_generic_search_html,
)


DDG_HTML = """
<html><body>
<div class="result results_links">
  <h2><a class="result__a"
    href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fdocs%3Fid%3D1&amp;rut=x">
    Example <b>Documentation</b>
  </a></h2>
  <a class="result__snippet" href="#">Official &amp; detailed documentation.</a>
</div>
<div class="result results_links">
  <h2><a rel="nofollow" class="result__a" href="https://example.org/news">News</a></h2>
  <span class="result__snippet">A <em>recent</em> update.</span>
</div>
</body></html>
"""

BING_HTML = """
<html><body>
<ol>
  <li class="b_algo">
    <h2><a href="https://example.com/deepseek">DeepSeek <strong>API</strong></a></h2>
    <div class="b_caption"><p class="b_lineclamp2">Official API documentation &amp; guides.</p></div>
  </li>
  <li class="b_algo">
    <h2><a href="https://www.bing.com/ck/a?u=a1aHR0cHM6Ly9leGFtcGxlLm9yZy9uZXdz">Example news</a></h2>
    <p>A recent <em>update</em>.</p>
  </li>
</ol>
</body></html>
"""

SOGOU_HTML = """
<html><body>
<div class="vrwrap">
  <h3 class="vr-title">
    <a href="/link?url=target-one">科比冰红茶：网络梗的出处与背景</a>
  </h3>
  <div class="fz-mid space-txt">解释科比与冰红茶梗的来源和相关网络讨论。</div>
</div>
<div class="vrwrap">
  <h3 class="vr-title">
    <a href="https://example.com/sun">孙宇晨相关饮料梗讨论</a>
  </h3>
  <p class="str_info">网友对孙宇晨外号的讨论。</p>
</div>
</body></html>
"""


class FakeProvider:
    def __init__(self, provider: str, results=None, error=None):
        self.provider = provider
        self.results = results or []
        self.error = error
        self.calls = 0
        self.limits: list[int] = []

    def search(self, query: str, max_results: int):
        self.calls += 1
        self.limits.append(max_results)
        if self.error:
            raise self.error
        return self.results


class SearchTests(unittest.TestCase):
    def test_duckduckgo_html_parser_and_redirect_unwrap(self) -> None:
        results = parse_duckduckgo_html(DDG_HTML, max_results=5)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].title, "Example Documentation")
        self.assertEqual(results[0].url, "https://example.com/docs?id=1")
        self.assertEqual(results[0].snippet, "Official & detailed documentation.")
        self.assertEqual(results[1].title, "News")
        self.assertEqual(results[1].snippet, "A recent update.")

    def test_bing_html_parser_and_tracking_url_unwrap(self) -> None:
        results = parse_bing_html(BING_HTML, max_results=5)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].title, "DeepSeek API")
        self.assertEqual(results[0].url, "https://example.com/deepseek")
        self.assertEqual(results[0].snippet, "Official API documentation & guides.")
        self.assertEqual(results[1].url, "https://example.org/news")
        self.assertEqual(results[1].snippet, "A recent update.")

    def test_sogou_and_360_style_cards_are_parsed(self) -> None:
        results = parse_generic_search_html(
            SOGOU_HTML,
            "https://www.sogou.com",
            "sogou",
            max_results=5,
        )
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].title, "科比冰红茶：网络梗的出处与背景")
        self.assertTrue(results[0].url.startswith("https://www.sogou.com/link?url="))
        self.assertEqual(
            results[0].snippet,
            "解释科比与冰红茶梗的来源和相关网络讨论。",
        )
        self.assertEqual(results[1].snippet, "网友对孙宇晨外号的讨论。")

    def test_chinese_auto_query_uses_sogou_first(self) -> None:
        from ds_agent.tools.search import SearchResult

        result = SearchResult(
            title="相关结果",
            url="https://example.com/meme",
            snippet="科比 冰红茶 梗",
            provider="sogou",
        )
        sogou = FakeProvider("sogou", results=[result])
        so360 = FakeProvider("360", error=ToolError("not expected"))
        bing = FakeProvider("bing", error=ToolError("not expected"))
        duckduckgo = FakeProvider("duckduckgo", error=ToolError("not expected"))
        settings = Settings(search_provider="auto", plugin_dirs=())
        service = SearchService(
            settings,
            sogou=sogou,
            so360=so360,
            bing=bing,
            duckduckgo=duckduckgo,
        )

        results = service.search("科比 冰红茶 梗", 3)

        self.assertEqual(results[0].provider, "sogou")
        self.assertEqual(sogou.calls, 1)
        self.assertEqual(so360.calls, 0)
        self.assertEqual(bing.calls, 0)

    def test_auto_provider_falls_back_from_tavily(self) -> None:
        from ds_agent.tools.search import SearchResult

        fallback_result = SearchResult(
            title="Fallback",
            url="https://example.com/fallback",
            snippet="ok",
            provider="bing",
        )
        tavily = FakeProvider("tavily", error=ToolError("rate limited"))
        bing = FakeProvider("bing", results=[fallback_result])
        duckduckgo = FakeProvider("duckduckgo", error=ToolError("not expected"))
        settings = Settings(
            tavily_api_key="test",
            search_provider="auto",
            plugin_dirs=(),
        )
        service = SearchService(
            settings,
            bing=bing,
            duckduckgo=duckduckgo,
            tavily=tavily,
        )

        results = service.search("test", 3)

        self.assertEqual(results[0].title, "Fallback")
        self.assertEqual(tavily.calls, 1)
        self.assertEqual(bing.calls, 1)
        self.assertEqual(duckduckgo.calls, 0)

    def test_search_cache_avoids_duplicate_provider_calls(self) -> None:
        from ds_agent.tools.search import SearchResult

        result = SearchResult("One", "https://example.com", "snippet", "duckduckgo")
        provider = FakeProvider("duckduckgo", results=[result])
        settings = Settings(search_provider="duckduckgo", plugin_dirs=())
        service = SearchService(settings, duckduckgo=provider)

        first = service.search("same query", 2)
        second = service.search("same query", 2)

        self.assertEqual(first, second)
        self.assertEqual(provider.calls, 1)

    def test_search_results_are_capped_by_configuration(self) -> None:
        from ds_agent.tools.search import SearchResult

        result = SearchResult("One", "https://example.com", "snippet", "bing")
        provider = FakeProvider("bing", results=[result])
        settings = Settings(
            search_provider="bing",
            web_search_max_results=5,
            plugin_dirs=(),
        )
        service = SearchService(settings, bing=provider)
        service.search("query", 10)
        self.assertEqual(provider.limits, [5])


if __name__ == "__main__":
    unittest.main()

