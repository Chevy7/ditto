"""Regression tests for Phase G5D correctness and edge-case invariants."""

from __future__ import annotations

import errno
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_application.processes.maintenance.data_architecture_migration import (
    DataArchitectureMigrationError,
    WorkstationMigrationHooks,
    execute_data_architecture_migration,
)
from ditto_apps.registry.storage_migration_v2 import (
    migrate_workstation_db_to_v7,
    record_workstation_maintenance_marker_on_path,
)
from ditto_data.lake.holder_trade import classify_holder_trade_stage
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_portfolio.account_ledger import AccountEventType

from .test_data_architecture_migration_g5d_integration import (
    _seed_full_legacy_sandbox,
    _seed_workstation_v6,
    _write_pq,
)

pytestmark = [pytest.mark.integration]

_WS_HOOKS = WorkstationMigrationHooks(
    migrate_to_v7=migrate_workstation_db_to_v7,
    record_marker=record_workstation_maintenance_marker_on_path,
)


_G5D_MIGRATED_DATASETS: frozenset[str] = frozenset(LAKE_DATASET_SPECS.keys()) - {
    "crypto_bar_daily",
    "fut_global_bar_daily",
    "fut_cn_bar_daily",
    "cb_bar_daily",
    "rate_exchange_repo_daily",
}


def test_operational_dq_anomaly_keys_preserve_idempotent_noop_and_34_datasets(
    tmp_path: Path,
) -> None:
    """Non-lake dq_anomaly keys ('eod_signal', 'instrument_master') must stay NOOP."""
    state_root = tmp_path / "state_ops_dq"
    _seed_full_legacy_sandbox(state_root)
    cat_db = state_root / "catalog" / "lake_catalog.sqlite"
    with closing(sqlite3.connect(str(cat_db))) as conn:
        now_z = "2026-06-01T08:00:00Z"
        conn.executemany(
            """
            INSERT INTO dq_anomalies (
                dataset_key, trade_date, instrument_id, ts_code, severity,
                rule_code, reason, disposition, detected_at
            ) VALUES (?, '2025-01-06', NULL, NULL, 'L3_DEGRADE_WITH_BADGE',
                      'OPS_NOTE', 'operational entry', 'resolved', ?)
            """,
            [("eod_signal", now_z), ("instrument_master", now_z)],
        )
        conn.commit()

    first = execute_data_architecture_migration(
        state_root, workstation_hooks=_WS_HOOKS, min_free_bytes=1
    )
    assert first.status == "MIGRATED"
    assert first.doctor_ok is True

    second = execute_data_architecture_migration(
        state_root, workstation_hooks=_WS_HOOKS, min_free_bytes=1
    )
    assert second.status == "NOOP_ALREADY_MIGRATED"

    reader = LakePartitionReader(state_root / "lake")
    present = {ds for ds in LAKE_DATASET_SPECS if reader.list_partitions(ds)}
    assert present == _G5D_MIGRATED_DATASETS


def test_mixed_canonical_lake_with_pending_workstation_preserves_all_34_datasets(
    tmp_path: Path,
) -> None:
    """Already-34-table lake + pending v6 workstation/stale lock must preserve lake."""
    state_root = tmp_path / "state_mixed"
    _seed_full_legacy_sandbox(state_root)

    first = execute_data_architecture_migration(
        state_root, workstation_hooks=_WS_HOOKS, min_free_bytes=1
    )
    assert first.status == "MIGRATED"

    # Simulate mixed state: lake is already 34-table, but workstation is still v6
    # and a retired lock file remains.
    ws_db = state_root / "workstation" / "workstation.sqlite"
    ws_db.unlink()
    _seed_workstation_v6(ws_db)
    stale_lock = state_root / "runtime" / "locks" / "lake_write_eq_bars_daily_2025.lock"
    stale_lock.write_text("", encoding="utf-8")

    second = execute_data_architecture_migration(
        state_root, workstation_hooks=_WS_HOOKS, min_free_bytes=1
    )
    assert second.status == "MIGRATED"
    assert second.doctor_ok is True
    assert not stale_lock.exists()

    reader = LakePartitionReader(state_root / "lake")
    present = {ds for ds in LAKE_DATASET_SPECS if reader.list_partitions(ds)}
    assert present == _G5D_MIGRATED_DATASETS
    with closing(sqlite3.connect(str(ws_db))) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 8


