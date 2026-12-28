"""Application tests for exact PIT technical-analysis queries (Lake v2)."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.technical_analysis import (
    TechnicalAnalysisFacade,
    TechnicalAnalysisQueryService,
    TechnicalAnalysisRequest,
    TechnicalAnalysisSourcePort,
    TechnicalAnalysisSpecDraft,
)
from ditto_application.queries.technical_analysis_source import (
    PublishedTechnicalAnalysisSource,
)
from ditto_data.query.contracts import PITQueryContext
from ditto_data.services.lake_market import LakeMarketReader
from ditto_features.technical_analysis.contracts import TechnicalBar
from ditto_features.technical_analysis.service import TechnicalAnalysisService
from ditto_kernel.identity import InstrumentId
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
)

_AS_OF = datetime(2026, 8, 31, 7, tzinfo=UTC)
_SNAP = "lake:eq_bar_daily:gen-1"


def _bar(day: int, close: float) -> TechnicalBar:
    occurred_at = datetime(2026, 8, day, 7, tzinfo=UTC)
    return TechnicalBar(
        occurred_at=occurred_at,
        knowledge_at=occurred_at + timedelta(minutes=5),
        publication_at=occurred_at,
        source_snapshot_id=_SNAP,
        open=close - 1,
        high=close + 2,
        low=close - 2,
        close=close,
        volume=1_000,
        turnover=100_000,
        adjustment_factor=1,
        suspended=False,
        benchmark_close=100 + day,
        industry_close=99 + day,
    )


def _request() -> TechnicalAnalysisRequest:
    return TechnicalAnalysisRequest(
        instrument_id=InstrumentId(600519),
        instrument_name="贵州茅台",
        instrument_code="600519.SH",
        as_of=_AS_OF,
        knowledge_cutoff=_AS_OF,
        publication_cutoff=_AS_OF,
        source_snapshot_ids=(_SNAP,),
        spec=TechnicalAnalysisSpecDraft(
            spec_id="technical-core",
            spec_version="1",
            timeframes=("daily",),
            return_window=3,
            trend_window=3,
            slope_window=3,
            rsi_window=3,
            macd_fast=2,
            macd_slow=3,
            macd_signal=2,
            atr_window=3,
            volatility_window=3,
            volume_window=3,
            donchian_window=3,
            support_resistance_window=5,
        ),
        selection_run_id="selection-run:sha256:a",
    )


@dataclass
class _Source:
    bars: tuple[TechnicalBar, ...]
    calls: list[tuple[PITQueryContext, InstrumentId, str]]

    def load(
        self,
        context: PITQueryContext,
        *,
        instrument_id: InstrumentId,
        instrument_code: str,
    ) -> tuple[TechnicalBar, ...]:
        self.calls.append((context, instrument_id, instrument_code))
        return self.bars


def _mock_lake_market() -> MagicMock:
    lake_market = MagicMock(spec=LakeMarketReader)
    lake_market.reference_store = MagicMock()
    lake_market.reference_store.get_instrument.return_value.asset_class = "stock"
    lake_market.version_id.return_value = _SNAP
    return lake_market


def _facade(source: TechnicalAnalysisSourcePort) -> TechnicalAnalysisFacade:
    query = TechnicalAnalysisQueryService(source, TechnicalAnalysisService())
    return TechnicalAnalysisFacade(lake_market=_mock_lake_market(), query=query)


@pytest.mark.pit
def test_query_resolves_exact_snapshots_and_computes_replayable_view() -> None:
    source = _Source(tuple(_bar(day, 100 + day) for day in range(1, 7)), [])

    snapshot = _facade(source).get_snapshot(_request())

    assert snapshot.instrument_id == InstrumentId(600519)
    assert snapshot.source_snapshot_ids == (_SNAP,)
    assert snapshot.selection_run_id == "selection-run:sha256:a"
    assert snapshot.status == "ready"
    assert source.calls[0][0].source_snapshot_ids == (_SNAP,)
    assert source.calls[0][1:] == (InstrumentId(600519), "600519.SH")


@pytest.mark.pit
def test_query_auto_resolves_lake_version_when_snapshot_ids_omitted() -> None:
    source = _Source(tuple(_bar(day, 100 + day) for day in range(1, 7)), [])

    snapshot = _facade(source).get_snapshot(replace(_request(), source_snapshot_ids=()))

    assert snapshot.source_snapshot_ids == (_SNAP,)
    assert snapshot.status == "ready"


def test_query_maps_source_lineage_drift_to_application_error() -> None:
    drifted = _Source(
        (replace(_bar(1, 100), source_snapshot_id="lake:equity_daily:other"),),
        [],
    )

    with pytest.raises(AppQueryError, match="source snapshot"):
        _facade(drifted).get_snapshot(_request())


def test_facade_fails_closed_for_duplicate_or_invalid_inputs() -> None:
    facade = TechnicalAnalysisFacade(lake_market=_mock_lake_market(), query=MagicMock())

    with pytest.raises(AppQueryError, match="unique"):
        facade.get_snapshot(replace(_request(), source_snapshot_ids=(_SNAP, _SNAP)))
    with pytest.raises(AppQueryError, match="instrument code"):
        facade.get_snapshot(replace(_request(), instrument_code=" 600519.SH "))


@pytest.mark.pit
@pytest.mark.parametrize(
    "case", ["stale_pin", "cross_dataset", "two_pins", "mid_read", "mid_read_pinned"]
)
def test_technical_read_never_labels_current_prices_with_another_publication(
    tmp_path: Path,
    case: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = build_lake_fixture(tmp_path)
    market = fx.lake_market
    iid = 1_000_001
    seed_instruments(fx.reference_store, [iid], asset_class="stock")
    seed_weekday_calendar(fx.reference_store, date(2026, 8, 21), date(2026, 8, 31))

    def publish(price: float) -> None:
        write_equity_bars(
            fx.writer,
            pl.DataFrame(
                {
                    "instrument_id": [iid] * 6,
                    "trade_date": [date(2026, 8, d) for d in (21, 24, 25, 26, 27, 28)],
                    "close": [10.0, 11.0, 12.0, 13.0, 14.0, price],
                }
            ),
        )

    def facade() -> TechnicalAnalysisFacade:
        return TechnicalAnalysisFacade(
            lake_market=market,
            query=TechnicalAnalysisQueryService(
                PublishedTechnicalAnalysisSource(market), TechnicalAnalysisService()
            ),
        )

    publish(15.0)
    original = market.version_id("eq_bar_daily")
    monday_pre_open = datetime(2026, 8, 31, 1, tzinfo=UTC)
    request = replace(
        _request(),
        instrument_id=InstrumentId(iid),
        source_snapshot_ids=(),
        as_of=monday_pre_open,
        knowledge_cutoff=monday_pre_open,
        publication_cutoff=monday_pre_open,
    )
    pinned = replace(request, source_snapshot_ids=(original,))
    first = facade().get_snapshot(request)
    assert first.source_snapshot_ids == (original,)
    assert first.last_visible_bar_at == datetime(2026, 8, 28, 7, tzinfo=UTC)
    assert facade().get_snapshot(pinned).input_hash == first.input_hash

    if case.startswith("mid_read"):
        resolve = market.version_id

        def resolve_then_revise(dataset: str = "eq_bar_daily") -> str:
            publication = resolve(dataset)
            if publication == original:
                publish(18.0)
            return publication

        with monkeypatch.context() as patch:
            patch.setattr(market, "version_id", resolve_then_revise)
            with pytest.raises(AppQueryError, match="行情版本"):
                facade().get_snapshot(request if case == "mid_read" else pinned)
    else:
        other = original.replace("eq_bar_daily", "etf_bar_daily")
        rejected = pinned
        if case == "stale_pin":
            publish(18.0)
        elif case == "cross_dataset":
            rejected = replace(request, source_snapshot_ids=(other,))
        else:
            rejected = replace(request, source_snapshot_ids=(original, other))
        with pytest.raises(AppQueryError, match="行情版本"):
            facade().get_snapshot(rejected)
        if case != "stale_pin":
            publish(18.0)

    latest = facade().get_snapshot(request)
    assert latest.source_snapshot_ids == (market.version_id("eq_bar_daily"),)
    assert latest.source_snapshot_ids != first.source_snapshot_ids
    assert latest.input_hash != first.input_hash
    assert latest.readings != first.readings
    assert latest.last_visible_bar_at == first.last_visible_bar_at


@pytest.mark.pit
@pytest.mark.parametrize(
    "case", ["pinned_zero", "orphan_rows", "index", "unresolved", "empty_window"]
)
def test_technical_analysis_requires_a_published_stock_or_etf(
    tmp_path: Path,
    case: str,
) -> None:
    fx = build_lake_fixture(tmp_path)
    iid = {"index": 3_000_001, "unresolved": 99}.get(case, 1_000_001)
    seed_weekday_calendar(fx.reference_store, date(2026, 8, 21), date(2026, 8, 31))
    if case != "unresolved":
        seed_instruments(
            fx.reference_store,
            [iid],
            asset_class="index" if case == "index" else "stock",
        )
    if case == "empty_window":
        seed_instruments(fx.reference_store, [1_000_002], asset_class="stock")
        write_equity_bars(
            fx.writer,
            pl.DataFrame(
                {
                    "instrument_id": [1_000_002],
                    "trade_date": [date(2026, 8, 28)],
                    "close": [16.0],
                }
            ),
        )
    if case == "orphan_rows":
        source = build_lake_fixture(tmp_path, "source")
        write_equity_bars(
            source.writer,
            pl.DataFrame(
                {
                    "instrument_id": [iid] * 6,
                    "trade_date": [date(2026, 8, d) for d in (21, 24, 25, 26, 27, 28)],
                    "close": [10.0, 11.0, 12.0, 13.0, 14.0, 15.0],
                }
            ),
        )
        shutil.copytree(source.lake_root, fx.lake_root, dirs_exist_ok=True)
        assert fx.reader.read_partition("eq_bar_daily", "2026").height == 6
    facade = TechnicalAnalysisFacade(
        lake_market=fx.lake_market,
        query=TechnicalAnalysisQueryService(
            PublishedTechnicalAnalysisSource(fx.lake_market), TechnicalAnalysisService()
        ),
    )
    cutoff = datetime(2026, 8, 31, 1, tzinfo=UTC)
    request = replace(
        _request(),
        instrument_id=InstrumentId(iid),
        as_of=cutoff,
        knowledge_cutoff=cutoff,
        publication_cutoff=cutoff,
        source_snapshot_ids=("lake:eq_bar_daily:gen-0",)
        if case == "pinned_zero"
        else (),
    )
    if case == "empty_window":
        for timeframes in (("daily",), ("weekly",), ("daily", "weekly")):
            empty = facade.get_snapshot(
                replace(request, spec=replace(request.spec, timeframes=timeframes))
            )
            assert empty.last_visible_bar_at is None
            assert empty.status == "blocked"
            assert empty.missing_inputs
            assert empty.source_snapshot_ids == (
                fx.lake_market.version_id("eq_bar_daily"),
            )
        return
    assert fx.catalog_store.get_watermark("eq_bar_daily") is None
    with pytest.raises(
        AppQueryError, match="标的" if case in ("index", "unresolved") else "行情版本"
    ):
        facade.get_snapshot(request)
