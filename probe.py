#!/usr/bin/env python3
"""Open-LLM-Probe: Global LLM API latency and reachability benchmark probe.

Measures decomposed HTTPS latency (DNS, TCP, TLS, TTFB, Total) across major
LLM API gateways using only the Python standard library, logs each result,
and appends measurements to latency_records.csv.
"""

from __future__ import annotations

import argparse
import csv
import http.client
import logging
import os
import socket
import ssl
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence
from urllib.parse import urlparse


@dataclass(frozen=True)
class ProviderTarget:
    """Configuration for a single LLM API endpoint to probe."""

    name: str
    url: str
    api_key_env: str
    auth_scheme: str = "bearer"  # "bearer" | "anthropic" | "google"


PROVIDERS: Sequence[ProviderTarget] = (
    ProviderTarget(
        name="OpenAI",
        url="https://api.openai.com/v1/models",
        api_key_env="OPENAI_API_KEY",
        auth_scheme="bearer",
    ),
    ProviderTarget(
        name="Anthropic",
        url="https://api.anthropic.com/v1/models",
        api_key_env="ANTHROPIC_API_KEY",
        auth_scheme="anthropic",
    ),
    ProviderTarget(
        name="Google Gemini",
        url="https://generativelanguage.googleapis.com/v1beta/models",
        api_key_env="GEMINI_API_KEY",
        auth_scheme="google",
    ),
    ProviderTarget(
        name="DeepSeek",
        url="https://api.deepseek.com/models",
        api_key_env="DEEPSEEK_API_KEY",
        auth_scheme="bearer",
    ),
    ProviderTarget(
        name="Mistral AI",
        url="https://api.mistral.ai/v1/models",
        api_key_env="MISTRAL_API_KEY",
        auth_scheme="bearer",
    ),
    ProviderTarget(
        name="Groq",
        url="https://api.groq.com/openai/v1/models",
        api_key_env="GROQ_API_KEY",
        auth_scheme="bearer",
    ),
    ProviderTarget(
        name="OpenRouter",
        url="https://openrouter.ai/api/v1/models",
        api_key_env="OPENROUTER_API_KEY",
        auth_scheme="bearer",
    ),
    ProviderTarget(
        name="xAI",
        url="https://api.x.ai/v1/models",
        api_key_env="XAI_API_KEY",
        auth_scheme="bearer",
    ),
    ProviderTarget(
        name="Alibaba Qwen",
        url="https://dashscope.aliyuncs.com/compatible-mode/v1/models",
        api_key_env="DASHSCOPE_API_KEY",
        auth_scheme="bearer",
    ),
)

CSV_FIELDNAMES: Sequence[str] = (
    "timestamp_utc",
    "probe_source",
    "provider",
    "endpoint",
    "auth_mode",
    "status",
    "http_status",
    "resolved_ip",
    "dns_ms",
    "tcp_ms",
    "tls_ms",
    "ttfb_ms",
    "total_ms",
    "error",
)

USER_AGENT = "Open-LLM-Probe/0.1 (+https://github.com/open-llm-probe)"
LOGGER = logging.getLogger("open_llm_probe")


def _fmt_ms(value: Optional[float]) -> str:
    return f"{value:.2f}" if value is not None else ""


def _sanitize_error(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}".replace("\r", " ").replace("\n", " ").strip()
    return text[:240]


def _build_headers(target: ProviderTarget, host: str) -> tuple[Dict[str, str], str]:
    headers: Dict[str, str] = {
        "Host": host,
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Connection": "close",
    }
    api_key = os.environ.get(target.api_key_env, "").strip()
    if not api_key:
        if target.auth_scheme == "anthropic":
            headers["anthropic-version"] = "2023-06-01"
        return headers, "unauthenticated"

    if target.auth_scheme == "bearer":
        headers["Authorization"] = f"Bearer {api_key}"
    elif target.auth_scheme == "anthropic":
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
    elif target.auth_scheme == "google":
        headers["x-goog-api-key"] = api_key
    return headers, "authenticated"


def _classify_http_status(code: int, auth_mode: str) -> str:
    if 200 <= code < 300:
        return "ok"
    if code in (401, 403):
        return "ok" if auth_mode == "unauthenticated" else "auth_error"
    if code == 429:
        return "rate_limited"
    if 500 <= code < 600:
        return "server_error"
    return "http_error"


