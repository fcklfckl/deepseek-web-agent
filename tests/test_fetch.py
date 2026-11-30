from __future__ import annotations

import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from ds_agent.config import Settings
from ds_agent.errors import ToolError
from ds_agent.tools.fetch import WebFetchTool, extract_readable_html, normalize_url
from ds_agent.tools.security import validate_public_url


SAMPLE_HTML = """
<!doctype html>
<html>
<head><title> Test Article </title><meta charset="utf-8"></head>
<body>
  <header>Global navigation</header>
  <nav>Home | News</nav>
  <main>
    <h1>DeepSeek tools</h1>
    <p>Function calling can invoke a <b>web search</b>.</p>
    <script>stealSecrets()</script>
    <ul><li>First point</li><li>Second point</li></ul>
  </main>
  <footer>Copyright</footer>
</body>
</html>
"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/short":
            body = b"<html><body><p>tiny</p></body></html>"
        else:
            body = SAMPLE_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        pass


class FetchTests(unittest.TestCase):
    def test_html_extraction_removes_navigation_and_scripts(self) -> None:
        title, text = extract_readable_html(SAMPLE_HTML)
        self.assertEqual(title, "Test Article")
        self.assertIn("DeepSeek tools", text)
        self.assertIn("web search", text)
        self.assertIn("First point", text)
        self.assertNotIn("Global navigation", text)
        self.assertNotIn("stealSecrets", text)
        self.assertNotIn("Copyright", text)

    def test_private_and_non_http_urls_are_blocked(self) -> None:
        for url in (
            "http://127.0.0.1/admin",
            "http://localhost/",
            "http://10.0.0.1/",
            "file:///C:/Windows/win.ini",
        ):
            with self.subTest(url=url):
                with self.assertRaises(ToolError):
                    validate_public_url(url)

    def test_unicode_url_path_and_query_are_percent_encoded(self) -> None:
        url = normalize_url(
            "https://zh.moegirl.org.cn/冰红茶?title=冰红茶&from=测试"
        )
        self.assertEqual(
            url,
            "https://zh.moegirl.org.cn/"
            "%E5%86%B0%E7%BA%A2%E8%8C%B6?"
            "title=%E5%86%B0%E7%BA%A2%E8%8C%B6&from=%E6%B5%8B%E8%AF%95",
        )

    def test_public_address_is_allowed_when_dns_adds_teredo_ipv6(self) -> None:
        addresses = [
            (2, 1, 6, "", ("2001::c73b:9459", 443, 0, 0)),
            (2, 1, 6, "", ("88.191.249.182", 443)),
        ]
        with mock.patch("socket.getaddrinfo", return_value=addresses):
            validate_public_url("https://html.duckduckgo.com/")

    def test_mixed_public_and_private_dns_is_blocked(self) -> None:
        addresses = [
            (2, 1, 6, "", ("127.0.0.1", 443)),
            (2, 1, 6, "", ("88.191.249.182", 443)),
        ]
        with mock.patch("socket.getaddrinfo", return_value=addresses):
            with self.assertRaises(ToolError):
                validate_public_url("https://example.com/")

    def test_local_page_fetch_end_to_end(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            settings = Settings(
                allow_private_networks=True,
                web_fetch_max_chars=2000,
                http_timeout=5,
                plugin_dirs=(),
            )
            result = WebFetchTool(settings).fetch(
                f"http://127.0.0.1:{server.server_port}/article",
                max_chars=1000,
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertTrue(result["ok"])
        self.assertEqual(result["title"], "Test Article")
        self.assertIn("Function calling can invoke a web search", result["content"])
        self.assertNotIn("Global navigation", result["content"])

    def test_tiny_dynamic_page_is_reported_as_unusable(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            settings = Settings(
                allow_private_networks=True,
                http_timeout=5,
                plugin_dirs=(),
            )
            tool = WebFetchTool(settings)
            with self.assertRaises(ToolError):
                tool.fetch(f"http://127.0.0.1:{server.server_port}/short")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()

