"""Unit tests for Stage A1 Batch A1D runtime caches, SQLite pool & backup."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

import polars as pl
import pytest
from ditto_data.config.intraday_cache import IntradayCacheSettings
from ditto_data.intraday_cache.ephemeral_live import EphemeralLiveStore
from ditto_data.intraday_cache.protocols import (
    LiveAuctionData,
    LiveBatchQuote,
    LiveFullQuote,
    LiveMarketStat,
    LiveVolumeComparison,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.state.control_store import (
    CustomFactorInput,
    StateControlStore,
    workstation_research_state_for_root,
)
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_backup import backup_database
from ditto_platform.foundation.storage.workstation_backup import (
    DEFAULT_CORE_DBS,
    WorkstationBackupError,
    WorkstationBackupService,
)

_CST = ZoneInfo("Asia/Shanghai")


class _FakeUsage(NamedTuple):
    total: int
    used: int
    free: int


class _StubLiveSource:
    def __init__(self) -> None:
        self.auction_calls = 0

    def fetch_batch_quotes(self, symbols: Sequence[str]) -> dict[str, LiveBatchQuote]:
        return {
            sym: LiveBatchQuote(
                symbol=sym,
                last_price=10.0,
                pre_close=9.9,
                open_price=10.0,
                high_price=10.2,
                low_price=9.8,
                change_pct=1.01,
                volume_shares=1000.0,
                amount_cny=10000.0,
                inside_dish_shares=400.0,
                outer_disc_shares=600.0,
                fetched_at=datetime(2026, 6, 1, 10, 0, tzinfo=_CST),
            )
            for sym in symbols
        }

    def fetch_full_quotes(self, symbols: Sequence[str]) -> dict[str, LiveFullQuote]:
        return {}

    def fetch_auction_data(
        self,
        symbol: str,
        *,
        trade_date: date | None = None,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> LiveAuctionData:
        self.auction_calls += 1
        return LiveAuctionData(
            symbol=symbol,
            trade_date=trade_date or date(2026, 6, 1),
            pre_close=ref_price or 10.0,
            open_price=10.1,
            open_volume_shares=5000.0,
            open_amount_cny=50500.0,
            open_change_pct=1.0,
            series=(),
            scale_normalized=1.0,
            frozen=True,
            fetched_at=datetime(2026, 6, 1, 9, 25, tzinfo=_CST),
        )

    def fetch_market_stat(self) -> LiveMarketStat:
        raise NotImplementedError

    def fetch_volume_comparison(self, symbol: str) -> LiveVolumeComparison:
        raise NotImplementedError

    def fetch_suspended_codes(self) -> frozenset[str]:
        return frozenset()

    def fetch_st_codes(self) -> frozenset[str]:
        return frozenset()


def test_lake_hot_cache_enforces_lru_byte_budget_and_evicts_oldest(
    tmp_path: Path,
) -> None:
    store = StateControlStore(tmp_path / "state")
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, control_store=store)
    reader = LakePartitionReader(lake_root=lake_root)

    for year in (2023, 2024, 2025):
        n = 400
        frame = pl.DataFrame(
            {
                "instrument_id": list(range(1, n + 1)),
                "trade_date": [date(year, 1, 2)] * n,
                "ticker": [f"{i:06d}.SZ" for i in range(1, n + 1)],
                "board": ["main"] * n,
                "open": [10.0] * n,
                "high": [10.5] * n,
                "low": [9.5] * n,
                "close": [10.2] * n,
                "pre_close": [10.0] * n,
                "volume": [1000.0] * n,
                "amount": [10000.0] * n,
                "adj_factor": [1.0] * n,
                "up_limit": [11.0] * n,
                "down_limit": [9.0] * n,
                "limit_rule": ["10%"] * n,
                "is_suspended": [False] * n,
                "is_st": [False] * n,
                "is_limit_up": [False] * n,
                "is_limit_down": [False] * n,
                "is_one_word_limit": [False] * n,
                "adj_status": ["OK"] * n,
                "source": ["test"] * n,
            }
        )
        writer.write_partition(
            "eq_bars_daily",
            frame,
            partition_key=str(year),
            source="test",
        )

    single_part_bytes = int(
        reader.read_partition("eq_bars_daily", "2023").estimated_size()
    )
    # Allow ~1.5 partitions in RAM so requesting year 2025 evicts LRU 2023.
    budget = int(single_part_bytes * 1.5)
    cache = LakeHotCache(reader=reader, control_store=store, max_memory_bytes=budget)

    df_2023 = cache.get_dataset("eq_bars_daily", years=(2023,))
    assert df_2023.height == 400
    assert cache.resident_bytes() <= budget

    df_2024 = cache.get_dataset("eq_bars_daily", years=(2024,))
    assert df_2024.height == 400
    assert cache.resident_bytes() <= budget

    df_2025 = cache.get_dataset("eq_bars_daily", years=(2025,))
    assert df_2025.height == 400
    assert cache.resident_bytes() <= budget
    # Only the most recent partition(s) fitting in budget remain cached.
    assert len(cache._lru) == 1
    assert ("eq_bars_daily", "2025") in cache._lru


def test_ephemeral_live_store_sweeps_prior_day_auctions_and_expired_quotes(
    tmp_path: Path,
) -> None:
    now_mono = [100.0]
    now_cst = [datetime(2026, 6, 1, 9, 31, tzinfo=_CST)]
    source = _StubLiveSource()
    store = EphemeralLiveStore(
        settings=IntradayCacheSettings(cache_dir=tmp_path),
        source=source,
        monotonic_clock=lambda: now_mono[0],
        cst_clock=lambda: now_cst[0],
    )

    store.get_batch_quotes(["000001.SZ"])
    auc = store.get_auction_data("000001.SZ")
    assert auc is not None
    assert ("000001.SZ", date(2026, 6, 1)) in store._auctions

    # Advance to next trading day + past TTL -> evicts quote & prior-day auction.
    now_mono[0] = 200.0
    now_cst[0] = datetime(2026, 6, 2, 9, 25, tzinfo=_CST)
    removed = store.sweep_expired()
    assert removed >= 2
    assert store._batch_quotes == {}
    assert ("000001.SZ", date(2026, 6, 1)) not in store._auctions


def test_state_control_store_caches_trading_calendar_and_invalidates_on_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = StateControlStore(tmp_path)
    store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 6, 1), True),
            (date(2026, 6, 2), False),
            (date(2026, 6, 3), True),
            (date(2026, 6, 4), True),
        ],
    )

    connect_count = 0
    orig_connect = store._connect_reference

    def _counting_connect(*, readonly: bool = False):
        nonlocal connect_count
        connect_count += 1
        return orig_connect(readonly=readonly)

    monkeypatch.setattr(store, "_connect_reference", _counting_connect)

    # First read populates the in-memory snapshot (1 SQLite connect).
    for _ in range(50):
        assert store.is_trading_day(date(2026, 6, 1)) is True
        assert store.is_trading_day(date(2026, 6, 2)) is False
        assert store.next_trading_day(date(2026, 6, 1)) == date(2026, 6, 3)
        assert store.on_or_next_trading_day(date(2026, 6, 2)) == date(2026, 6, 3)
        assert store.prev_trading_day(date(2026, 6, 3)) == date(2026, 6, 1)
        assert store.offset_trading_days(date(2026, 6, 1), 2) == date(2026, 6, 4)
        assert store.calendar_bounds() == (date(2026, 6, 1), date(2026, 6, 4))
        assert store.list_trading_days(date(2026, 6, 1), date(2026, 6, 4)) == [
            date(2026, 6, 1),
            date(2026, 6, 3),
            date(2026, 6, 4),
        ]
        # Shared CN exchange fallback (SZSE -> SSE) also served from cache.
        assert store.is_trading_day(date(2026, 6, 1), exchange="SZSE") is True

    assert connect_count == 1

    # In-process write invalidates cache immediately.
    store.upsert_trading_calendar("SSE", [(date(2026, 6, 5), True)])
    assert store.calendar_bounds() == (date(2026, 6, 1), date(2026, 6, 5))

    # External SQLite WAL write from another connection also invalidates cache.
    with sqlite3.connect(store.reference_db_path) as ext:
        ext.execute(
            """
            INSERT INTO trading_calendar (
                exchange, trade_date, is_open, session_ordinal,
                prev_open_date, next_open_date
            ) VALUES ('SSE', '2026-06-08', 1, 5, '2026-06-05', NULL)
            """
        )
        ext.commit()
    assert store.calendar_bounds() == (date(2026, 6, 1), date(2026, 6, 8))


def test_sqlite_pool_busy_timeout_15s_and_close_all_generation_recycle(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "pool.sqlite"
    pool = SQLitePool(str(db_path))
    try:
        conn1 = pool.get_connection()
        timeout_ms = conn1.execute("PRAGMA busy_timeout").fetchone()[0]
        assert timeout_ms == 15000

        pool.close_all()
        conn2 = pool.get_connection()
        assert conn2 is not conn1
        assert tuple(conn2.execute("SELECT 1").fetchone()) == (1,)
    finally:
        pool.close_all()


def test_backup_database_succeeds_without_toctou_under_concurrent_wal_writer(
    tmp_path: Path,
) -> None:
    src = tmp_path / "live.sqlite"
    with sqlite3.connect(src) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE ticks (id INTEGER PRIMARY KEY, v INTEGER)")
        conn.executemany("INSERT INTO ticks (v) VALUES (?)", [(i,) for i in range(500)])
        conn.commit()

    stop = threading.Event()
    errors: list[Exception] = []

    def _writer() -> None:
        conn = sqlite3.connect(src, timeout=30.0)
        try:
            conn.execute("PRAGMA busy_timeout = 15000")
            idx = 1000
            while not stop.is_set():
                conn.execute("INSERT INTO ticks (v) VALUES (?)", (idx,))
                conn.commit()
                idx += 1
                time.sleep(0.001)
        except Exception as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)
        finally:
            conn.close()

    t = threading.Thread(target=_writer, daemon=True)
    t.start()
    try:
        for attempt in range(5):
            dst = tmp_path / f"snap_{attempt}.sqlite"
            report = backup_database(src, dst)
            assert report.integrity_check == "ok"
            assert report.table_row_counts["ticks"] >= 500
    finally:
        stop.set()
        t.join(timeout=5.0)

    assert not errors


def test_workstation_backup_core_defaults_to_the_ledger_and_requires_trading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert DEFAULT_CORE_DBS == ("workstation", "reference")
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)

    # core backs up RPO=0 workstation + reference; lake_catalog is rebuildable.
    for rel in ("workstation/workstation.sqlite", "reference/reference.sqlite"):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(p) as conn:
            conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
            conn.commit()

    svc = WorkstationBackupService(
        tmp_path,
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    receipt = svc.backup(profile="core")
    assert receipt.status == "completed"
    assert receipt.included_dbs == ("workstation", "reference")

    # Explicitly requesting missing lake_catalog must fail closed.
    with pytest.raises(WorkstationBackupError, match="lake_catalog"):
        svc.backup(profile="core", dbs=["workstation", "lake_catalog"])

    # Removing workstation.sqlite must fail closed even on default core profile.
    (tmp_path / "workstation" / "workstation.sqlite").unlink()
    with pytest.raises(WorkstationBackupError, match="workstation"):
        svc.backup(profile="core")


def test_calendar_cache_does_not_stamp_stale_snapshot_on_concurrent_wal_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent external WAL commit during snapshot load must not be stamped stale."""
    store = StateControlStore(tmp_path)
    store.upsert_trading_calendar("SSE", [(date(2026, 6, 1), True)])
    orig_connect = store._connect_reference
    injected = False

    class _InjectOnExit:
        def __init__(self, cm):
            self._cm = cm

        def __enter__(self):
            return self._cm.__enter__()

        def __exit__(self, exc_type, exc, tb):
            nonlocal injected
            res = self._cm.__exit__(exc_type, exc, tb)
            if not injected:
                injected = True
                with sqlite3.connect(store.reference_db_path) as ext:
                    ext.execute(
                        """
                        INSERT INTO trading_calendar (
                            exchange, trade_date, is_open, session_ordinal,
                            prev_open_date, next_open_date
                        ) VALUES ('SSE', '2026-06-09', 1, 2, '2026-06-01', NULL)
                        """
                    )
                    ext.commit()
            return res

    def _racy_connect(*, readonly: bool = False):
        return _InjectOnExit(orig_connect(readonly=readonly))

    monkeypatch.setattr(store, "_connect_reference", _racy_connect)

    # First read returns pre-commit snapshot, detects sig_after != sig_before,
    # and leaves _calendar_cache_sig invalidated so the next read reloads.
    assert store.is_trading_day(date(2026, 6, 1)) is True
    assert store._calendar_cache_sig is None
    assert store.is_trading_day(date(2026, 6, 9)) is True


