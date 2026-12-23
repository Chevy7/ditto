"""
Full legacy sandbox integration tests for Phase G5D offline Data Architecture Migrator.

Covers:
1. Full 27-table Parquet + reference v2 + lake_catalog v1 + workstation v6 +
   mixed bootstrap checkpoint + stale runtime locks sandbox.
2. ``--dry-run`` zero-mutation guarantee and accurate plan reporting.
3. Full ``--yes`` execution under strict zero-network guard (``socket.socket.connect``
   blocked): verifies 34 canonical Parquet tables, 64 singular STRICT SQLite tables,
   EXPLAIN QUERY PLAN index hits, numerical/ledger conservation, SCD2 intervals,
   strict PIT ``available_date`` rules, offline reference enrichment, checkpoint
   canonicalization, stale lock cleanup, and independent ``DataLakeDoctor``.
4. Idempotent second run -> ``NOOP_ALREADY_MIGRATED`` with zero extra backups.
5. Parametrized full-stage fault-injection rollback across every migration stage
   + synthetic Doctor verification failure -> byte-for-byte restoration.
6. Preflight fail-closed checks: active locks, low disk space, incomplete journal.
7. Decoupled ``--lake-root`` and ``fin_metrics_ttm``-missing fallback rebuild.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import socket
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_application.processes.maintenance import (
    G5_MAINTENANCE_MARKER_KEY,
    LEGACY_27_DATASETS,
    DataArchitectureMigrationError,
    DataArchitectureMigrationLockError,
    DataArchitectureMigrationSpaceError,
    WorkstationMigrationHooks,
    dry_run_data_architecture_migration,
    execute_data_architecture_migration,
)
from ditto_apps.registry.infra.workstation_storage import WORKSTATION_SQLITE_MIGRATIONS
from ditto_apps.registry.storage_migration_v2 import (
    migrate_workstation_db_to_v7,
    record_workstation_maintenance_marker_on_path,
)
from ditto_data.catalog.lake_catalog_store import (
    CATALOG_TABLE_NAMES,
    LakeCatalogStore,
    lake_catalog_migrations,
)
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.lake.contracts import validate_parquet_lineage_metadata
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import get_lake_schema
from ditto_data.reference.store import (
    REFERENCE_TABLE_NAMES,
    ReferenceStore,
    reference_store_migrations,
)
from ditto_platform.foundation import SQLitePool, run_sqlite_migrations
from ditto_portfolio.account_ledger import AccountEventType

pytestmark = [pytest.mark.integration]

_WS_HOOKS = WorkstationMigrationHooks(
    migrate_to_v7=migrate_workstation_db_to_v7,
    record_marker=record_workstation_maintenance_marker_on_path,
)

_RETIRED_PRE_V6_TABLES = (
    "account_snapshots",
    "actual_positions",
    "execution_fill_adjustments",
    "execution_fills",
    "trade_intents",
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _snapshot_tree(
    root: Path, *, ignore_prefixes: tuple[str, ...] = ()
) -> dict[str, str]:
    """Return relative-path -> sha256 map for all files under ``root``."""
    out: dict[str, str] = {}
    for item in sorted(root.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(root).as_posix()
        if any(rel.startswith(prefix) for prefix in ignore_prefixes):
            continue
        out[rel] = _sha256_file(item)
    return out


def _build_weekday_calendar_rows(
    start: date, end: date
) -> list[tuple[str, str, int, int | None, str | None, str | None]]:
    """Build deterministic Mon-Fri trading calendar rows for SSE."""
    days: list[date] = []
    cur = start
    while cur <= end:
        days.append(cur)
        cur += timedelta(days=1)

    open_days = [d for d in days if d.weekday() < 5]
    ordinal_by_day = {d: idx + 1 for idx, d in enumerate(open_days)}

    rows: list[tuple[str, str, int, int | None, str | None, str | None]] = []
    for d in days:
        is_open = 1 if d in ordinal_by_day else 0
        prev_open = max((od for od in open_days if od < d), default=None)
        next_open = min((od for od in open_days if od > d), default=None)
        rows.append(
            (
                "SSE",
                d.isoformat(),
                is_open,
                ordinal_by_day.get(d),
                prev_open.isoformat() if prev_open is not None else None,
                next_open.isoformat() if next_open is not None else None,
            )
        )
    return rows


def _seed_reference_v2(ref_db: Path) -> None:
    ref_db.parent.mkdir(parents=True, exist_ok=True)
    v1_v2 = tuple(m for m in reference_store_migrations() if m.version <= 2)
    with closing(sqlite3.connect(str(ref_db))) as conn:
        run_sqlite_migrations(conn, v1_v2)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        now_z = "2026-06-01T00:00:00Z"
        conn.executemany(
            """
            INSERT INTO instrument_master (
                instrument_id, ts_code, ticker, name, asset_class, exchange,
                board, list_date, delist_date, is_active, etf_category,
                settlement_cycle, price_limit_rate, nav_lag_days, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    1,
                    "600519.SH",
                    "600519",
                    "贵州茅台",
                    "stock",
                    "SSE",
                    "main",
                    "2001-08-27",
                    None,
                    1,
                    None,
                    1,
                    0.10,
                    None,
                    now_z,
                ),
                (
                    2,
                    "000001.SZ",
                    "000001",
                    "平安银行",
                    "stock",
                    "SZSE",
                    "main",
                    "1991-04-03",
                    None,
                    1,
                    None,
                    1,
                    0.10,
                    None,
                    now_z,
                ),
                (
                    3,
                    "510300.SH",
                    "510300",
                    "沪深300ETF",
                    "etf",
                    "SSE",
                    None,
                    "2012-05-28",
                    None,
                    1,
                    "cn_equity",
                    1,
                    0.10,
                    0,
                    now_z,
                ),
            ],
        )
        conn.executemany(
            """
            INSERT INTO instrument_alias (
                instrument_id, source, alias_code, effective_from, effective_to
            ) VALUES (?, ?, ?, ?, ?)
            """,
            [
                (1, "tushare", "600519.SH", "2001-08-27", None),
                (2, "tushare", "000001.SZ", "1991-04-03", None),
                (3, "tushare", "510300.SH", "2012-05-28", None),
            ],
        )
        cal_rows = _build_weekday_calendar_rows(date(2024, 1, 1), date(2025, 12, 31))
        conn.executemany(
            """
            INSERT INTO trading_calendar (
                exchange, trade_date, is_open, session_ordinal,
                prev_open_date, next_open_date
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            cal_rows,
        )
        conn.commit()


def _seed_workstation_v6(ws_db: Path) -> str:
    """Populate realistic workstation.sqlite v6 + 5 empty retired pre-v6 tables."""
    ws_db.parent.mkdir(parents=True, exist_ok=True)
    v1_to_v6 = tuple(m for m in WORKSTATION_SQLITE_MIGRATIONS if m.version <= 6)
    pool = SQLitePool(str(ws_db))
    try:
        conn = pool.get_connection()
        run_sqlite_migrations(conn, v1_to_v6)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 6

        now_z = "2026-06-01T08:00:00Z"
        conn.execute(
            """
            INSERT INTO ledger_accounts (
                account_id, account_kind, account_name, opened_at, currency
            ) VALUES ('manual-1', 'manual', 'Primary Manual', ?, 'CNY')
            """,
            (now_z,),
        )
        ev_payload = json.dumps(
            {
                "event_id": "ev-g5d-001",
                "account_id": "manual-1",
                "event_type": AccountEventType.BUY.value,
                "trade_date": "2025-01-06",
                "created_at": now_z,
                "idempotency_key": "k-g5d-1",
                "instrument_id": 1,
                "ts_code": "600519.SH",
                "shares": 100,
                "price": "1500.00",
            },
            sort_keys=True,
        )
        ev_hash = hashlib.sha256(ev_payload.encode("utf-8")).hexdigest()
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_id, account_id, idempotency_key, event_hash, payload_json
            ) VALUES ('ev-g5d-001', 'manual-1', 'k-g5d-1', ?, ?)
            """,
            (ev_hash, ev_payload),
        )
        conn.execute(
            """
            INSERT INTO paper_sessions (session_id, revision, payload_json)
            VALUES ('ps-g5d-1', 1, '{"session_id":"ps-g5d-1"}')
            """
        )
        conn.execute(
            """
            INSERT INTO paper_reconciliations (
                reconciliation_id, session_id, payload_json
            ) VALUES ('pr-g5d-1', 'ps-g5d-1', '{}')
            """
        )
        conn.execute(
            """
            INSERT INTO strategy_specs (
                strategy_id, version, state, spec_hash, auto_follow_paper,
                paper_price_mode, created_at, updated_at, payload_json
            ) VALUES ('strat-1', 1, 'active', 'h1', 1, 'next_open', ?, ?, '{}')
            """,
            (now_z, now_z),
        )
        conn.execute(
            """
            INSERT INTO reconciliation_repair_actions (
                action_id, report_id, account_id, trade_date, action_index,
                action_type, mismatch_type, status, order_id, priority,
                requires_manual_review, reason, created_at
            ) VALUES (
                'act-1', 'rep-1', 'manual-1', '2025-01-06', 0,
                'import_broker_fill', 'missing_fill', 'pending_review',
                'ord-1', 'high', 1, 'check', ?
            )
            """,
            (now_z,),
        )
        for retired in _RETIRED_PRE_V6_TABLES:
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {retired} (id INTEGER PRIMARY KEY)"
            )
        conn.commit()
        return ev_hash
    finally:
        pool.close_all()


