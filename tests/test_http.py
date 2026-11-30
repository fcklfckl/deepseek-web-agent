from __future__ import annotations

import gzip
import io
import unittest
import urllib.error
import zlib
from email.message import Message

from ds_agent.errors import NetworkError
from ds_agent.tools.http import _decompress, _safe_http_error_detail


class HttpCompressionTests(unittest.TestCase):
    def test_gzip_response_is_decompressed(self) -> None:
        data = "中文网页内容".encode("utf-8") * 100
        result = _decompress(gzip.compress(data), "gzip", len(data) + 1)
        self.assertEqual(result, data)

    def test_deflate_response_is_decompressed(self) -> None:
        data = b"deflate payload" * 100
        zlib_data = zlib.compress(data)
        self.assertEqual(_decompress(zlib_data, "deflate", len(data) + 1), data)

    def test_decompressed_size_limit_is_enforced(self) -> None:
        data = b"x" * 2000
        result = _decompress(gzip.compress(data), "gzip", 100)
        self.assertGreater(len(result), 100)

    def test_invalid_stream_returns_network_error(self) -> None:
        with self.assertRaises(NetworkError):
            _decompress(b"not-gzip", "gzip", 1000)

    def test_compressed_http_error_body_is_readable(self) -> None:
        headers = Message()
        headers["Content-Type"] = "text/html; charset=utf-8"
        headers["Content-Encoding"] = "gzip"
        error = urllib.error.HTTPError(
            "https://example.com/",
            403,
            "Forbidden",
            headers,
            io.BytesIO(gzip.compress(b"<html><body>Access Denied</body></html>")),
        )
        self.assertEqual(_safe_http_error_detail(error), "Access Denied")

    def test_binary_http_error_does_not_show_garbage(self) -> None:
        headers = Message()
        headers["Content-Type"] = "application/octet-stream"
        error = urllib.error.HTTPError(
            "https://example.com/",
            403,
            "Forbidden",
            headers,
            io.BytesIO(b"\x00\xff\xfe\x01"),
        )
        self.assertEqual(_safe_http_error_detail(error), "Forbidden")

    def test_inline_scripts_are_removed_from_http_error_text(self) -> None:
        headers = Message()
        headers["Content-Type"] = "text/html; charset=utf-8"
        body = (
            b"<html><script>function challenge(){return false}</script>"
            b"<body>Baidu security verification</body></html>"
        )
        error = urllib.error.HTTPError(
            "https://example.com/",
            403,
            "Forbidden",
            headers,
            io.BytesIO(body),
        )
        self.assertEqual(
            _safe_http_error_detail(error),
            "Baidu security verification",
        )


if __name__ == "__main__":
    unittest.main()
