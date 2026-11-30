"""Outbound network helpers: diagnostics and an optional IPv4-only mode."""

from __future__ import annotations

import logging
import socket
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import urllib3.util.connection as urllib3_connection

log = logging.getLogger(__name__)

_original_gai_family = None


def set_ipv4_only(enabled: bool) -> None:
    """Force urllib3/requests to use IPv4 addresses only.

    Some Docker/NAS setups advertise IPv6 but have no working IPv6 route,
    which surfaces as 'Network is unreachable'.
    """
    global _original_gai_family
    if enabled:
        if _original_gai_family is None:
            _original_gai_family = urllib3_connection.allowed_gai_family
        urllib3_connection.allowed_gai_family = lambda: socket.AF_INET
    elif _original_gai_family is not None:
        urllib3_connection.allowed_gai_family = _original_gai_family
        _original_gai_family = None


def is_ipv4_only() -> bool:
    return _original_gai_family is not None


@dataclass
class AddressCheck:
    family: str
    address: str
    ok: bool
    error: str = ""


def diagnose(host: str, port: int = 443, timeout: float = 5.0) -> list[AddressCheck]:
    """Resolve a host and try a TCP connection to every returned address."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        return [AddressCheck(family="dns", address=host, ok=False, error=str(exc))]

    checks: list[AddressCheck] = []
    seen: set[tuple[int, str]] = set()
    for family, _socktype, _proto, _canonname, sockaddr in infos:
        address = str(sockaddr[0])
        key = (family, address)
        if key in seen:
            continue
        seen.add(key)
        name = "ipv4" if family == socket.AF_INET else "ipv6" if family == socket.AF_INET6 else str(family)
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout)
                sock.connect(sockaddr)
            checks.append(AddressCheck(family=name, address=address, ok=True))
        except OSError as exc:
            checks.append(AddressCheck(family=name, address=address, ok=False, error=str(exc)))
    return checks


def build_socks5_url(
    address: str | None,
    username: str | None = "",
    password: str | None = "",
) -> str | None:
    """Build a requests-compatible SOCKS5 URL.

    ``socks5h`` is used by default so DNS is resolved by the proxy, which also
    helps when local DNS is broken. Credentials are optional.
    """
    raw = str(address or "").strip()
    if not raw:
        return None

    candidate = raw if "://" in raw else f"socks5h://{raw}"
    parts = urlsplit(candidate)
    scheme = parts.scheme.lower()
    if scheme not in {"socks5", "socks5h"}:
        raise ValueError(f"expected socks5:// or socks5h://, got {scheme!r}")
    if not parts.hostname:
        raise ValueError(f"no proxy host in {raw!r}")
    try:
        port = parts.port or 1080
    except ValueError as exc:
        raise ValueError(f"invalid proxy port in {raw!r}") from exc

    host = parts.hostname
    host_part = f"[{host}]" if ":" in host else host

    user = str(username or "") or unquote(parts.username or "")
    secret = str(password or "") if username else unquote(parts.password or "")

    if user:
        credentials = quote(user, safe="")
        if secret:
            credentials += ":" + quote(secret, safe="")
        netloc = f"{credentials}@{host_part}:{port}"
    else:
        netloc = f"{host_part}:{port}"

    return urlunsplit((scheme, netloc, "", "", ""))


def display_proxy(proxy_url: str) -> str:
    """Proxy URL without credentials, safe for logs."""
    parts = urlsplit(proxy_url)
    host = parts.hostname or ""
    host_part = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{host_part}:{parts.port or 1080}"


def tcp_check(host: str, port: int, timeout: float = 5.0) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, ""
    except OSError as exc:
        return False, str(exc)


def explain_socks_error(exc: BaseException) -> str:
    text = str(exc)
    lowered = text.lower()
    if "auth" in lowered:
        return f"{text} (check SOCKS5_USERNAME/SOCKS5_PASSWORD)"
    if "timed out" in lowered or "timeout" in lowered:
        return (
            f"{text} (TCP to the proxy may be fine, but the SOCKS5 handshake or"
            " the target connection did not complete: wrong proxy type/port,"
            " firewall, or blocked upstream)"
        )
    if "refused" in lowered:
        return f"{text} (proxy or target refused the connection)"
    if "network is unreachable" in lowered or "no route to host" in lowered:
        return f"{text} (no route to the proxy or target)"
    return text


def check_socks5(
    proxy_url: str,
    target: tuple[str, int] = ("api.themoviedb.org", 443),
    timeout: float = 5.0,
    rdns: bool | None = None,
) -> tuple[bool, str]:
    """Open a TCP connection to ``target`` through the SOCKS5 proxy."""
    try:
        import socks  # PySocks
    except ImportError:
        return False, "PySocks is not installed"

    parts = urlsplit(proxy_url)
    remote_dns = parts.scheme.lower() == "socks5h" if rdns is None else rdns
    try:
        sock = socks.socksocket()
        sock.set_proxy(
            socks.SOCKS5,
            parts.hostname,
            parts.port or 1080,
            rdns=remote_dns,
            username=unquote(parts.username) if parts.username else None,
            password=unquote(parts.password) if parts.password else None,
        )
        sock.settimeout(timeout)
        sock.connect(target)
        sock.close()
        return True, ""
    except Exception as exc:  # PySocks raises its own exceptions
        return False, explain_socks_error(exc)


def is_route_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "network is unreachable" in text or "no route to host" in text


def is_dns_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "name or service not known",
            "temporary failure in name resolution",
            "nodename nor servname",
            "getaddrinfo failed",
        )
    )
