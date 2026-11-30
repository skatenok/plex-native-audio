import socket

import pytest

from app import network
from app.network import build_socks5_url, display_proxy


def test_ipv4_toggle():
    original = network.is_ipv4_only()
    try:
        network.set_ipv4_only(True)
        assert network.is_ipv4_only()
        assert network.urllib3_connection.allowed_gai_family() == socket.AF_INET
    finally:
        network.set_ipv4_only(False)
    assert not network.is_ipv4_only()
    if original:
        network.set_ipv4_only(True)


def test_diagnose_local_address():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    try:
        checks = network.diagnose("127.0.0.1", port, timeout=1)
    finally:
        server.close()

    assert checks
    assert all(check.family == "ipv4" for check in checks)
    assert any(check.ok for check in checks)


def test_diagnose_bad_dns():
    checks = network.diagnose("does-not-exist.invalid", timeout=1)
    assert checks and checks[0].family == "dns"
    assert checks[0].ok is False


def test_tcp_check_local_address():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    try:
        ok, error = network.tcp_check("127.0.0.1", port, timeout=1)
    finally:
        server.close()
    assert ok is True
    assert error == ""


def test_explain_socks_error_hints():
    auth = network.explain_socks_error(RuntimeError("SOCKS5 authentication failed"))
    assert "SOCKS5_USERNAME" in auth

    timeout = network.explain_socks_error(RuntimeError("Connection to api.themoviedb.org timed out"))
    assert "SOCKS5 handshake" in timeout

    refused = network.explain_socks_error(RuntimeError("Error connecting to SOCKS5 proxy: Connection refused"))
    assert "refused" in refused


def test_build_socks5_url_defaults():
    assert build_socks5_url("127.0.0.1:1080") == "socks5h://127.0.0.1:1080"
    assert build_socks5_url("proxy") == "socks5h://proxy:1080"
    assert build_socks5_url("socks5://proxy:1081") == "socks5://proxy:1081"
    assert build_socks5_url("[::1]:1080") == "socks5h://[::1]:1080"
    assert build_socks5_url("") is None
    assert build_socks5_url(None) is None


def test_build_socks5_url_credentials():
    url = build_socks5_url("proxy:1080", "user", "p@ss word")
    assert url == "socks5h://user:p%40ss%20word@proxy:1080"
    assert display_proxy(url) == "socks5h://proxy:1080"


def test_build_socks5_url_credentials_from_address():
    url = build_socks5_url("user:pass@proxy:1080")
    assert url == "socks5h://user:pass@proxy:1080"
    assert "pass" not in display_proxy(url)


def test_build_socks5_url_rejects_other_schemes():
    with pytest.raises(ValueError):
        build_socks5_url("http://proxy:8080")
    with pytest.raises(ValueError):
        build_socks5_url("socks5://:1080")


def test_error_classification():
    assert network.is_route_error(RuntimeError("[Errno 101] Network is unreachable"))
    assert network.is_route_error(RuntimeError("No route to host"))
    assert network.is_dns_error(RuntimeError("Temporary failure in name resolution"))
    assert not network.is_route_error(RuntimeError("Connection refused"))