def probe_provider(
    target: ProviderTarget,
    probe_source: str,
    timeout: float,
    ssl_ctx: ssl.SSLContext,
) -> Dict[str, str]:
    """Run one decomposed latency probe against a single LLM provider endpoint."""
    timestamp_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    parsed = urlparse(target.url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname or ""
    port = parsed.port or (443 if scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    headers, auth_mode = _build_headers(target, host)

    dns_ms: Optional[float] = None
    tcp_ms: Optional[float] = None
    tls_ms: Optional[float] = None
    ttfb_ms: Optional[float] = None
    total_ms: Optional[float] = None
    http_status: Optional[int] = None
    resolved_ip = ""
    status = "error"
    error_msg = ""

    raw_sock: Optional[socket.socket] = None
    tls_sock: Optional[ssl.SSLSocket] = None
    conn: Optional[http.client.HTTPConnection] = None

    t_overall_start = time.perf_counter()

    try:
        # 1. DNS resolution
        t_dns_start = time.perf_counter()
        addr_info = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        dns_ms = (time.perf_counter() - t_dns_start) * 1000.0
        if not addr_info:
            raise socket.gaierror(f"No DNS records returned for {host}")

        # 2. TCP connect (iterate candidates so IPv6-only failure falls back to IPv4)
        last_connect_err: Optional[OSError] = None
        for af, socktype, proto, _canon, sockaddr in addr_info:
            candidate: Optional[socket.socket] = None
            try:
                candidate = socket.socket(af, socktype, proto)
                candidate.settimeout(timeout)
                t_tcp_start = time.perf_counter()
                candidate.connect(sockaddr)
                tcp_ms = (time.perf_counter() - t_tcp_start) * 1000.0
                raw_sock = candidate
                resolved_ip = str(sockaddr[0])
                break
            except OSError as exc:
                last_connect_err = exc
                if candidate is not None:
                    candidate.close()

        if raw_sock is None:
            raise last_connect_err or OSError(f"TCP connection failed for {host}:{port}")

        # 3. TLS handshake (for HTTPS endpoints)
        if scheme == "https":
            t_tls_start = time.perf_counter()
            tls_sock = ssl_ctx.wrap_socket(raw_sock, server_hostname=host)
            tls_sock.settimeout(timeout)
            tls_ms = (time.perf_counter() - t_tls_start) * 1000.0
            active_sock: socket.socket = tls_sock
            conn = http.client.HTTPSConnection(host, port, timeout=timeout)
        else:
            tls_ms = 0.0
            active_sock = raw_sock
            conn = http.client.HTTPConnection(host, port, timeout=timeout)

        # 4. HTTP request and Time-to-First-Byte (response headers)
        conn.sock = active_sock
        t_req_start = time.perf_counter()
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        t_ttfb_end = time.perf_counter()

        ttfb_ms = (t_ttfb_end - t_req_start) * 1000.0
        total_ms = (t_ttfb_end - t_overall_start) * 1000.0
        http_status = resp.status
        status = _classify_http_status(http_status, auth_mode)

        # Read a small slice to confirm body availability without skewing latency
        resp.read(1024)
        if status != "ok":
            error_msg = f"HTTP {http_status} {resp.reason}".strip()

    except (socket.timeout, TimeoutError) as exc:
        status = "timeout"
        total_ms = (time.perf_counter() - t_overall_start) * 1000.0
        error_msg = _sanitize_error(exc)
    except Exception as exc:  # noqa: BLE001
        status = "error"
        total_ms = (time.perf_counter() - t_overall_start) * 1000.0
        error_msg = _sanitize_error(exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
        elif tls_sock is not None:
            try:
                tls_sock.close()
            except OSError:
                pass
        elif raw_sock is not None:
            try:
                raw_sock.close()
            except OSError:
                pass

    return {
        "timestamp_utc": timestamp_utc,
        "probe_source": probe_source,
        "provider": target.name,
        "endpoint": target.url,
        "auth_mode": auth_mode,
        "status": status,
        "http_status": str(http_status) if http_status is not None else "",
        "resolved_ip": resolved_ip,
        "dns_ms": _fmt_ms(dns_ms),
        "tcp_ms": _fmt_ms(tcp_ms),
        "tls_ms": _fmt_ms(tls_ms),
        "ttfb_ms": _fmt_ms(ttfb_ms),
        "total_ms": _fmt_ms(total_ms),
        "error": error_msg,
    }


def append_records_csv(csv_path: Path, records: Sequence[Dict[str, str]]) -> None:
    """Append probe records to a CSV file, writing the header if needed."""
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = (not csv_path.exists()) or (csv_path.stat().st_size == 0)

    with csv_path.open(mode="a", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDNAMES)
        if write_header:
            writer.writeheader()
        writer.writerows(records)


def resolve_default_source() -> str:
    env_source = os.environ.get("PROBE_SOURCE", "").strip()
    if env_source:
        return env_source
    if os.environ.get("GITHUB_ACTIONS", "").lower() == "true":
        return "github-actions"
    return "local"


def select_providers(filters: Optional[Sequence[str]]) -> List[ProviderTarget]:
    if not filters:
        return list(PROVIDERS)
    lowered = [item.lower() for item in filters]
    selected = [
        provider
        for provider in PROVIDERS
        if any(token in provider.name.lower() for token in lowered)
    ]
    return selected


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    default_output = Path(__file__).resolve().parent / "latency_records.csv"
    parser = argparse.ArgumentParser(
        description="Probe global LLM API endpoints and append latency metrics to CSV."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=default_output,
        help=f"Path to CSV output file (default: {default_output})",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Socket timeout in seconds per phase (default: 10.0)",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=1,
        help="Number of probe iterations per provider (default: 1)",
    )
    parser.add_argument(
        "--providers",
        nargs="+",
        default=None,
        help="Optional provider name filters (case-insensitive substring match)",
    )
    parser.add_argument(
        "--source",
        type=str,
        default=resolve_default_source(),
        help="Label stored in the probe_source column",
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="INFO",
        help="Logging verbosity (default: INFO)",
    )
    return parser.parse_args(argv)


def configure_logging(level_name: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level_name),
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S UTC",
        stream=sys.stdout,
    )
    logging.Formatter.converter = time.gmtime


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    configure_logging(args.log_level)

    if args.timeout <= 0:
        LOGGER.error("--timeout must be greater than 0 (got %s)", args.timeout)
        return 2
    if args.runs < 1:
        LOGGER.error("--runs must be at least 1 (got %s)", args.runs)
        return 2

    targets = select_providers(args.providers)
    if not targets:
        LOGGER.error("No providers matched filter: %s", args.providers)
        return 2

    ssl_ctx = ssl.create_default_context()
    all_records: List[Dict[str, str]] = []

    LOGGER.info(
        "Starting Open-LLM-Probe | source=%s | providers=%d | runs=%d | timeout=%.1fs | output=%s",
        args.source,
        len(targets),
        args.runs,
        args.timeout,
        args.output,
    )

    for run_idx in range(1, args.runs + 1):
        if args.runs > 1:
            LOGGER.info("--- Run %d/%d ---", run_idx, args.runs)

        for target in targets:
            record = probe_provider(
                target=target,
                probe_source=args.source,
                timeout=args.timeout,
                ssl_ctx=ssl_ctx,
            )
            all_records.append(record)

            if record["status"] == "ok":
                LOGGER.info(
                    "%-14s | %-7s | HTTP %-3s | total=%7sms (dns=%s tcp=%s tls=%s ttfb=%s) | ip=%s [%s]",
                    record["provider"],
                    record["status"].upper(),
                    record["http_status"],
                    record["total_ms"],
                    record["dns_ms"],
                    record["tcp_ms"],
                    record["tls_ms"],
                    record["ttfb_ms"],
                    record["resolved_ip"],
                    record["auth_mode"],
                )
            else:
                LOGGER.warning(
                    "%-14s | %-12s | HTTP %-3s | total=%7sms | error=%s",
                    record["provider"],
                    record["status"].upper(),
                    record["http_status"] or "---",
                    record["total_ms"],
                    record["error"],
                )

    append_records_csv(args.output, all_records)

    ok_count = sum(1 for row in all_records if row["status"] == "ok")
    fail_count = len(all_records) - ok_count
    LOGGER.info(
        "Probe complete | total=%d | ok=%d | non_ok=%d | appended_to=%s",
        len(all_records),
        ok_count,
        fail_count,
        args.output,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
