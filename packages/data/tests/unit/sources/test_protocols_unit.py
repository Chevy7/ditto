"""Tests for domain-level Fetcher Protocols and SourceRegistry."""

from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest
from ditto_data.sources.protocols import (
    CapitalFetcher,
    FundamentalFetcher,
    MacroFetcher,
    MarketFetcher,
    MetadataFetcher,
)
from ditto_data.sources.registry import SourceRegistry

# ---------------------------------------------------------------------------
# Helpers: concrete implementations for Protocol structural typing tests
#
# 各 stub 只实现测试真实消费的成员；协议其余成员按真实签名补齐并
# raise AssertionError fail-closed（stub 误被当真实源调用时立即暴露）。
# ---------------------------------------------------------------------------


class _StubMetadataFetcher:
    """Stub implementing MetadataFetcher Protocol."""

    def fetch_stock_basic(self, source_ticker: str | None = None) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_etf_basic(self) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_index_basic(self) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_calendar(self, start_date: str, end_date: str) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_sw_industry(self, level: int | None = 1) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_csrc_industry(self) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")

    def fetch_sw_industry_concepts(
        self,
        asof_date: str | None = None,
        level: int = 1,
        *,
        knowledge_date: date | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()


class _StubMarketFetcher:
    """Stub implementing MarketFetcher Protocol."""

    def fetch_stock_daily(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_etf_daily(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_index_daily(
        self,
        trade_date: str | None = None,
        ts_codes: list[str] | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_global_index_daily(
        self,
        codes: list[str],
        start_date: str,
        end_date: str,
        *,
        observed_at: datetime | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_adj_factor(self, trade_date: str) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_adj_factor_by_ticker(
        self,
        ts_code: str,
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_fund_adj(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_etf_dividend(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_fund_nav(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")

    def fetch_stock_status(self, trade_date: str) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_stock_limit(self, trade_date: str) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")

    def fetch_st_history(
        self,
        ts_code: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")

    def fetch_limit_list(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")

    def fetch_fund_share(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")

    def fetch_name_history(
        self,
        ts_code: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")


class _StubFundamentalFetcher:
    """Stub implementing FundamentalFetcher Protocol."""

    def fetch_fund_holders(self, source_ticker: str | None = None) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_balance_sheet(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_income_statement(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_cash_flow(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_dividend(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_dividend_range(self, start_date: str, end_date: str) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_corporate_actions(self, trade_date: str) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_fina_indicator(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")

    def fetch_earnings_forecast(
        self,
        ann_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")

    def fetch_earnings_express(
        self,
        ann_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")


class _StubCapitalFetcher:
    """Stub implementing CapitalFetcher Protocol."""

    def fetch_valuation_metrics(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_margin_trading(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_pledge_ratio(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_index_weight(
        self,
        index_code: str,
        trade_date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")

    def fetch_index_valuation(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")

    def fetch_moneyflow(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")

    def fetch_cyq_perf(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")

    def fetch_top_list(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")

    def fetch_top_inst(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        raise AssertionError("stub member not exercised by these tests")


class _StubMacroFetcher:
    """Stub implementing MacroFetcher Protocol."""

    def fetch_macro_indicators(self, trade_date: str) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_macro_indicators_by_codes(
        self,
        codes: list[str],
        start_date: str,
        end_date: str,
        *,
        observed_on: date | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_fx_daily(
        self,
        ts_codes: list[str],
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_commodities(
        self,
        codes: list[str],
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def fetch_metal_daily(
        self,
        codes: list[str],
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        return pl.DataFrame()


class _StubFullSource(
    _StubMetadataFetcher,
    _StubMarketFetcher,
    _StubFundamentalFetcher,
    _StubCapitalFetcher,
    _StubMacroFetcher,
):
    """Stub implementing all 5 Fetcher Protocols."""

    pass


# ---------------------------------------------------------------------------
# Protocol structural typing tests
# ---------------------------------------------------------------------------


class TestMetadataFetcherProtocol:
    def test_structural_subtyping(self) -> None:
        stub = _StubMetadataFetcher()
        source: MetadataFetcher = stub
        assert source.fetch_stock_basic().shape == (0, 0)

    def test_all_methods_callable(self) -> None:
        stub = _StubMetadataFetcher()
        stub.fetch_stock_basic()
        stub.fetch_etf_basic()
        stub.fetch_index_basic()
        stub.fetch_calendar("2024-01-01", "2024-12-31")
        stub.fetch_sw_industry(level=2)
        stub.fetch_sw_industry_concepts(level=1, knowledge_date=date(2026, 9, 1))


class TestMarketFetcherProtocol:
    def test_structural_subtyping(self) -> None:
        stub = _StubMarketFetcher()
        source: MarketFetcher = stub
        assert source.fetch_stock_daily("2024-01-02").shape == (0, 0)

    def test_all_methods_callable(self) -> None:
        stub = _StubMarketFetcher()
        stub.fetch_stock_daily("2024-01-02")
        stub.fetch_etf_daily("2024-01-02")
        stub.fetch_index_daily("2024-01-02")
        stub.fetch_global_index_daily(
            ["SPX"],
            "2024-03-25",
            "2024-04-02",
            observed_at=datetime(2026, 9, 1, tzinfo=UTC),
        )
        stub.fetch_adj_factor("2024-01-02")
        stub.fetch_adj_factor_by_ticker("000001.SZ", "20240101", "20240131")
        stub.fetch_fund_adj("2024-01-02")
        stub.fetch_stock_status("2024-01-02")


class TestFundamentalFetcherProtocol:
    def test_structural_subtyping(self) -> None:
        stub = _StubFundamentalFetcher()
        source: FundamentalFetcher = stub
        assert source.fetch_balance_sheet("2024-01-02").shape == (0, 0)

    def test_all_methods_callable(self) -> None:
        stub = _StubFundamentalFetcher()
        stub.fetch_balance_sheet("2024-01-02")
        stub.fetch_income_statement("2024-01-02")
        stub.fetch_cash_flow("2024-01-02")
        stub.fetch_dividend("2024-01-02")
        stub.fetch_corporate_actions("2024-01-02")


class TestCapitalFetcherProtocol:
    def test_structural_subtyping(self) -> None:
        stub = _StubCapitalFetcher()
        source: CapitalFetcher = stub
        assert source.fetch_valuation_metrics("2024-01-02").shape == (0, 0)

    def test_all_methods_callable(self) -> None:
        stub = _StubCapitalFetcher()
        stub.fetch_valuation_metrics("2024-01-02")
        stub.fetch_margin_trading("2024-01-02")
        stub.fetch_pledge_ratio("2024-01-02")


class TestMacroFetcherProtocol:
    def test_structural_subtyping(self) -> None:
        stub = _StubMacroFetcher()
        source: MacroFetcher = stub
        assert source.fetch_macro_indicators("2024-01-02").shape == (0, 0)

    def test_all_methods_callable(self) -> None:
        stub = _StubMacroFetcher()
        stub.fetch_macro_indicators("2024-01-02")
        stub.fetch_fx_daily(["USDCNH.FXCM"], "2024-01-01", "2024-01-31")
        stub.fetch_commodities(["COMMOD_WTI"], "2024-01-01", "2024-01-31")
        stub.fetch_metal_daily(["COMMOD_GOLD"], "2024-01-01", "2024-01-31")


class TestFullSource:
    def test_satisfies_all_protocols(self) -> None:
        stub = _StubFullSource()
        metadata: MetadataFetcher = stub
        market: MarketFetcher = stub
        fundamental: FundamentalFetcher = stub
        capital: CapitalFetcher = stub
        macro: MacroFetcher = stub
        assert metadata.fetch_etf_basic().shape == (0, 0)
        assert market.fetch_stock_daily("2024-01-02").shape == (0, 0)
        assert fundamental.fetch_balance_sheet("2024-01-02").shape == (0, 0)
        assert capital.fetch_valuation_metrics("2024-01-02").shape == (0, 0)
        assert macro.fetch_macro_indicators("2024-01-02").shape == (0, 0)


# ---------------------------------------------------------------------------
# SourceRegistry tests
# ---------------------------------------------------------------------------


class TestSourceRegistry:
    def test_register_and_get(self) -> None:
        registry = SourceRegistry()
        stub = _StubMetadataFetcher()
        registry.register("tushare", MetadataFetcher, stub)

        result = registry.get("tushare", MetadataFetcher)
        assert result is stub

    def test_get_unknown_name_raises(self) -> None:
        registry = SourceRegistry()
        with pytest.raises(ValueError, match="No source registered"):
            registry.get("unknown", MetadataFetcher)

    def test_get_unknown_protocol_raises(self) -> None:
        registry = SourceRegistry()
        stub = _StubMetadataFetcher()
        registry.register("tushare", MetadataFetcher, stub)

        with pytest.raises(ValueError, match="No source registered"):
            registry.get("tushare", MarketFetcher)

    def test_get_all(self) -> None:
        registry = SourceRegistry()
        stub1 = _StubMetadataFetcher()
        stub2 = _StubMetadataFetcher()
        registry.register("tushare", MetadataFetcher, stub1)
        registry.register("fred", MetadataFetcher, stub2)

        all_sources = registry.get_all(MetadataFetcher)
        assert len(all_sources) == 2
        assert stub1 in all_sources
        assert stub2 in all_sources

    def test_get_all_empty(self) -> None:
        registry = SourceRegistry()
        assert registry.get_all(MetadataFetcher) == []

    def test_multiple_protocols(self) -> None:
        registry = SourceRegistry()
        full = _StubFullSource()
        registry.register("tushare", MetadataFetcher, full)
        registry.register("tushare", MarketFetcher, full)
        registry.register("tushare", FundamentalFetcher, full)

        assert registry.get("tushare", MetadataFetcher) is full
        assert registry.get("tushare", MarketFetcher) is full
        assert registry.get("tushare", FundamentalFetcher) is full

    def test_replace_registration(self) -> None:
        registry = SourceRegistry()
        old = _StubMetadataFetcher()
        new = _StubMetadataFetcher()
        registry.register("tushare", MetadataFetcher, old)
        registry.register("tushare", MetadataFetcher, new)

        assert registry.get("tushare", MetadataFetcher) is new
        assert registry.get_all(MetadataFetcher) == [new]

    def test_type_safety(self) -> None:
        registry = SourceRegistry()
        registry.register("tushare", MetadataFetcher, _StubMetadataFetcher())

        result: MetadataFetcher = registry.get("tushare", MetadataFetcher)
        assert result.fetch_etf_basic().shape == (0, 0)

    def test_lazy_factory_lifecycle_and_default_10_source_registry(self) -> None:
        from typing import Any, cast

        from ditto_data.config import DataSourceSettings
        from ditto_data.di.sources import build_lake_source_registry
        from ditto_data.intraday_cache.protocols import (
            IntradayBarSourcePort,
            IntradayFallbackBarSourcePort,
        )
        from ditto_data.sources.protocols import (
            BinanceKlinesClientPort,
            CnbcBatchQuoteClientPort,
            CnBondYieldProviderPort,
            FredMacroSyncPort,
            FuyaoEmergencySourcePort,
            TwelveDataClientPort,
            YahooChartClientPort,
        )

        settings = DataSourceSettings(
            tushare_token="tok",
            fred_api_key="fred-key",
            fuyao_api_key="fy-key",
            twelvedata_api_key="td-key",
        )
        registry = build_lake_source_registry(
            source_settings=settings,
            tushare_source=cast(Any, _StubFullSource()),
        )
        with registry:
            assert set(registry.registered_sources()) == {
                "binance",
                "cn_bond",
                "cnbc",
                "eltdx",
                "fred",
                "fuyao",
                "tencent",
                "tushare",
                "twelvedata",
                "yahoo",
            }
            assert registry.has("binance", BinanceKlinesClientPort)
            assert registry.has("yahoo", YahooChartClientPort)
            assert registry.has("twelvedata", TwelveDataClientPort)
            assert registry.has("cnbc", CnbcBatchQuoteClientPort)
            assert registry.has("cn_bond", CnBondYieldProviderPort)
            assert registry.has("fred", FredMacroSyncPort)
            assert registry.has("fuyao", FuyaoEmergencySourcePort)
            assert registry.has("eltdx", IntradayBarSourcePort)
            assert registry.has("tencent", IntradayFallbackBarSourcePort)
            assert registry.try_get("missing", MetadataFetcher) is None

    def test_descriptor_registry_validation_invariants(self) -> None:
        from ditto_data.ingestion.descriptors import (
            DEFAULT_DESCRIPTOR_REGISTRY,
            DatasetDescriptorRegistry,
            DatasetIngestionDescriptor,
        )

        assert len(DEFAULT_DESCRIPTOR_REGISTRY.all_descriptors()) == 39
        eq_desc = DEFAULT_DESCRIPTOR_REGISTRY.get("eq_bar_daily")
        assert eq_desc.wave == "wave1"
        assert eq_desc.criticality == "C0"

        with pytest.raises(ValueError, match="Duplicate"):
            DatasetDescriptorRegistry([eq_desc, eq_desc], require_complete=False)
        with pytest.raises(ValueError, match="Incomplete"):
            DatasetDescriptorRegistry([eq_desc], require_complete=True)
        from ditto_data.sources.protocols import SourceId

        bad_meta = DatasetIngestionDescriptor(
            dataset_key="eq_bar_daily",
            wave="wave2",
            criticality="C0",
            hard_dependencies=(),
            required_sources=(SourceId.TUSHARE,),
            extract_and_shape=eq_desc.extract_and_shape,
        )
        with pytest.raises(ValueError, match="metadata mismatch"):
            DatasetDescriptorRegistry([bad_meta], require_complete=False)

    def test_close_continues_after_error_and_recreates_owned_tencent_and_eltdx(
        self,
    ) -> None:
        from typing import Any, cast

        from ditto_data.config import DataSourceSettings
        from ditto_data.di.sources import build_lake_source_registry
        from ditto_data.intraday_cache.protocols import (
            IntradayBarSourcePort,
            IntradayFallbackBarSourcePort,
            LiveQuoteFallbackSourcePort,
        )
        from ditto_data.sources.eltdx import EldtxIntradayAdapter
        from ditto_data.sources.protocols import EltdxEmergencyBarPort, SourceId
        from ditto_data.sources.tencent import TencentIfzqFallbackSource

        closed_order: list[str] = []

        class _Closeable:
            def __init__(self, label: str, *, fail: bool = False) -> None:
                self.label = label
                self.fail = fail

            def close(self) -> None:
                closed_order.append(self.label)
                if self.fail:
                    raise RuntimeError(f"boom:{self.label}")

        reg = SourceRegistry()
        reg.register_factory(
            "first", MetadataFetcher, lambda: cast(Any, _Closeable("first"))
        )
        reg.register_factory(
            "second", MetadataFetcher, lambda: cast(Any, _Closeable("second"))
        )
        reg.register_factory(
            "third",
            MetadataFetcher,
            lambda: cast(Any, _Closeable("third", fail=True)),
        )
        reg.get("first", MetadataFetcher)
        reg.get("second", MetadataFetcher)
        reg.get("third", MetadataFetcher)

        with pytest.raises(RuntimeError, match="boom:third"):
            reg.close()
        assert closed_order == ["third", "second", "first"]

        # Shared lazy singletons for eltdx & tencent close cleanly and recreate fresh.
        lake_reg = build_lake_source_registry(
            source_settings=DataSourceSettings(tushare_token="tok")
        )
        eltdx_bar = lake_reg.get(SourceId.ELTDX, IntradayBarSourcePort)
        eltdx_emg = lake_reg.get(SourceId.ELTDX, EltdxEmergencyBarPort)
        assert eltdx_bar is eltdx_emg
        assert isinstance(eltdx_bar, EldtxIntradayAdapter)

        tencent_bar = lake_reg.get(SourceId.TENCENT, IntradayFallbackBarSourcePort)
        tencent_quote = lake_reg.get(SourceId.TENCENT, LiveQuoteFallbackSourcePort)
        assert tencent_bar is tencent_quote
        assert isinstance(tencent_bar, TencentIfzqFallbackSource)

        tencent_client = tencent_bar._client
        assert not tencent_client.is_closed
        lake_reg.close()
        assert tencent_client.is_closed

        # Next access after close() materializes a fresh live client, not a closed one.
        tencent_after = lake_reg.get(SourceId.TENCENT, IntradayFallbackBarSourcePort)
        assert isinstance(tencent_after, TencentIfzqFallbackSource)
        assert tencent_after is not tencent_bar
        assert not tencent_after._client.is_closed
        lake_reg.close()

    def test_shared_factory_partial_override_decouples_group_and_close_safe(
        self,
    ) -> None:
        """Finding #1: overriding one protocol in a shared group decouples siblings."""
        from typing import Any, cast

        class _ClosableStub:
            def __init__(self, tag: str) -> None:
                self.tag = tag
                self.closed = False

            def close(self) -> None:
                self.closed = True

        # (a) register() overrides one protocol in a shared group.
        reg = SourceRegistry()
        reg.register_shared_factory(
            "svc",
            (MetadataFetcher, MarketFetcher),
            lambda: _ClosableStub("shared"),
        )
        custom_p1 = _ClosableStub("custom_p1")
        reg.register("svc", MetadataFetcher, cast(Any, custom_p1))
        p2 = cast(Any, reg.get("svc", MarketFetcher))
        assert p2.tag == "shared"
        assert reg.get("svc", MetadataFetcher) is custom_p1
        reg.close()
        assert p2.closed is True
        resolved_p1 = cast(Any, reg.get("svc", MetadataFetcher))
        assert resolved_p1 is custom_p1
        assert resolved_p1.closed is False

        # (b) register_factory() overrides one protocol in a shared group.
        reg2 = SourceRegistry()
        reg2.register_shared_factory(
            "svc",
            (MetadataFetcher, MarketFetcher),
            lambda: _ClosableStub("shared"),
        )
        reg2.register_factory(
            "svc", MetadataFetcher, lambda: cast(Any, _ClosableStub("f2"))
        )
        assert cast(Any, reg2.get("svc", MarketFetcher)).tag == "shared"
        assert cast(Any, reg2.get("svc", MetadataFetcher)).tag == "f2"
        reg2.close()

        # (c) second register_shared_factory() re-groups one protocol cleanly.
        reg3 = SourceRegistry()
        reg3.register_shared_factory(
            "svc",
            (MetadataFetcher, MarketFetcher),
            lambda: _ClosableStub("g1"),
        )
        reg3.register_shared_factory(
            "svc",
            (MetadataFetcher, CapitalFetcher),
            lambda: _ClosableStub("g2"),
        )
        m = cast(Any, reg3.get("svc", MarketFetcher))
        meta = cast(Any, reg3.get("svc", MetadataFetcher))
        cap = cast(Any, reg3.get("svc", CapitalFetcher))
        assert m.tag == "g1"
        assert meta.tag == "g2"
        assert cap is meta
        reg3.close()

    def test_canonical_bootstrap_order_respects_companion_coverage_anchors(
        self,
    ) -> None:
        """Finding #3: companion datasets bootstrap strictly after their bar anchors."""
        from ditto_data.lake.layout import LAKE_DATASET_SPECS
        from ditto_data.services.lake_runtime import CANONICAL_BOOTSTRAP_DATASETS

        order = CANONICAL_BOOTSTRAP_DATASETS
        for ds_key, spec in LAKE_DATASET_SPECS.items():
            if spec.companion_coverage_anchor is None or ds_key not in order:
                continue
            anchor = spec.companion_coverage_anchor[0]
            assert anchor in order
            assert order.index(anchor) < order.index(ds_key), (
                f"{anchor} must bootstrap before companion {ds_key}"
            )

    def test_sources_provider_explicit_instances_tushare_factory_and_fred_filter(
        self, tmp_path: Path
    ) -> None:
        """Cover explicit fred/fuyao/cn_bond DI registration & FRED catalog filter."""
        from typing import Any, cast

        from ditto_data.catalog.macro_indicators import list_fred_indicators
        from ditto_data.config import DataSourceSettings
        from ditto_data.di.sources import SourcesProvider, build_lake_source_registry
        from ditto_data.reference.store import ReferenceStore
        from ditto_data.sources.protocols import (
            CnBondYieldProviderPort,
            FuyaoEmergencySourcePort,
            SourceId,
        )

        # list_fred_indicators filters by category & frequency
        all_ind = list_fred_indicators()
        assert len(all_ind) > 0
        sample = all_ind[0]
        by_cat = list_fred_indicators(category=sample.category)
        assert sample in by_cat
        by_freq = list_fred_indicators(frequency=sample.frequency)
        assert sample in by_freq

        # Explicit fred_source, fuyao_source, cn_bond_provider instances registered
        stub_fred = _StubFullSource()
        stub_fuyao = _StubFullSource()
        stub_bond = cast(CnBondYieldProviderPort, object())
        reg = build_lake_source_registry(
            source_settings=DataSourceSettings(tushare_token="tok"),
            fred_source=cast(Any, stub_fred),
            fuyao_source=cast(Any, stub_fuyao),
            cn_bond_provider=stub_bond,
        )
        assert reg.get(SourceId.FRED, MacroFetcher) is stub_fred
        assert reg.get(SourceId.FUYAO, FuyaoEmergencySourcePort) is stub_fuyao
        assert reg.get(SourceId.CN_BOND, CnBondYieldProviderPort) is stub_bond
        reg.close()

        # SourcesProvider.source_registry registers lazy TushareSource when token set
        provider = SourcesProvider()
        ref = ReferenceStore(tmp_path / "state")
        gen = provider.source_registry(
            data_source_settings=DataSourceSettings(tushare_token="tok-di"),
            reference_store=ref,
            fred_source=None,
            fuyao_source=None,
        )
        di_reg = next(gen)
        assert di_reg.has(SourceId.TUSHARE, MetadataFetcher)
        assert di_reg.has(SourceId.TUSHARE, MarketFetcher)
        try:
            next(gen)
        except StopIteration:
            pass