def _seed_catalog_v1(cat_db: Path) -> None:
    cat_db.parent.mkdir(parents=True, exist_ok=True)
    v1_only = tuple(m for m in lake_catalog_migrations() if m.version <= 1)
    with closing(sqlite3.connect(str(cat_db))) as conn:
        run_sqlite_migrations(conn, v1_only)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        now_z = "2026-06-01T08:00:00Z"
        # Include valid legacy generation + orphan idx_valuation_daily:all generation
        conn.executemany(
            """
            INSERT INTO lake_generations (
                dataset_key, partition_key, row_count, checksum_sha256,
                source, committed_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                ("eq_bars_daily", "2025", 4, "oldhash1", "tushare", now_z),
                ("idx_valuation_daily", "all", 99, "orphanhash", "tushare", now_z),
            ],
        )
        conn.executemany(
            """
            INSERT INTO dataset_watermarks (
                dataset_key, wave, latest_business_date, row_count,
                lake_generation_id, status, source, degraded_reason,
                optional_skip, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "eq_bars_daily",
                    "wave1",
                    "2025-01-08",
                    4,
                    1,
                    "ready",
                    "tushare",
                    None,
                    0,
                    now_z,
                ),
                (
                    "idx_valuation_daily",
                    "wave2",
                    "2025-01-06",
                    1,
                    2,
                    "ready",
                    "tushare",
                    None,
                    0,
                    now_z,
                ),
            ],
        )
        conn.execute(
            """
            INSERT INTO ingestion_runs (
                run_id, wave, dataset_key, target_date, status, source,
                rows_fetched, rows_written, duration_ms, started_at, finished_at
            ) VALUES (
                'run-legacy-1', 'wave1', 'eq_bars_daily', '2025-01-08',
                'success', 'tushare', 4, 4, 15.0, ?, ?
            )
            """,
            (now_z, now_z),
        )
        conn.execute(
            """
            INSERT INTO dq_anomalies (
                dataset_key, trade_date, instrument_id, ts_code, severity,
                rule_code, reason, disposition, detected_at
            ) VALUES (
                'eq_bars_daily', '2025-01-06', 1, '600519.SH',
                'L3_DEGRADE_WITH_BADGE', 'PRICE_JUMP', 'sample warning',
                'open', ?
            )
            """,
            (now_z,),
        )
        conn.execute(
            """
            INSERT INTO historical_drift_log (
                dataset_key, partition_key, business_date_min, business_date_max,
                rows_added, rows_removed, rows_modified, sample_keys_json, recorded_at
            ) VALUES (
                'eq_chip_dist_daily', '2025', '2025-01-06', '2025-01-06',
                1, 0, 0, '["1:2025-01-06"]', ?
            )
            """,
            (now_z,),
        )
        conn.commit()


