"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import requests

from . import __version__
from .config import load_config, validate_config
from .engine import Engine, print_report
from .metadata import TargetResolver
from .network import build_socks5_url, check_socks5, display_proxy, tcp_check
from .network import diagnose as diagnose_network
from .network import set_ipv4_only
from .opensubtitles import OpenSubtitlesClient, OpenSubtitlesError
from .plex import PlexClient, PlexError
from .state import State, StateError
from .tmdb import TmdbClient, TmdbError
from .util import redact, truncate
from .webui import WebUI

log = logging.getLogger("plex_native_audio")


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass


def configure_network(cfg: dict) -> None:
    if cfg["network"]["force_ipv4"]:
        set_ipv4_only(True)
        log.info("IPv4-only outbound requests enabled (network.force_ipv4)")


def socks5_proxy(cfg: dict) -> str | None:
    socks = cfg["network"]["socks5"]
    return build_socks5_url(socks.get("address"), socks.get("username"), socks.get("password"))


def build_engine(cfg: dict) -> tuple[Engine, PlexClient, State]:
    configure_network(cfg)
    proxy = socks5_proxy(cfg)
    if proxy:
        log.info("SOCKS5 proxy for TMDB/OpenSubtitles: %s", display_proxy(proxy))

    state = State(cfg["state_path"])
    plex = PlexClient(
        url=cfg["plex"]["url"],
        token=cfg["plex"]["token"],
        verify_ssl=bool(cfg["plex"]["verify_ssl"]),
        timeout=int(cfg["plex"]["timeout"]),
    )
    tmdb = TmdbClient(
        token=cfg["tmdb"]["token"],
        language=cfg["tmdb"]["language"],
        timeout=int(cfg["tmdb"]["timeout"]),
        cache=state,
        cache_days=int(cfg["tmdb"]["cache_days"]),
        proxy=proxy,
    )
    resolver = TargetResolver(cfg, plex, tmdb)
    os_client = OpenSubtitlesClient(
        api_key=cfg["opensubtitles"]["api_key"],
        username=cfg["opensubtitles"]["username"],
        password=cfg["opensubtitles"]["password"],
        user_agent=cfg["opensubtitles"]["user_agent"],
        timeout=int(cfg["opensubtitles"]["timeout"]),
        proxy=proxy,
    )
    engine = Engine(cfg, plex, resolver, os_client, state)
    return engine, plex, state


