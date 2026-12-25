"""ETF daily fetcher against a retained real Tushare payload (captured 2026-12-18)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.ingestion.fetchers.etfs import (
    fetch_etf_bar_daily_dates,
    fetch_etf_nav_daily_dates,
)
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.reference import InstrumentMasterRow

_PAYLOAD = Path(__file__).parent / "fixtures" / "etf_zone_20260612.json"
_DAY = date(2026, 6, 12)


def _frame(rows: list[dict[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame(rows, infer_schema_length=None) if rows else pl.DataFrame()


class _RetainedClient:
    """Replays the retained answers: by date, or by the requested code list."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.by_code_calls: list[tuple[str, str]] = []

    def query_each(
        self, items: list[Any], query_one: Any
    ) -> list[pl.DataFrame]:  # pragma: no cover - single date in this test
        return [query_one(self, item) for item in items]

    def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        del fields
        if "ts_code" in params:
            self.by_code_calls.append((api_name, str(params["ts_code"])))
            key = "fund_nav_by_code" if api_name == "fund_nav" else "fund_share_by_code"
            return _frame(self._payload[key])
        if api_name in {"fund_daily", "fund_adj", "etf_share_size"}:
            return _frame(self._payload[api_name])
        if api_name == "etf_limit":
            return pl.DataFrame()
        raise AssertionError(f"unexpected call {api_name} {params}")


@pytest.mark.unit
def test_fetch_etf_daily_on_retained_real_payload(tmp_path: Path) -> None:
    """Real 2026-06-12 answers: zone NAV/share for plain ETFs, fund fills the rest."""
    payload = json.loads(_PAYLOAD.read_text(encoding="utf-8"))
    store = ReferenceStore(tmp_path / "state")
    rows = []
    # instrument_id, ts_code, category and nav lag as in the production master.
    for instrument_id, ts_code, name, category, lag in (
        (2_001_034, "510300.SH", "华泰柏瑞沪深300ETF", "broad_equity", 0),
        (2_001_299, "513010.SH", "易方达恒生科技ETF(QDII)", "cross_border_qdii", 2),
        (2_001_218, "159501.SZ", "嘉实纳斯达克100ETF(QDII)", "cross_border_qdii", 2),
        (2_002_233, "180101.SZ", "博时招商蛇口产业园REIT", "sector_theme", 0),
    ):
        rows.append(
            InstrumentMasterRow(
                instrument_id=instrument_id,
                vendor_code=ts_code,
                ticker=ts_code[:6],
                name=name,
                asset_class="etf",
                exchange="SZ" if ts_code.endswith("SZ") else "SSE",
                etf_category=category,
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=lag,
            )
        )
    store.upsert_instruments(rows)
    client = _RetainedClient(payload)

    bars = fetch_etf_bar_daily_dates(
        client=cast(TushareClient, client), reference_store=store, trade_dates=(_DAY,)
    )
    assert "ticker" not in bars.columns
    assert "unit_nav" not in bars.columns
    assert "fund_shares" not in bars.columns
    assert "is_limit_up" not in bars.columns
    bars_by_id = {r["instrument_id"]: r for r in bars.to_dicts()}
    assert set(bars_by_id) == {2_001_034, 2_001_299, 2_001_218, 2_002_233}
    assert bars_by_id[2_001_034]["close"] == pytest.approx(4.818)
    assert bars_by_id[2_001_034]["adj_factor"] == pytest.approx(1.2671)
    assert bars_by_id[2_001_034]["adj_status"] == "OK"

    navs = fetch_etf_nav_daily_dates(
        client=cast(TushareClient, client), reference_store=store, trade_dates=(_DAY,)
    )
    assert "ticker" not in navs.columns
    assert "close" not in navs.columns
    navs_by_id = {r["instrument_id"]: r for r in navs.to_dicts()}
    assert set(navs_by_id) == {2_001_034, 2_001_299, 2_001_218, 2_002_233}
    # Zone nav is the session's own unit NAV: it equals fund_nav's same-day value.
    reference = {r["ts_code"]: r["unit_nav"] for r in payload["fund_nav_by_date"]}
    plain = navs_by_id[2_001_034]
    assert plain["unit_nav"] == reference["510300.SH"] == pytest.approx(4.8077)
    assert plain["trade_date"] == _DAY
    assert plain["available_date"] == date(2026, 6, 15)
    # total_share arrives in 万份, the same unit as fund_share's fd_share.
    assert plain["fund_shares"] == pytest.approx(2_862_408.77 * 10_000.0)
    assert plain["share_available_date"] == date(2026, 6, 15)
    assert plain["accum_nav"] is None

    hk = navs_by_id[2_001_299]
    assert hk["unit_nav"] == reference["513010.SH"] == pytest.approx(0.619)
    # Fri 2026-06-12 + (nav_lag_days=2 + 1) trading days -> PRE_OPEN Wed 2026-06-17.
    assert hk["available_date"] == date(2026, 6, 17)
    assert hk["share_available_date"] == date(2026, 6, 15)

    # Zone nav stays null for this cross-border ETF: fund_nav per code supplies it.
    us = navs_by_id[2_001_218]
    assert us["unit_nav"] == pytest.approx(1.8919)
    assert us["trade_date"] == _DAY
    assert us["available_date"] == date(2026, 6, 17)
    assert us["fund_shares"] == pytest.approx(631_498.6575 * 10_000.0)
    assert us["share_available_date"] == date(2026, 6, 15)

    # REIT absent from the zone: share per code, no NAV from either source.
    reit = navs_by_id[2_002_233]
    assert reit["unit_nav"] is None
    assert reit["fund_shares"] == pytest.approx(142_113.0866 * 10_000.0)
    assert reit["available_date"] == date(2026, 6, 15)
    assert reit["share_available_date"] == date(2026, 6, 15)

    assert client.by_code_calls == [
        ("fund_nav", "159501.SZ,180101.SZ"),
        ("fund_share", "159501.SZ,180101.SZ"),
    ]