def test_coexisting_legacy_and_canonical_lake_fails_closed(tmp_path: Path) -> None:
    """Simultaneous legacy-only + canonical-distinct Parquet files must fail closed."""
    state_root = tmp_path / "state_conflict"
    _seed_full_legacy_sandbox(state_root)
    # Plant a canonical non-same-path eq_bar_daily alongside legacy eq_bars_daily
    _write_pq(
        state_root / "lake" / "eq" / "bar_daily" / "2025.parquet",
        pl.DataFrame({"instrument_id": [1], "trade_date": [date(2025, 1, 6)]}),
    )
    with pytest.raises(DataArchitectureMigrationError, match="Mixed legacy 27-table"):
        execute_data_architecture_migration(
            state_root, workstation_hooks=_WS_HOOKS, min_free_bytes=1
        )


def test_etf_nav_pit_shift_etf_profile_backfill_and_null_split_conservation(
    tmp_path: Path,
) -> None:
    """Verify ETF NAV strict-after-publication shift, ETF profile backfill, NULLs."""
    state_root = tmp_path / "state_pit_nulls"
    _seed_full_legacy_sandbox(state_root)
    lake_root = state_root / "lake"
    ref_db = state_root / "reference" / "reference.sqlite"

    # Add QDII ETF (instrument_id=4) with NULL v2 profile cols
    with closing(sqlite3.connect(str(ref_db))) as conn:
        conn.execute(
            """
            INSERT INTO instrument_master (
                instrument_id, ts_code, ticker, name, asset_class, exchange,
                board, list_date, delist_date, is_active, etf_category,
                settlement_cycle, price_limit_rate, nav_lag_days, updated_at
            ) VALUES (
                4, '513100.SH', '513100', '纳指ETF', 'etf', 'SSE',
                NULL, '2013-05-15', NULL, 1, NULL, NULL, NULL, NULL,
                '2026-06-01T00:00:00Z'
            )
            """
        )
        conn.commit()

    d1 = date(2025, 1, 6)  # Monday
    d2 = date(2025, 1, 7)  # Tuesday
    d3 = date(2025, 1, 8)  # Wednesday

    # ETF legacy rows carry legacy nav_available_date (= publication date):
    # domestic 510300.SH publishes evening of d1 -> available_date must be d2
    # QDII 513100.SH publishes d2 -> available_date must be d3
    _write_pq(
        lake_root / "etf/bars_nav_daily/2025.parquet",
        pl.DataFrame(
            {
                "instrument_id": [3, 4],
                "ticker": ["510300.SH", "513100.SH"],
                "trade_date": [d1, d1],
                "etf_category": ["cn_equity", "qdii"],
                "settlement_cycle": [1, 0],
                "price_limit_rate": [0.10, 0.10],
                "open": [3.80, 1.50],
                "high": [3.85, 1.52],
                "low": [3.79, 1.49],
                "close": [3.83, 1.51],
                "pre_close": [3.80, 1.50],
                "volume": [5e7, 2e7],
                "amount": [1.9e8, 3e7],
                "adj_factor": [1.0, 1.0],
                "up_limit": [4.18, 1.65],
                "down_limit": [3.42, 1.35],
                "limit_rule": ["etf_10", "etf_10"],
                "limit_source": ["derived", "derived"],
                "adj_status": ["OK", "OK"],
                "unit_nav": [3.829, 1.505],
                "accum_nav": [4.512, 2.100],
                "nav_available_date": [d1, d2],
                "fund_shares": [2.5e10, 8.0e9],
                "share_as_of_date": [d1, d1],
                "source": ["tushare", "tushare"],
            }
        ),
    )

    # Plant NULL nullable split columns in idx_bars_daily, macro_cn, mkt_fx_commodity
    _write_pq(
        lake_root / "idx/bars_daily/2025.parquet",
        pl.DataFrame(
            {
                "index_code": ["000300.SH", "000905.SH", "SPX"],
                "market": ["CN", None, "GLOBAL"],
                "trade_date": [d1, d1, d1],
                "open": [3800.0, 5600.0, 5900.0],
                "high": [3850.0, 5650.0, 5950.0],
                "low": [3790.0, 5580.0, 5880.0],
                "close": [3830.0, 5620.0, 5930.0],
                "pre_close": [3805.0, 5600.0, 5890.0],
                "volume": [1.2e10, 8.0e9, 1.0e9],
                "amount": [2.5e11, 1.5e11, 0.0],
                "change_rate": [0.0066, 0.0036, 0.0068],
                "source": ["tushare", "tushare", "tushare"],
            }
        ),
    )
    _write_pq(
        lake_root / "macro/cn_indicators_pit.parquet",
        pl.DataFrame(
            {
                "indicator_code": ["CN_BOND_YIELD_10Y", "SHIBOR_ON"],
                "obs_date": [d1, d1],
                "available_date": [d1, d1],
                "value": [0.0165, 0.0150],
                "frequency": ["daily", "daily"],
                "unit": ["ratio", "ratio"],
                "source": ["eastmoney", None],
            }
        ),
    )
    _write_pq(
        lake_root / "mkt/fx_commodity_bars_daily/2025.parquet",
        pl.DataFrame(
            {
                "symbol": ["USDCNH", "EURUSD", "XAUUSD"],
                "category": ["fx", None, "commodity"],
                "trade_date": [d1, d1, d1],
                "open": [7.31, 1.04, 2640.0],
                "high": [7.34, 1.05, 2660.0],
                "low": [7.30, 1.03, 2635.0],
                "close": [7.33, 1.045, 2655.0],
                "pre_close": [7.31, 1.04, 2642.0],
                "change_rate": [0.0027, 0.0048, 0.0049],
                "source": ["akshare", "akshare", "akshare"],
            }
        ),
    )

    report = execute_data_architecture_migration(
        state_root, workstation_hooks=_WS_HOOKS, min_free_bytes=1
    )
    assert report.status == "MIGRATED"
    assert report.reference_enrichment["etf_profiles_backfilled"] >= 1

    # ETF NAV strict > publication date (domestic d1->d2, QDII d2->d3)
    etf_nav = pl.read_parquet(lake_root / "etf/nav_daily/2025.parquet").sort(
        "instrument_id"
    )
    assert etf_nav["available_date"].to_list() == [d2, d3]
    assert etf_nav["share_available_date"].to_list() == [d2, d2]

    # ETF profile backfilled from local Parquet for NULL v2 ETF
    with closing(sqlite3.connect(str(ref_db))) as conn:
        row = conn.execute(
            "SELECT etf_category, settlement_days, price_limit_rate, nav_lag_days "
            "FROM etf_profile WHERE instrument_id = 4"
        ).fetchone()
        assert row == ("qdii", 0, 0.10, 1)

    # Zero row drops on NULL split columns
    assert pl.read_parquet(lake_root / "idx/bar_daily/2025.parquet").height == 2
    assert pl.read_parquet(lake_root / "idx/global_bar_daily/2025.parquet").height == 1
    assert (
        pl.read_parquet(lake_root / "macro/cn_indicator_vintages.parquet").height == 1
    )
    assert pl.read_parquet(lake_root / "rate/cn_yield_daily.parquet").height == 1
    assert pl.read_parquet(lake_root / "fx/bar_daily/2025.parquet").height == 2
    assert (
        pl.read_parquet(lake_root / "commodity/spot_bar_daily/2025.parquet").height == 1
    )


