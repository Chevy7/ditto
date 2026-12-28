"""Pure unit tests for N1A guards, classifiers, CN macro parsing, and adjustments."""

from __future__ import annotations

from datetime import date
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.errors.integrity import AdjustmentFactorMissingError
from ditto_data.errors.network import (
    DataSourceError,
    SourceAuthenticationError,
    SourceFetchError,
    SourceRateLimitError,
)
from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _query_range_with_bisection,
)
from ditto_data.ingestion.fetchers.cn_macro import fetch_cn_macro_series_range
from ditto_data.ingestion.guards import DEFAULT_PROVIDER_PAGE_CAPS
from ditto_data.services.market_adjustment import apply_lake_adjustment
from ditto_data.services.market_types import AdjType
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.proxy_probe import is_permission_denied_error


class _StubClient:
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    def query(
        self,
        *,
        api_name: str,
        fields: str = "",
        **params: str | int,
    ) -> pl.DataFrame:
        _ = fields
        return self._handler(api_name, dict(params))


@pytest.mark.unit
def test_permission_classifier_separates_endpoint_denial_from_auth_and_rate_limit() -> (
    None
):
    """Auth 401/40101, rate-limit 40203, and timeout '4030ms' must NOT be skipped."""
    err_403 = SourceAuthenticationError("HTTP 403", source="tushare")
    err_403.details["http_status"] = 403
    err_2002 = SourceAuthenticationError("code=2002", source="tushare")
    err_2002.details["code"] = 2002
    err_40101 = SourceAuthenticationError("token invalid", source="tushare")
    err_40101.details["code"] = 40101
    err_401 = SourceAuthenticationError("HTTP 401", source="tushare")
    err_401.details["http_status"] = 401
    err_rate = SourceRateLimitError(
        "抱歉, 您每分钟最多访问该接口200次", source="tushare"
    )
    err_rate.details["code"] = 40203

    # Per-endpoint permission denials -> True
    assert is_permission_denied_error(err_403)
    assert is_permission_denied_error(err_2002)
    assert is_permission_denied_error(
        SourceFetchError(
            "没有接口访问权限",
            source="tushare",
            details={"code": 50101, "failure_code": "SOURCE_PERMISSION_DENIED"},
        )
    )
    assert is_permission_denied_error(
        DataSourceError(
            "unsupported",
            source="tushare",
            details={"failure_code": "SOURCE_UNSUPPORTED"},
        )
    )
    assert is_permission_denied_error(RuntimeError("HTTP 403 Forbidden"))

    # Global auth failures, rate limits, and transient errors -> False (fail closed)
    assert not is_permission_denied_error(err_40101)
    assert not is_permission_denied_error(err_401)
    assert not is_permission_denied_error(
        SourceAuthenticationError("expired token", source="tushare")
    )
    assert not is_permission_denied_error(err_rate)
    assert not is_permission_denied_error(
        RuntimeError("upstream request timed out after 4030ms")
    )
    assert not is_permission_denied_error(RuntimeError("connection reset by peer"))
    assert not is_permission_denied_error(
        PermissionError(13, "Permission denied", "snapshot.parquet")
    )
    assert not is_permission_denied_error(ValueError("permission denied"))
    assert not is_permission_denied_error(RuntimeError("本地目录权限不足"))
    assert not is_permission_denied_error(
        RuntimeError("write failed at ./HTTP 403.json")
    )
    assert is_permission_denied_error(RuntimeError("没有接口访问权限"))
    assert not is_permission_denied_error(
        RuntimeError("permission denied: local writer")
    )


@pytest.mark.unit
def test_bisection_guard_fails_closed_when_subwindow_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transient error on one bisected half must propagate, not truncate silently."""
    monkeypatch.setitem(DEFAULT_PROVIDER_PAGE_CAPS, "index_weight", 2)

    def _failing_right_half(_api: str, params: dict[str, Any]) -> pl.DataFrame:
        start = str(params["start_date"])
        end = str(params["end_date"])
        if start == "20260401" and end == "20260404":
            return pl.DataFrame({"trade_date": ["20260401", "20260402"]})
        if start >= "20260403":
            raise RuntimeError("transient 502 on right bisected half")
        return pl.DataFrame({"trade_date": [start]})

    with pytest.raises(RuntimeError, match="transient 502"):
        _query_range_with_bisection(
            cast(TushareClient, _StubClient(_failing_right_half)),
            "index_weight",
            "trade_date",
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 4),
        )


@pytest.mark.unit
def test_cn_macro_monthly_parser_drops_malformed_rows_with_polars() -> None:
    """Malformed monthly strings, invalid months, and non-numeric values are dropped."""
    day = date(2026, 4, 20)
    client = cast(
        TushareClient,
        _StubClient(
            lambda api, _p: (
                pl.DataFrame(
                    {
                        "month": [None, "2026", "202613", "202605", "2026-03"],
                        "nt_yoy": ["1.0", "1.0", "1.0", "bad", "0.6"],
                    }
                )
                if api == "cn_cpi"
                else pl.DataFrame({"date": ["20260420"], "other": [1.0]})
                if api == "shibor"
                else pl.DataFrame({"date": ["bad"], "1y": [None]})
                if api == "shibor_lpr"
                else pl.DataFrame()
            )
        ),
    )
    out = fetch_cn_macro_series_range(client=client, start_date=day, end_date=day)
    assert out.height == 1
    assert out["indicator_code"][0] == "CN_CPI"
    assert out["obs_date"][0] == date(2026, 3, 1)
    assert out["period_end_date"][0] == date(2026, 3, 31)
    assert out["available_date"][0] == date(2026, 4, 13)
    assert out["value"][0] == pytest.approx(0.006)


@pytest.mark.unit
def test_apply_lake_adjustment_handles_suspended_null_and_rejects_active_null() -> None:
    """Unpriced suspended rows do not crash QFQ/HFQ; active nulls fail closed."""
    bars = pl.DataFrame(
        {
            "instrument_id": [1_000_001, 1_000_001, 1_000_001],
            "trade_date": [date(2026, 6, 4), date(2026, 6, 5), date(2026, 6, 8)],
            "open": [14.8, None, 16.0],
            "high": [15.2, None, 16.8],
            "low": [14.7, None, 15.9],
            "close": [15.0, None, 16.5],
            "volume": [100_000.0, 0.0, 120_000.0],
            "adj_factor": [1.0, None, 1.0],
            "is_suspended": [False, True, False],
        }
    )
    adjusted = apply_lake_adjustment(bars, adj=AdjType.QFQ, asof=date(2026, 6, 8))
    assert adjusted.height == 3
    assert adjusted["trade_date"].to_list() == [
        date(2026, 6, 4),
        date(2026, 6, 5),
        date(2026, 6, 8),
    ]
    assert adjusted["close"][0] == pytest.approx(15.0)
    assert adjusted["close"][1] is None
    assert adjusted["close"][2] == pytest.approx(16.5)

    # Priced active row missing adj_factor still fails closed
    bad_active = pl.DataFrame(
        {
            "instrument_id": [1_000_001],
            "trade_date": [date(2026, 6, 5)],
            "open": [15.0],
            "high": [15.5],
            "low": [14.9],
            "close": [15.2],
            "volume": [50_000.0],
            "adj_factor": [None],
            "is_suspended": [False],
        }
    )
    with pytest.raises(AdjustmentFactorMissingError):
        apply_lake_adjustment(bad_active, adj=AdjType.QFQ, asof=date(2026, 6, 5))
