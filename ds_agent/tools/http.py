from __future__ import annotations

import gzip
import json
import re
import socket
import time
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

from ds_agent.errors import NetworkError
from ds_agent.tools.security import validate_public_url


@dataclass(frozen=True)
class HttpResponse:
    status: int
    url: str
    headers: dict[str, str]
    body: bytes


_SPACE_RE = re.compile(r"\s+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HTML_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style|noscript)\b[^>]*>.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)


class _PublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_private: bool):
        super().__init__()
        self.allow_private = allow_private

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        target = urljoin(req.full_url, newurl)
        validate_public_url(target, allow_private=self.allow_private)
        return super().redirect_request(req, fp, code, msg, headers, target)


def request_bytes(
    url: str,
    *,
    timeout: float,
    max_bytes: int,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    retries: int = 2,
    allow_private: bool = False,
    check_security: bool = True,
) -> HttpResponse:
    if check_security:
        validate_public_url(url, allow_private=allow_private)

    request_headers = dict(headers or {})
    request_headers.setdefault("Accept-Encoding", "gzip, deflate")
    data = None
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")

    last_error: Exception | None = None
    for attempt in range(retries + 1):
        request = urllib.request.Request(
            url,
            data=data,
            headers=request_headers,
            method=method,
        )
        opener = urllib.request.build_opener(_PublicRedirectHandler(allow_private))
        try:
            with opener.open(request, timeout=timeout) as response:
                raw = response.read(max_bytes + 1)
                if len(raw) > max_bytes:
                    raise NetworkError(f"响应体超过限制 {max_bytes} 字节")
                decoded = _decompress(
                    raw,
                    response.headers.get("Content-Encoding", ""),
                    max_bytes,
                )
                if len(decoded) > max_bytes:
                    raise NetworkError(f"解压后的响应体超过限制 {max_bytes} 字节")
                return HttpResponse(
                    status=response.status,
                    url=response.geturl(),
                    headers={key.lower(): value for key, value in response.headers.items()},
                    body=decoded,
                )
        except urllib.error.HTTPError as exc:
            status = exc.code
            detail = _safe_http_error_detail(exc)
            last_error = NetworkError(f"HTTP {status}: {detail}")
            if status not in {429, 500, 502, 503, 504} or attempt >= retries:
                raise last_error from exc
        except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError) as exc:
            reason = getattr(exc, "reason", exc)
            last_error = NetworkError(f"网络请求失败: {reason}")
            if attempt >= retries:
                raise last_error from exc
        if attempt < retries:
            time.sleep(0.7 * (2**attempt))
    raise last_error or NetworkError("网络请求失败")


def post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str],
    timeout: float,
    max_bytes: int = 4_000_000,
    retries: int = 2,
    check_security: bool = False,
    allow_private: bool = False,
) -> HttpResponse:
    return request_bytes(
        url,
        timeout=timeout,
        max_bytes=max_bytes,
        method="POST",
        headers=headers,
        json_body=payload,
        retries=retries,
        allow_private=allow_private,
        check_security=check_security,
    )


def parse_json_response(response: HttpResponse) -> dict[str, Any]:
    try:
        payload = json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NetworkError("服务返回的不是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise NetworkError("服务返回的 JSON 顶层必须是对象")
    return payload


def _decompress(data: bytes, content_encoding: str, max_bytes: int) -> bytes:
    encoding = content_encoding.lower().strip()
    try:
        if encoding == "gzip":
            with gzip.GzipFile(fileobj=_BytesReader(data)) as stream:
                return stream.read(max_bytes + 1)
        if encoding == "deflate":
            for window_bits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
                try:
                    decompressor = zlib.decompressobj(window_bits)
                    return decompressor.decompress(data, max_bytes + 1)
                except zlib.error:
                    continue
            raise zlib.error("invalid deflate stream")
    except (OSError, zlib.error) as exc:
        raise NetworkError("无法解压服务响应") from exc
    return data


class _BytesReader:
    """Minimal seekable file object for gzip.GzipFile."""

    def __init__(self, data: bytes):
        self._data = data
        self._position = 0

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            size = len(self._data) - self._position
        start = self._position
        end = min(len(self._data), start + size)
        self._position = end
        return self._data[start:end]

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == 0:
            position = offset
        elif whence == 1:
            position = self._position + offset
        elif whence == 2:
            position = len(self._data) + offset
        else:
            raise ValueError(f"invalid whence: {whence}")
        if position < 0:
            raise ValueError("negative seek position")
        self._position = min(position, len(self._data))
        return self._position


def _safe_http_error_detail(exc: urllib.error.HTTPError) -> str:
    reason = str(exc.reason or f"HTTP {exc.code}")
    content_type = exc.headers.get("content-type", "") if exc.headers else ""
    if content_type and not _is_textual_content_type(content_type):
        return reason
    try:
        raw = exc.read(16_384)
    except Exception:
        return reason
    if not raw:
        return reason
    content_encoding = exc.headers.get("content-encoding", "") if exc.headers else ""
    try:
        raw = _decompress(raw, content_encoding, 8192)
    except NetworkError:
        return reason
    charset = _charset_from_content_type(content_type)
    try:
        body = raw.decode(charset, "replace")
    except LookupError:
        body = raw.decode("utf-8", "replace")
    if not _looks_textual(body):
        return reason
    try:
        parsed = json.loads(body)
        if isinstance(parsed, dict):
            error = parsed.get("error")
            if isinstance(error, dict) and error.get("message"):
                return str(error["message"])
            if isinstance(error, str):
                return error
            if parsed.get("message"):
                return str(parsed["message"])
    except json.JSONDecodeError:
        pass
    if "html" in content_type.lower():
        body = _HTML_SCRIPT_STYLE_RE.sub(" ", body)
        body = _HTML_TAG_RE.sub(" ", body)
    compact = _SPACE_RE.sub(" ", body).strip()
    compact = "".join(character for character in compact if character.isprintable())
    return compact[:300] or reason


def _is_textual_content_type(content_type: str) -> bool:
    mime = content_type.split(";", 1)[0].strip().lower()
    return (
        mime.startswith("text/")
        or "json" in mime
        or "xml" in mime
        or mime in {"application/x-www-form-urlencoded", ""}
    )


def _charset_from_content_type(content_type: str) -> str:
    for part in content_type.split(";")[1:]:
        key, separator, value = part.strip().partition("=")
        if separator and key.lower() == "charset":
            return value.strip("\"' ")
    return "utf-8"


def _looks_textual(body: str) -> bool:
    if not body:
        return False
    printable = sum(character.isprintable() or character.isspace() for character in body)
    replacement_or_control = sum(
        character == "\ufffd" or (not character.isprintable() and not character.isspace())
        for character in body
    )
    return printable / len(body) >= 0.85 and replacement_or_control / len(body) < 0.08