# -- commands -----------------------------------------------------------
def cmd_doctor(cfg: dict) -> int:
    errors = 0
    configure_network(cfg)
    print(f"Plex Native Audio {__version__}")
    print(f"Config: {cfg.get('_config_path') or '(defaults + environment)'}")

    for problem in validate_config(cfg):
        print(f"  {problem}")
        if problem.startswith("ERROR:"):
            errors += 1

    # Plex
    try:
        plex = PlexClient(
            cfg["plex"]["url"],
            cfg["plex"]["token"],
            verify_ssl=bool(cfg["plex"]["verify_ssl"]),
            timeout=int(cfg["plex"]["timeout"]),
        )
        info = plex.server_info()
        print(f"  OK   Plex: {info.get('friendlyName', '?')} (version {info.get('version', '?')})")
        for section in plex.sections():
            print(f"       library: {section.get('title')} [{section.get('type')}] key={section.get('key')}")
    except PlexError as exc:
        print(f"  FAIL Plex: {exc}")
        errors += 1
        plex = None

    # TMDB
    if cfg["tmdb"]["token"]:
        try:
            tmdb = TmdbClient(cfg["tmdb"]["token"], timeout=int(cfg["tmdb"]["timeout"]))
            details = tmdb.details("movie", "550")
            if details:
                print(
                    f"  OK   TMDB: Fight Club -> original_language={details.get('original_language')}"
                    f", countries={[c.get('code') for c in details.get('countries', [])]}"
                )
            else:
                print("  WARN TMDB: test request returned no data")
        except TmdbError as exc:
            print(f"  FAIL TMDB: {exc}")
            errors += 1

    # Raw network checks: useful when TMDB/OpenSubtitles are unreachable.
    print("  -- network --")
    if cfg["network"]["force_ipv4"]:
        print("       IPv4-only mode is enabled")

    try:
        proxy = socks5_proxy(cfg)
    except ValueError as exc:
        print(f"  FAIL socks5: {exc}")
        errors += 1
        proxy = None
    if proxy:
        print(f"  OK   socks5: {display_proxy(proxy)} (TMDB/OpenSubtitles only)")
        parts = urlsplit(proxy)
        tcp_ok, tcp_error = tcp_check(parts.hostname or "", parts.port or 1080, timeout=5)
        tcp_suffix = f": {tcp_error}" if tcp_error else ""
        print(f"  {'OK  ' if tcp_ok else 'FAIL'} socks5 tcp {parts.hostname}:{parts.port or 1080}{tcp_suffix}")
        if not tcp_ok:
            errors += 1
        for host in ("api.themoviedb.org", "api.opensubtitles.com"):
            ok, proxy_error = check_socks5(proxy, (host, 443), timeout=8)
            suffix = f": {proxy_error}" if proxy_error else ""
            print(f"  {'OK  ' if ok else 'FAIL'} socks5 -> {host}:443{suffix}")
        print("       (detail: python -m app proxy-test)")

    for host in ("api.themoviedb.org", "api.opensubtitles.com"):
        checks = diagnose_network(host)
        if not checks:
            print(f"  FAIL net {host}: no addresses")
            continue
        for check in checks:
            status = "OK  " if check.ok else "FAIL"
            extra = f": {check.error}" if check.error else ""
            print(f"  {status} net {host} {check.family} {check.address}{extra}")

    # OpenSubtitles
    if cfg["opensubtitles"]["api_key"]:
        os_client = OpenSubtitlesClient(
            cfg["opensubtitles"]["api_key"],
            cfg["opensubtitles"]["username"],
            cfg["opensubtitles"]["password"],
            timeout=int(cfg["opensubtitles"]["timeout"]),
        )
        try:
            candidates = os_client.search(imdb_id="0137523", language=cfg["subtitles"]["language"])
            print(f"  OK   OpenSubtitles: search returned {len(candidates)} candidate(s)")
            if not os_client.can_download:
                print("       WARN: login is not configured, downloads will fail")
        except OpenSubtitlesError as exc:
            print(f"  FAIL OpenSubtitles: {exc}")
            errors += 1

    # Path mappings
    mappings = cfg["paths"]["mappings"]
    if not mappings:
        print("  WARN paths.mappings is empty: subtitles will be uploaded through Plex")
    for mapping in mappings:
        target = Path(str(mapping.get("to") or ""))
        exists = target.exists()
        writable = exists and os.access(target, os.W_OK)
        state = "OK  " if exists and writable else "WARN"
        print(f"  {state} path: {mapping.get('from')} -> {target} (exists={exists}, writable={writable})")

    # State database (permissions are the most common deployment problem)
    state_path = Path(str(cfg["state_path"]))
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        probe = state_path.parent / ".pna-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        print(f"  OK   state: {state_path}")
    except OSError as exc:
        print(f"  FAIL state: {state_path}: {exc}")
        errors += 1

    print("Doctor finished:", "OK" if errors == 0 else f"{errors} error(s)")
    return 0 if errors == 0 else 1


def cmd_scan(cfg: dict, args: argparse.Namespace) -> int:
    engine, _plex, state = build_engine(cfg)
    try:
        results = engine.scan(
            apply=args.apply,
            recent_days=args.recent_days,
            library=args.library,
            limit=args.limit,
        )
    finally:
        state.close()

    if args.json:
        print(json.dumps([result.__dict__ for result in results], ensure_ascii=False, indent=2))
    else:
        print_report(results)
        counts = Counter(result.status for result in results)
        print("\nSummary:", ", ".join(f"{status}={count}" for status, count in sorted(counts.items())))
    return 0


