"""
China sovereign bond yield provider (Eastmoney / ChinaBond / Tushare yc_cb switch).

Solves the Tushare ``yc_cb`` privilege gap without adding third-party dependencies:
- Primary historical + daily source: Eastmoney DataCenter ``RPTA_WEB_TREASURYYIELD``
  (2Y / 5Y / 10Y / 30Y back to 2002, exact verified column codes).
- Official fallback & 1Y complement: ChinaBond ``POST /cbweb-mn/yc/ycDetail``
  (1Y / 2Y / 5Y / 10Y / 30Y matching Eastmoney to 4 decimal places).
- Optional switch: ``tushare_yc_cb`` via injected adapter Protocol.
- All outputs normalized to decimal yields (e.g. 1.5173% -> 0.015173) with
  bounds validation ``(0.005, 0.08)`` and T-1 carry-forward capped at 5 trading
  days (``L3_DEGRADE_WITH_BADGE``), failing closed beyond 5 trading days.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date, timedelta
from html import unescape
from typing import Final, Literal, Protocol, cast
from urllib.parse import parse_qs

import httpx
import polars as pl
from ditto_platform.foundation import json_loads, logger

from ditto_data.errors.network import (
    EmptyLakeBondCurveUnavailableError,
)
from ditto_data.sources.throttle import MinIntervalThrottle, retry_after_backoff_seconds

__all__ = [
    "CN_BOND_YIELD_CODES",
    "MAX_CARRY_FORWARD_TRADING_DAYS",
    "CnBondYieldFetchResult",
    "CnBondYieldProvider",
    "EmptyLakeBondCurveUnavailableError",
    "FredCrossCheckResult",
    "cross_check_with_fred_monthly",
]


type BondYieldProviderMode = Literal["auto", "eastmoney", "chinabond", "tushare_yc_cb"]

CN_BOND_YIELD_CODES: Final[tuple[str, ...]] = (
    "CN_BOND_YIELD_1Y",
    "CN_BOND_YIELD_2Y",
    "CN_BOND_YIELD_5Y",
    "CN_BOND_YIELD_10Y",
    "CN_BOND_YIELD_30Y",
)

# Verified live against ChinaBond official curve (exact 4-decimal parity).
_EASTMONEY_COLUMN_MAP: Final[dict[str, str]] = {
    "EMM00588704": "CN_BOND_YIELD_2Y",
    "EMM00166462": "CN_BOND_YIELD_5Y",
    "EMM00166466": "CN_BOND_YIELD_10Y",
    "EMM00166469": "CN_BOND_YIELD_30Y",
}

_CHINABOND_TERM_MAP: Final[dict[str, str]] = {
    "1": "CN_BOND_YIELD_1Y",
    "2": "CN_BOND_YIELD_2Y",
    "5": "CN_BOND_YIELD_5Y",
    "10": "CN_BOND_YIELD_10Y",
    "30": "CN_BOND_YIELD_30Y",
}

_EASTMONEY_ENDPOINT: Final[str] = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_CHINABOND_ENDPOINT: Final[str] = "https://yield.chinabond.com.cn/cbweb-mn/yc/ycDetail"
_CHINABOND_GOV_CURVE_ID: Final[str] = "2c9081e50a2f9606010a3068cae70001"

_MIN_VALID_YIELD_DECIMAL: Final[float] = 0.005  # 0.5%
_MAX_VALID_YIELD_DECIMAL: Final[float] = 0.08  # 8.0%
MAX_CARRY_FORWARD_TRADING_DAYS: Final[int] = 5
_PERCENT_INPUT_THRESHOLD: Final[float] = 0.25
_ISO_DATE_LEN: Final[int] = 10
_CHINABOND_COMPLEMENT_MAX_DAYS: Final[int] = 7
_WEEKDAY_LIMIT: Final[int] = 5
_EASTMONEY_COLUMNS: Final[str] = (
    "SOLAR_DATE,EMM00588704,EMM00166462,EMM00166466,EMM00166469"
)

_CN_BOND_OUTPUT_SCHEMA: Final[dict[str, pl.DataType | type[pl.DataType]]] = {
    "indicator_code": pl.String,
    "obs_date": pl.Date,
    "period_end": pl.Date,
    "available_date": pl.Date,
    "value": pl.Float64,
    "frequency": pl.String,
    "unit": pl.String,
    "source": pl.String,
}

_TR_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"<tr[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL
)
_TD_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"<td[^>]*>(.*?)</td>", re.IGNORECASE | re.DOTALL
)
_TAG_STRIP_PATTERN: Final[re.Pattern[str]] = re.compile(r"<[^>]+>")


class _TushareBondYieldAdapterProtocol(Protocol):
    """Minimal Protocol decoupling ``sources.bond`` from ``sources.tushare``."""

    def fetch_bond_yield(
        self, codes: list[str], start_date: str, end_date: str
    ) -> pl.DataFrame: ...


@dataclass(frozen=True, slots=True)
class CnBondYieldFetchResult:
    """Normalized China sovereign bond yield batch with degradation metadata."""

    frame: pl.DataFrame
    provider_used: str
    degraded: bool = False
    severity: Literal["OK", "L3_DEGRADE_WITH_BADGE"] = "OK"
    carry_forward_days: int = 0
    degraded_reason: str | None = None


@dataclass(frozen=True, slots=True)
class FredCrossCheckResult:
    """Monthly drift audit comparing local 10Y yields against FRED monthly series."""

    months_compared: int
    max_abs_diff: float
    tolerance_abs: float
    within_tolerance: bool


def _empty_bond_frame() -> pl.DataFrame:
    return pl.DataFrame(schema=_CN_BOND_OUTPUT_SCHEMA)


def _to_decimal_yield(raw_value: object) -> float | None:
    if raw_value is None or raw_value == "":
        return None
    try:
        numeric = float(str(raw_value).strip().rstrip("%"))
    except ValueError:
        return None
    # Upstream providers report percent (e.g. 1.5173 -> 0.015173); guard decimal inputs.
    return numeric / 100.0 if numeric > _PERCENT_INPUT_THRESHOLD else numeric


def _parse_iso_date(raw: object) -> date | None:
    if isinstance(raw, date):
        return raw
    if raw is None:
        return None
    text = str(raw).strip()
    if len(text) >= _ISO_DATE_LEN:
        try:
            return date.fromisoformat(text[:_ISO_DATE_LEN])
        except ValueError:
            return None
    return None


def _chinabond_quote_table(html: str, obs_date: date) -> str:
    # ycDetail identifies the returned curve and date in the download link.
    tables = re.findall(r"<table\b[^>]*>(.*?)</table>", html, re.IGNORECASE | re.DOTALL)
    if len(tables) != 2:
        return ""
    title, quotes = tables
    links = re.findall(r"""href=["']/cbweb-mn/yc/downBzqxDetail\?([^"']+)["']""", title)
    if len(links) != 1 or ">中债国债收益率曲线(到期)<" not in title:
        return ""
    query = parse_qs(unescape(links[0]), keep_blank_values=True)
    if (
        query.get("ycDefIds") != [_CHINABOND_GOV_CURVE_ID]
        or query.get("zblx") != ["txy"]
        or query.get("workTime") != [obs_date.isoformat()]
    ):
        return ""
    return quotes


def _parse_chinabond_html(html: str, obs_date: date) -> list[dict[str, object]]:
    yields: dict[str, float] = {}
    quotes = _chinabond_quote_table(html, obs_date)
    for index, tr_match in enumerate(_TR_PATTERN.finditer(quotes)):
        cells = [
            _TAG_STRIP_PATTERN.sub("", td_match.group(1)).strip()
            for td_match in _TD_PATTERN.finditer(tr_match.group(1))
        ]
        if index == 0:
            if cells != ["标准期限", "收益率(%)"]:
                return []
            continue
        if len(cells) != 2:
            continue
        term = re.fullmatch(r"([0-9]+)(?:\.0+)?(?:[yY]|年)?", cells[0])
        if term is None:
            continue
        indicator_code = _CHINABOND_TERM_MAP.get(term[1])
        if indicator_code is None or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", cells[1]):
            continue
        decimal_val = float(cells[1]) / 100.0
        if yields.setdefault(indicator_code, decimal_val) != decimal_val:
            # Conflicting quotes invalidate this day's curve regardless of row order.
            return []
    return [
        {
            "indicator_code": code,
            "obs_date": obs_date,
            "period_end": obs_date,
            "available_date": obs_date,
            "value": value,
            "frequency": "daily",
            "unit": "decimal_rate",
            "source": "chinabond",
        }
        for code, value in yields.items()
    ]


def cross_check_with_fred_monthly(
    daily_cn_bond: pl.DataFrame,
    fred_monthly: pl.DataFrame,
    *,
    tolerance_abs: float = 0.005,
) -> FredCrossCheckResult:
    """Compare monthly mean of local 10Y yield against FRED ``IRLTLT01CNM156N``."""
    if daily_cn_bond.is_empty() or fred_monthly.is_empty():
        return FredCrossCheckResult(
            months_compared=0,
            max_abs_diff=0.0,
            tolerance_abs=tolerance_abs,
            within_tolerance=True,
        )

    local_10y = (
        daily_cn_bond.filter(pl.col("indicator_code") == "CN_BOND_YIELD_10Y")
        .with_columns(pl.col("obs_date").dt.truncate("1mo").alias("month_key"))
        .group_by("month_key")
        .agg(pl.col("value").mean().alias("local_mean"))
    )
    fred_norm = fred_monthly.with_columns(
        pl.col("obs_date").cast(pl.Date).dt.truncate("1mo").alias("month_key"),
        pl.when(pl.col("value").cast(pl.Float64) > _PERCENT_INPUT_THRESHOLD)
        .then(pl.col("value").cast(pl.Float64) / 100.0)
        .otherwise(pl.col("value").cast(pl.Float64))
        .alias("fred_val"),
    ).select(["month_key", "fred_val"])

    joined = local_10y.join(fred_norm, on="month_key", how="inner")
    if joined.is_empty():
        return FredCrossCheckResult(
            months_compared=0,
            max_abs_diff=0.0,
            tolerance_abs=tolerance_abs,
            within_tolerance=True,
        )
    diffs = joined.select(
        (pl.col("local_mean") - pl.col("fred_val")).abs().alias("diff")
    )
    raw_max = diffs["diff"].max()
    max_diff = float(raw_max) if isinstance(raw_max, (int, float)) else 0.0
    return FredCrossCheckResult(
        months_compared=joined.height,
        max_abs_diff=max_diff,
        tolerance_abs=tolerance_abs,
        within_tolerance=max_diff <= tolerance_abs,
    )


class CnBondYieldProvider:
    """Multi-provider China sovereign bond yield client with fail-closed degradation."""

    def __init__(
        self,
        *,
        provider_mode: BondYieldProviderMode = "auto",
        tushare_adapter: _TushareBondYieldAdapterProtocol | None = None,
        timeout_seconds: float = 20.0,
        min_request_interval: float = 0.5,
        max_retries: int = 3,
    ) -> None:
        self._provider_mode: BondYieldProviderMode = provider_mode
        self._tushare_adapter = tushare_adapter
        self._timeout_seconds = timeout_seconds
        self._throttle = MinIntervalThrottle(min_request_interval)
        self._max_retries = max(1, max_retries)

    @property
    def provider_mode(self) -> BondYieldProviderMode:
        """Configured provider routing mode."""
        return self._provider_mode

    def fetch(
        self,
        *,
        start_date: date,
        end_date: date,
        prior_frame: pl.DataFrame | None = None,
        carry_forward_days_used: int = 0,
    ) -> CnBondYieldFetchResult:
        """Fetch daily China sovereign bond yields across ``[start_date, end_date]``."""
        if end_date < start_date:
            msg = f"end_date ({end_date}) must be >= start_date ({start_date})"
            raise ValueError(msg)

        provider_used = self._provider_mode
        frame: pl.DataFrame = _empty_bond_frame()
        failure_reason: str | None = None

        try:
            if self._provider_mode == "tushare_yc_cb":
                frame = self._fetch_tushare_yc_cb(start_date, end_date)
                provider_used = "tushare_yc_cb"
            elif self._provider_mode == "eastmoney":
                frame = self._fetch_eastmoney(start_date, end_date)
                provider_used = "eastmoney"
            elif self._provider_mode == "chinabond":
                frame = self._fetch_chinabond(start_date, end_date)
                provider_used = "chinabond"
            else:
                frame, provider_used = self._fetch_auto(start_date, end_date)
        except Exception as exc:
            failure_reason = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "CN bond yield upstream fetch failed",
                event="cn_bond_yield_fetch_error",
                provider=self._provider_mode,
                error=failure_reason,
            )

        valid_frame, invalid_count = self._filter_bounds(frame)
        has_benchmark_10y = (
            not valid_frame.is_empty()
            and not valid_frame.filter(
                pl.col("indicator_code") == "CN_BOND_YIELD_10Y"
            ).is_empty()
        )
        if not valid_frame.is_empty() and has_benchmark_10y:
            return CnBondYieldFetchResult(
                frame=valid_frame.sort(["indicator_code", "obs_date"]),
                provider_used=provider_used,
                degraded=False,
                severity="OK",
                carry_forward_days=0,
                degraded_reason=None,
            )

        if not valid_frame.is_empty() and not has_benchmark_10y:
            missing_10y_reason = (
                "Benchmark CN_BOND_YIELD_10Y missing or breached bounds "
                f"({invalid_count} invalid rows dropped)"
            )
            carried = self._carry_forward_or_fail(
                target_date=end_date,
                prior_frame=prior_frame,
                carry_forward_days_used=carry_forward_days_used,
                reason=missing_10y_reason,
                provider_used=provider_used,
                only_codes=("CN_BOND_YIELD_10Y",),
            )
            merged = (
                pl.concat([valid_frame, carried.frame], how="vertical")
                .unique(subset=["indicator_code", "obs_date"], keep="first")
                .sort(["indicator_code", "obs_date"])
            )
            return CnBondYieldFetchResult(
                frame=merged,
                provider_used=f"{provider_used}+carry_forward_10y",
                degraded=True,
                severity="L3_DEGRADE_WITH_BADGE",
                carry_forward_days=carried.carry_forward_days,
                degraded_reason=missing_10y_reason,
            )

        if failure_reason is None:
            if invalid_count > 0:
                failure_reason = (
                    f"All {invalid_count} fetched bond yield rows breached "
                    + f"bounds ({_MIN_VALID_YIELD_DECIMAL}, {_MAX_VALID_YIELD_DECIMAL})"
                )
            else:
                failure_reason = (
                    f"Provider {provider_used!r} returned zero valid rows for "
                    + f"{start_date.isoformat()}..{end_date.isoformat()}"
                )

        return self._carry_forward_or_fail(
            target_date=end_date,
            prior_frame=prior_frame,
            carry_forward_days_used=carry_forward_days_used,
            reason=failure_reason,
            provider_used=provider_used,
        )

    def _fetch_auto(self, start_date: date, end_date: date) -> tuple[pl.DataFrame, str]:
        eastmoney_frame = _empty_bond_frame()
        try:
            eastmoney_frame = self._fetch_eastmoney(start_date, end_date)
        except Exception as exc:
            logger.warning(
                "Eastmoney CN bond yield failed; falling back to ChinaBond",
                event="cn_bond_eastmoney_fallback",
                error=str(exc),
            )

        valid_em, _ = self._filter_bounds(eastmoney_frame)
        if not valid_em.is_empty():
            # Complement 1Y from ChinaBond for short windows (<= 7 calendar days)
            if (end_date - start_date).days <= _CHINABOND_COMPLEMENT_MAX_DAYS:
                try:
                    cb_frame = self._fetch_chinabond(start_date, end_date)
                    cb_1y = cb_frame.filter(
                        pl.col("indicator_code") == "CN_BOND_YIELD_1Y"
                    )
                    if not cb_1y.is_empty():
                        merged = pl.concat([valid_em, cb_1y], how="vertical")
                        return merged.unique(
                            subset=["indicator_code", "obs_date"], keep="first"
                        ), "eastmoney+chinabond"
                except Exception as exc:
                    logger.debug(
                        "ChinaBond 1Y complement skipped",
                        event="cn_bond_1y_complement_skipped",
                        error=str(exc),
                    )
            return valid_em, "eastmoney"

        cb_frame = self._fetch_chinabond(start_date, end_date)
        return cb_frame, "chinabond"

    def _request_with_retries(
        self,
        client: httpx.Client,
        method: Literal["GET", "POST"],
        url: str,
        *,
        params: dict[str, str | int] | None = None,
        data: dict[str, str] | None = None,
    ) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            self._throttle.wait()
            try:
                response = client.request(method, url, params=params, data=data)
                if (
                    response.status_code in {429, 500, 502, 503, 504}
                    and attempt < self._max_retries
                ):
                    delay = retry_after_backoff_seconds(
                        response.headers.get("Retry-After"),
                        attempt=attempt,
                        base_seconds=0.5,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                response.raise_for_status()
                return response
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt >= self._max_retries:
                    raise
        if last_exc is not None:
            raise last_exc
        msg = "HTTP request retries exhausted without response"
        raise RuntimeError(msg)

    @staticmethod
    def _parse_eastmoney_page(
        payload_obj: object,
        *,
        start_date: date,
        end_date: date,
    ) -> tuple[list[dict[str, object]], int, bool]:
        if not isinstance(payload_obj, dict):
            return [], 1, False
        payload_dict = cast(dict[str, object], payload_obj)
        result_obj = payload_dict.get("result")
        if not isinstance(result_obj, dict):
            return [], 1, False
        result_dict = cast(dict[str, object], result_obj)
        data_rows_obj = result_dict.get("data")
        if not isinstance(data_rows_obj, list) or not data_rows_obj:
            return [], 1, False

        rows: list[dict[str, object]] = []
        for item_obj in cast(list[object], data_rows_obj):
            if not isinstance(item_obj, dict):
                continue
            item = cast(dict[str, object], item_obj)
            obs_date = _parse_iso_date(item.get("SOLAR_DATE"))
            if obs_date is None or obs_date < start_date or obs_date > end_date:
                continue
            for em_col, code in _EASTMONEY_COLUMN_MAP.items():
                val = _to_decimal_yield(item.get(em_col))
                if val is None:
                    continue
                rows.append(
                    {
                        "indicator_code": code,
                        "obs_date": obs_date,
                        "period_end": obs_date,
                        "available_date": obs_date,
                        "value": val,
                        "frequency": "daily",
                        "unit": "decimal_rate",
                        "source": "eastmoney",
                    }
                )
        raw_pages = result_dict.get("pages")
        total_pages = int(raw_pages) if isinstance(raw_pages, (int, float, str)) else 1
        return rows, total_pages, True

    def _fetch_eastmoney(self, start_date: date, end_date: date) -> pl.DataFrame:
        page_size = 500
        page_number = 1
        rows: list[dict[str, object]] = []
        filter_expr = (
            f"(SOLAR_DATE>='{start_date.isoformat()}')"
            f"(SOLAR_DATE<='{end_date.isoformat()}')"
        )
        headers = {
            "User-Agent": "DittoQuantWorkstation/2.0 (local research)",
            "Accept": "application/json",
        }
        with httpx.Client(timeout=self._timeout_seconds, headers=headers) as client:
            while True:
                response = self._request_with_retries(
                    client,
                    "GET",
                    _EASTMONEY_ENDPOINT,
                    params={
                        "reportName": "RPTA_WEB_TREASURYYIELD",
                        "columns": _EASTMONEY_COLUMNS,
                        "pageNumber": page_number,
                        "pageSize": page_size,
                        "sortColumns": "SOLAR_DATE",
                        "sortTypes": -1,
                        "filter": filter_expr,
                    },
                )
                page_rows, total_pages, has_data = self._parse_eastmoney_page(
                    json_loads(response.content),
                    start_date=start_date,
                    end_date=end_date,
                )
                if not has_data:
                    break
                rows.extend(page_rows)
                if page_number >= total_pages:
                    break
                page_number += 1

        if not rows:
            return _empty_bond_frame()
        return pl.DataFrame(rows, schema=_CN_BOND_OUTPUT_SCHEMA).unique(
            subset=["indicator_code", "obs_date"], keep="first"
        )

    def _fetch_chinabond(self, start_date: date, end_date: date) -> pl.DataFrame:
        rows: list[dict[str, object]] = []
        headers = {
            "User-Agent": "DittoQuantWorkstation/2.0 (local research)",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        current = start_date
        with httpx.Client(timeout=self._timeout_seconds, headers=headers) as client:
            while current <= end_date:
                if current.weekday() < _WEEKDAY_LIMIT:
                    response = self._request_with_retries(
                        client,
                        "POST",
                        _CHINABOND_ENDPOINT,
                        data={
                            "ycDefIds": _CHINABOND_GOV_CURVE_ID,
                            "zblx": "txy",
                            "workTime": current.isoformat(),
                            "dxbj": "0",
                            "qxlx": "0,",
                            "yqqxN": "N",
                            "yqqxK": "K",
                            "wrjxCBFlag": "0",
                            "locale": "zh_CN",
                        },
                    )
                    rows.extend(_parse_chinabond_html(response.text, current))
                current += timedelta(days=1)

        if not rows:
            return _empty_bond_frame()
        return pl.DataFrame(rows, schema=_CN_BOND_OUTPUT_SCHEMA).unique(
            subset=["indicator_code", "obs_date"], keep="first"
        )

    def _fetch_tushare_yc_cb(self, start_date: date, end_date: date) -> pl.DataFrame:
        if self._tushare_adapter is None:
            msg = "tushare_adapter must be provided when provider_mode='tushare_yc_cb'"
            raise ValueError(msg)
        raw = self._tushare_adapter.fetch_bond_yield(
            list(CN_BOND_YIELD_CODES),
            start_date.isoformat(),
            end_date.isoformat(),
        )
        if raw.is_empty():
            return _empty_bond_frame()
        date_col = "obs_date" if "obs_date" in raw.columns else "date"
        rows: list[dict[str, object]] = []
        for item in raw.iter_rows(named=True):
            obs_date = _parse_iso_date(item.get(date_col))
            val = _to_decimal_yield(item.get("value"))
            code = str(item.get("indicator_code") or "")
            if obs_date is None or val is None or not code:
                continue
            rows.append(
                {
                    "indicator_code": code,
                    "obs_date": obs_date,
                    "period_end": obs_date,
                    "available_date": obs_date,
                    "value": val,
                    "frequency": "daily",
                    "unit": "decimal_rate",
                    "source": "tushare_yc_cb",
                }
            )
        if not rows:
            return _empty_bond_frame()
        return pl.DataFrame(rows, schema=_CN_BOND_OUTPUT_SCHEMA).unique(
            subset=["indicator_code", "obs_date"], keep="first"
        )

    @staticmethod
    def _filter_bounds(frame: pl.DataFrame) -> tuple[pl.DataFrame, int]:
        if frame.is_empty():
            return _empty_bond_frame(), 0
        valid_mask = (
            pl.col("value").is_not_null()
            & (pl.col("value") > _MIN_VALID_YIELD_DECIMAL)
            & (pl.col("value") < _MAX_VALID_YIELD_DECIMAL)
        )
        valid = frame.filter(valid_mask)
        invalid_count = frame.height - valid.height
        return valid, invalid_count

    @staticmethod
    def _carry_forward_or_fail(
        *,
        target_date: date,
        prior_frame: pl.DataFrame | None,
        carry_forward_days_used: int,
        reason: str,
        provider_used: str,
        only_codes: tuple[str, ...] | None = None,
    ) -> CnBondYieldFetchResult:
        next_carry_days = carry_forward_days_used + 1
        if next_carry_days > MAX_CARRY_FORWARD_TRADING_DAYS:
            msg = (
                "CN bond yield carry-forward exceeded "
                f"{MAX_CARRY_FORWARD_TRADING_DAYS} trading days "
                f"(attempted day {next_carry_days}): {reason}"
            )
            raise RuntimeError(msg)
        if prior_frame is None or prior_frame.is_empty():
            msg = (
                "CN bond yield unavailable and no prior_frame to carry forward: "
                f"{reason}"
            )
            raise EmptyLakeBondCurveUnavailableError(msg)

        allowed_codes = list(only_codes or CN_BOND_YIELD_CODES)
        eligible = prior_frame.filter(
            pl.col("indicator_code").is_in(allowed_codes)
            & (pl.col("obs_date").cast(pl.Date) <= target_date)
        )
        if eligible.is_empty():
            msg = (
                "CN bond yield unavailable and prior_frame has no eligible "
                f"bond rows <= {target_date.isoformat()}: {reason}"
            )
            raise RuntimeError(msg)

        latest_per_code = (
            eligible.sort(["indicator_code", "obs_date"])
            .group_by("indicator_code", maintain_order=True)
            .last()
            .with_columns(
                pl.lit(target_date, dtype=pl.Date).alias("obs_date"),
                pl.lit(target_date, dtype=pl.Date).alias("period_end"),
                pl.lit(target_date, dtype=pl.Date).alias("available_date"),
                pl.lit("daily", dtype=pl.String).alias("frequency"),
                pl.lit("decimal_rate", dtype=pl.String).alias("unit"),
                pl.lit(f"{provider_used}_carry_forward", dtype=pl.String).alias(
                    "source"
                ),
            )
            .select(list(_CN_BOND_OUTPUT_SCHEMA))
        )
        return CnBondYieldFetchResult(
            frame=latest_per_code,
            provider_used=f"{provider_used}_carry_forward",
            degraded=True,
            severity="L3_DEGRADE_WITH_BADGE",
            carry_forward_days=next_carry_days,
            degraded_reason=reason,
        )