def test_insider_stage_weekend_fin_parity_margin_false_and_sw_taxonomy_isolation(
    tmp_path: Path,
) -> None:
    """Verify insider stage preservation, weekend fin parity, margin False, SW tax."""
    state_root = tmp_path / "state_semantics"
    _seed_full_legacy_sandbox(state_root)
    lake_root = state_root / "lake"

    sat = date(2025, 1, 4)
    mon = date(2025, 1, 6)
    tue = date(2025, 1, 7)
    wed = date(2025, 1, 8)

    # 1. Insider trade with Chinese disclosure_stage='减持计划' and close_date==ann_date
    _write_pq(
        lake_root / "corp/insider_trade_events.parquet",
        pl.DataFrame(
            {
                "instrument_id": [2],
                "ann_date": [mon],
                "holder_name": ["Senior Exec"],
                "holder_type": ["P"],
                "trade_direction": ["decrease"],
                "change_shares": [50_000.0],
                "change_ratio": [0.0001],
                "post_trade_shares": [150_000.0],
                "post_trade_holding_ratio": [0.0003],
                "avg_price": [11.2],
                "close_date": [mon],
                "disclosure_stage": ["减持计划"],
            }
        ),
    )

    # 2. Paired weekend-to-Monday initial filing (update_flag=0, first_ann=Sat, ann=Mon)
    _write_pq(
        lake_root / "fin/statements_pit/2025.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["600519.SH"],
                "period_end_date": [date(2024, 12, 31)],
                "first_ann_date": [sat],
                "ann_date": [mon],
                "available_date": [mon],
                "statement_type": ["income"],
                "report_type": [1],
                "update_flag": [0],
                "total_revenue": [1.5e11],
                "net_profit_parent": [7.5e10],
                "total_assets": [3.0e11],
                "total_liabilities": [6.0e10],
                "parent_equity": [2.3e11],
                "operating_cash_flow": [6.5e10],
                "source": ["tushare"],
            }
        ),
    )
    (lake_root / "fin/statements_pit/2024.parquet").unlink()
    _write_pq(
        lake_root / "fin/metrics_ttm.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["600519.SH"],
                "period_end_date": [date(2024, 12, 31)],
                "first_ann_date": [sat],
                "ann_date": [mon],
                "available_date": [mon],
                "revenue_q": [4.0e10],
                "net_profit_q": [2.0e10],
                "revenue_ttm": [1.5e11],
                "net_profit_ttm": [7.5e10],
                "deducted_net_profit_ttm": [7.4e10],
                "roe_q": [0.09],
                "fcff_ttm": [7.0e10],
                "gross_margin": [0.91],
            }
        ),
    )

    # 3. Margin daily with explicit is_margin_eligible=False + residual balance on D2
    _write_pq(
        lake_root / "eq/margin_daily/2025.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 2],
                "trade_date": [mon, tue, tue],
                "margin_buy_balance": [1.0e9, 8.0e8, 5.0e8],
                "margin_buy_amount": [5.0e7, 0.0, 2.0e7],
                "short_sell_balance": [1.0e7, 0.0, 5.0e6],
                "short_sell_volume": [6000.0, 0.0, 3000.0],
                "is_margin_eligible": [True, False, True],
            }
        ),
    )

    report = execute_data_architecture_migration(
        state_root, workstation_hooks=_WS_HOOKS, min_free_bytes=1
    )
    assert report.status == "MIGRATED"

    # Insider reduction plan preserved as 'plan'
    insider = pl.read_parquet(lake_root / "corp/insider_trade_events.parquet")
    classified = classify_holder_trade_stage(insider)
    assert classified["trade_stage"].to_list() == ["plan"]

    # Weekend initial filing parity: both statement & metric available_date == Mon
    stmt = pl.read_parquet(lake_root / "fin/statement_vintages/2025.parquet")
    metric = pl.read_parquet(lake_root / "fin/metric_vintages.parquet")
    assert stmt["available_date"].to_list() == [mon]
    assert metric["available_date"].to_list() == [mon]

    # Margin explicit False closes stock 1's eligible interval on wed (next_open(tue))
    margin_iv = pl.read_parquet(
        lake_root / "ref/margin_eligibility_intervals.parquet"
    ).filter(pl.col("instrument_id") == 1)
    assert margin_iv.sort("effective_from")["is_margin_buy_eligible"].to_list() == [
        True,
        False,
    ]
    assert margin_iv.sort("effective_from")["effective_from"].to_list() == [tue, wed]

    # SW taxonomy_sector isolation: sw_2014 vs sw_2021 codes must not cross-pollute
    ref_db = state_root / "reference" / "reference.sqlite"
    with closing(sqlite3.connect(str(ref_db))) as conn:
        sw14 = {
            str(r[0])
            for r in conn.execute(
                "SELECT sector_code FROM taxonomy_sector WHERE taxonomy = 'sw_2014'"
            ).fetchall()
        }
        sw21 = {
            str(r[0])
            for r in conn.execute(
                "SELECT sector_code FROM taxonomy_sector WHERE taxonomy = 'sw_2021'"
            ).fetchall()
        }
        assert "801123.SI" in sw14
        assert "801125.SI" not in sw14
        assert "801125.SI" in sw21
        assert "801123.SI" not in sw21