def cmd_report(cfg: dict, args: argparse.Namespace) -> int:
    state = State(cfg["state_path"])
    try:
        rows = state.decisions(limit=args.limit)
    finally:
        state.close()

    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("No decisions recorded yet.")
        return 0

    widths = (12, 50, 6, 8, 8, 16)
    print("  ".join(title.ljust(width) for title, width in zip(("UPDATED", "TITLE", "LANG", "AUDIO", "SUBS", "STATUS"), widths)))
    print("-" * (sum(widths) + 10))
    for row in rows:
        updated = time.strftime("%Y-%m-%d", time.localtime(row["updated_at"]))
        print(
            "  ".join(
                truncate(value, width).ljust(width)
                for value, width in zip(
                    (
                        updated,
                        row["title"] or "",
                        row["target_lang"] or "-",
                        str(row["audio_stream_id"] or "-"),
                        str(row["subtitle_stream_id"] or "-"),
                        row["status"] or "",
                    ),
                    widths,
                )
            )
        )
    return 0


def _install_signal_handlers(stop: threading.Event) -> None:
    def handle_signal(signum, _frame) -> None:
        log.info("Signal %s received, stopping", signum)
        stop.set()

    for name in ("SIGTERM", "SIGINT"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), handle_signal)
            except (ValueError, OSError):
                pass


def _scan_interval_seconds(cfg: dict) -> int:
    return max(1, int(cfg["scan"]["interval_minutes"])) * 60


def _run_scan(engine: Engine, cfg: dict, webui: WebUI | None, op_lock: threading.Lock) -> list:
    started = time.time()
    if not op_lock.acquire(blocking=False):
        log.info("Scheduled scan skipped: a web UI operation is running")
        return []

    results: list = []
    scan_error = ""
    if webui:
        webui.begin_external_scan()
    try:
        results = engine.scan()
        counts = Counter(result.status for result in results)
        log.info(
            "Scan done in %.1fs: %s",
            time.time() - started,
            ", ".join(f"{status}={count}" for status, count in sorted(counts.items())) or "nothing",
        )
    except Exception as exc:
        scan_error = str(exc)
        log.exception("Scan failed")
    finally:
        if webui:
            webui.finish_external_scan(
                results,
                bool(cfg["scan"]["apply"]),
                scan_error,
                getattr(engine, "last_scan_skipped", 0),
            )
        op_lock.release()
    return results