def _write_pq(path: Path, frame: pl.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(path)


def _seed_legacy_27_parquet_lake(
    lake_root: Path,
    *,
    include_fin_metrics_ttm: bool = True,
) -> None:
    """Write all 27 legacy Parquet tables with realistic pre-G5 schemas & edge cases."""
    d1 = date(2025, 1, 6)  # Monday
    d2 = date(2025, 1, 7)  # Tuesday
    d3 = date(2025, 1, 8)  # Wednesday
    d4 = date(2025, 1, 9)  # Thursday

    # 1. eq_bars_daily (with ticker/source + is_st transition on inst 2)
    _write_pq(
        lake_root / "eq/bars_daily/2025.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 2, 2, 2],
                "ticker": [
                    "600519.SH",
                    "600519.SH",
                    "000001.SZ",
                    "000001.SZ",
                    "000001.SZ",
                ],
                "trade_date": [d1, d2, d1, d2, d3],
                "open": [1500.0, 1510.0, 11.0, 11.2, 11.4],
                "high": [1520.0, 1530.0, 11.3, 11.5, 11.6],
                "low": [1495.0, 1505.0, 10.9, 11.1, 11.3],
                "close": [1510.0, 1525.0, 11.2, 11.4, 11.5],
                "pre_close": [1498.0, 1510.0, 11.0, 11.2, 11.4],
                "volume": [10000.0, 12000.0, 50000.0, 52000.0, 53000.0],
                "amount": [15100000.0, 18300000.0, 560000.0, 592800.0, 609500.0],
                "adj_factor": [10.0, 10.0, 2.0, 2.0, 2.0],
                "up_limit": [1647.8, 1661.0, 12.1, 12.32, 12.54],
                "down_limit": [1348.2, 1359.0, 9.9, 10.08, 10.26],
                "limit_rule": ["main_10", "main_10", "main_10", "st_5", "main_10"],
                "is_st": [False, False, False, True, False],
                "is_suspended": [False, False, False, False, False],
                "adj_status": ["OK", "OK", "OK", "OK", "OK"],
                "source": ["tushare"] * 5,
            }
        ),
    )

    # 2. eq_valuation_daily
    _write_pq(
        lake_root / "eq/valuation_daily/2025.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["600519.SH"],
                "trade_date": [d1],
                "pe": [22.5],
                "pe_ttm": [21.8],
                "pb": [8.1],
                "ps": [11.2],
                "ps_ttm": [10.9],
                "dividend_yield": [0.021],
                "dividend_yield_ttm": [0.022],
                "total_market_cap": [1.9e12],
                "float_market_cap": [1.9e12],
                "free_float_shares": [1.25e9],
                "free_float_turnover_rate": [0.002],
                "volume_ratio": [1.1],
                "source": ["tushare"],
            }
        ),
    )

    # 3. eq_moneyflow_daily
    _write_pq(
        lake_root / "eq/moneyflow_daily/2025.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [d1],
                "source_caliber": ["tushare_std"],
                "net_amount": [5_000_000.0],
                "buy_elg_amount": [10_000_000.0],
                "sell_elg_amount": [7_000_000.0],
                "buy_lg_amount": [8_000_000.0],
                "sell_lg_amount": [6_000_000.0],
                "buy_md_amount": [4_000_000.0],
                "sell_md_amount": [4_000_000.0],
                "buy_sm_amount": [2_000_000.0],
                "sell_sm_amount": [2_000_000.0],
                "net_amount_rate": [0.05],
            }
        ),
    )

    # 4. eq_chip_dist_daily
    _write_pq(
        lake_root / "eq/chip_dist_daily/2025.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [d1],
                "hist_low_price": [1200.0],
                "hist_high_price": [1800.0],
                "chip_cost_p05": [1350.0],
                "chip_cost_p15": [1400.0],
                "chip_cost_p50": [1500.0],
                "chip_cost_p85": [1600.0],
                "chip_cost_p95": [1680.0],
                "weighted_avg_cost": [1505.0],
                "winner_rate": [0.58],
            }
        ),
    )

    # 5. eq_limit_hit_daily
    _write_pq(
        lake_root / "eq/limit_hit_daily/2025.parquet",
        pl.DataFrame(
            {
                "instrument_id": [2],
                "trade_date": [d1],
                "limit_type": ["U"],
                "limit_turnover_amount": [120_000_000.0],
                "seal_order_amount": [50_000_000.0],
                "open_times": [0],
                "limit_times": [1],
            }
        ),
    )

    # 6. eq_dragon_tiger_inst_daily
    _write_pq(
        lake_root / "eq/dragon_tiger_inst_daily/2025.parquet",
        pl.DataFrame(
            {
                "instrument_id": [2],
                "trade_date": [d1],
                "side": ["buy"],
                "seat_name": ["机构专用"],
                "reason": ["日涨幅偏离值达7%"],
                "buy_amount": [50_000_000.0],
                "sell_amount": [0.0],
                "net_buy_amount": [50_000_000.0],
            }
        ),
    )

    # 7. eq_margin_daily (balance rows + 1 pure eligibility-only row with null balances)
    _write_pq(
        lake_root / "eq/margin_daily/2025.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 2],
                "trade_date": [d1, d3, d1],
                "margin_buy_balance": [1.0e9, 1.1e9, None],
                "margin_buy_amount": [5.0e7, 6.0e7, None],
                "short_sell_balance": [1.0e7, 1.1e7, None],
                "short_sell_volume": [6000.0, 6200.0, None],
                "is_margin_eligible": [None, True, True],
            }
        ),
    )

    # 8. etf_bars_nav_daily (row 1 has bar+nav+shares; row 2 has bar-only with null nav)
    _write_pq(
        lake_root / "etf/bars_nav_daily/2025.parquet",
        pl.DataFrame(
            {
                "instrument_id": [3, 3],
                "ticker": ["510300.SH", "510300.SH"],
                "trade_date": [d1, d2],
                "open": [3.80, 3.82],
                "high": [3.85, 3.86],
                "low": [3.79, 3.81],
                "close": [3.83, 3.84],
                "pre_close": [3.80, 3.83],
                "volume": [5e7, 4e7],
                "amount": [1.9e8, 1.5e8],
                "adj_factor": [1.0, 1.0],
                "up_limit": [4.18, 4.21],
                "down_limit": [3.42, 3.45],
                "limit_rule": ["etf_10", "etf_10"],
                "limit_source": ["derived", "derived"],
                "adj_status": ["OK", "OK"],
                "unit_nav": [3.829, None],
                "accum_nav": [4.512, None],
                "fund_shares": [2.5e10, None],
                "source": ["tushare", "tushare"],
            }
        ),
    )

    # 9. etf_dividend_events
    _write_pq(
        lake_root / "etf/dividend_events.parquet",
        pl.DataFrame(
            {
                "instrument_id": [3],
                "ann_date": [d1],
                "ex_date": [d3],
                "record_date": [d2],
                "pay_date": [d4],
                "cash_div_per_unit": [0.05],
                "stage": ["implemented"],
            }
        ),
    )

    # 10. idx_bars_daily (CN + SW_L1 + GLOBAL markets)
    _write_pq(
        lake_root / "idx/bars_daily/2025.parquet",
        pl.DataFrame(
            {
                "index_code": ["000300.SH", "801010.SI", "SPX"],
                "market": ["CN", "SW_L1", "GLOBAL"],
                "trade_date": [d1, d1, d1],
                "open": [3800.0, 2500.0, 5900.0],
                "high": [3850.0, 2550.0, 5950.0],
                "low": [3790.0, 2480.0, 5880.0],
                "close": [3830.0, 2520.0, 5930.0],
                "pre_close": [3805.0, 2505.0, 5890.0],
                "volume": [1.2e10, 3.0e9, 1.0e9],
                "amount": [2.5e11, 4.0e10, 0.0],
                "change_rate": [0.0066, 0.0060, 0.0068],
                "source": ["tushare", "tushare", "tushare"],
            }
        ),
    )

    # 11. idx_valuation_daily
    _write_pq(
        lake_root / "idx/valuation_daily/2025.parquet",
        pl.DataFrame(
            {
                "index_code": ["000300.SH"],
                "trade_date": [d1],
                "total_market_cap": [5.0e13],
                "float_market_cap": [3.5e13],
                "pe": [12.5],
                "pe_ttm": [12.1],
                "pb": [1.35],
                "turnover_rate": [0.008],
            }
        ),
    )

    # 12. idx_constituent_weights_monthly
    _write_pq(
        lake_root / "idx/constituent_weights_monthly/2025.parquet",
        pl.DataFrame(
            {
                "index_code": ["000300.SH"],
                "instrument_id": [1],
                "obs_date": [d1],
                "weight": [0.045],
            }
        ),
    )

    # 13. idx_ths_sector_moneyflow_daily
    _write_pq(
        lake_root / "idx/ths_sector_moneyflow_daily/2025.parquet",
        pl.DataFrame(
            {
                "sector_code": ["885001.TI"],
                "sector_name": ["白酒概念"],
                "trade_date": [d1],
                "change_rate": [0.015],
                "constituent_count": [20],
                "net_buy_amount": [8.0e8],
                "net_sell_amount": [5.0e8],
                "net_amount": [3.0e8],
            }
        ),
    )

    # 14. fut_index_basis_daily
    _write_pq(
        lake_root / "fut/index_basis_daily.parquet",
        pl.DataFrame(
            {
                "product": ["IF"],
                "trade_date": [d1],
                "dominant_contract": ["IF2503.CFX"],
                "futures_close": [3845.0],
                "futures_settle": [3842.0],
                "spot_close": [3830.0],
                "basis": [15.0],
                "basis_rate": [0.0039],
                "annualized_basis_rate": [0.019],
                "volume": [80000.0],
                "open_interest": [120000.0],
            }
        ),
    )

    # 15. macro_cn_indicators_pit (eastmoney CN10Y + daily SHIBOR_ON avail==obs)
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
                "source": ["eastmoney", "tushare"],
            }
        ),
    )

    # 16. macro_us_indicators_pit (US_BOND_YIELD_3MO/DGS3MO + DGS10 + CPIAUCSL)
    _write_pq(
        lake_root / "macro/us_indicators_pit.parquet",
        pl.DataFrame(
            {
                "indicator_code": [
                    "US_BOND_YIELD_3MO",
                    "US_BOND_YIELD_10Y",
                    "US_CPI_ALL",
                ],
                "series_id": ["DGS3MO", "DGS10", "CPIAUCSL"],
                "obs_date": [d1, d1, date(2024, 12, 1)],
                "available_date": [d2, d2, d3],
                "realtime_start": [d1, d1, d2],
                "value": [0.0431, 0.0462, 315.6],
                "is_pit_revised": [False, False, True],
                "frequency": ["daily", "daily", "monthly"],
                "unit": ["ratio", "ratio", "index"],
            }
        ),
    )

    # 17. mkt_fx_commodity_bars_daily (1 FX + 1 spot commodity)
    _write_pq(
        lake_root / "mkt/fx_commodity_bars_daily/2025.parquet",
        pl.DataFrame(
            {
                "symbol": ["USDCNH", "XAUUSD"],
                "category": ["fx", "commodity"],
                "trade_date": [d1, d1],
                "open": [7.31, 2640.0],
                "high": [7.34, 2660.0],
                "low": [7.30, 2635.0],
                "close": [7.33, 2655.0],
                "pre_close": [7.31, 2642.0],
                "change_rate": [0.0027, 0.0049],
                "source": ["akshare", "akshare"],
            }
        ),
    )

    # 18. fin_statements_pit (year-end ann_date=2024-12-31 rolls into 2025!)
    # Use annual period_end_date=2023-12-31 (announced 2024-12-31) so fallback
    # build_financial_ttm produces non-null revenue_ttm and net_profit_ttm.
    _write_pq(
        lake_root / "fin/statements_pit/2024.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["600519.SH"],
                "period_end_date": [date(2023, 12, 31)],
                "first_ann_date": [date(2024, 12, 31)],
                "ann_date": [date(2024, 12, 31)],
                "available_date": [date(2024, 12, 31)],
                "statement_type": ["income"],
                "report_type": [1],
                "update_flag": [0],
                "total_revenue": [1.2e11],
                "net_profit_parent": [6.0e10],
                "total_assets": [2.8e11],
                "total_liabilities": [6.0e10],
                "parent_equity": [2.1e11],
                "operating_cash_flow": [5.5e10],
                "source": ["tushare"],
            }
        ),
    )

    # 19. fin_metrics_ttm (preserves fina_indicator_vip cols & strips redundant cols)
    if include_fin_metrics_ttm:
        _write_pq(
            lake_root / "fin/metrics_ttm.parquet",
            pl.DataFrame(
                {
                    "instrument_id": [1],
                    "ticker": ["600519.SH"],
                    "period_end_date": [date(2024, 9, 30)],
                    "first_ann_date": [date(2024, 12, 31)],
                    "ann_date": [date(2024, 12, 31)],
                    "available_date": [date(2024, 12, 31)],
                    "revenue_q": [4.0e10],
                    "net_profit_q": [2.0e10],
                    "revenue_ttm": [1.6e11],
                    "net_profit_ttm": [8.0e10],
                    "deducted_net_profit_ttm": [7.9e10],
                    "roe_q": [0.095],
                    "fcff_ttm": [7.2e10],
                    "gross_margin": [0.915],
                    "total_assets": [2.8e11],
                    "total_liabilities": [6.0e10],
                    "parent_equity": [2.1e11],
                }
            ),
        )

    # 20. fin_earnings_events
    _write_pq(
        lake_root / "fin/earnings_events.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "event_type": ["forecast"],
                "period_end_date": [date(2024, 12, 31)],
                "ann_date": [d1],
                "update_flag": [0],
                "net_profit_yoy_min": [0.14],
                "net_profit_yoy_max": [0.16],
                "net_profit_min": [8.5e10],
                "net_profit_max": [8.7e10],
                "total_revenue": [1.7e11],
                "net_profit_parent": [8.6e10],
                "summary": ["2024 annual forecast"],
            }
        ),
    )

    # 21. corp_dividend_events
    _write_pq(
        lake_root / "corp/dividend_events.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ann_date": [d1],
                "ex_date": [d3],
                "record_date": [d2],
                "pay_date": [d4],
                "cash_div_per_share_pretax": [25.0],
                "stock_div_per_share": [0.0],
                "stage": ["implemented"],
            }
        ),
    )

    # 22. corp_repurchase_events
    _write_pq(
        lake_root / "corp/repurchase_events.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ann_date": [d1],
                "cutoff_date": [d2],
                "expiration_date": [date(2025, 12, 31)],
                "stage": ["in_progress"],
                "repurchased_shares": [100_000.0],
                "amount": [1.5e8],
            }
        ),
    )

    # 23. corp_share_unlock_events
    _write_pq(
        lake_root / "corp/share_unlock_events.parquet",
        pl.DataFrame(
            {
                "instrument_id": [2],
                "ann_date": [d1],
                "unlock_date": [d4],
                "unlock_shares": [1_000_000.0],
                "unlock_share_ratio": [0.005],
                "holder_name": ["Holder A"],
                "share_type": ["首发原股东限售股份"],
            }
        ),
    )

    # 24. corp_insider_trade_events
    _write_pq(
        lake_root / "corp/insider_trade_events.parquet",
        pl.DataFrame(
            {
                "instrument_id": [2],
                "ann_date": [d1],
                "holder_name": ["Senior Exec"],
                "holder_type": ["P"],
                "trade_direction": ["increase"],
                "change_shares": [50_000.0],
                "change_ratio": [0.0001],
                "post_trade_shares": [150_000.0],
                "post_trade_holding_ratio": [0.0003],
                "avg_price": [11.2],
                "close_date": [d1],
            }
        ),
    )

    # 25. corp_holder_count_events
    _write_pq(
        lake_root / "corp/holder_count_events.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ann_date": [d2],
                "record_date": [date(2024, 12, 31)],
                "holder_count": [180_000],
            }
        ),
    )

    # 26. corp_equity_pledge_weekly (tests +2 trading-day CSDCC disclosure lag!)
    _write_pq(
        lake_root / "corp/equity_pledge_weekly/2025.parquet",
        pl.DataFrame(
            {
                "instrument_id": [2],
                "trade_date": [d1],
                "pledge_count": [3],
                "unrestricted_pledged_shares": [5_000_000.0],
                "restricted_pledged_shares": [0.0],
                "pledge_ratio": [0.025],
            }
        ),
    )

    # 27. ref_industry_membership_intervals -> sw_2014 / sw_2021 / sw_pit
    _write_pq(
        lake_root / "ref/industry_membership_intervals.parquet",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "taxonomy": ["sw_2014", "sw_2021"],
                "l1_code": ["801120.SI", "801120.SI"],
                "l1_name": ["食品饮料", "食品饮料"],
                "l2_code": ["801123.SI", "801125.SI"],
                "l2_name": ["饮料制造", "白酒Ⅱ"],
                "l3_code": ["851231.SI", "851251.SI"],
                "l3_name": ["白酒", "白酒Ⅲ"],
                "effective_from": [date(2015, 1, 1), date(2021, 12, 13)],
                "effective_to": [date(2021, 12, 12), None],
            }
        ),
    )