def test_rollback_preserves_uncheckpointed_sqlite_wal_commits(
    tmp_path: Path,
) -> None:
    """WAL-only RPO=0 ledger commits must survive post-swap rollback intact."""
    state_root = tmp_path / "state_wal_rollback"
    _seed_full_legacy_sandbox(state_root)
    ws_db = state_root / "workstation" / "workstation.sqlite"

    # Keep an active reader connection while committing a new ledger_event with
    # wal_autocheckpoint=0 so the commit resides strictly in workstation.sqlite-wal.
    wal_payload = json.dumps(
        {
            "event_id": "ev-wal-only",
            "account_id": "manual-1",
            "event_type": AccountEventType.BUY.value,
            "trade_date": "2025-01-07",
            "created_at": "2026-06-01T09:00:00Z",
            "idempotency_key": "k-wal-1",
            "instrument_id": 1,
            "ts_code": "600519.SH",
            "shares": 200,
            "price": "1510.00",
        },
        sort_keys=True,
    )
    wal_hash = hashlib.sha256(wal_payload.encode("utf-8")).hexdigest()
    conn_w = sqlite3.connect(str(ws_db))
    conn_w.execute("PRAGMA journal_mode = WAL")
    conn_w.execute("PRAGMA wal_autocheckpoint = 0")
    conn_r = sqlite3.connect(str(ws_db))
    conn_r.execute("BEGIN")
    conn_r.execute("SELECT COUNT(*) FROM ledger_events").fetchone()
    conn_w.execute(
        """
        INSERT INTO ledger_events (
            event_id, account_id, idempotency_key, event_hash, payload_json
        ) VALUES ('ev-wal-only', 'manual-1', 'k-wal-1', ?, ?)
        """,
        (wal_hash, wal_payload),
    )
    conn_w.commit()
    # Close writer while reader holds WAL snapshot, then force checkpoint-free close
    # by backing up WAL bytes, closing connections, and restoring uncheckpointed files.
    wal_path = Path(f"{ws_db}-wal")
    assert wal_path.is_file()
    assert wal_path.stat().st_size > 0
    raw_main = ws_db.read_bytes()
    raw_wal = wal_path.read_bytes()
    conn_w.close()
    conn_r.close()
    ws_db.write_bytes(raw_main)
    wal_path.write_bytes(raw_wal)

    def _fail_before_doctor(stage: str) -> None:
        if stage == "before_doctor":
            msg = "Simulated failure after swap"
            raise RuntimeError(msg)

    with pytest.raises(DataArchitectureMigrationError):
        execute_data_architecture_migration(
            state_root,
            workstation_hooks=_WS_HOOKS,
            min_free_bytes=1,
            fault_injector=_fail_before_doctor,
        )

    with closing(sqlite3.connect(str(ws_db))) as check_conn:
        row = check_conn.execute(
            "SELECT event_hash FROM ledger_events WHERE event_id = 'ev-wal-only'"
        ).fetchone()
        assert row is not None
        assert row[0] == wal_hash


