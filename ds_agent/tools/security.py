from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

from ds_agent.errors import ToolError


_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".lan", ".localhost")
_TEREDO_NETWORK = ipaddress.ip_network("2001::/32")


def validate_public_url(url: str, *, allow_private: bool = False) -> str:
    """Reject non-HTTP and local/private destinations before making a request."""
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise ToolError(f"URL 格式无效: {url}") from exc
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ToolError("只支持 http:// 和 https:// URL")
    if parsed.username or parsed.password:
        raise ToolError("URL 不能包含用户名或密码")
    host = parsed.hostname
    if not host:
        raise ToolError("URL 缺少主机名")
    if not allow_private:
        _validate_public_target(host, parsed.port)
    return url


def _validate_public_target(host: str, port: int | None) -> None:
    normalized = host.rstrip(".").lower()
    if normalized == "localhost" or normalized.endswith(_BLOCKED_HOST_SUFFIXES):
        raise ToolError("出于 SSRF 防护，不能访问本机或内网地址")
    if port is not None and port not in {80, 443}:
        raise ToolError("公开网页抓取仅允许 80/443 端口")

    try:
        literal = ipaddress.ip_address(normalized.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        _validate_public_ip(literal)
        return

    try:
        addresses = socket.getaddrinfo(normalized, port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ToolError(f"无法解析域名 {normalized!r}: {exc}") from exc
    if not addresses:
        raise ToolError(f"域名 {normalized!r} 没有可用地址")
    safe_addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    blocked_addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for address in addresses:
        ip = ipaddress.ip_address(address[4][0])
        try:
            _validate_public_ip(ip)
        except ToolError:
            blocked_addresses.append(ip)
        else:
            safe_addresses.append(ip)
    if not safe_addresses:
        raise ToolError("出于 SSRF 防护，不能访问本机、内网保留地址或组播地址")
    if blocked_addresses:
        # Some DNS resolvers add a Teredo address beside a valid public A record.
        # Allow that narrow case, but reject mixed public/private answers that could
        # otherwise enable a DNS-rebinding attack.
        transition_only = all(
            isinstance(ip, ipaddress.IPv6Address) and ip in _TEREDO_NETWORK
            for ip in blocked_addresses
        )
        if not transition_only:
            raise ToolError("域名 DNS 同时返回了公网和私网地址，已拒绝以防 DNS 重绑定")


def _validate_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    blocked = (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )
    if isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local:
        blocked = True
    if blocked:
        raise ToolError("出于 SSRF 防护，不能访问本机、内网保留地址或组播地址")