def _seed_full_legacy_sandbox(
    state_root: Path,
    *,
    lake_root: Path | None = None,
    include_fin_metrics_ttm: bool = True,
) -> str:
    """Create a complete pre-G5 5-domain sandbox and return ledger event hash."""
    resolved_lake = lake_root if lake_root is not None else state_root / "lake"
    _seed_reference_v2(state_root / "reference" / "reference.sqlite")
    _seed_catalog_v1(state_root / "catalog" / "lake_catalog.sqlite")
    ev_hash = _seed_workstation_v6(state_root / "workstation" / "workstation.sqlite")
    _seed_legacy_27_parquet_lake(
        resolved_lake, include_fin_metrics_ttm=include_fin_metrics_ttm
    )

    # Mixed legacy bootstrap checkpoint (retired pre-G1 + 27-table tokens)
    ckpt_path = state_root / "catalog" / "bootstrap_v2_checkpoint.json"
    ckpt_path.write_bytes(
        json.dumps(
            {
                "completed": [
                    "equity_daily:2025",
                    "smart_pledge_margin:all",
                    "eq_bars_daily:2025",
                    "idx_bars_daily:2025",
                    "macro_cn_indicators_pit:all",
                ]
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )

    # Retired and canonical per-dataset locks under runtime/locks/
    locks_dir = state_root / "runtime" / "locks"
    locks_dir.mkdir(parents=True, exist_ok=True)
    (locks_dir / "lake_write_eq_bars_daily_2025.lock").write_text("", encoding="utf-8")
    (locks_dir / "lake_write_eq_chip_dist_daily_2025.lock").write_text(
        "", encoding="utf-8"
    )
    (locks_dir / "lake_write_eq_valuation_daily_2025.lock").write_text(
        "", encoding="utf-8"
    )
    return ev_hash


def _assert_all_tables_strict(db_path: Path, expected_tables: set[str]) -> None:
    with closing(sqlite3.connect(str(db_path))) as conn:
        integrity = [
            row[0] for row in conn.execute("PRAGMA integrity_check").fetchall()
        ]
        assert integrity == ["ok"], (
            f"{db_path.name} integrity_check failed: {integrity}"
        )
        fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        assert fk_violations == [], f"{db_path.name} FK violations: {fk_violations}"

        rows = conn.execute(
            """
            SELECT name, sql
            FROM sqlite_master
            WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
            """
        ).fetchall()
        table_names = {str(r[0]) for r in rows}
        assert table_names == expected_tables
        for name, sql in rows:
            assert "STRICT" in str(sql).upper(), f"{db_path.name}.{name} is not STRICT"


def test_g5d_dry_run_is_zero_mutation_and_reports_full_plan(tmp_path: Path) -> None:
    state_root = tmp_path / "state"
    _seed_full_legacy_sandbox(state_root)
    assert len(LEGACY_27_DATASETS) == 27

    before = _snapshot_tree(state_root)

    report = dry_run_data_architecture_migration(state_root, min_free_bytes=1)
    assert report.status == "DRY_RUN"
    assert report.source_files_found == 27
    assert report.target_files_written == 0
    assert report.checkpoint_updated is True
    assert report.stale_locks_removed == 2
    assert report.doctor_ok is None
    assert {
        s.db_name: (s.version_before, s.version_after) for s in report.sqlite_upgrades
    } == {
        "reference": (2, 3),
        "lake_catalog": (1, 2),
        "workstation": (6, 7),
    }

    after = _snapshot_tree(state_root)
    assert after == before


_G8B_NEW_ONLY_DATASETS: frozenset[str] = frozenset(
    {
        "crypto_bar_daily",
        "fut_global_bar_daily",
        "fut_cn_bar_daily",
        "cb_bar_daily",
        "rate_exchange_repo_daily",
    }
)
_G5D_MIGRATED_DATASETS: frozenset[str] = (
    frozenset(LAKE_DATASET_SPECS.keys()) - _G8B_NEW_ONLY_DATASETS
)


def _assert_34_parquet_tables(lake_root: Path) -> None:
    for ds_key in _G5D_MIGRATED_DATASETS:
        spec = LAKE_DATASET_SPECS[ds_key]
        if spec.partitioned_by_year:
            part_dir = lake_root / Path(spec.relative_template).parent
            pq_files = sorted(part_dir.glob("*.parquet"))
        else:
            pq_files = [lake_root / spec.relative_template]
        assert pq_files, f"Missing canonical Parquet file(s) for {ds_key}"
        canonical_schema = get_lake_schema(ds_key)
        for pq_path in pq_files:
            df = pl.read_parquet(pq_path)
            assert list(df.columns) == list(canonical_schema.keys())
            assert "ticker" not in df.columns
            assert "source" not in df.columns
            footer_meta = pl.read_parquet_metadata(pq_path)
            meta_errors = validate_parquet_lineage_metadata(ds_key, footer_meta)
            assert meta_errors == [], (
                f"Lineage metadata error for {ds_key}: {meta_errors}"
            )
            raw_bytes = pq_path.read_bytes()
            assert raw_bytes[:4] == b"PAR1"
            assert raw_bytes[-4:] == b"PAR1"


def _assert_domain_transform_semantics(lake_root: Path) -> None:
    # idx_bar_daily keeps CN + SW_L1; idx_global_bar_daily gets only GLOBAL
    idx_cn = pl.read_parquet(lake_root / "idx/bar_daily/2025.parquet")
    idx_gl = pl.read_parquet(lake_root / "idx/global_bar_daily/2025.parquet")
    assert idx_cn.height == 2
    assert idx_gl.height == 1

    # etf_bar_daily vs etf_nav_daily split (bar-only row excluded from nav)
    etf_bar = pl.read_parquet(lake_root / "etf/bar_daily/2025.parquet")
    etf_nav = pl.read_parquet(lake_root / "etf/nav_daily/2025.parquet")
    assert etf_bar.height == 2
    assert etf_nav.height == 1

    # eq_margin_daily drops eligibility-only row; intervals sealed with 9999-12-31
    eq_margin = pl.read_parquet(lake_root / "eq/margin_daily/2025.parquet")
    assert eq_margin.height == 2
    assert eq_margin["available_date"].to_list() == [date(2025, 1, 7), date(2025, 1, 9)]

    status_iv = pl.read_parquet(lake_root / "ref/security_status_intervals.parquet")
    assert date(9999, 12, 31) in status_iv["effective_to"].to_list()
    assert True in status_iv["is_st"].to_list()

    margin_iv = pl.read_parquet(lake_root / "ref/margin_eligibility_intervals.parquet")
    assert date(9999, 12, 31) in margin_iv["effective_to"].to_list()
    assert set(margin_iv["instrument_id"].to_list()) == {1, 2}

    ind_iv = pl.read_parquet(lake_root / "ref/industry_intervals.parquet")
    assert set(ind_iv["taxonomy"].to_list()) == {"sw_2014", "sw_2021", "sw_pit"}
    assert date(9999, 12, 31) in ind_iv["effective_to"].to_list()

    # Macro & rates splits (eastmoney CN10Y + US3M/US10Y + strict CN daily PIT)
    macro_cn = pl.read_parquet(lake_root / "macro/cn_indicator_vintages.parquet")
    rate_cn = pl.read_parquet(lake_root / "rate/cn_yield_daily.parquet")
    assert macro_cn.height == 1
    assert macro_cn["ann_date"].to_list() == [date(2025, 1, 6)]
    assert macro_cn["available_date"].to_list() == [date(2025, 1, 7)]
    assert rate_cn.height == 1

    macro_us = pl.read_parquet(lake_root / "macro/us_indicator_vintages.parquet")
    rate_us = pl.read_parquet(lake_root / "rate/us_yield_daily.parquet")
    assert macro_us.height == 1
    assert rate_us.height == 2

    # fin_statement_vintages cross-year rollover & fin_metric_vintages vip cols
    assert not (lake_root / "fin/statement_vintages/2024.parquet").exists()
    fin_stmt_2025 = pl.read_parquet(lake_root / "fin/statement_vintages/2025.parquet")
    assert fin_stmt_2025["available_date"].to_list() == [date(2025, 1, 1)]
    fin_metrics = pl.read_parquet(lake_root / "fin/metric_vintages.parquet")
    assert fin_metrics["available_date"].to_list() == [date(2025, 1, 1)]
    assert fin_metrics["gross_margin"].to_list() == [pytest.approx(0.915)]
    assert fin_metrics["deducted_net_profit_ttm"].to_list() == [pytest.approx(7.9e10)]

    # corp_equity_pledge_weekly +2 trading days (Mon Jan 6 -> Wed Jan 8)
    pledge = pl.read_parquet(lake_root / "corp/equity_pledge_weekly/2025.parquet")
    assert pledge["available_date"].to_list() == [date(2025, 1, 8)]


def _assert_sqlite_triad_and_plans(state_root: Path, expected_ev_hash: str) -> None:
    ref_db = state_root / "reference" / "reference.sqlite"
    cat_db = state_root / "catalog" / "lake_catalog.sqlite"
    ws_db = state_root / "workstation" / "workstation.sqlite"

    _assert_all_tables_strict(ref_db, set(REFERENCE_TABLE_NAMES))
    _assert_all_tables_strict(cat_db, set(CATALOG_TABLE_NAMES))
    with closing(sqlite3.connect(str(ws_db))) as conn:
        ws_tables = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert len(ws_tables) == 51
        for retired in _RETIRED_PRE_V6_TABLES:
            assert retired not in ws_tables
    _assert_all_tables_strict(ws_db, ws_tables)
    assert len(REFERENCE_TABLE_NAMES) + len(CATALOG_TABLE_NAMES) + len(ws_tables) == 64

    with closing(sqlite3.connect(str(ref_db))) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        core_ids = dict(
            conn.execute(
                "SELECT vendor_code, instrument_id FROM instrument "
                "WHERE vendor_code IN ('600519.SH', '000001.SZ', '510300.SH')"
            ).fetchall()
        )
        assert core_ids == {"600519.SH": 1, "000001.SZ": 2, "510300.SH": 3}
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM etf_profile WHERE instrument_id = 3"
            ).fetchone()[0]
            == 1
        )
        fut_row = conn.execute(
            "SELECT product_code, spot_instrument_id FROM futures_product "
            "WHERE product_code = 'IF'"
        ).fetchone()
        assert fut_row is not None
        assert fut_row[1] is not None
        taxonomies = {
            str(r[0])
            for r in conn.execute(
                "SELECT DISTINCT taxonomy FROM taxonomy_sector"
            ).fetchall()
        }
        assert {"sw_2014", "sw_2021", "ths"}.issubset(taxonomies)
        asset_classes = {
            str(r[0])
            for r in conn.execute(
                "SELECT DISTINCT asset_class FROM instrument"
            ).fetchall()
        }
        assert {"stock", "etf", "index", "futures", "rate", "fx", "commodity"}.issubset(
            asset_classes
        )
        plan_ref = " ".join(
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM instrument_alias "
                "WHERE instrument_id = 1"
            ).fetchall()
        )
        assert "idx_instrument_alias_instrument_effective" in plan_ref

    with closing(sqlite3.connect(str(cat_db))) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        orphan_cnt = conn.execute(
            "SELECT COUNT(*) FROM lake_generation "
            "WHERE dataset_key = 'idx_valuation_daily' AND partition_key = 'all'"
        ).fetchone()[0]
        assert orphan_cnt == 0
        wm_keys = {
            str(r[0])
            for r in conn.execute(
                "SELECT dataset_key FROM dataset_watermark"
            ).fetchall()
        }
        assert wm_keys == _G5D_MIGRATED_DATASETS
        plan_cat = " ".join(
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM dq_anomaly WHERE disposition = 'open'"
            ).fetchall()
        )
        assert "idx_dq_anomaly_open" in plan_cat

    with closing(sqlite3.connect(str(ws_db))) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
        row = conn.execute(
            "SELECT event_hash FROM ledger_event WHERE event_id = 'ev-g5d-001'"
        ).fetchone()
        assert row is not None
        assert row[0] == expected_ev_hash
        marker = conn.execute(
            "SELECT marker_key FROM workstation_maintenance_marker "
            "WHERE marker_key = ?",
            (G5_MAINTENANCE_MARKER_KEY,),
        ).fetchone()
        assert marker is not None
        plan_ws_fk = " ".join(
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM paper_reconciliation "
                "WHERE session_id = 'ps-g5d-1'"
            ).fetchall()
        )
        assert "idx_paper_reconciliation_session_seq" in plan_ws_fk
        plan_ws_partial = " ".join(
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT action_id FROM reconciliation_repair_action "
                "WHERE status = 'pending_review' AND account_id = 'manual-1' "
                "AND trade_date = '2025-01-06'"
            ).fetchall()
        )
        assert "idx_reconciliation_repair_pending" in plan_ws_partial
        plan_ws_clustered = " ".join(
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT marker_key "
                "FROM workstation_maintenance_marker WHERE marker_key = ?",
                (G5_MAINTENANCE_MARKER_KEY,),
            ).fetchall()
        )
        assert "PRIMARY KEY" in plan_ws_clustered