def cmd_daemon(cfg: dict, args: argparse.Namespace) -> int:
    engine, _plex, state = build_engine(cfg)
    stop = threading.Event()
    _install_signal_handlers(stop)

    webui: WebUI | None = None
    op_lock = threading.Lock()
    if cfg["webui"]["enabled"] and not args.once:
        try:
            webui = WebUI(cfg, engine, state)
            op_lock = webui.op_lock
            webui.start()
        except OSError as exc:
            log.error("Cannot start web UI on port %s: %s", cfg["webui"]["port"], exc)

    try:
        if args.once:
            print_report(_run_scan(engine, cfg, None, op_lock))
            return 0

        interval = _scan_interval_seconds(cfg)
        next_scan_at = time.time() + interval
        log.info(
            "Startup scan disabled; first scheduled scan in %s minute(s)",
            interval // 60,
        )

        while not stop.is_set():
            while not stop.is_set() and time.time() < next_scan_at:
                configured = _scan_interval_seconds(cfg)
                if configured != interval:
                    interval = configured
                    next_scan_at = time.time() + interval
                    log.info("Scan interval changed; next scan in %s minute(s)", interval // 60)
                stop.wait(min(30.0, max(1.0, next_scan_at - time.time())))

            if stop.is_set():
                break

            _run_scan(engine, cfg, webui, op_lock)

            interval = _scan_interval_seconds(cfg)
            next_scan_at = time.time() + interval
            log.info("Next scheduled scan in %s minute(s)", interval // 60)
    finally:
        if webui:
            webui.stop()
        state.close()
    return 0


def cmd_proxy_test(cfg: dict, args: argparse.Namespace) -> int:
    configure_network(cfg)
    try:
        proxy = socks5_proxy(cfg)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if not proxy:
        print("SOCKS5_PROXY is empty: proxy is not configured.")
        return 0

    parts = urlsplit(proxy)
    host = parts.hostname or ""
    port = parts.port or 1080
    print(f"Proxy: {display_proxy(proxy)}")
    print(f"Auth: {'yes' if parts.username else 'no'}")
    print(f"Timeout: {args.timeout}s")

    ok, error = tcp_check(host, port, timeout=args.timeout)
    print(f"{'OK  ' if ok else 'FAIL'} tcp {host}:{port}" + (f": {error}" if error else ""))
    if not ok:
        print(
            "Container cannot reach the proxy. Check the IP, bind address"
            " (0.0.0.0 vs 127.0.0.1), firewall and Docker network."
        )
        return 1

    failures = 0
    for target_host in ("api.themoviedb.org", "api.opensubtitles.com", "example.com"):
        ok, error = check_socks5(proxy, (target_host, 443), timeout=args.timeout)
        suffix = f": {error}" if error else ""
        print(f"{'OK  ' if ok else 'FAIL'} socks5 -> {target_host}:443{suffix}")
        if not ok:
            failures += 1

    if failures == 3:
        print(
            "TCP to the proxy works, but every SOCKS5 handshake/target connection fails.\n"
            "Most common causes: the port is an HTTP proxy (use HTTP_PROXY/HTTPS_PROXY),"
            " the proxy only listens on 127.0.0.1 of another machine, or its upstream"
            " blocks these hosts."
        )

    try:
        session = requests.Session()
        session.proxies.update({"http": proxy, "https": proxy})
        response = session.get("https://api.themoviedb.org/3/configuration", timeout=args.timeout)
        print(f"OK   https api.themoviedb.org: HTTP {response.status_code} (401 is expected)")
    except Exception as exc:
        print(f"FAIL https api.themoviedb.org: {redact(exc)}")
        failures += 1

    return 0 if failures == 0 else 1


def cmd_subtitle_debug(cfg: dict, args: argparse.Namespace) -> int:
    from .languages import stream_language
    from .planner import is_forced_subtitle
    from .subtitle_probe import _media_path, probe_forced_subtitles
    from .util import as_list, to_int

    plex = PlexClient(
        url=cfg["plex"]["url"],
        token=cfg["plex"]["token"],
        verify_ssl=bool(cfg["plex"]["verify_ssl"]),
        timeout=int(cfg["plex"]["timeout"]),
    )
    item = plex.item(args.rating_key)
    print(f"Title: {item.get('grandparentTitle') or item.get('title') or ''}")
    print(f"Episode: {item.get('title') or ''}")
    print(f"Rating key: {item.get('ratingKey')}")
    print(f"Duration: {to_int(item.get('duration'))} ms")

    for media_index, media in enumerate(as_list(item.get("Media")), start=1):
        for part in as_list(media.get("Part")):
            print(f"\nMedia {media_index}, part {part.get('id')}: {part.get('file')}")
            container_path = _media_path(part, cfg)
            print(f"  container path: {container_path or 'NOT ACCESSIBLE'}")
            subtitles = [
                stream
                for stream in as_list(part.get("Stream"))
                if to_int(stream.get("streamType")) == 3
            ]
            if not subtitles:
                print("  (no subtitle streams)")
            for stream in subtitles:
                print(
                    "  subtitle"
                    f" id={stream.get('id')}"
                    f" index={stream.get('index')}"
                    f" codec={stream.get('codec') or stream.get('format')}"
                    f" lang={stream_language(stream)}"
                    f" forced={bool(is_forced_subtitle(stream))}"
                    f" selected={bool(stream.get('selected'))}"
                    f" location={stream.get('location') or '-'}"
                    f" key={stream.get('key') or '-'}"
                    f" title={stream.get('displayTitle') or stream.get('title') or '-'}"
                )

    print("\nProbe result:")
    notes = probe_forced_subtitles(item, plex, cfg, {})
    if notes:
        for note in notes:
            print(f"  {note}")
    else:
        print("  no forced-only tracks needed correction")
    return 0


def cmd_webui(cfg: dict, args: argparse.Namespace) -> int:
    engine, _plex, state = build_engine(cfg)
    webui = WebUI(cfg, engine, state)
    webui.start()
    print(f"Web UI: http://{cfg['webui']['host']}:{cfg['webui']['port']}")
    print("Press Ctrl+C to stop.")

    stop = threading.Event()
    _install_signal_handlers(stop)
    try:
        while not stop.is_set():
            stop.wait(1)
    finally:
        webui.stop()
        state.close()
    return 0


# -- argument parsing ---------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="plex-native-audio",
        description="Set the native-language audio track and Russian full subtitles in Plex.",
    )
    parser.add_argument("--config", help="Path to config.yaml (default: /config/config.yaml or ./config/config.yaml)")
    parser.add_argument("--verbose", action="store_true", help="Debug logging")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("doctor", help="Check configuration and connectivity")

    scan = subparsers.add_parser("scan", help="Scan libraries (dry-run unless --apply is given)")
    mode = scan.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Actually change tracks and download subtitles")
    mode.add_argument("--dry-run", action="store_false", dest="apply", help="Only report what would change")
    scan.set_defaults(apply=None)
    scan.add_argument("--recent-days", type=int, default=None, help="Only items added in the last N days")
    scan.add_argument("--library", help="Only scan libraries whose title contains this text")
    scan.add_argument("--limit", type=int, default=None, help="Stop after N items")
    scan.add_argument("--json", action="store_true", help="Machine-readable output")

    daemon = subparsers.add_parser("daemon", help="Run scans on a schedule and serve the web UI")
    daemon.add_argument("--once", action="store_true", help="Run a single scan and exit")
    daemon.set_defaults(apply=None)

    subparsers.add_parser("webui", help="Only run the web interface")

    subtitle_debug = subparsers.add_parser(
        "subtitle-debug",
        help="Inspect subtitle streams and forced-track detection for one item",
    )
    subtitle_debug.add_argument("--rating-key", required=True, help="Plex ratingKey")

    proxy_test = subparsers.add_parser("proxy-test", help="Check SOCKS5 connectivity to TMDB/OpenSubtitles")
    proxy_test.add_argument("--timeout", type=float, default=10.0)

    report = subparsers.add_parser("report", help="Show the last recorded decisions")
    report.add_argument("--limit", type=int, default=100)
    report.add_argument("--json", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        cfg = load_config(args.config)
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    level = "DEBUG" if args.verbose else cfg["log_level"]
    setup_logging(level)

    if args.command not in {"doctor", "report", "proxy-test"}:
        errors = [problem for problem in validate_config(cfg) if problem.startswith("ERROR:")]
        if errors:
            for problem in errors:
                print(problem, file=sys.stderr)
            return 2

    try:
        if args.command == "doctor":
            return cmd_doctor(cfg)
        if args.command == "scan":
            return cmd_scan(cfg, args)
        if args.command == "report":
            return cmd_report(cfg, args)
        if args.command == "daemon":
            return cmd_daemon(cfg, args)
        if args.command == "webui":
            return cmd_webui(cfg, args)
        if args.command == "subtitle-debug":
            return cmd_subtitle_debug(cfg, args)
        if args.command == "proxy-test":
            return cmd_proxy_test(cfg, args)
    except (PlexError, TmdbError, OpenSubtitlesError, StateError) as exc:
        log.error("%s", exc)
        return 1

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
