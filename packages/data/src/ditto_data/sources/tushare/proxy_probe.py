"""
Read-only capability probe for Tushare proxy endpoints (Batch 1A-1 M1).

Probes the five newly introduced Tushare interfaces (`stk_holdernumber`,
`stk_holdertrade`, `moneyflow_ind_ths`, `moneyflow_dc`, and CFFEX index
futures `IF/IC/IM/IH` via `fut_daily`) in isolation so unavailable or
permission-gated endpoints are automatically marked ``optional_skip = True``
without blocking Wave 1/2 ingestion.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final, Literal, Protocol

import httpx
import polars as pl
from ditto_platform.foundation import logger

from ditto_data.errors.network import (
    DataSourceError,
    NetworkError,
    SourceAuthenticationError,
    SourceFetchError,
    SourceRateLimitError,
)
from ditto_data.sources.tushare.transport.gateway_response import has_endpoint_denial

__all__ = [
    "CFFEX_INDEX_FUTURES_PREFIXES",
    "DEFAULT_PROXY_PROBE_SPECS",
    "ProxyEndpointProbeResult",
    "ProxyEndpointProbeSpec",
    "ProxyProbeClientProtocol",
    "ProxyProbeReport",
    "ProxyProbeStatus",
    "TushareProxyProbe",
    "is_permission_denied_error",
    "probe_tushare_points",
]

_TUSHARE_HTTP_URL: Final[str] = "https://api.tushare.pro"
_POINTS_PRO: Final[int] = 5000
_POINTS_STANDARD: Final[int] = 2000
_POINTS_FREE: Final[int] = 120


def probe_tushare_points(
    token: str,
    *,
    transport: object | None = None,
    timeout: float = 8.0,
) -> tuple[int | None, str | None]:
    """Probe effective Tushare tier (120 / 2000 / 5000 pts) via minimal API calls."""
    cleaned = token.strip()
    if not cleaned:
        return None, "missing Tushare token"
    if transport is not None and not isinstance(transport, httpx.BaseTransport):
        msg = "transport must be an httpx.BaseTransport instance"
        raise TypeError(msg)
    resolved_transport: httpx.BaseTransport | None = transport

    probes: tuple[tuple[int, str, dict[str, str]], ...] = (
        (_POINTS_PRO, "cyq_perf", {"ts_code": "000001.SZ", "limit": "1"}),
        (_POINTS_STANDARD, "daily_basic", {"ts_code": "000001.SZ", "limit": "1"}),
        (_POINTS_FREE, "trade_cal", {"exchange": "SSE", "limit": "1"}),
    )
    last_err: str | None = None
    try:
        with httpx.Client(
            base_url=_TUSHARE_HTTP_URL,
            timeout=timeout,
            transport=resolved_transport,
        ) as client:
            for tier_pts, api_name, params in probes:
                resp = client.post(
                    "/",
                    json={
                        "api_name": api_name,
                        "token": cleaned,
                        "params": params,
                        "fields": "",
                    },
                )
                resp.raise_for_status()
                body = json.loads(resp.content)
                if isinstance(body, dict) and body.get("code") == 0:
                    return tier_pts, None
                msg = body.get("msg") if isinstance(body, dict) else "unknown response"
                last_err = f"{api_name}: {msg}"
    except (httpx.HTTPError, ValueError) as exc:
        return None, f"Tushare probe failed: {exc}"
    return 0, last_err


type ProxyProbeStatus = Literal["available", "empty", "forbidden", "error"]

CFFEX_INDEX_FUTURES_PREFIXES: tuple[str, ...] = ("IF", "IC", "IM", "IH")
_CFFEX_CONTRACT_PATTERN = re.compile(r"^(IF|IC|IM|IH)(\d{4})?\.CFX$")
_HTTP_FORBIDDEN = 403
_TUSHARE_NO_PERMISSION_CODE = 2002
_HTTP_403_PATTERN = re.compile(
    r"\bhttp\s*403\b|\b403\s+forbidden\b|\bstatus[=:\s]+403\b",
    re.IGNORECASE,
)


class ProxyProbeClientProtocol(Protocol):
    """Minimal query contract satisfied by :class:`TushareClient`."""

    def query(
        self,
        api_name: str,
        fields: str,
        **params: str | int,
    ) -> pl.DataFrame:
        """Execute a bounded read-only Tushare query."""
        ...


@dataclass(frozen=True, slots=True)
class ProxyEndpointProbeSpec:
    """Declarative specification for one read-only Tushare endpoint probe."""

    dataset_key: str
    api_name: str
    fields: str
    description: str
    build_params: Callable[[date], dict[str, str | int]]
    validate_frame: Callable[[pl.DataFrame], bool] | None = None
    optional_on_failure: bool = True


@dataclass(frozen=True, slots=True)
class ProxyEndpointProbeResult:
    """Structured availability result for a single Tushare endpoint."""

    dataset_key: str
    api_name: str
    available: bool
    optional_skip: bool
    row_count: int
    latency_ms: float
    status: ProxyProbeStatus
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dict."""
        return {
            "dataset_key": self.dataset_key,
            "api_name": self.api_name,
            "available": self.available,
            "optional_skip": self.optional_skip,
            "row_count": self.row_count,
            "latency_ms": round(self.latency_ms, 2),
            "status": self.status,
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class ProxyProbeReport:
    """Aggregated read-only probe report across all configured endpoints."""

    probed_at: str
    probe_trade_date: str
    base_url: str
    results: tuple[ProxyEndpointProbeResult, ...]

    def optional_skip_map(self) -> dict[str, bool]:
        """Return ``{dataset_key: optional_skip}`` for scheduler configuration."""
        return {item.dataset_key: item.optional_skip for item in self.results}

    def to_dict(self) -> dict[str, Any]:
        """Serialize full report to JSON-compatible dict."""
        return {
            "probed_at": self.probed_at,
            "probe_trade_date": self.probe_trade_date,
            "base_url": self.base_url,
            "optional_skip": self.optional_skip_map(),
            "results": [item.to_dict() for item in self.results],
        }

    def to_markdown_table(self) -> str:
        """Render a concise Markdown summary suitable for handoff records."""
        lines = [
            "| Dataset Key | Tushare API | Status | Available | Optional Skip | "
            + "Rows | Latency (ms) | Detail |",
            "|---|---|---|---|---|---:|---:|---|",
        ]
        for item in self.results:
            detail = (item.error or "OK").replace("|", "/").replace("\n", " ")[:120]
            lines.append(
                f"| `{item.dataset_key}` | `{item.api_name}` | `{item.status}` | "
                + f"{'yes' if item.available else 'no'} | "
                + f"{'true' if item.optional_skip else 'false'} | "
                + f"{item.row_count} | {item.latency_ms:.1f} | {detail} |"
            )
        return "\n".join(lines)


def _compact(day: date) -> str:
    return day.strftime("%Y%m%d")


def _has_cffex_index_futures(frame: pl.DataFrame) -> bool:
    if frame.is_empty() or "ts_code" not in frame.columns:
        return False
    codes = frame.get_column("ts_code").cast(pl.String).drop_nulls().to_list()
    return any(_CFFEX_CONTRACT_PATTERN.match(str(code)) is not None for code in codes)


DEFAULT_PROXY_PROBE_SPECS: tuple[ProxyEndpointProbeSpec, ...] = (
    ProxyEndpointProbeSpec(
        dataset_key="holder_number",
        api_name="stk_holdernumber",
        fields="ts_code,ann_date,end_date,holder_num",
        description="股东户数 (筹码集中度)",
        build_params=lambda day: {
            "ts_code": "000001.SZ",
            "start_date": _compact(day - timedelta(days=365)),
            "end_date": _compact(day),
            "limit": 5,
            "offset": 0,
        },
    ),
    ProxyEndpointProbeSpec(
        dataset_key="holder_trade",
        api_name="stk_holdertrade",
        fields="ts_code,ann_date,holder_name,holder_type,in_de,change_vol,change_ratio",
        description="重要股东增减持 (减持排雷)",
        build_params=lambda day: {
            "start_date": _compact(day - timedelta(days=30)),
            "end_date": _compact(day),
            "limit": 5,
            "offset": 0,
        },
    ),
    ProxyEndpointProbeSpec(
        dataset_key="industry_flow_ths",
        api_name="moneyflow_ind_ths",
        fields="trade_date,ts_code,industry,lead_stock,net_amount,net_buy_amount,net_sell_amount",
        description="同花顺行业资金流",
        build_params=lambda day: {
            "trade_date": _compact(day),
            "limit": 5,
            "offset": 0,
        },
    ),
    ProxyEndpointProbeSpec(
        dataset_key="moneyflow_dc",
        api_name="moneyflow_dc",
        fields="trade_date,ts_code,net_amount,buy_elg_amount,buy_lg_amount",
        description="东财个股资金流",
        build_params=lambda day: {
            "trade_date": _compact(day),
            "limit": 5,
            "offset": 0,
        },
    ),
    ProxyEndpointProbeSpec(
        dataset_key="cffex_futures_basis",
        api_name="fut_daily",
        fields="ts_code,trade_date,open,high,low,close,settle,vol,oi",
        description="中金所 IF/IC/IM/IH 股指期货主力日线",
        build_params=lambda day: {
            "ts_code": "IF.CFX",
            "start_date": _compact(day - timedelta(days=14)),
            "end_date": _compact(day),
            "limit": 10,
            "offset": 0,
        },
        validate_frame=_has_cffex_index_futures,
    ),
)


def is_permission_denied_error(exc: Exception) -> bool:
    """
    Return True only for per-endpoint 403/points/unsupported-API denials.

    Rate limits (including Tushare ``code=40203`` frequency caps) and global
    authentication failures (HTTP 401, ``code=40101``, expired/invalid tokens)
    return ``False`` so they fail closed instead of degrading to ``optional_skip``.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == _HTTP_FORBIDDEN
    # A failed proxy tunnel or socket has no endpoint response. In particular
    # a CONNECT rejection can contain the text "403 Forbidden".
    if isinstance(exc, httpx.HTTPError | NetworkError | SourceRateLimitError):
        return False
    if isinstance(exc, DataSourceError) and "failure_code" in exc.details:
        failure_code = exc.details["failure_code"]
        return isinstance(failure_code, str) and failure_code.upper() in (
            "SOURCE_PERMISSION_DENIED",
            "SOURCE_UNSUPPORTED",
        )
    if isinstance(exc, SourceAuthenticationError):
        status_code = exc.details.get("status_code") or exc.details.get("http_status")
        return status_code == _HTTP_FORBIDDEN or exc.details.get("code") in (
            _TUSHARE_NO_PERMISSION_CODE,
            _HTTP_FORBIDDEN,
        )
    if isinstance(exc, DataSourceError):
        status_code = exc.details.get("status_code") or exc.details.get("http_status")
        if status_code is not None:
            return status_code == _HTTP_FORBIDDEN
        if exc.details.get("code") == _TUSHARE_NO_PERMISSION_CODE:
            return True
    # Some legacy adapters signal an HTTP status or a provider-specific
    # refusal via RuntimeError. Filesystem and storage failures may also say
    # "permission denied", but are never evidence about endpoint access.
    if isinstance(exc, SourceFetchError):
        text = str(exc)
        return bool(_HTTP_403_PATTERN.search(text)) or has_endpoint_denial(text)
    if isinstance(exc, RuntimeError):
        return str(exc).strip().casefold() in (
            "http 403 forbidden",
            "http 403",
            "403 forbidden",
            "没有接口访问权限",
        )
    return False


def _is_forbidden_error(exc: Exception) -> bool:
    if isinstance(exc, SourceAuthenticationError) or is_permission_denied_error(exc):
        return True
    if isinstance(exc, DataSourceError):
        return False
    text = str(exc).casefold()
    return any(marker in text for marker in ("unauthorized", "token"))


def _redact(text: str, secrets: Sequence[str]) -> str:
    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "<redacted>")
    return redacted


class TushareProxyProbe:
    """Runs bounded read-only availability probes against a Tushare transport."""

    def __init__(
        self,
        client: ProxyProbeClientProtocol,
        *,
        base_url: str,
        specs: Sequence[ProxyEndpointProbeSpec] = DEFAULT_PROXY_PROBE_SPECS,
        redact_secrets: Sequence[str] = (),
    ) -> None:
        self._client = client
        self._base_url = base_url
        self._specs = tuple(specs)
        self._redact_secrets = tuple(s for s in redact_secrets if s)

    def run(self, *, probe_trade_date: date) -> ProxyProbeReport:
        """Probe every configured endpoint without mutating any data store."""
        probed_at = datetime.now(UTC).isoformat()
        results: list[ProxyEndpointProbeResult] = []
        for spec in self._specs:
            results.append(self._probe_one(spec, probe_trade_date))
        return ProxyProbeReport(
            probed_at=probed_at,
            probe_trade_date=probe_trade_date.isoformat(),
            base_url=self._base_url,
            results=tuple(results),
        )

    def _probe_one(
        self,
        spec: ProxyEndpointProbeSpec,
        probe_trade_date: date,
    ) -> ProxyEndpointProbeResult:
        started = time.perf_counter()
        params = spec.build_params(probe_trade_date)
        try:
            frame = self._client.query(
                api_name=spec.api_name,
                fields=spec.fields,
                **params,
            )
        except (DataSourceError, SourceFetchError, Exception) as exc:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            status: ProxyProbeStatus = (
                "forbidden" if _is_forbidden_error(exc) else "error"
            )
            error_text = _redact(str(exc), self._redact_secrets)
            logger.warning(
                "Tushare proxy endpoint probe failed",
                event="tushare_proxy_probe_failed",
                dataset_key=spec.dataset_key,
                api_name=spec.api_name,
                status=status,
                latency_ms=round(elapsed_ms, 2),
                error=error_text,
            )
            return ProxyEndpointProbeResult(
                dataset_key=spec.dataset_key,
                api_name=spec.api_name,
                available=False,
                optional_skip=spec.optional_on_failure,
                row_count=0,
                latency_ms=elapsed_ms,
                status=status,
                error=error_text,
            )

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        row_count = frame.height
        valid = row_count > 0 and (
            spec.validate_frame(frame) if spec.validate_frame is not None else True
        )
        if valid:
            return ProxyEndpointProbeResult(
                dataset_key=spec.dataset_key,
                api_name=spec.api_name,
                available=True,
                optional_skip=False,
                row_count=row_count,
                latency_ms=elapsed_ms,
                status="available",
                error=None,
            )
        reason = (
            "response lacked expected CFFEX IF/IC/IM/IH contracts"
            if row_count > 0
            else "empty response for probe date"
        )
        return ProxyEndpointProbeResult(
            dataset_key=spec.dataset_key,
            api_name=spec.api_name,
            available=False,
            optional_skip=spec.optional_on_failure,
            row_count=row_count,
            latency_ms=elapsed_ms,
            status="empty",
            error=reason,
        )