def test_g5d_full_offline_migration_idempotency_and_invariants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "state"
    expected_ev_hash = _seed_full_legacy_sandbox(state_root)

    # Guarantee ZERO external network access during Stage 1-8 execution
    def _forbid_network(*_args: object, **_kwargs: object) -> None:
        msg = "External network call forbidden during offline G5D migration"
        raise AssertionError(msg)

    monkeypatch.setattr(socket.socket, "connect", _forbid_network)

    report = execute_data_architecture_migration(
        state_root,
        workstation_hooks=_WS_HOOKS,
        min_free_bytes=1,
    )
    assert report.status == "MIGRATED"
    assert report.doctor_ok is True
    assert report.doctor_errors == ()
    assert report.source_files_found == 27
    assert report.target_files_written == 34
    assert report.checkpoint_updated is True
    assert report.stale_locks_removed == 2
    assert report.backup_dir is not None
    assert Path(report.backup_dir).is_dir()

    lake_root = state_root / "lake"
    migrated_keys = {ds.dataset_key for ds in report.datasets}
    assert migrated_keys == _G5D_MIGRATED_DATASETS
    assert len(migrated_keys) == 34

    _assert_34_parquet_tables(lake_root)
    _assert_domain_transform_semantics(lake_root)
    _assert_sqlite_triad_and_plans(state_root, expected_ev_hash)

    # Verify checkpoint canonicalization & stale lock removal
    ckpt_data = json.loads(
        (state_root / "catalog" / "bootstrap_v2_checkpoint.json").read_bytes()
    )
    assert list(ckpt_data.keys()) == ["completed"]
    completed_tokens = ckpt_data["completed"]
    assert all(tok.split(":", 1)[0] in LAKE_DATASET_SPECS for tok in completed_tokens)
    assert not (
        state_root / "runtime" / "locks" / "lake_write_eq_bars_daily_2025.lock"
    ).exists()
    assert not (
        state_root / "runtime" / "locks" / "lake_write_eq_chip_dist_daily_2025.lock"
    ).exists()
    assert (
        state_root / "runtime" / "locks" / "lake_write_eq_valuation_daily_2025.lock"
    ).is_file()

    # Independent DataLakeDoctor verification
    doctor_report = DataLakeDoctor(
        lake_reader=LakePartitionReader(lake_root),
        catalog_store=LakeCatalogStore(state_root),
        reference_store=ReferenceStore(state_root),
    ).run()
    assert doctor_report.ok is True, f"Doctor errors: {doctor_report.checks}"

    # Idempotency: second run is NOOP_ALREADY_MIGRATED with zero new backups
    backups_before = sorted((state_root / "backups").iterdir())
    noop_report = execute_data_architecture_migration(
        state_root,
        workstation_hooks=_WS_HOOKS,
        min_free_bytes=1,
    )
    assert noop_report.status == "NOOP_ALREADY_MIGRATED"
    assert noop_report.backup_dir is None
    assert sorted((state_root / "backups").iterdir()) == backups_before
    dry_noop = dry_run_data_architecture_migration(state_root, min_free_bytes=1)
    assert dry_noop.status == "NOOP_ALREADY_MIGRATED"


