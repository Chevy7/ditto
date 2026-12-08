"""Chunked and spilled freeze invariants（票 local-002）。

lineage 逐行独立（exact 走 join、ranged 批量取每行覆盖窗最新者，均无跨行
依赖），因此按标的分块与落盘物化不得改变冻结输出——这里用同一 synthetic
目录在「单块内存 / 多块内存 / 多块落盘」三种形态间做排序后逐位比较。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.ingestion import (
    frozen_history as frozen_history_module,
)
from ditto_application.processes.ingestion.data_provider import (
    frozen_interval_grid,
    resolve_frozen_snapshot_rows,
)
from ditto_application.processes.ingestion.frozen_history import (
    FrozenHistoryProvider,
    HistoryFreezeRequest,
)
from ditto_data.catalog.contracts import DataAssetRef
from ditto_data.catalog.snapshot_reader import SnapshotContents, SnapshotReadService
from ditto_data.catalog.source_snapshot import (
    ProviderSnapshot,
    ProviderSnapshotDraft,
    request_parameters_hash,
)
from ditto_data.provider import BarQuery
from ditto_kernel.identity import InstrumentId

pytestmark = pytest.mark.pit

_RECEIPT = datetime(2026, 11, 9, tzinfo=UTC)
_DAYS = [date(2014, 10, 13) + timedelta(days=i) for i in range(5)]
_TICKERS = [f"00000{i}.SZ" for i in range(1, 6)]
_IDS = {
    ticker: InstrumentId(2_000_000 + index) for index, ticker in enumerate(_TICKERS)
}


def _snapshot(
    snapshots: list[ProviderSnapshot],
    contents: dict[str, SnapshotContents],
    *,
    dataset: str,
    request_start: str,
    request_end: str,
    frame: pl.DataFrame,
    created_at: datetime = _RECEIPT,
    sequence: int = 0,
    schema_version: str | None = None,
) -> None:
    """Retain one tushare snapshot the way ingestion would (ticket local-002)."""
    snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id=dataset,
            source="tushare",
            request_start=request_start,
            request_end=request_end,
            schema_version=schema_version or f"{dataset}.v1",
            checksum=f"{(0x9E3779B9 * (sequence + 1)) % 16**32:032x}",
            canonical_asset=DataAssetRef(dataset, "market"),
            request_parameters_hash=f"{'a' * 31}{sequence % 16:x}",
            response_metadata=(),
            row_count=frame.height,
            payload_uri=f"{dataset}-{sequence}.parquet",
            payload_retained=True,
            created_at=created_at,
        )
    )
    snapshots.append(snapshot)
    contents[snapshot.snapshot_id] = SnapshotContents(snapshot, None, created_at, frame)


def test_valuation_uses_code_effective_on_its_own_session():
    legacy, current, excluded = _TICKERS[:3]
    iid, outside = _IDS[legacy], _IDS[excluded]
    before, after = _DAYS[0], _DAYS[2]
    days = [before, before, after, after, after]
    valuations = pl.DataFrame(
        {
            "source_ticker": [legacy, current, legacy, current, excluded],
            "trade_date": days,
            "knowledge_date": [day + timedelta(days=1) for day in days],
            "effective_from": days,
            "effective_to": pl.Series([None] * len(days), dtype=pl.Date),
            "free_float_shares": [100.0, 1e12, 1e12, 125.0, 200.0],
        }
    )
    snapshots: list[ProviderSnapshot] = []
    contents: dict[str, SnapshotContents] = {}
    _snapshot(
        snapshots,
        contents,
        dataset="valuation_metrics",
        request_start=before.isoformat(),
        request_end=after.isoformat(),
        frame=valuations,
        schema_version="capital.valuation_metrics.v2",
    )
    # The same session fetched again later: its value covers the first observation.
    _snapshot(
        snapshots,
        contents,
        dataset="valuation_metrics",
        request_start=before.isoformat(),
        request_end=before.isoformat(),
        frame=valuations.head(1).with_columns(pl.lit(150.0).alias("free_float_shares")),
        schema_version="capital.valuation_metrics.v2",
        created_at=_RECEIPT + timedelta(hours=1),
        sequence=1,
    )
    provider = FrozenHistoryProvider(_reader(snapshots, contents), frozen_at=_RECEIPT)
    provider._completed_ids = frozenset(
        {snapshot.snapshot_id for snapshot in snapshots}
    )
    provider.disclosure_code_periods = [
        (iid, legacy, before.isoformat(), _DAYS[1].isoformat()),
        (iid, current, after.isoformat(), None),
        (outside, excluded, before.isoformat(), None),
    ]
    provider.freeze_free_float_shares(
        {legacy: iid}, before.isoformat(), after.isoformat()
    )
    frozen = provider._frame_view("valuation_metrics")
    rows = (
        frozen.select("instrument_id", "trade_date", "free_float_shares")
        .sort("trade_date")
        .collect()
        .rows()
    )
    assert rows == [(iid, before, 150.0), (iid, after, 125.0)]
    assert "available_at" not in frozen.collect_schema().names()


def _bars(
    tickers: list[str] = _TICKERS,
    days: list[date] = _DAYS,
    close: float = 10.0,
) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "source_ticker": [ticker for ticker in tickers for _ in days],
            "trade_date": days * len(tickers),
            "knowledge_date": [day + timedelta(days=1) for day in days] * len(tickers),
            "open": [close] * (len(tickers) * len(days)),
            "high": [close + 1] * (len(tickers) * len(days)),
            "low": [close - 1] * (len(tickers) * len(days)),
            "close": [close] * (len(tickers) * len(days)),
            "pre_close": [close] * (len(tickers) * len(days)),
            "volume": [1000.0] * (len(tickers) * len(days)),
            "amount": [100.0] * (len(tickers) * len(days)),
        }
    )


def test_sparse_coverage_intervals_resolve_the_same_sources_as_every_calendar_day():
    snapshots, _ = _stock_catalog()
    ranged = [s for s in snapshots if s.dataset_id == "stock_daily"]
    ticker_day = replace(
        ranged[0],
        canonical_asset=DataAssetRef(
            "stock_daily",
            "market",
            ("trade_date=2014-10-14", "source_ticker=000001.SZ"),
        ),
    )
    candidates = [*ranged[1:], ticker_day]
    end = _DAYS[-1] + timedelta(days=2)
    boundaries = frozen_interval_grid(
        _TICKERS,
        candidates,
        source="tushare",
        first=_DAYS[0],
        end=end,
        boundaries={_TICKERS[2]: {_DAYS[2]}},
    )
    resolved = resolve_frozen_snapshot_rows(boundaries, candidates)
    expanded = resolved.with_columns(
        pl.date_ranges("trade_date", "_coverage_end").alias("trade_date")
    ).explode("trade_date")
    daily = (
        pl.DataFrame({"source_ticker": _TICKERS})
        .join(
            pl.DataFrame({"trade_date": pl.date_range(_DAYS[0], end, eager=True)}),
            how="cross",
        )
        .with_columns(pl.lit("tushare").alias("source"))
    )
    expected = resolve_frozen_snapshot_rows(daily, candidates)
    keys = ["source_ticker", "trade_date", "source_snapshot_id"]
    assert expanded.select(keys).sort(keys).equals(expected.select(keys).sort(keys))


def _stock_catalog() -> tuple[list[ProviderSnapshot], dict[str, SnapshotContents]]:
    """A five-member stock catalog with overlapping lineage windows."""
    snapshots: list[ProviderSnapshot] = []
    contents: dict[str, SnapshotContents] = {}
    # stock_daily：全窗快照（close=10）被同窗更晚观察快照（close=11）遮蔽，
    # 最新观察的部分窗快照（close=12）再遮蔽 10-16..10-17 两天。
    _snapshot(
        snapshots,
        contents,
        dataset="stock_daily",
        request_start="2014-10-13",
        request_end="2014-10-17",
        frame=_bars(close=10.0),
        sequence=1,
    )
    _snapshot(
        snapshots,
        contents,
        dataset="stock_daily",
        request_start="2014-10-13",
        request_end="2014-10-17",
        frame=_bars(close=11.0),
        created_at=_RECEIPT + timedelta(seconds=1),
        sequence=2,
    )
    _snapshot(
        snapshots,
        contents,
        dataset="stock_daily",
        request_start="2014-10-16",
        request_end="2014-10-17",
        frame=_bars(days=_DAYS[3:], close=12.0),
        created_at=_RECEIPT + timedelta(seconds=2),
        sequence=3,
    )
    _snapshot(
        snapshots,
        contents,
        dataset="adj_factor",
        request_start="2014-10-13",
        request_end="2014-10-17",
        frame=_bars()
        .select("source_ticker", "trade_date", "knowledge_date")
        .with_columns(pl.lit(1.0).alias("adj_factor")),
        sequence=4,
    )
    # stock_status/stock_limit：单日窗快照序列（exact lineage 主形态），无
    # knowledge_date 列（realized execution facts）。
    for index, day in enumerate(_DAYS):
        daily = pl.DataFrame(
            {
                "source_ticker": _TICKERS,
                "trade_date": [day] * len(_TICKERS),
            }
        )
        _snapshot(
            snapshots,
            contents,
            dataset="stock_status",
            request_start=day.isoformat(),
            request_end=day.isoformat(),
            frame=daily.with_columns(
                pl.lit(day == _DAYS[1]).alias("is_suspended"),
                pl.lit("").alias("suspend_timing"),
                pl.lit(False).alias("is_st"),
                pl.lit("L").alias("list_status"),
            ),
            sequence=10 + index,
        )
        _snapshot(
            snapshots,
            contents,
            dataset="stock_limit",
            request_start=day.isoformat(),
            request_end=day.isoformat(),
            frame=daily.with_columns(
                pl.lit(11.0).alias("up_limit"), pl.lit(9.0).alias("down_limit")
            ),
            sequence=20 + index,
        )
    _snapshot(
        snapshots,
        contents,
        dataset="calendar",
        request_start="2014-10-13",
        request_end="2014-10-17",
        frame=pl.DataFrame({"trade_date": _DAYS}).with_columns(
            pl.lit(True).alias("is_open")
        ),
        sequence=30,
    )
    income = pl.DataFrame(
        {
            "source_ticker": _TICKERS,
            "report_date": [date(2014, 6, 30)] * len(_TICKERS),
            "knowledge_date": [_DAYS[0]] * len(_TICKERS),
            "net_profit": [10.0] * len(_TICKERS),
            "revenue": [100.0] * len(_TICKERS),
            "eps": [1.0] * len(_TICKERS),
        }
    )
    _snapshot(
        snapshots,
        contents,
        dataset="income_statement",
        request_start="2014-10-13",
        request_end="2014-10-17",
        frame=income,
        sequence=31,
        created_at=datetime(2014, 10, 12, 12, tzinfo=UTC),
    )
    _snapshot(
        snapshots,
        contents,
        dataset="balance_sheet",
        request_start="2014-10-13",
        request_end="2014-10-17",
        frame=income.select(
            "source_ticker", "report_date", "knowledge_date"
        ).with_columns(pl.lit(100.0).alias("net_assets")),
        sequence=32,
        created_at=datetime(2014, 10, 12, 12, tzinfo=UTC),
    )
    return snapshots, contents


def _reader(
    snapshots: list[ProviderSnapshot], contents: dict[str, SnapshotContents]
) -> MagicMock:
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.side_effect = lambda **kw: tuple(
        s for s in snapshots if s.dataset_id == kw.get("dataset_id", s.dataset_id)
    )
    reader.read.side_effect = lambda identity, **_: contents[identity]
    reader.completion_times.side_effect = lambda candidates, cutoff: {
        snapshot.snapshot_id: snapshot.created_at
        for snapshot in candidates
        if snapshot.created_at <= cutoff
    }
    return reader


def _collect(frame: pl.DataFrame | pl.LazyFrame) -> pl.DataFrame:
    """Narrow a frozen frame handle to its eager form (ticket local-002)."""
    return frame.collect() if isinstance(frame, pl.LazyFrame) else frame


def _canonical(frame: pl.DataFrame) -> tuple:
    """Order-independent fingerprint: schema, columns, then sorted rows."""
    keys = [
        name
        for name in ("instrument_id", "source_ticker", "trade_date", "knowledge_date")
        if name in frame.columns
    ]
    return (tuple(frame.columns), frame.schema, tuple(sorted(frame.sort(keys).rows())))


def _frozen_frames(provider: FrozenHistoryProvider) -> dict[str, tuple]:
    return {
        dataset: _canonical(_collect(frame))
        for dataset, frame in provider._frames.items()
    }


def _freeze_stock_catalog(
    snapshots: list[ProviderSnapshot],
    contents: dict[str, SnapshotContents],
    *,
    scratch_root: Path | None,
    monkeypatch: pytest.MonkeyPatch,
    chunk_budget: int = 10**12,
    spill_threshold: int = 10**12,
) -> FrozenHistoryProvider:
    monkeypatch.setattr(frozen_history_module, "_CHUNK_CELL_BUDGET", chunk_budget)
    monkeypatch.setattr(frozen_history_module, "_SPILL_CELL_THRESHOLD", spill_threshold)
    provider = FrozenHistoryProvider(
        _reader(snapshots, contents),
        frozen_at=_RECEIPT + timedelta(seconds=3),
        scratch_root=scratch_root,
    )
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids=_IDS,
            asset_class="stock",
            start="2014-10-13",
            end="2014-10-17",
            financial_datasets=("income_statement", "balance_sheet") if True else (),
        )
    )
    return provider


@pytest.mark.parametrize(
    "failure",
    [None, "incomplete", "future", "scope", "metadata", "identity", "not_missing"],
)
def test_completed_empty_factor_response_only_explains_a_missing_value(failure):
    day, ticker = "2014-10-13", _TICKERS[0]
    checksum = "empty:sha256:" + "1" * 64
    receipt = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id="adj_factor",
            source="tushare",
            request_start=day,
            request_end=day,
            schema_version="market.adj_factor.v1",
            checksum=checksum,
            canonical_asset=DataAssetRef("adj_factor", "market"),
            request_parameters_hash=request_parameters_hash(
                "adj_factor",
                "tushare",
                day,
                day,
                "wrong" if failure == "scope" else ticker,
            ),
            response_metadata=(
                ("source_ticker", ticker),
                ("snapshot_layer", "verified_empty_provider_observation"),
                ("canonical_checksum", checksum),
                ("canonical_row_count", "1" if failure == "metadata" else "0"),
            ),
            row_count=0,
            payload_retained=False,
            payload_uri=None,
            created_at=_RECEIPT + timedelta(days=1)
            if failure == "future"
            else _RECEIPT,
        )
    )
    if failure == "identity":
        receipt = replace(receipt, snapshot_id=receipt.snapshot_id + "x")
    provider = FrozenHistoryProvider(_reader([receipt], {}), frozen_at=_RECEIPT)
    provider.roster = [{"instrument_id": _IDS[ticker], "source_ticker": ticker}]
    provider._ticker_ids = {ticker: _IDS[ticker]}
    provider._completed_ids = (
        frozenset() if failure == "incomplete" else frozenset({receipt.snapshot_id})
    )
    row = pl.DataFrame(
        {"instrument_id": [_IDS[ticker]], "trade_date": [date.fromisoformat(day)]}
    )
    if failure == "not_missing":
        provider._record_execution_gaps(row, "missing_valuation_factor")
        del provider._frames["execution_gaps"]
        with pytest.raises(AppBuilderError, match="lacks a verified source pull"):
            provider._record_execution_gaps(
                row.with_columns(
                    pl.lit(receipt.snapshot_id).alias("adjustment_source_snapshot_id")
                ),
                "unverified_corporate_action",
            )
    elif failure is not None:
        with pytest.raises(AppBuilderError, match="lacks a verified source pull"):
            provider._record_execution_gaps(row, "missing_valuation_factor")
    else:
        provider._record_execution_gaps(row, "missing_valuation_factor")
        gaps = provider.execution_gaps()
        assert gaps is not None
        assert gaps["source_snapshot_id"].to_list() == [receipt.snapshot_id]
        assert provider.sources[0]["rows"] == 0
        assert (
            provider.sources[0]["snapshot_layer"]
            == "verified_empty_provider_observation"
        )


@pytest.mark.parametrize("spill_threshold", [1, 50])
def test_market_dividend_snapshot_spans_renamed_and_ordinary_chunks(
    tmp_path, monkeypatch, spill_threshold
):
    snapshots, contents = [], {}
    facts = pl.DataFrame(
        {
            "source_ticker": ["OLD.SZ", "NEW.SZ", "THIRD.SZ"],
            "knowledge_date": [date(2014, 1, 2), date(2014, 1, 20), date(2014, 1, 2)],
            "gross_dividend_per_share": [1.0, 2.0, 3.0],
        }
    )
    _snapshot(
        snapshots,
        contents,
        dataset="dividend",
        request_start="2014-01-01",
        request_end="2014-01-30",
        frame=facts,
    )
    monkeypatch.setattr(frozen_history_module, "_CHUNK_CELL_BUDGET", 40)
    monkeypatch.setattr(frozen_history_module, "_SPILL_CELL_THRESHOLD", spill_threshold)
    provider = FrozenHistoryProvider(
        _reader(snapshots, contents), frozen_at=_RECEIPT, scratch_root=tmp_path
    )
    provider.disclosure_code_periods = [
        (1, "OLD.SZ", "2014-01-01", "2014-01-10"),
        (1, "NEW.SZ", "2014-01-12", None),
    ]
    provider.disclosure_code_gaps = [(1, "2014-01-11", "2014-01-11")]
    scope = {
        "OLD.SZ": InstrumentId(1),
        "NEW.SZ": InstrumentId(1),
        "THIRD.SZ": InstrumentId(2),
    }
    try:
        frame = _collect(
            provider._freeze_dataset(
                "dividend",
                scope,
                start=None,
                end="2014-01-30",
                coverage_starts=dict.fromkeys(scope, "2014-01-01"),
            )
        )
        assert (
            frame.select(facts.columns)
            .sort("source_ticker")
            .equals(facts.sort("source_ticker"))
        )
    finally:
        provider.release()


def test_chunked_and_spilled_freeze_match_single_chunk_bit_for_bit(
    tmp_path, monkeypatch
):
    """I1：多块内存与多块落盘的冻结输出排序后与单块逐位相等。"""
    snapshots, contents = _stock_catalog()
    baseline = _freeze_stock_catalog(
        snapshots, contents, scratch_root=None, monkeypatch=monkeypatch
    )
    baseline_frames = _frozen_frames(baseline)
    baseline_daily = _collect(baseline._frames["stock_daily"])
    # sanity：同窗遮蔽 + 部分窗再遮蔽的 lineage 语义生效。
    daily_by_day = {
        str(row["trade_date"]): row["close"]
        for row in baseline_daily.filter(pl.col("source_ticker") == "000001.SZ")
        .sort("trade_date")
        .to_dicts()
    }
    assert daily_by_day == {
        "2014-10-13": 11.0,
        "2014-10-14": 11.0,
        "2014-10-15": 11.0,
        "2014-10-16": 12.0,
        "2014-10-17": 12.0,
    }

    fresh, fresh_contents = _stock_catalog()
    chunked = _freeze_stock_catalog(
        fresh,
        fresh_contents,
        scratch_root=None,
        monkeypatch=monkeypatch,
        chunk_budget=12,  # 5 天 × 每块 2 只 = 3 块
    )
    assert _frozen_frames(chunked) == baseline_frames

    spilled_snapshots, spilled_contents = _stock_catalog()
    spilled = _freeze_stock_catalog(
        spilled_snapshots,
        spilled_contents,
        scratch_root=tmp_path / "scratch",
        monkeypatch=monkeypatch,
        chunk_budget=12,
        spill_threshold=1,  # 全部 grid 数据集走落盘
    )
    assert _frozen_frames(spilled) == baseline_frames
    assert isinstance(spilled._frames["stock_daily"], pl.LazyFrame)
    # 财务披露不走拉取窗格子（票 765 F1），永远保持内存帧。
    assert isinstance(spilled._frames["income_statement"], pl.DataFrame)
    # I2：消费的快照证据（含遮蔽落选者）与内存车道一致。
    assert {
        (s["dataset"], s["snapshot_id"], s["verified"]) for s in spilled.sources
    } == {(s["dataset"], s["snapshot_id"], s["verified"]) for s in baseline.sources}
    # 落盘句柄可直接服务行查询（带 execution 状态的消费形态）。
    bars = spilled.get_bars(
        BarQuery(
            instruments=("000001.SZ",),
            start="2014-10-13",
            end="2014-10-17",
            with_execution_state=True,
        )
    )
    assert bars.height == 5
    assert bars["close"].to_list() == [11.0, 11.0, 11.0, 12.0, 12.0]


def test_spilled_freeze_requires_explicit_scratch_root(monkeypatch):
    """大格点无 scratch root 时结构化失败，而不是静默超内存包络。"""
    snapshots, contents = _stock_catalog()
    monkeypatch.setattr(frozen_history_module, "_SPILL_CELL_THRESHOLD", 1)
    provider = FrozenHistoryProvider(_reader(snapshots, contents), frozen_at=_RECEIPT)
    with pytest.raises(AppBuilderError, match="freeze scratch root required"):
        provider.freeze(
            HistoryFreezeRequest(
                ticker_ids=_IDS,
                asset_class="stock",
                start="2014-10-13",
                end="2014-10-17",
                financial_datasets=("income_statement", "balance_sheet")
                if True
                else (),
            )
        )


def test_memory_watermark_guard_fails_closed_with_progress(monkeypatch):
    """RSS 预算越界先于 OS 终止触发结构化错误，消息带数据集与块进度。"""
    snapshots, contents = _stock_catalog()
    readings = iter((100, 102))
    monkeypatch.setattr(frozen_history_module, "peak_rss_bytes", lambda: next(readings))
    provider = FrozenHistoryProvider(
        _reader(snapshots, contents), frozen_at=_RECEIPT, rss_budget_bytes=1
    )
    with pytest.raises(
        AppBuilderError, match=r"freeze memory watermark exceeded.*dataset=\w+ "
    ):
        provider.freeze(
            HistoryFreezeRequest(
                ticker_ids=_IDS,
                asset_class="stock",
                start="2014-10-13",
                end="2014-10-17",
                financial_datasets=("income_statement", "balance_sheet")
                if True
                else (),
            )
        )


def test_freeze_emits_structured_progress_logs(monkeypatch):
    """每数据集每块一条进度、每数据集一条完成汇总（进度可见）。"""
    from loguru import logger as loguru_logger

    messages: list[str] = []
    sink = loguru_logger.add(lambda record: messages.append(str(record)), level="INFO")
    try:
        snapshots, contents = _stock_catalog()
        provider = FrozenHistoryProvider(
            _reader(snapshots, contents),
            frozen_at=_RECEIPT + timedelta(seconds=3),
            scratch_root=None,
        )
        provider.freeze(
            HistoryFreezeRequest(
                ticker_ids=_IDS,
                asset_class="stock",
                start="2014-10-13",
                end="2014-10-17",
                financial_datasets=("income_statement", "balance_sheet")
                if True
                else (),
            )
        )
    finally:
        loguru_logger.remove(sink)
    progress = [m for m in messages if "freeze_progress" in m]
    done = [m for m in messages if "freeze_done" in m]
    assert any("dataset=stock_daily" in m and "chunk=1/1" in m for m in progress)
    assert any("dataset=stock_status" in m for m in progress)
    assert any("dataset=stock_daily" in m and "spill=false" in m for m in done)


def test_release_recovers_scratch_directory_idempotently(tmp_path, monkeypatch):
    """I5：run 结束清理 scratch 物化，重复 release 幂等。"""
    snapshots, contents = _stock_catalog()
    scratch = tmp_path / "freeze-run-42"
    provider = FrozenHistoryProvider(
        _reader(snapshots, contents),
        frozen_at=_RECEIPT + timedelta(seconds=3),
        scratch_root=scratch,
    )
    monkeypatch.setattr(frozen_history_module, "_SPILL_CELL_THRESHOLD", 1)
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids=_IDS,
            asset_class="stock",
            start="2014-10-13",
            end="2014-10-17",
            financial_datasets=("income_statement", "balance_sheet") if True else (),
        )
    )
    assert scratch.exists()
    provider.release()
    assert not scratch.exists()
    provider.release()
    assert not scratch.exists()


def _halted_stock_catalog() -> tuple[
    list[ProviderSnapshot], dict[str, SnapshotContents]
]:
    """One halted member whose pre-warmup anchor lives in an earlier snapshot."""
    snapshots: list[ProviderSnapshot] = []
    contents: dict[str, SnapshotContents] = {}
    # 000003.SZ 冻结窗首日即停牌中：剔除 10-13..10-15 行，迫使锚点搜索
    # 回溯到 2014-08-01 的更早快照（warmup 前行情锚）。
    quote = _bars().filter(
        ~(
            (pl.col("source_ticker") == "000003.SZ")
            & pl.col("trade_date").is_in(_DAYS[0:3])
        )
    )
    _snapshot(
        snapshots,
        contents,
        dataset="stock_daily",
        request_start="2014-10-13",
        request_end="2014-10-17",
        frame=quote,
        sequence=1,
    )
    anchor = _bars(tickers=["000003.SZ"], days=[date(2014, 8, 1)], close=9.0)
    _snapshot(
        snapshots,
        contents,
        dataset="stock_daily",
        request_start="2014-08-01",
        request_end="2014-08-01",
        frame=anchor,
        sequence=2,
    )
    _snapshot(
        snapshots,
        contents,
        dataset="adj_factor",
        request_start="2014-10-13",
        request_end="2014-10-17",
        frame=_bars()
        .select("source_ticker", "trade_date", "knowledge_date")
        .with_columns(pl.lit(1.0).alias("adj_factor")),
        sequence=3,
    )
    for index, day in enumerate(_DAYS):
        daily = pl.DataFrame(
            {"source_ticker": _TICKERS, "trade_date": [day] * len(_TICKERS)}
        )
        _snapshot(
            snapshots,
            contents,
            dataset="stock_status",
            request_start=day.isoformat(),
            request_end=day.isoformat(),
            frame=daily.with_columns(
                pl.lit(day in _DAYS[1:3]).alias("is_suspended"),
                pl.lit("").alias("suspend_timing"),
                pl.lit(False).alias("is_st"),
                pl.lit("L").alias("list_status"),
            ),
            sequence=10 + index,
        )
        _snapshot(
            snapshots,
            contents,
            dataset="stock_limit",
            request_start=day.isoformat(),
            request_end=day.isoformat(),
            frame=daily.with_columns(
                pl.lit(11.0).alias("up_limit"), pl.lit(9.0).alias("down_limit")
            ),
            sequence=20 + index,
        )
    _snapshot(
        snapshots,
        contents,
        dataset="calendar",
        request_start="2014-10-13",
        request_end="2014-10-17",
        frame=pl.DataFrame({"trade_date": _DAYS}).with_columns(
            pl.lit(True).alias("is_open")
        ),
        sequence=30,
    )
    return snapshots, contents


def test_unretained_payload_snapshot_window_falls_to_engine_fail_closed():
    """payload 未留存的快照窗不参与 lineage，格子由引擎消费 fail-closed。

    对齐活车道 ``_catalog_windows`` 的 consumable 语义（票 local-002）：
    完成登记但 payload 未留存的遗留窗（真实根 stock_status 2016-01 空
    响应快照）不得在冻结读取时炸掉整个 run；该窗格子保持 null，引擎在
    消费侧以 unknown stock status 诚实失败。
    """
    snapshots, contents = _stock_catalog()
    # 最新观察的单日窗遮蔽 10-16 的正常 status 快照，但 payload 未留存。
    unretained = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id="stock_status",
            source="tushare",
            request_start="2014-10-16",
            request_end="2014-10-16",
            schema_version="stock_status.v1",
            checksum="9" * 32,
            canonical_asset=DataAssetRef("stock_status", "market"),
            request_parameters_hash="8" * 32,
            response_metadata=(),
            row_count=0,
            payload_uri=None,
            payload_retained=False,
            created_at=_RECEIPT + timedelta(days=1),
        )
    )
    snapshots.append(unretained)
    provider = FrozenHistoryProvider(
        _reader(snapshots, contents), frozen_at=_RECEIPT + timedelta(days=2)
    )
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids=_IDS,
            asset_class="stock",
            start="2014-10-13",
            end="2014-10-17",
            financial_datasets=("income_statement", "balance_sheet") if True else (),
        )
    )
    # 冻结完成；unretained 快照从未进入消费证据（I2 门对被消费者不弱化）。
    assert all(
        entry["snapshot_id"] != unretained.snapshot_id for entry in provider.sources
    )
    covered = provider.get_bars(
        BarQuery(
            instruments=("000001.SZ",),
            start="2014-10-13",
            end="2014-10-14",
            with_execution_state=True,
        )
    )
    assert covered.height == 2
    with pytest.raises(AppBuilderError, match="unknown stock status"):
        provider.get_bars(
            BarQuery(
                instruments=("000001.SZ",),
                start="2014-10-13",
                end="2014-10-17",
                with_execution_state=True,
            )
        )


@pytest.mark.parametrize("spill", [False, True])
def test_suspension_anchors_survive_chunking_and_spill(spill, tmp_path, monkeypatch):
    """停牌锚点在多块/落盘车道把 warmup 前行情追加进冻结帧（语义不变）。"""
    snapshots, contents = _halted_stock_catalog()
    monkeypatch.setattr(
        frozen_history_module, "_SPILL_CELL_THRESHOLD", 1 if spill else 10_000
    )
    current, old = _TICKERS[0], "900001.SZ"
    main = next(
        s
        for s in snapshots
        if s.dataset_id == "stock_daily" and s.request_start == "2014-10-13"
    )
    entry = contents[main.snapshot_id]
    contents[main.snapshot_id] = replace(
        entry,
        frame=pl.concat(
            [
                entry.frame,
                entry.frame.filter(pl.col("source_ticker") == current).with_columns(
                    pl.lit(old).alias("source_ticker"), pl.lit(99.0).alias("close")
                ),
            ]
        ),
    )
    scratch = tmp_path / "scratch" if spill else None
    provider = FrozenHistoryProvider(
        _reader(snapshots, contents),
        frozen_at=_RECEIPT + timedelta(seconds=3),
        scratch_root=scratch,
    )
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids=_IDS,
            asset_class="stock",
            start="2014-10-14",
            end="2014-10-17",
            financial_datasets=("income_statement", "balance_sheet") if False else (),
            alias_ticker_ids={old: _IDS[current]},
            primary_tickers=frozenset({current}),
        )
    )
    all_quotes = provider._frame_view("stock_daily").collect()
    assert isinstance(provider._frames["stock_daily"], pl.LazyFrame) == spill
    assert (
        all_quotes.select("instrument_id", "trade_date").n_unique() == all_quotes.height
    )
    assert all_quotes.filter(pl.col("instrument_id") == _IDS[current])[
        "close"
    ].unique().to_list() == [10.0]
    anchor_snapshot = next(s for s in snapshots if s.request_start == "2014-08-01")
    valuation = (
        provider._frame_view("stock_daily")
        .filter(pl.col("source_ticker") == "000003.SZ")
        .collect()
    )
    anchor_rows = valuation.filter(pl.col("trade_date") == date(2014, 8, 1))
    assert anchor_rows.height == 1
    assert anchor_rows["source_snapshot_id"].to_list() == [anchor_snapshot.snapshot_id]
    bars = provider.get_bars(
        BarQuery(
            instruments=("000003.SZ",),
            start="2014-10-14",
            end="2014-10-15",
            with_execution_state=True,
        )
    )
    assert bars["valuation_date"].to_list() == [date(2014, 8, 1)] * 2
    assert bars["source_snapshot_id"].to_list() == [anchor_snapshot.snapshot_id] * 2


@pytest.mark.parametrize(
    ("confirmed", "quote_code", "status_code"),
    [
        (False, "000003.SZ", "000003.SZ"),
        (True, "000003.SZ", "000003.SZ"),
        (True, "000003.SZ", "900003.SZ"),
        (True, "900003.SZ", "000003.SZ"),
        (False, "900003.SZ", "000003.SZ"),
    ],
)
def test_pre_window_halt_reference_cannot_become_a_quote_anchor(
    confirmed, quote_code, status_code
):
    snapshots, contents = _halted_stock_catalog()
    day = date(2014, 10, 9)
    placeholder = _bars([quote_code], [day], close=99.0).with_columns(
        pl.lit(0.0).alias(name) for name in ("open", "high", "low", "volume", "amount")
    )
    _snapshot(
        snapshots,
        contents,
        dataset="stock_daily",
        request_start=str(day),
        request_end=str(day),
        frame=placeholder,
        sequence=100,
    )
    status = placeholder.select("source_ticker", "trade_date").with_columns(
        pl.lit(status_code).alias("source_ticker"),
        pl.lit(confirmed).alias("is_suspended"),
        pl.lit("").alias("suspend_timing"),
        pl.lit(False).alias("is_st"),
        pl.lit("L").alias("list_status"),
    )
    _snapshot(
        snapshots,
        contents,
        dataset="stock_status",
        request_start=str(day),
        request_end=str(day),
        frame=status,
        sequence=101,
    )
    provider = FrozenHistoryProvider(
        _reader(snapshots, contents), frozen_at=_RECEIPT + timedelta(seconds=3)
    )
    request = HistoryFreezeRequest(
        ticker_ids=_IDS,
        asset_class="stock",
        start="2014-10-14",
        end="2014-10-17",
        alias_ticker_ids={"900003.SZ": _IDS["000003.SZ"]},
        primary_tickers=frozenset(_IDS),
    )
    if not confirmed:
        with pytest.raises(AppBuilderError, match="unconfirmed suspension anchor"):
            provider.freeze(request)
        return
    provider.freeze(request)
    bars = provider.get_bars(
        BarQuery(
            instruments=("000003.SZ",),
            start="2014-10-14",
            end="2014-10-15",
            with_execution_state=True,
        )
    )
    assert bars["valuation_date"].to_list() == [date(2014, 8, 1)] * 2
    assert bars["close"].to_list() == [9.0] * 2


def test_suspension_anchor_search_skips_empty_middle_span(tmp_path):
    """锚搜索跨过「请求窗覆盖但无行」的空段继续扩窗（票 local-041）。

    真实形态（000557）：主回补快照 request_start 早于留存边界、行全在其后
    （中间空段），锚在更早的独立窗快照（2010 回补）里——旧版把空段零行当
    no consumable 拒绝，阻断扩窗到更早锚快照。
    """
    snapshots, contents = _halted_stock_catalog()
    index = next(
        i
        for i, s in enumerate(snapshots)
        if s.dataset_id == "stock_daily" and s.request_start == "2014-10-13"
    )
    # 主快照改造成大窗稀疏形态：请求窗自 2012-07 起、行自冻结窗起（2014
    # 留存边界前全市场无行的等价物）。
    main = replace(snapshots[index], request_start="2012-07-25")
    snapshots[index] = main
    entry = contents[main.snapshot_id]
    contents[main.snapshot_id] = SnapshotContents(
        main,
        entry.previous_snapshot_id,
        entry.observed_at,
        entry.frame.filter(pl.col("trade_date") >= _DAYS[1]),
    )
    # 锚快照挪到主窗之前的独立窗（等价 2010 回补快照之于 2012 主窗）。
    anchor_index = next(
        i
        for i, s in enumerate(snapshots)
        if s.dataset_id == "stock_daily" and s.request_start == "2014-08-01"
    )
    old_anchor = snapshots.pop(anchor_index)
    anchor_frame = contents.pop(old_anchor.snapshot_id).frame
    _snapshot(
        snapshots,
        contents,
        dataset="stock_daily",
        request_start="2012-01-10",
        request_end="2012-01-10",
        frame=anchor_frame.with_columns(pl.lit(date(2012, 1, 10)).alias("trade_date")),
        sequence=2,
    )
    provider = FrozenHistoryProvider(
        _reader(snapshots, contents),
        frozen_at=_RECEIPT + timedelta(seconds=3),
        scratch_root=tmp_path / "scratch",
    )
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids=_IDS,
            asset_class="stock",
            start="2014-10-14",
            end="2014-10-17",
            financial_datasets=("income_statement", "balance_sheet") if False else (),
        )
    )
    valuation = (
        provider._frame_view("stock_daily")
        .filter(pl.col("source_ticker") == "000003.SZ")
        .collect()
    )
    anchor_rows = valuation.filter(pl.col("trade_date") == date(2012, 1, 10))
    assert anchor_rows.height == 1


def _drift_stock_catalog(
    *, mutate: str
) -> tuple[list[ProviderSnapshot], dict[str, SnapshotContents]]:
    """stock_daily 两窗遮蔽目录：晚观察的部分窗快照携带 schema 变体。

    mutate="column" 追加基线没有的列；mutate="dtype" 把 volume 改成 String
    dtype（列集不变）。候选序即插入序（fake reader 保序），基线 part 确定
    取自首个全窗快照——这正是要钉住的车道分叉点。
    """
    snapshots: list[ProviderSnapshot] = []
    contents: dict[str, SnapshotContents] = {}
    _snapshot(
        snapshots,
        contents,
        dataset="stock_daily",
        request_start="2014-10-13",
        request_end="2014-10-17",
        frame=_bars(),
        sequence=1,
    )
    partial = _bars(days=_DAYS[3:], close=12.0)
    if mutate == "column":
        partial = partial.with_columns(pl.lit("x").alias("extra_flag"))
    else:
        # 非数值字符串：str→float 严格 cast 必败（数值串会被静默转换）。
        partial = partial.with_columns(
            pl.lit("not-a-number").alias("volume").cast(pl.String)
        )
    _snapshot(
        snapshots,
        contents,
        dataset="stock_daily",
        request_start="2014-10-16",
        request_end="2014-10-17",
        frame=partial,
        created_at=_RECEIPT + timedelta(seconds=1),
        sequence=2,
    )
    _snapshot(
        snapshots,
        contents,
        dataset="adj_factor",
        request_start="2014-10-13",
        request_end="2014-10-17",
        frame=_bars()
        .select("source_ticker", "trade_date", "knowledge_date")
        .with_columns(pl.lit(1.0).alias("adj_factor")),
        sequence=3,
    )
    for index, day in enumerate(_DAYS):
        daily = pl.DataFrame(
            {"source_ticker": _TICKERS, "trade_date": [day] * len(_TICKERS)}
        )
        _snapshot(
            snapshots,
            contents,
            dataset="stock_status",
            request_start=day.isoformat(),
            request_end=day.isoformat(),
            frame=daily.with_columns(
                pl.lit(False).alias("is_suspended"),
                pl.lit("").alias("suspend_timing"),
                pl.lit(False).alias("is_st"),
                pl.lit("L").alias("list_status"),
            ),
            sequence=10 + index,
        )
        _snapshot(
            snapshots,
            contents,
            dataset="stock_limit",
            request_start=day.isoformat(),
            request_end=day.isoformat(),
            frame=daily.with_columns(
                pl.lit(11.0).alias("up_limit"), pl.lit(9.0).alias("down_limit")
            ),
            sequence=20 + index,
        )
    _snapshot(
        snapshots,
        contents,
        dataset="calendar",
        request_start="2014-10-13",
        request_end="2014-10-17",
        frame=pl.DataFrame({"trade_date": _DAYS}).with_columns(
            pl.lit(True).alias("is_open")
        ),
        sequence=30,
    )
    return snapshots, contents


def test_schema_drift_lanes_pin_intentional_divergence(tmp_path, monkeypatch):
    """新列漂移：内存车道 diagonal_relaxed 并集成功，落盘车道 fail-closed。

    这是已记录的有意分叉（票 local-002 正确性 F2）：同 schema 管线下不触
    发；钉住测试防止未来任一车道被无意改动。
    """
    snapshots, contents = _drift_stock_catalog(mutate="column")
    memory = FrozenHistoryProvider(
        _reader(snapshots, contents), frozen_at=_RECEIPT + timedelta(seconds=2)
    )
    memory.freeze(
        HistoryFreezeRequest(
            ticker_ids=_IDS, asset_class="stock", start="2014-10-13", end="2014-10-17"
        )
    )
    daily = _collect(memory._frames["stock_daily"])
    assert "extra_flag" in daily.columns
    assert daily["extra_flag"].null_count() == 3 * len(_TICKERS)

    spilled_snapshots, spilled_contents = _drift_stock_catalog(mutate="column")
    monkeypatch.setattr(frozen_history_module, "_SPILL_CELL_THRESHOLD", 1)
    spilled = FrozenHistoryProvider(
        _reader(spilled_snapshots, spilled_contents),
        frozen_at=_RECEIPT + timedelta(seconds=2),
        scratch_root=tmp_path / "scratch",
    )
    with pytest.raises(AppBuilderError, match="freeze spill schema drift"):
        spilled.freeze(
            HistoryFreezeRequest(
                ticker_ids=_IDS,
                asset_class="stock",
                start="2014-10-13",
                end="2014-10-17",
            )
        )


def test_spill_dtype_drift_raises_structured_error(tmp_path, monkeypatch):
    """dtype 漂移的落盘车道以 AppBuilderError 落地（不是逃逸的 polars 异常）。

    构建层 except (AppError, ...) 依赖这一点做 scratch 回收与失败证据落盘
    （票 local-002 正确性 F1）。
    """
    snapshots, contents = _drift_stock_catalog(mutate="dtype")
    monkeypatch.setattr(frozen_history_module, "_SPILL_CELL_THRESHOLD", 1)
    provider = FrozenHistoryProvider(
        _reader(snapshots, contents),
        frozen_at=_RECEIPT + timedelta(seconds=2),
        scratch_root=tmp_path / "scratch",
    )
    with pytest.raises(AppBuilderError, match="freeze spill schema"):
        provider.freeze(
            HistoryFreezeRequest(
                ticker_ids=_IDS,
                asset_class="stock",
                start="2014-10-13",
                end="2014-10-17",
            )
        )


def test_watermark_guard_is_baseline_relative(monkeypatch):
    """守卫按构造时基线的增长计数：进程既有峰值不误杀新冻结（F3）。"""

    def _fake_readings(*values: int):
        calls = iter(values)

        def read() -> int:
            value = next(calls, values[-1])
            return value

        return read

    snapshots, contents = _stock_catalog()
    # 6 GiB 进程既有峰值（构造前），冻结期间只再涨 0.5 GiB。
    monkeypatch.setattr(
        frozen_history_module,
        "peak_rss_bytes",
        _fake_readings(6 * 1024**3, 6 * 1024**3, int(6.5 * 1024**3)),
    )
    provider = FrozenHistoryProvider(
        _reader(snapshots, contents),
        frozen_at=_RECEIPT + timedelta(seconds=3),
        rss_budget_bytes=5 * 1024**3,
    )
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids=_IDS, asset_class="stock", start="2014-10-13", end="2014-10-17"
        )
    )  # 绝对峰值 6.5 GiB > 预算 5 GiB，但本冻结只长 0.5 GiB——必须放行。

    # 对照：低基线起步、冻结自身长 6 GiB——必须结构化拒绝。
    fresh_snapshots, fresh_contents = _stock_catalog()
    monkeypatch.setattr(
        frozen_history_module,
        "peak_rss_bytes",
        _fake_readings(0, 0, 6 * 1024**3),
    )
    strict = FrozenHistoryProvider(
        _reader(fresh_snapshots, fresh_contents),
        frozen_at=_RECEIPT + timedelta(seconds=3),
        rss_budget_bytes=5 * 1024**3,
    )
    with pytest.raises(AppBuilderError, match="freeze memory watermark exceeded"):
        strict.freeze(
            HistoryFreezeRequest(
                ticker_ids=_IDS,
                asset_class="stock",
                start="2014-10-13",
                end="2014-10-17",
            )
        )


def test_alias_scope_joins_old_code_status_and_dedups():
    """票 local-043 C2: 迁码别名扩市场 scope——旧码 status 行归并同 instrument.

    场景（源端实证）：status 对迁码史只回旧码（001914/302132 族）、limit
    同日双码并存；别名使旧码行入帧，双码日保留现码行（无 duplicate 守卫误炸）。
    """
    snapshots, contents = _stock_catalog()
    current, old = _TICKERS[0], "900001.SZ"
    day = _DAYS[2]
    # 10-15 的 status 快照行改键为旧码（源端 status 不 relabel 的形态）。
    for snapshot in snapshots:
        if (
            snapshot.dataset_id == "stock_status"
            and snapshot.request_start == day.isoformat()
        ):
            frame = contents[snapshot.snapshot_id].frame
            contents[snapshot.snapshot_id] = SnapshotContents(
                snapshot,
                contents[snapshot.snapshot_id].previous_snapshot_id,
                contents[snapshot.snapshot_id].observed_at,
                frame.with_columns(
                    pl.when(pl.col("source_ticker") == current)
                    .then(pl.lit(old))
                    .otherwise(pl.col("source_ticker"))
                    .alias("source_ticker")
                ),
            )
    # 同日 limit 替换快照内双码并存（对抗轴复核：双码须在单一被选快照内
    # 才真正命中去重路径，跨快照会被谱系二选一绕过）。
    limit_day = next(
        s
        for s in snapshots
        if s.dataset_id == "stock_limit" and s.request_start == day.isoformat()
    )
    original = contents[limit_day.snapshot_id].frame
    extra_row = original.filter(pl.col("source_ticker") == current).with_columns(
        pl.lit(old).alias("source_ticker")
    )
    dual_frame = pl.concat([original, extra_row], how="diagonal_relaxed")
    dual_snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id="stock_limit",
            source="tushare",
            request_start=day.isoformat(),
            request_end=day.isoformat(),
            schema_version="stock_limit.v1",
            checksum="e" * 32,
            canonical_asset=DataAssetRef("stock_limit", "market"),
            request_parameters_hash="f" * 32,
            response_metadata=(),
            row_count=dual_frame.height,
            payload_uri=f"limit-alias-{day.isoformat()}.parquet",
            payload_retained=True,
            created_at=_RECEIPT + timedelta(seconds=30),
        )
    )
    snapshots.append(dual_snapshot)
    contents[dual_snapshot.snapshot_id] = SnapshotContents(
        dual_snapshot, None, _RECEIPT + timedelta(seconds=30), dual_frame
    )
    provider = FrozenHistoryProvider(_reader(snapshots, contents), frozen_at=_RECEIPT)
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids=_IDS,
            asset_class="stock",
            start="2014-10-13",
            end="2014-10-17",
            alias_ticker_ids={old: _IDS[current]},
        )
    )
    bars = provider.get_bars(
        BarQuery(
            instruments=(current,),
            start="2014-10-13",
            end="2014-10-17",
            with_execution_state=True,
        )
    )
    assert bars.height == 5
    assert bars["trade_date"].n_unique() == 5
    # 双码日无重复行且 status 归并成功（未知状态门未炸）。
    assert bars.filter(pl.col("trade_date") == day)["limit_up"].to_list() == [11.0]


def test_alias_dedup_prefers_primary_code_when_member_is_old_code():
    """对抗轴 F2：起点早于迁码日时成员=旧码、别名=现码，去重仍保留现码行."""
    snapshots, contents = _stock_catalog()
    current, old = _TICKERS[0], "900001.SZ"
    day = _DAYS[2]
    limit_snapshot = next(
        s
        for s in snapshots
        if s.dataset_id == "stock_limit" and s.request_start == day.isoformat()
    )
    # 同日双码 limit 行取可分辨值：现码 11.0（原始帧）、旧码 99.0。
    base = contents[limit_snapshot.snapshot_id].frame
    extra = base.filter(pl.col("source_ticker") == current).with_columns(
        pl.lit(old).alias("source_ticker"), pl.lit(99.0).alias("up_limit")
    )
    merged = pl.concat([base, extra], how="diagonal_relaxed")
    dual_snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id="stock_limit",
            source="tushare",
            request_start=day.isoformat(),
            request_end=day.isoformat(),
            schema_version="stock_limit.v1",
            checksum="a" * 32,
            canonical_asset=DataAssetRef("stock_limit", "market"),
            request_parameters_hash="b" * 32,
            response_metadata=(),
            row_count=merged.height,
            payload_uri=f"limit-f2-{day.isoformat()}.parquet",
            payload_retained=True,
            created_at=_RECEIPT + timedelta(seconds=31),
        )
    )
    snapshots.append(dual_snapshot)
    contents[dual_snapshot.snapshot_id] = SnapshotContents(
        dual_snapshot, None, _RECEIPT + timedelta(seconds=31), merged
    )
    ids = dict(_IDS)
    ids[old] = ids[current]
    provider = FrozenHistoryProvider(_reader(snapshots, contents), frozen_at=_RECEIPT)
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids={old: _IDS[current]},
            asset_class="stock",
            start="2014-10-13",
            end="2014-10-17",
            alias_ticker_ids={current: _IDS[current]},
            primary_tickers=frozenset({current}),
        )
    )
    bars = provider.get_bars(
        BarQuery(
            instruments=(current,),
            start="2014-10-13",
            end="2014-10-17",
            with_execution_state=True,
        )
    )
    kept = bars.filter(pl.col("trade_date") == day)["limit_up"].to_list()
    assert kept == [11.0]


@pytest.mark.parametrize("post_exit", [False, True])
@pytest.mark.parametrize("spill", [False, True])
def test_alias_trade_cannot_hide_behind_a_halt_placeholder(
    tmp_path, monkeypatch, spill, post_exit
):
    current, old = _TICKERS[0], "900001.SZ"
    day = _DAYS[1]  # The retained status already marks this date suspended.
    snapshots, contents = _stock_catalog()
    placeholder = _bars([current], [day]).with_columns(
        pl.lit(0.0).alias(name) for name in ("open", "high", "low", "volume", "amount")
    )
    _snapshot(
        snapshots,
        contents,
        dataset="stock_daily",
        request_start=day.isoformat(),
        request_end=day.isoformat(),
        frame=pl.concat([placeholder, _bars([old], [day])]),
        created_at=_RECEIPT + timedelta(minutes=1),
        sequence=260,
    )
    if spill:
        monkeypatch.setattr(frozen_history_module, "_SPILL_CELL_THRESHOLD", 1)
    provider = FrozenHistoryProvider(
        _reader(snapshots, contents),
        frozen_at=_RECEIPT + timedelta(minutes=2),
        scratch_root=tmp_path,
    )
    provider.roster = [
        {
            "instrument_id": int(_IDS[current]),
            "delist_date": day.isoformat() if post_exit else None,
            "source_ticker": current,
            "asset_class": "stock",
        }
    ]
    request = HistoryFreezeRequest(
        ticker_ids={current: _IDS[current]},
        asset_class="stock",
        start=_DAYS[0].isoformat(),
        end=day.isoformat(),
        alias_ticker_ids={old: _IDS[current]},
        primary_tickers=frozenset({current}),
    )
    if post_exit:
        with pytest.raises(AppBuilderError, match=rf"quoted after exit: {old} {day}"):
            provider.freeze(request)
        return
    provider.freeze(request)
    actual = (
        provider._frame_view("stock_daily")
        .filter(pl.col("trade_date") == day)
        .collect()
    )
    assert actual.select("source_ticker", "volume").rows() == [(old, 1000.0)]
