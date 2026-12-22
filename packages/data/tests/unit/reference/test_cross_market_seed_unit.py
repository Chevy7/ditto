"""Unit tests for cross-market master seeding & O(1) alias resolution (G8A)."""

from __future__ import annotations

from pathlib import Path

import pytest
from ditto_data.reference.cross_market_seed import (
    CROSS_MARKET_FUTURES_SPECS,
    CROSS_MARKET_INSTRUMENT_SEEDS,
    seed_cross_market_instruments,
)
from ditto_data.reference.store import ReferenceStore


@pytest.mark.unit
class TestCrossMarketSeed:
    """Idempotent 6-category seeding, futures spot bindings, and O(1) alias lookup."""

    def test_seeds_all_six_categories_and_is_100_percent_idempotent(
        self, tmp_path: Path
    ) -> None:
        store = ReferenceStore(tmp_path)

        first = seed_cross_market_instruments(store)
        second = seed_cross_market_instruments(store)

        assert first.instrument_ids == second.instrument_ids
        assert first.futures_products_written == len(CROSS_MARKET_FUTURES_SPECS)
        assert first.aliases_written > 0
        assert store.integrity_check() == "ok"

        # Verify all 6 categories are registered with first-class instrument_ids.
        by_class = {
            ac: {r.vendor_code for r in store.list_instruments(asset_class=ac)}
            for ac in ("crypto", "rate", "commodity", "futures", "fx", "index")
        }
        assert by_class["crypto"] == {"BTCUSDT", "ETHUSDT", "SOLUSDT"}
        assert {"US3M", "US2Y", "US5Y", "US10Y", "US30Y"} <= by_class["rate"]
        assert {"CN1Y", "CN2Y", "CN5Y", "CN10Y", "CN30Y"} <= by_class["rate"]
        assert {"XAUUSD", "XAGUSD", "AU9999", "AUTD", "AGTD"} <= by_class["commodity"]
        assert {
            "ES",
            "NQ",
            "YM",
            "GC",
            "SI",
            "HG",
            "CL",
            "BZ",
            "IF",
            "IH",
            "IC",
            "IM",
            "AU",
            "AG",
            "CU",
            "SC",
            "RB",
            "I",
        } <= by_class["futures"]
        assert {
            "DXY",
            "USDCNH",
            "USDCNY",
            "EURUSD",
            "USDJPY",
            "GBPUSD",
            "AUDUSD",
            "USDCAD",
        } <= by_class["fx"]
        assert {
            "SPX",
            "NDX",
            "DJI",
            "RUT",
            "SOX",
            "VIX",
            "HSI",
            "HSTECH",
            "N225",
            "KS11",
            "TWII",
            "GDAXI",
            "FTSE",
            "FCHI",
            "STOXX50E",
            "XIN9",
        } <= by_class["index"]
        assert len(CROSS_MARKET_INSTRUMENT_SEEDS) >= 50

    def test_multi_source_aliases_resolve_in_o1_from_memory_snapshot(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = ReferenceStore(tmp_path)
        result = seed_cross_market_instruments(store)

        # Prime snapshot once, then forbid any SQLite _connect calls to prove O(1) hit.
        assert (
            store.resolve_instrument_id("BTCUSDT", source="binance")
            == (result.instrument_ids["BTCUSDT"])
        )

        def _forbid_sqlite(*_args: object, **_kwargs: object) -> object:
            msg = "resolve_instrument_id must hit O(1) in-memory snapshot"
            raise AssertionError(msg)

        monkeypatch.setattr(store, "_connect", _forbid_sqlite)

        expected_aliases = [
            ("binance", "BTCUSDT", "BTCUSDT"),
            ("binance", "SOLUSDT", "SOLUSDT"),
            ("fred", "DGS10", "US10Y"),
            ("cnbc", "US2Y", "US2Y"),
            ("twelvedata", "USD/CNH", "USDCNH"),
            ("tushare", "USDCNH.FXCM", "USDCNH"),
            ("cnbc", ".DXY", "DXY"),
            ("yahoo", "DX-Y.NYB", "DXY"),
            ("twelvedata", "XAU/USD", "XAUUSD"),
            ("tushare", "XAUUSD.FXCM", "XAUUSD"),
            ("cnbc", "XAU=", "XAUUSD"),
            ("eltdx", "46:Au99.99", "AU9999"),
            ("yahoo", "ES=F", "ES"),
            ("cnbc", "@SP.1", "ES"),
            ("eltdx", "16:GC00W", "GC"),
            ("eltdx", "18:YM00W", "YM"),
            ("yahoo", "^NDX", "NDX"),
            ("cnbc", ".HSTECH", "HSTECH"),
            ("tushare", "HKTECH", "HSTECH"),
            ("eltdx", "12:CNY0", "XIN9"),
            ("fred", "COMMOD_WTI", "CL"),
            ("fred", "VIX_30D", "VIX"),
        ]
        for source, alias_code, canonical in expected_aliases:
            resolved = store.resolve_instrument_id(alias_code, source=source)
            assert resolved == result.instrument_ids[canonical], (
                f"Expected ({source}, {alias_code}) -> {canonical}"
            )

    def test_futures_product_spot_instrument_bindings(self, tmp_path: Path) -> None:
        store = ReferenceStore(tmp_path)
        result = seed_cross_market_instruments(store)

        expected_spot_links = {
            "ES": "SPX",
            "NQ": "NDX",
            "YM": "DJI",
            "GC": "XAUUSD",
            "SI": "XAGUSD",
            "IF": "000300.SH",
            "IH": "000016.SH",
            "IC": "000905.SH",
            "IM": "000852.SH",
            "AU": "AU9999",
            "AG": "AGTD",
        }
        for product_code, spot_code in expected_spot_links.items():
            fp = store.get_futures_product(product_code)
            assert fp is not None, f"Missing futures_product {product_code}"
            assert fp.instrument_id == result.instrument_ids[product_code]
            assert fp.spot_instrument_id == result.instrument_ids[spot_code]

        # Commodities without a spot benchmark keep nullable spot_instrument_id.
        cl_fp = store.get_futures_product("CL")
        assert cl_fp is not None
        assert cl_fp.spot_instrument_id is None

    def test_source_codes_has_zero_hardcoded_magic_instrument_ids(self) -> None:
        """Exit gate: source_codes.py has zero 4_000_00*/5_000_00* constants."""
        from ditto_data.models import source_codes

        for retired in (
            "COMMODITY_CODE_TO_INSTRUMENT_ID",
            "VIX_CODE_TO_INSTRUMENT_ID",
            "FX_CODE_TO_INSTRUMENT_ID",
            "SINA_FOREIGN_FUTURES",
        ):
            assert not hasattr(source_codes, retired), f"{retired} must be retired"

        for name, value in vars(source_codes).items():
            if name.startswith("_"):
                continue
            if isinstance(value, dict):
                for item in value.values():
                    assert not isinstance(item, int), (
                        f"Hardcoded int constant found in source_codes.{name}"
                    )

    def test_reconciles_preexisting_g5_hktech_and_csx5p_without_identity_split(
        self, tmp_path: Path
    ) -> None:
        """F2 regression: existing G5 HKTECH/CSX5P keep single instrument_id."""
        from datetime import date

        from ditto_data.reference.store import InstrumentRegistrationSpec

        store = ReferenceStore(tmp_path)
        pre = store.register_instruments(
            [
                InstrumentRegistrationSpec(
                    asset_class="index",
                    vendor_code="HKTECH",
                    exchange="HKEX",
                    ticker="HKTECH",
                    name="HKTECH",
                    market_region="HK",
                    currency="HKD",
                ),
                InstrumentRegistrationSpec(
                    asset_class="index",
                    vendor_code="CSX5P",
                    exchange="GLOBAL",
                    ticker="CSX5P",
                    name="CSX5P",
                    market_region="GLOBAL",
                    currency="EUR",
                ),
            ]
        )
        hktech_id = pre["HKTECH"]
        csx5p_id = pre["CSX5P"]

        first = seed_cross_market_instruments(store)
        second = seed_cross_market_instruments(store)
        assert first.instrument_ids == second.instrument_ids
        assert first.instrument_ids["HSTECH"] == hktech_id
        assert first.instrument_ids["STOXX50E"] == csx5p_id

        # Resolution agrees with and without as_of_date across all sources.
        day = date(2026, 1, 5)
        assert store.resolve_instrument_id("HKTECH", source="tushare") == hktech_id
        assert (
            store.resolve_instrument_id("HKTECH", as_of_date=day, source="tushare")
            == hktech_id
        )
        assert store.resolve_instrument_id("HSTECH", source="tushare") == hktech_id
        assert store.resolve_instrument_id(".HSTECH", source="cnbc") == hktech_id
        assert store.resolve_instrument_id("CSX5P", source="tushare") == csx5p_id
        assert (
            store.resolve_instrument_id("CSX5P", as_of_date=day, source="tushare")
            == csx5p_id
        )
        assert store.resolve_instrument_id("STOXX50E", source="tushare") == csx5p_id
        assert store.resolve_instrument_id(".STOXX50E", source="cnbc") == csx5p_id

    def test_seeds_all_20_official_tushare_global_index_codes(
        self, tmp_path: Path
    ) -> None:
        """Spec A2 regression: all 20 CORE_GLOBAL_INDICES resolve via tushare."""
        from ditto_data.ingestion.fetchers.indices_futures import CORE_GLOBAL_INDICES

        store = ReferenceStore(tmp_path)
        seed_cross_market_instruments(store)
        for code in CORE_GLOBAL_INDICES:
            assert store.resolve_instrument_id(code, source="tushare") is not None, (
                f"Missing Tushare index_global code {code}"
            )