def test_upsert_custom_factor_explicit_id_and_sibling_name_conflict_raises(
    tmp_path: Path,
) -> None:
    """Explicit factor_id updates in place and rejects colliding with sibling name."""
    store = workstation_research_state_for_root(tmp_path)
    fa = store.upsert_custom_factor(
        CustomFactorInput(
            name="alpha_a",
            expression="cs_zscore(eq.close)",
            asset_class="stock",
            category="momentum",
        )
    )
    fb = store.upsert_custom_factor(
        CustomFactorInput(
            name="alpha_b",
            expression="cs_rank(eq.volume)",
            asset_class="stock",
            category="liquidity",
        )
    )

    renamed = store.upsert_custom_factor(
        CustomFactorInput(
            factor_id=fa.factor_id,
            name="alpha_a_v2",
            expression="cs_zscore(eq.adj_close)",
            asset_class="stock",
            category="momentum",
        )
    )
    assert renamed.factor_id == fa.factor_id
    assert renamed.name == "alpha_a_v2"

    with pytest.raises(ValueError, match="already exists"):
        store.upsert_custom_factor(
            CustomFactorInput(
                factor_id=fa.factor_id,
                name="alpha_b",
                expression="cs_zscore(eq.close)",
                asset_class="stock",
                category="momentum",
            )
        )
    # Sibling alpha_b and renamed alpha_a_v2 remain untouched.
    by_id = {row.factor_id: row for row in store.list_custom_factors()}
    assert by_id[fa.factor_id].name == "alpha_a_v2"
    assert by_id[fb.factor_id].name == "alpha_b"
