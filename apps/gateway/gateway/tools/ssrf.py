"""SSRF guard for outbound tool calls (http / mcp_http kinds)."""
from __future__ import annotations

import asyncio
import fnmatch
import ipaddress
import os
import socket
from urllib.parse import urlsplit

from ..contracts.errors import GatewayError


def _blocked(msg: str) -> GatewayError:
    return GatewayError("ssrf_blocked", f"Outbound request blocked: {msg}")


def ip_is_public(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    return a.is_global and not a.is_multicast


async def resolve_host(host: str) -> list[str]:
    """Resolve to all A/AAAA addresses (overridable in tests)."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({i[4][0] for i in infos})


def global_allowed_hosts() -> list[str]:
    return [h.strip().lower() for h in os.environ.get("TOOLS_ALLOWED_HOSTS", "").split(",")
            if h.strip()]


def check_url_syntax(url: str, allowed_hosts: list[str] | None = None) -> str:
    """Static checks (no DNS): https only, no credentials, host allow-list. Returns host."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise _blocked("only https URLs are allowed")
    if parts.username or parts.password:
        raise _blocked("credentials in URL are not allowed")
    host = (parts.hostname or "").lower()
    if not host:
        raise _blocked("missing host")
    if parts.port not in (None, 443):
        raise _blocked("only port 443 is allowed")
    for allow in (allowed_hosts or []), global_allowed_hosts():
        if allow and not any(fnmatch.fnmatch(host, p.lower()) for p in allow):
            raise _blocked(f"host '{host}' is not allow-listed")
    try:  # literal IP in URL
        ipaddress.ip_address(host)
    except ValueError:
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            raise _blocked("internal hostnames are not allowed") from None
    else:
        if not ip_is_public(host):
            raise _blocked("private or loopback address")
    return host


async def check_url(url: str, allowed_hosts: list[str] | None = None) -> str:
    """Static checks plus DNS resolution: every resolved address must be public."""
    host = check_url_syntax(url, allowed_hosts)
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    try:
        addrs = await resolve_host(host)
    except OSError:
        raise _blocked("host could not be resolved") from None
    if not addrs or not all(ip_is_public(a) for a in addrs):
        raise _blocked("host resolves to a private or loopback address")
    return host


# --------------------------------------------------------------------------- pinned egress
class PinnedPublicBackend:
    """httpcore network backend that resolves, validates and connects in ONE step.

    The TCP connection goes to a vetted public IP while httpx/httpcore keep the original
    hostname for the Host header and TLS SNI/certificate verification. Because validation and
    connect use the same resolution result there is no DNS-rebinding window.
    """

    def __init__(self) -> None:
        from httpcore._backends.anyio import AnyIOBackend
        self._inner = AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None,
                          socket_options=None):
        import httpcore
        try:
            ipaddress.ip_address(host)
            addrs = [host]
        except ValueError:
            try:
                addrs = await resolve_host(host)
            except OSError:
                raise httpcore.ConnectError("host could not be resolved") from None
        if not addrs or not all(ip_is_public(a) for a in addrs):
            raise httpcore.ConnectError("host resolves to a private or loopback address")
        last: Exception | None = None
        for ip in addrs:
            try:
                return await self._inner.connect_tcp(
                    ip, port, timeout=timeout, local_address=local_address,
                    socket_options=socket_options)
            except Exception as exc:  # noqa: BLE001 - try the next vetted address
                last = exc
        raise last or httpcore.ConnectError("no address")

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        import httpcore
        raise httpcore.ConnectError("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def make_pinned_client(timeout: float = 10.0):
    """httpx client for untrusted-URL egress (tools, alert webhooks): connects only to the
    IPs it validated itself. Proxies and env trust are disabled on purpose."""
    import httpcore
    import httpx
    transport = httpx.AsyncHTTPTransport(trust_env=False)
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=httpx.create_ssl_context(trust_env=False), max_connections=50,
        keepalive_expiry=5.0, network_backend=PinnedPublicBackend())
    return httpx.AsyncClient(transport=transport, timeout=timeout, trust_env=False)
