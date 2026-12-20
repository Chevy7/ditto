"""ETF daily fetcher against a retained real Tushare payload (captured 2026-12-18)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.reference.store import ReferenceStore
from ditto_data.services._lake_v2_fetchers import fetch_etf_daily_dates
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
                ts_code=ts_code,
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

    frame = fetch_etf_daily_dates(
        client=cast(TushareClient, client), reference_store=store, trade_dates=(_DAY,)
    )
    by_code = {r["ticker"]: r for r in frame.to_dicts()}
    assert set(by_code) == {"510300.SH", "513010.SH", "159501.SZ", "180101.SZ"}
    # Zone nav is the session's own unit NAV: it equals fund_nav's same-day value.
    reference = {r["ts_code"]: r["unit_nav"] for r in payload["fund_nav_by_date"]}
    plain = by_code["510300.SH"]
    assert plain["unit_nav"] == reference["510300.SH"] == pytest.approx(4.8077)
    assert plain["nav_as_of_date"] == _DAY
    # total_share arrives in 万份, the same unit as fund_share's fd_share.
    assert plain["fund_shares"] == pytest.approx(2_862_408.77 * 10_000.0)
    assert plain["share_as_of_date"] == _DAY
    assert plain["accum_nav"] is None
    assert plain["close"] == pytest.approx(4.818)
    assert plain["adj_factor"] == pytest.approx(1.2671)
    assert plain["adj_status"] == "OK"

    hk = by_code["513010.SH"]
    assert hk["unit_nav"] == reference["513010.SH"] == pytest.approx(0.619)
    # 2026-06-12 is Friday; +2 trading days (not calendar days) = Tue 2026-06-16.
    assert hk["nav_available_date"] == date(2026, 6, 16)

    # Zone nav stays null for this cross-border ETF: fund_nav per code supplies it.
    us = by_code["159501.SZ"]
    assert us["unit_nav"] == pytest.approx(1.8919)
    assert us["nav_as_of_date"] == _DAY
    assert us["fund_shares"] == pytest.approx(631_498.6575 * 10_000.0)

    # REIT absent from the zone: share per code, no NAV from either source.
    reit = by_code["180101.SZ"]
    assert reit["unit_nav"] is None
    assert reit["nav_as_of_date"] is None
    assert reit["fund_shares"] == pytest.approx(142_113.0866 * 10_000.0)

    assert client.by_code_calls == [
        ("fund_nav", "159501.SZ,180101.SZ"),
        ("fund_share", "159501.SZ,180101.SZ"),
    ]
