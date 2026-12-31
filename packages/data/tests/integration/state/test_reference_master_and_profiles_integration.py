"""Integration tests for reference.sqlite master, profiles, O(1) cache & calendar."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from ditto_data.reference._snapshot import load_master_snapshot
from ditto_data.reference.store import (
    REFERENCE_TABLE_NAMES,
    InstrumentRegistrationSpec,
    ReferenceStore,
)
from ditto_kernel.reference import (
    CBProfileRow,
    ETFProfileRow,
    FuturesProductRow,
    InstrumentMasterRow,
    ReferenceReaderPort,
    TaxonomySectorRow,
)
from ditto_platform.foundation.db.sqlite_migrator import (
    UnsupportedHistoricalSchemaVersionError,
    read_sqlite_user_version,
)


def _explain_details(
    conn: sqlite3.Connection,
    sql: str,
    params: tuple[object, ...] = (),
) -> str:
    rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
    return " | ".join(str(r[3]) for r in rows)


@pytest.mark.integration
def test_reference_fresh_schema_strict_without_rowid_and_query_plans(
    tmp_path: Path,
) -> None:
    """Fresh reference.sqlite reaches v3 with 7 singular STRICT tables and indexes."""
    store = ReferenceStore(tmp_path)
    assert isinstance(store, ReferenceReaderPort)
    assert store.user_version() == 3
    assert store.integrity_check() == "ok"

    expected_tables = frozenset(
        {
            "instrument",
            "etf_profile",
            "cb_profile",
            "futures_product",
            "taxonomy_sector",
            "instrument_alias",
            "trading_calendar",
        }
    )
    assert frozenset(REFERENCE_TABLE_NAMES) == expected_tables
    assert store.table_names() == expected_tables

    expected_without_rowid = {
        "etf_profile",
        "cb_profile",
        "futures_product",
        "taxonomy_sector",
        "trading_calendar",
    }

    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        ddls = {
            str(r[0]): str(r[1])
            for r in conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert set(ddls) == expected_tables
        for tbl, ddl in ddls.items():
            upper = ddl.upper()
            assert "STRICT" in upper, f"{tbl} missing STRICT: {ddl}"
            if tbl in expected_without_rowid:
                assert "WITHOUT ROWID" in upper, f"{tbl} missing WITHOUT ROWID: {ddl}"

        indexes = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert "idx_instrument_alias_lookup" not in indexes
        assert "idx_instrument_alias_instrument_effective" in indexes
        assert "idx_etf_profile_underlying" in indexes
        assert "idx_cb_profile_underlying" in indexes
        assert "idx_futures_product_spot" in indexes
        assert "idx_taxonomy_sector_parent" in indexes

        assert "idx_instrument_alias_instrument_effective" in _explain_details(
            conn,
            "SELECT * FROM instrument_alias "
            "WHERE instrument_id = ? AND effective_from >= ?",
            (1, "2020-01-01"),
        )
        assert "PRIMARY KEY" in _explain_details(
            conn,
            "SELECT * FROM etf_profile WHERE instrument_id = ?",
            (1,),
        )
        assert "idx_etf_profile_underlying" in _explain_details(
            conn,
            "SELECT * FROM etf_profile WHERE underlying_index_id = ?",
            (300001,),
        )
        assert "idx_cb_profile_underlying" in _explain_details(
            conn,
            "SELECT * FROM cb_profile WHERE underlying_instrument_id = ?",
            (100001,),
        )
        assert "idx_futures_product_spot" in _explain_details(
            conn,
            "SELECT * FROM futures_product WHERE spot_instrument_id = ?",
            (300001,),
        )

        # Seed realistic taxonomy_sector hierarchy + ANALYZE for partial index plan.
        conn.executemany(
            """
            INSERT INTO taxonomy_sector (
                taxonomy, sector_code, sector_name, level, parent_code, is_active
            ) VALUES (?, ?, ?, ?, ?, 1)
            """,
            [
                ("sw_2021", f"80{i:04d}", f"S{i}", 2, f"80{i % 20:04d}")
                for i in range(200)
            ],
        )
        conn.execute("ANALYZE")
        assert "idx_taxonomy_sector_parent" in _explain_details(
            conn,
            "SELECT * FROM taxonomy_sector "
            "WHERE taxonomy = ? AND parent_code = ? AND parent_code IS NOT NULL",
            ("sw_2021", "800001"),
        )
        assert "PRIMARY KEY" in _explain_details(
            conn,
            "SELECT * FROM trading_calendar WHERE exchange = ? AND trade_date = ?",
            ("SSE", "2026-06-12"),
        )
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.integration
def test_reference_rejects_historical_v1_v2_and_reopens_v3_idempotently(
    tmp_path: Path,
) -> None:
    """Historical v1/v2 reference DBs fail closed; v3 reopens with zero data loss."""
    for old_ver in (1, 2):
        old_root = tmp_path / f"historical_v{old_ver}"
        old_db = old_root / "reference" / "reference.sqlite"
        old_db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(old_db)) as conn:
            conn.execute(f"PRAGMA user_version = {old_ver}")
            conn.commit()
        with pytest.raises(UnsupportedHistoricalSchemaVersionError) as exc_info:
            ReferenceStore(old_root)
        assert exc_info.value.current_version == old_ver
        assert exc_info.value.required_version == 3
        assert read_sqlite_user_version(old_db) == old_ver

    # Seed a live v3 store and verify idempotent reopen preserves all rows & profiles.
    live_root = tmp_path / "live_v3"
    store = ReferenceStore(live_root)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=100001,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=200002,
                vendor_code="513100.SH",
                ticker="513100",
                name="纳指ETF",
                asset_class="etf",
                exchange="SSE",
                etf_category="qdii",
                settlement_cycle=0,
                price_limit_rate=0.10,
                nav_lag_days=2,
            ),
        ]
    )
    store.upsert_alias(
        instrument_id=100001,
        source="tushare",
        alias_code="600519.SH",
        effective_from=date(2001, 8, 27),
    )
    store.upsert_trading_calendar("SSE", [(date(2026, 6, 12), True)])

    reopened = ReferenceStore(live_root)
    assert reopened.user_version() == 3
    assert reopened.integrity_check() == "ok"

    stock = reopened.get_instrument(100001)
    assert stock is not None
    assert stock.instrument_id == 100001
    assert stock.vendor_code == "600519.SH"
    assert stock.market_region == "CN"
    assert stock.currency == "CNY"
    assert stock.etf_category is None

    etf = reopened.get_instrument(200002)
    assert etf is not None
    assert etf.etf_category == "qdii"
    assert etf.settlement_cycle == 0
    assert etf.price_limit_rate == pytest.approx(0.10)
    assert etf.nav_lag_days == 2

    profile = reopened.get_etf_profile(200002)
    assert profile == ETFProfileRow(
        instrument_id=200002,
        etf_category="qdii",
        settlement_days=0,
        price_limit_rate=0.10,
        nav_lag_days=2,
        underlying_index_id=None,
    )
    assert reopened.get_etf_profile(100001) is None
    assert reopened.resolve_instrument_id("600519.SH") == 100001
    assert reopened.is_trading_day(date(2026, 6, 12)) is True

    with closing(sqlite3.connect(reopened.db_path)) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.integration
def test_reference_ten_asset_classes_profiles_and_o1_cache_invalidation(
    tmp_path: Path,
) -> None:
    """All 10 asset classes, orthogonal profiles, deterministic IDs & O(1) cache."""
    store = ReferenceStore(tmp_path)

    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=100001,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=300001,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="CSI",
            ),
        ]
    )

    typed_specs = [
        InstrumentRegistrationSpec(
            asset_class="etf",
            vendor_code="510300.SH",
            ticker="510300",
            name="沪深300ETF",
            exchange="SSE",
        ),
        InstrumentRegistrationSpec(
            asset_class="cb",
            vendor_code="113050.SH",
            ticker="113050",
            name="南银转债",
            exchange="SSE",
        ),
        InstrumentRegistrationSpec(
            asset_class="repo",
            vendor_code="204001.SH",
            ticker="204001",
            name="GC001",
            exchange="SSE",
        ),
        InstrumentRegistrationSpec(
            asset_class="futures",
            vendor_code="IF.CFX",
            ticker="IF",
            name="沪深300股指期货",
            exchange="CFFEX",
        ),
        InstrumentRegistrationSpec(
            asset_class="futures",
            vendor_code="CL=F",
            ticker="CL",
            name="WTI原油期货",
            exchange="NYMEX",
            market_region="US",
            currency="USD",
        ),
        InstrumentRegistrationSpec(
            asset_class="fx",
            vendor_code="USDCNH",
            ticker="USDCNH",
            name="离岸人民币",
            exchange="OTC",
            market_region="GLOBAL",
            currency="USD",
        ),
        InstrumentRegistrationSpec(
            asset_class="commodity",
            vendor_code="XAUUSD",
            ticker="XAUUSD",
            name="伦敦现货黄金",
            exchange="OTC",
            market_region="GLOBAL",
            currency="USD",
        ),
        InstrumentRegistrationSpec(
            asset_class="crypto",
            vendor_code="BTCUSDT",
            ticker="BTCUSDT",
            name="比特币",
            exchange="BINANCE",
            market_region="GLOBAL",
            currency="USDT",
        ),
        InstrumentRegistrationSpec(
            asset_class="rate",
            vendor_code="CN10Y",
            ticker="CN10Y",
            name="10年期中债收益率",
            exchange="CCDC",
        ),
    ]
    assigned_first = store.register_instruments(typed_specs)
    assigned_second = store.register_instruments(list(reversed(typed_specs)))
    assert assigned_first == assigned_second
    assert all(iid > 300001 for iid in assigned_first.values())
    assert len(set(assigned_first.values())) == len(typed_specs)

    etf_id = assigned_first["510300.SH"]
    cb_id = assigned_first["113050.SH"]
    if_id = assigned_first["IF.CFX"]
    cl_id = assigned_first["CL=F"]

    store.upsert_etf_profiles(
        [
            ETFProfileRow(
                instrument_id=etf_id,
                etf_category="broad_equity",
                settlement_days=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
                underlying_index_id=300001,
            )
        ]
    )
    store.upsert_cb_profiles(
        [
            CBProfileRow(
                instrument_id=cb_id,
                underlying_instrument_id=100001,
                par_value=100.0,
                issue_size_cny=20_000_000_000.0,
                maturity_date=date(2029, 6, 15),
                convert_start_date=date(2023, 12, 21),
                convert_end_date=date(2029, 6, 14),
                initial_convert_price=10.10,
            )
        ]
    )
    store.upsert_futures_products(
        [
            FuturesProductRow(
                product_code="IF",
                instrument_id=if_id,
                spot_instrument_id=300001,
                exchange="CFFEX",
                contract_multiplier=300.0,
                default_margin_ratio=0.12,
            ),
            FuturesProductRow(
                product_code="CL",
                instrument_id=cl_id,
                spot_instrument_id=None,
                exchange="NYMEX",
                contract_multiplier=1000.0,
                default_margin_ratio=0.08,
            ),
        ]
    )
    store.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow(
                taxonomy="sw_2021",
                sector_code="801120",
                sector_name="食品饮料",
                level=1,
                parent_code=None,
            ),
            TaxonomySectorRow(
                taxonomy="sw_2021",
                sector_code="801125",
                sector_name="白酒II",
                level=2,
                parent_code="801120",
            ),
        ]
    )

    summary = store.get_instrument_summary(cb_id)
    assert summary is not None
    assert summary.asset_class == "cb"
    assert summary.ticker == "113050"
    assert set(store.get_instrument_summaries([100001, cb_id])) == {100001, cb_id}
    etf_prof = store.get_etf_profile(etf_id)
    assert etf_prof is not None
    assert etf_prof.underlying_index_id == 300001
    cb_prof = store.get_cb_profile(cb_id)
    assert cb_prof is not None
    assert cb_prof.underlying_instrument_id == 100001
    assert cb_prof.maturity_date == date(2029, 6, 15)
    assert store.get_futures_product("IF") is not None
    cl_prod = store.get_futures_product("CL")
    assert cl_prod is not None
    assert cl_prod.spot_instrument_id is None
    assert len(store.list_futures_products()) == 2
    assert store.get_taxonomy_sector("sw_2021", "801125") is not None
    assert len(store.list_taxonomy_sectors(taxonomy="sw_2021")) == 2

    # Mutating via store invalidates O(1) cache immediately.
    store.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow(
                taxonomy="sw_2021",
                sector_code="801125",
                sector_name="白酒",
                level=2,
                parent_code="801120",
            )
        ]
    )
    updated_sector = store.get_taxonomy_sector("sw_2021", "801125")
    assert updated_sector is not None
    assert updated_sector.sector_name == "白酒"


@pytest.mark.integration
def test_partial_etf_upsert_preserves_existing_profile_and_nav_lag_days(
    tmp_path: Path,
) -> None:
    """Partial ETF InstrumentMasterRow upsert never clobbers nav_lag_days/settlement."""
    store = ReferenceStore(tmp_path)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=300099,
                vendor_code="NDX.GI",
                ticker="NDX",
                name="纳斯达克100",
                asset_class="index",
                exchange="NASDAQ",
                market_region="US",
                currency="USD",
            ),
            InstrumentMasterRow(
                instrument_id=200002,
                vendor_code="513100.SH",
                ticker="513100",
                name="纳指ETF",
                asset_class="etf",
                exchange="SSE",
            ),
        ]
    )
    store.upsert_etf_profiles(
        [
            ETFProfileRow(
                instrument_id=200002,
                etf_category="qdii",
                settlement_days=0,
                price_limit_rate=0.20,
                nav_lag_days=2,
                underlying_index_id=300099,
            )
        ]
    )

    # Partial update providing only etf_category (leaving other 3 ETF fields None).
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=200002,
                vendor_code="513100.SH",
                ticker="513100",
                name="纳指ETF(改名)",
                asset_class="etf",
                exchange="SSE",
                etf_category="qdii",
            )
        ]
    )

    prof = store.get_etf_profile(200002)
    assert prof == ETFProfileRow(
        instrument_id=200002,
        etf_category="qdii",
        settlement_days=0,
        price_limit_rate=0.20,
        nav_lag_days=2,
        underlying_index_id=300099,
    )
    inst = store.get_instrument(200002)
    assert inst is not None
    assert inst.name == "纳指ETF(改名)"
    assert inst.nav_lag_days == 2
    assert inst.settlement_cycle == 0
    assert inst.price_limit_rate == pytest.approx(0.20)


@pytest.mark.integration
def test_etf_rotation_reuses_current_master_rows_and_observes_external_writes(
    tmp_path: Path,
) -> None:
    store = ReferenceStore(tmp_path)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                200003, "513101.SH", "513101", "旧ETF", "etf", "SSE", is_active=False
            ),
            InstrumentMasterRow(200002, "513100.SH", "513100", "纳指ETF", "etf", "SSE"),
            InstrumentMasterRow(1, "600001.SH", "600001", "股票", "stock", "SSE"),
        ]
    )
    store.upsert_etf_profiles([ETFProfileRow(200002, "qdii", 0, 0.20, 2)])
    cold = store.list_instruments(asset_class="etf")
    assert [row.instrument_id for row in cold] == [200002, 200003]
    assert [row.nav_lag_days for row in cold] == [2, None]
    first = store.get_instrument(200002)
    warm = store.list_instruments(asset_class="etf")
    assert warm == cold
    assert warm[0] is first
    assert store.list_instruments(asset_class="etf", is_active=True) == warm[:1]
    assert store.list_instruments(asset_class="etf", limit=1, offset=1) == warm[1:]
    assert store.list_instruments(asset_class="etf", instrument_ids=[]) == []
    assert store.list_instruments(asset_class="etf", search="旧") == warm[1:]
    assert store.list_instruments(asset_class="etf", exchange="SZSE") == []

    ReferenceStore(tmp_path).upsert_etf_profiles(
        [ETFProfileRow(200002, "qdii", 0, 0.20, 1)]
    )
    assert store.list_instruments(asset_class="etf")[0].nav_lag_days == 1


@pytest.mark.integration
def test_register_instruments_fails_closed_on_null_or_blank_fields(
    tmp_path: Path,
) -> None:
    """register_instruments rejects None/blank identity fields and handles defaults."""
    store = ReferenceStore(tmp_path)

    with pytest.raises(ValueError, match="vendor_code"):
        store.register_instruments(
            [{"asset_class": "fx", "vendor_code": None, "exchange": "OTC"}]
        )
    with pytest.raises(ValueError, match="vendor_code"):
        store.register_instruments(
            [{"asset_class": "fx", "vendor_code": "   ", "exchange": "OTC"}]
        )
    with pytest.raises(ValueError, match="exchange"):
        store.register_instruments(
            [{"asset_class": "fx", "vendor_code": "USDCNH", "exchange": "   "}]
        )

    assigned = store.register_instruments(
        [
            {
                "asset_class": "fx",
                "vendor_code": "USDCNH",
                "ticker": "   ",
                "name": "   ",
                "exchange": "OTC",
                "market_region": "GLOBAL",
                "currency": "USD",
                "is_active": None,
            }
        ]
    )
    iid = assigned["USDCNH"]
    inst = store.get_instrument(iid)
    assert inst is not None
    assert inst.vendor_code == "USDCNH"
    assert inst.ticker == "USDCNH"
    assert inst.name == "USDCNH"
    assert inst.is_active is True


@pytest.mark.integration
def test_load_master_snapshot_reads_within_single_transaction(
    tmp_path: Path,
) -> None:
    """load_master_snapshot executes all 6 table reads inside one read transaction."""
    store = ReferenceStore(tmp_path)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=200001,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                etf_category="broad_equity",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
            )
        ]
    )

    seen_tx_states: list[bool] = []
    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.row_factory = sqlite3.Row

        def _trace(sql: str) -> None:
            if sql.lstrip().upper().startswith("SELECT"):
                seen_tx_states.append(conn.in_transaction)

        conn.set_trace_callback(_trace)
        snap = load_master_snapshot(conn)
        assert conn.in_transaction is False
        assert 200001 in snap.instruments
        assert 200001 in snap.etf_profiles
    assert len(seen_tx_states) == 6
    assert all(seen_tx_states)


@pytest.mark.integration
def test_first_trading_day_strictly_after_friday_weekend_and_holiday(
    tmp_path: Path,
) -> None:
    """Friday, weekend, and multi-day holidays map strictly to post-holiday open day."""
    store = ReferenceStore(tmp_path)
    store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 6, 4), True),
            (date(2026, 6, 5), True),
            (date(2026, 6, 6), False),
            (date(2026, 6, 7), False),
            (date(2026, 6, 8), True),
            (date(2026, 6, 9), True),
            (date(2026, 9, 30), True),
            (date(2026, 10, 1), False),
            (date(2026, 10, 2), False),
            (date(2026, 10, 3), False),
            (date(2026, 10, 4), False),
            (date(2026, 10, 5), False),
            (date(2026, 10, 6), False),
            (date(2026, 10, 7), False),
            (date(2026, 10, 8), True),
            (date(2026, 10, 9), True),
        ],
    )

    # Friday / Saturday / Sunday -> Monday 2026-06-08 (zero Friday/Saturday drift).
    assert store.first_trading_day_strictly_after(date(2026, 6, 5)) == date(2026, 6, 8)
    assert store.first_trading_day_strictly_after(date(2026, 6, 6)) == date(2026, 6, 8)
    assert store.first_trading_day_strictly_after(date(2026, 6, 7)) == date(2026, 6, 8)
    assert store.first_trading_day_strictly_after(date(2026, 6, 8)) == date(2026, 6, 9)

    # Multi-day holiday: pre-holiday Wed and every closed day -> Thu 2026-10-08.
    assert store.first_trading_day_strictly_after(date(2026, 9, 30)) == date(
        2026, 10, 8
    )
    for day_num in range(1, 8):
        assert store.first_trading_day_strictly_after(date(2026, 10, day_num)) == date(
            2026, 10, 8
        )

    # Fail closed beyond calendar right boundary.
    with pytest.raises(LookupError):
        store.first_trading_day_strictly_after(date(2026, 10, 9))
    with pytest.raises(LookupError):
        store.first_trading_day_strictly_after(date(2026, 10, 10))

    # offset_trading_days (+2 from Fri = Tue; +2 from Wed before holiday = Fri Oct 9).
    assert store.offset_trading_days(date(2026, 6, 5), 2) == date(2026, 6, 9)
    assert store.offset_trading_days(date(2026, 9, 30), 2) == date(2026, 10, 9)