@pytest.mark.parametrize(
    "fault_stage",
    [
        "after_pre_backup",
        "after_reference_staging",
        "after_parquet_staging",
        "before_catalog_commit",
        "after_sqlite_staging",
        "after_atomic_swap",
        "before_doctor",
        "after_doctor_before_commit",
    ],
)
def test_g5d_fault_injection_rolls_back_byte_for_byte(
    tmp_path: Path,
    fault_stage: str,
) -> None:
    state_root = tmp_path / f"state_{fault_stage}"
    _seed_full_legacy_sandbox(state_root)

    ignore_transient = (
        "backups/",
        "runtime/.server.lock",
        "runtime/.backup.lock",
        "runtime/migrate_data_architecture_journal.json",
        "lake/.writer.lock",
    )
    before_tree = _snapshot_tree(state_root, ignore_prefixes=ignore_transient)

    def _injector(stage: str) -> None:
        if stage == fault_stage:
            msg = f"Simulated crash at {stage}"
            raise RuntimeError(msg)

    with pytest.raises(DataArchitectureMigrationError):
        execute_data_architecture_migration(
            state_root,
            workstation_hooks=_WS_HOOKS,
            min_free_bytes=1,
            fault_injector=_injector,
        )

    after_tree = _snapshot_tree(state_root, ignore_prefixes=ignore_transient)
    assert after_tree == before_tree, f"Rollback mismatch after fault at {fault_stage}"

    journal = json.loads(
        (state_root / "runtime" / "migrate_data_architecture_journal.json").read_bytes()
    )
    assert journal["status"] == "rolled_back"
    assert fault_stage in journal["error"]
    assert not (state_root / "lake" / ".g5_staging").exists()
    assert not (state_root / "lake" / ".g5_backup").exists()
    assert not (state_root / "runtime" / ".g5_staging_db").exists()