def test_cross_volume_exdev_guard_on_decoupled_lake_swap_and_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Swap and rollback must never rename across state_root and lake_root volumes."""
    state_root = tmp_path / "vol_state"
    lake_root = tmp_path / "vol_ssd_lake"
    _seed_full_legacy_sandbox(state_root, lake_root=lake_root)

    real_replace = Path.replace

    def _forbid_cross_volume_replace(self: Path, target: Path | str) -> Path:
        dst = Path(target)
        src_in_lake = self.resolve(strict=False).is_relative_to(lake_root.resolve())
        dst_in_lake = dst.resolve(strict=False).is_relative_to(lake_root.resolve())
        if src_in_lake != dst_in_lake:
            raise OSError(errno.EXDEV, "Invalid cross-device link", str(self), str(dst))
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", _forbid_cross_volume_replace)

    # 1. Rollback after atomic swap must succeed with zero cross-volume rename
    def _fail_after_swap(stage: str) -> None:
        if stage == "after_atomic_swap":
            msg = "Simulated post-swap failure"
            raise RuntimeError(msg)

    with pytest.raises(DataArchitectureMigrationError):
        execute_data_architecture_migration(
            state_root,
            lake_root=lake_root,
            workstation_hooks=_WS_HOOKS,
            min_free_bytes=1,
            fault_injector=_fail_after_swap,
        )

    # 2. Full live migration across volumes must succeed cleanly
    report = execute_data_architecture_migration(
        state_root,
        lake_root=lake_root,
        workstation_hooks=_WS_HOOKS,
        min_free_bytes=1,
    )
    assert report.status == "MIGRATED"
    assert report.doctor_ok is True
    assert report.stale_locks_removed == 2