def test_g5d_synthetic_doctor_failure_rolls_back_byte_for_byte(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state_doctor_fail"
    _seed_full_legacy_sandbox(state_root)

    ignore_transient = (
        "backups/",
        "runtime/.server.lock",
        "runtime/.backup.lock",
        "runtime/migrate_data_architecture_journal.json",
        "lake/.writer.lock",
    )
    before_tree = _snapshot_tree(state_root, ignore_prefixes=ignore_transient)

    def _corrupt_before_doctor(stage: str) -> None:
        if stage == "before_doctor":
            # Corrupt a swapped Parquet file so inline Doctor rejects checksum/schema
            (state_root / "lake" / "eq" / "bar_daily" / "2025.parquet").write_bytes(
                b"corrupted-parquet-bytes"
            )

    with pytest.raises(
        DataArchitectureMigrationError, match="Inline verification failed"
    ):
        execute_data_architecture_migration(
            state_root,
            workstation_hooks=_WS_HOOKS,
            min_free_bytes=1,
            fault_injector=_corrupt_before_doctor,
        )

    after_tree = _snapshot_tree(state_root, ignore_prefixes=ignore_transient)
    assert after_tree == before_tree


def test_g5d_preflight_blocks_active_locks_low_space_and_incomplete_journal(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state_preflight"
    _seed_full_legacy_sandbox(state_root)

    # 1. Active flock on .server.lock -> DataArchitectureMigrationLockError
    server_lock = state_root / "runtime" / ".server.lock"
    server_lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(server_lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(DataArchitectureMigrationLockError):
            dry_run_data_architecture_migration(state_root, min_free_bytes=1)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    # 2. Insufficient free disk space -> DataArchitectureMigrationSpaceError
    with pytest.raises(DataArchitectureMigrationSpaceError):
        dry_run_data_architecture_migration(state_root, min_free_bytes=10**18)

    # 3. Incomplete in_progress journal -> DataArchitectureMigrationError
    journal_path = state_root / "runtime" / "migrate_data_architecture_journal.json"
    journal_path.write_bytes(
        json.dumps(
            {"status": "in_progress"}, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    )
    with pytest.raises(DataArchitectureMigrationError, match="Incomplete prior"):
        dry_run_data_architecture_migration(state_root, min_free_bytes=1)


def test_g5d_decoupled_lake_root_and_missing_fin_metrics_ttm_fallback(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state_decoupled"
    external_lake = tmp_path / "ssd_lake"
    _seed_full_legacy_sandbox(
        state_root,
        lake_root=external_lake,
        include_fin_metrics_ttm=False,
    )

    report = execute_data_architecture_migration(
        state_root,
        lake_root=external_lake,
        workstation_hooks=_WS_HOOKS,
        min_free_bytes=1,
    )
    assert report.status == "MIGRATED"
    assert report.doctor_ok is True
    assert report.lake_root == str(external_lake.resolve())
    assert (external_lake / "fin" / "metric_vintages.parquet").is_file()
    metrics = pl.read_parquet(external_lake / "fin" / "metric_vintages.parquet")
    assert metrics.height == 1
    assert metrics["available_date"].to_list() == [date(2025, 1, 1)]
    assert (
        DataLakeDoctor(
            lake_reader=LakePartitionReader(external_lake),
            catalog_store=LakeCatalogStore(state_root),
            reference_store=ReferenceStore(state_root),
        )
        .run()
        .ok
        is True
    )
