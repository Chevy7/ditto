"""Idempotent 6-category cross-market reference master seeder (local-224 G8A)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Final

from ditto_kernel.reference import (
    FuturesProductRow,
    InstrumentMasterRow,
    MarketRegion,
    ReferenceAssetClass,
)

from ditto_data.reference.store import InstrumentRegistrationSpec, ReferenceStore

__all__ = [
    "CROSS_MARKET_ALIAS_SOURCES",
    "CROSS_MARKET_FUTURES_SPECS",
    "CROSS_MARKET_INSTRUMENT_SEEDS",
    "EXCHANGE_REPO_SEEDS",
    "CrossMarketFuturesSpec",
    "CrossMarketInstrumentSeed",
    "CrossMarketSeedResult",
    "seed_cross_market_instruments",
    "seed_exchange_repo_instruments",
]

DEFAULT_ALIAS_EFFECTIVE_FROM: Final[date] = date(2000, 1, 1)

CROSS_MARKET_ALIAS_SOURCES: Final[tuple[str, ...]] = (
    "tushare",
    "fred",
    "twelvedata",
    "yahoo",
    "binance",
    "cnbc",
    "eltdx",
)


@dataclass(frozen=True, slots=True)
class CrossMarketInstrumentSeed:
    """Declarative cross-market master seed row + multi-source aliases."""

    asset_class: ReferenceAssetClass
    vendor_code: str
    ticker: str
    name: str
    exchange: str
    market_region: MarketRegion
    currency: str
    aliases: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class CrossMarketFuturesSpec:
    """Declarative ``reference.futures_product`` row with optional spot binding."""

    product_code: str
    spot_vendor_code: str | None
    exchange: str
    contract_multiplier: float
    default_margin_ratio: float


@dataclass(frozen=True, slots=True)
class CrossMarketSeedResult:
    """Summary returned by ``seed_cross_market_instruments``."""

    instrument_ids: dict[str, int]
    aliases_written: int
    futures_products_written: int


# ---------------------------------------------------------------------------
# Six orthogonal cross-market asset categories (zero hardcoded integer IDs)
# ---------------------------------------------------------------------------

_CRYPTO_SEEDS: Final[tuple[CrossMarketInstrumentSeed, ...]] = (
    CrossMarketInstrumentSeed(
        asset_class="crypto",
        vendor_code="BTCUSDT",
        ticker="BTCUSDT",
        name="比特币 BTC/USDT",
        exchange="BINANCE",
        market_region="GLOBAL",
        currency="USDT",
        aliases=(("binance", "BTCUSDT"),),
    ),
    CrossMarketInstrumentSeed(
        asset_class="crypto",
        vendor_code="ETHUSDT",
        ticker="ETHUSDT",
        name="以太坊 ETH/USDT",
        exchange="BINANCE",
        market_region="GLOBAL",
        currency="USDT",
        aliases=(("binance", "ETHUSDT"),),
    ),
    CrossMarketInstrumentSeed(
        asset_class="crypto",
        vendor_code="SOLUSDT",
        ticker="SOLUSDT",
        name="索拉纳 SOL/USDT",
        exchange="BINANCE",
        market_region="GLOBAL",
        currency="USDT",
        aliases=(("binance", "SOLUSDT"),),
    ),
)

_RATE_SEEDS: Final[tuple[CrossMarketInstrumentSeed, ...]] = (
    # US Treasury Yields
    CrossMarketInstrumentSeed(
        asset_class="rate",
        vendor_code="US3M",
        ticker="US3M",
        name="美国 3 月期国债收益率",
        exchange="UST",
        market_region="US",
        currency="USD",
        aliases=(
            ("fred", "DGS3MO"),
            ("fred", "US_BOND_YIELD_3MO"),
            ("cnbc", "US3M"),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="rate",
        vendor_code="US2Y",
        ticker="US2Y",
        name="美国 2 年期国债收益率",
        exchange="UST",
        market_region="US",
        currency="USD",
        aliases=(
            ("fred", "DGS2"),
            ("fred", "US_BOND_YIELD_2Y"),
            ("cnbc", "US2Y"),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="rate",
        vendor_code="US5Y",
        ticker="US5Y",
        name="美国 5 年期国债收益率",
        exchange="UST",
        market_region="US",
        currency="USD",
        aliases=(
            ("fred", "DGS5"),
            ("fred", "US_BOND_YIELD_5Y"),
            ("cnbc", "US5Y"),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="rate",
        vendor_code="US10Y",
        ticker="US10Y",
        name="美国 10 年期国债收益率",
        exchange="UST",
        market_region="US",
        currency="USD",
        aliases=(
            ("fred", "DGS10"),
            ("fred", "US_BOND_YIELD_10Y"),
            ("cnbc", "US10Y"),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="rate",
        vendor_code="US30Y",
        ticker="US30Y",
        name="美国 30 年期国债收益率",
        exchange="UST",
        market_region="US",
        currency="USD",
        aliases=(
            ("fred", "DGS30"),
            ("fred", "US_BOND_YIELD_30Y"),
            ("cnbc", "US30Y"),
        ),
    ),
    # China Sovereign Yields
    CrossMarketInstrumentSeed(
        asset_class="rate",
        vendor_code="CN1Y",
        ticker="CN1Y",
        name="中国 1 年期国债收益率",
        exchange="CCDC",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "CN_BOND_YIELD_1Y"), ("tushare", "1011000.IB:1Y")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="rate",
        vendor_code="CN2Y",
        ticker="CN2Y",
        name="中国 2 年期国债收益率",
        exchange="CCDC",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "CN_BOND_YIELD_2Y"), ("tushare", "1011000.IB:2Y")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="rate",
        vendor_code="CN5Y",
        ticker="CN5Y",
        name="中国 5 年期国债收益率",
        exchange="CCDC",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "CN_BOND_YIELD_5Y"), ("tushare", "1011000.IB:5Y")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="rate",
        vendor_code="CN10Y",
        ticker="CN10Y",
        name="中国 10 年期国债收益率",
        exchange="CCDC",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "CN_BOND_YIELD_10Y"), ("tushare", "1011000.IB:10Y")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="rate",
        vendor_code="CN30Y",
        ticker="CN30Y",
        name="中国 30 年期国债收益率",
        exchange="CCDC",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "CN_BOND_YIELD_30Y"), ("tushare", "1011000.IB:30Y")),
    ),
)

_COMMODITY_SPOT_SEEDS: Final[tuple[CrossMarketInstrumentSeed, ...]] = (
    CrossMarketInstrumentSeed(
        asset_class="commodity",
        vendor_code="XAUUSD",
        ticker="XAUUSD",
        name="伦敦现货黄金",
        exchange="OTC",
        market_region="GLOBAL",
        currency="USD",
        aliases=(
            ("twelvedata", "XAU/USD"),
            ("tushare", "XAUUSD.FXCM"),
            ("tushare", "COMMOD_GOLD"),
            ("tushare", "GOLD"),
            ("cnbc", "XAU="),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="commodity",
        vendor_code="XAGUSD",
        ticker="XAGUSD",
        name="伦敦现货白银",
        exchange="OTC",
        market_region="GLOBAL",
        currency="USD",
        aliases=(
            ("twelvedata", "XAG/USD"),
            ("tushare", "XAGUSD.FXCM"),
            ("tushare", "COMMOD_SILVER"),
            ("tushare", "SILVER"),
            ("cnbc", "XAG="),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="commodity",
        vendor_code="AU9999",
        ticker="AU9999",
        name="上金所黄金现货 Au99.99",
        exchange="SGE",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "Au99.99"), ("eltdx", "46:Au99.99")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="commodity",
        vendor_code="AUTD",
        ticker="AUTD",
        name="上金所黄金延期 Au(T+D)",
        exchange="SGE",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "Au(T+D)"),),
    ),
    CrossMarketInstrumentSeed(
        asset_class="commodity",
        vendor_code="AGTD",
        ticker="AGTD",
        name="上金所白银延期 Ag(T+D)",
        exchange="SGE",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "Ag(T+D)"),),
    ),
)

_FX_SEEDS: Final[tuple[CrossMarketInstrumentSeed, ...]] = (
    CrossMarketInstrumentSeed(
        asset_class="fx",
        vendor_code="DXY",
        ticker="DXY",
        name="美元指数 DXY",
        exchange="ICE",
        market_region="GLOBAL",
        currency="USD",
        aliases=(("yahoo", "DX-Y.NYB"), ("cnbc", ".DXY")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="fx",
        vendor_code="USDCNH",
        ticker="USDCNH",
        name="美元/离岸人民币",
        exchange="OTC",
        market_region="GLOBAL",
        currency="CNH",
        aliases=(
            ("twelvedata", "USD/CNH"),
            ("tushare", "USDCNH.FXCM"),
            ("cnbc", "CNH="),
            ("eltdx", "10:USDCNH"),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="fx",
        vendor_code="USDCNY",
        ticker="USDCNY",
        name="美元/在岸人民币",
        exchange="CFETS",
        market_region="CN",
        currency="CNY",
        aliases=(
            ("twelvedata", "USD/CNY"),
            ("yahoo", "CNY=X"),
            ("cnbc", "CNY="),
            ("eltdx", "10:USDCNY"),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="fx",
        vendor_code="EURUSD",
        ticker="EURUSD",
        name="欧元/美元",
        exchange="OTC",
        market_region="GLOBAL",
        currency="USD",
        aliases=(
            ("twelvedata", "EUR/USD"),
            ("yahoo", "EURUSD=X"),
            ("tushare", "EURUSD.FXCM"),
            ("cnbc", "EUR="),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="fx",
        vendor_code="USDJPY",
        ticker="USDJPY",
        name="美元/日元",
        exchange="OTC",
        market_region="GLOBAL",
        currency="JPY",
        aliases=(
            ("twelvedata", "USD/JPY"),
            ("yahoo", "JPY=X"),
            ("tushare", "USDJPY.FXCM"),
            ("cnbc", "JPY="),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="fx",
        vendor_code="GBPUSD",
        ticker="GBPUSD",
        name="英镑/美元",
        exchange="OTC",
        market_region="GLOBAL",
        currency="USD",
        aliases=(
            ("twelvedata", "GBP/USD"),
            ("yahoo", "GBPUSD=X"),
            ("tushare", "GBPUSD.FXCM"),
            ("cnbc", "GBP="),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="fx",
        vendor_code="AUDUSD",
        ticker="AUDUSD",
        name="澳元/美元",
        exchange="OTC",
        market_region="GLOBAL",
        currency="USD",
        aliases=(
            ("twelvedata", "AUD/USD"),
            ("yahoo", "AUDUSD=X"),
            ("tushare", "AUDUSD.FXCM"),
            ("cnbc", "AUD="),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="fx",
        vendor_code="USDCAD",
        ticker="USDCAD",
        name="美元/加元",
        exchange="OTC",
        market_region="GLOBAL",
        currency="CAD",
        aliases=(
            ("twelvedata", "USD/CAD"),
            ("yahoo", "CAD=X"),
            ("tushare", "USDCAD.FXCM"),
            ("cnbc", "CAD="),
        ),
    ),
)

_INDEX_SEEDS: Final[tuple[CrossMarketInstrumentSeed, ...]] = (
    # US Core Indices
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="SPX",
        ticker="SPX",
        name="标普 500 指数",
        exchange="US",
        market_region="US",
        currency="USD",
        aliases=(("tushare", "SPX"), ("yahoo", "^GSPC"), ("cnbc", ".SPX")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="NDX",
        ticker="NDX",
        name="纳斯达克 100 指数",
        exchange="US",
        market_region="US",
        currency="USD",
        aliases=(("yahoo", "^NDX"), ("cnbc", ".NDX"), ("eltdx", "12:A_NDX")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="DJI",
        ticker="DJI",
        name="道琼斯工业平均指数",
        exchange="US",
        market_region="US",
        currency="USD",
        aliases=(("tushare", "DJI"), ("yahoo", "^DJI"), ("cnbc", ".DJI")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="IXIC",
        ticker="IXIC",
        name="纳斯达克综合指数",
        exchange="US",
        market_region="US",
        currency="USD",
        aliases=(("tushare", "IXIC"), ("yahoo", "^IXIC"), ("cnbc", ".IXIC")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="RUT",
        ticker="RUT",
        name="罗素 2000 指数",
        exchange="US",
        market_region="US",
        currency="USD",
        aliases=(("tushare", "RUT"), ("yahoo", "^RUT"), ("cnbc", ".RUT")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="SOX",
        ticker="SOX",
        name="费城半导体指数",
        exchange="US",
        market_region="US",
        currency="USD",
        aliases=(("yahoo", "^SOX"), ("cnbc", ".SOX"), ("eltdx", "12:A_SOX")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="VIX",
        ticker="VIX",
        name="CBOE 恐慌指数 VIX",
        exchange="CBOE",
        market_region="US",
        currency="USD",
        aliases=(
            ("yahoo", "^VIX"),
            ("cnbc", ".VIX"),
            ("fred", "VIXCLS"),
            ("fred", "VIX_30D"),
        ),
    ),
    # HK & Asia-Pacific Indices
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="HSI",
        ticker="HSI",
        name="恒生指数",
        exchange="HKEX",
        market_region="HK",
        currency="HKD",
        aliases=(("tushare", "HSI"), ("yahoo", "^HSI"), ("cnbc", ".HSI")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="HSTECH",
        ticker="HSTECH",
        name="恒生科技指数",
        exchange="HKEX",
        market_region="HK",
        currency="HKD",
        aliases=(
            ("tushare", "HKTECH"),
            ("cnbc", ".HSTECH"),
            ("eltdx", "27:HZ5017"),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="N225",
        ticker="N225",
        name="日经 225 指数",
        exchange="TSE",
        market_region="GLOBAL",
        currency="JPY",
        aliases=(("tushare", "N225"), ("yahoo", "^N225"), ("cnbc", ".N225")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="KS11",
        ticker="KS11",
        name="韩国综合指数 KOSPI",
        exchange="KRX",
        market_region="GLOBAL",
        currency="KRW",
        aliases=(("tushare", "KS11"), ("yahoo", "^KS11"), ("cnbc", ".KS11")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="TWII",
        ticker="TWII",
        name="台湾加权指数",
        exchange="TWSE",
        market_region="GLOBAL",
        currency="TWD",
        aliases=(("tushare", "TWII"), ("yahoo", "^TWII"), ("cnbc", ".TWII")),
    ),
    # Europe & Global Indices
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="GDAXI",
        ticker="GDAXI",
        name="德国 DAX 指数",
        exchange="XETRA",
        market_region="GLOBAL",
        currency="EUR",
        aliases=(("tushare", "GDAXI"), ("yahoo", "^GDAXI"), ("cnbc", ".GDAXI")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="FTSE",
        ticker="FTSE",
        name="英国富时 100 指数",
        exchange="LSE",
        market_region="GLOBAL",
        currency="GBP",
        aliases=(("tushare", "FTSE"), ("yahoo", "^FTSE"), ("cnbc", ".FTSE")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="FCHI",
        ticker="FCHI",
        name="法国 CAC 40 指数",
        exchange="EURONEXT",
        market_region="GLOBAL",
        currency="EUR",
        aliases=(("tushare", "FCHI"), ("yahoo", "^FCHI"), ("cnbc", ".FCHI")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="STOXX50E",
        ticker="STOXX50E",
        name="欧洲斯托克 50 指数",
        exchange="STOXX",
        market_region="GLOBAL",
        currency="EUR",
        aliases=(
            ("tushare", "CSX5P"),
            ("yahoo", "^STOXX50E"),
            ("cnbc", ".STOXX50E"),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="XIN9",
        ticker="XIN9",
        name="富时中国 A50 指数",
        exchange="SGX",
        market_region="GLOBAL",
        currency="USD",
        aliases=(("tushare", "XIN9"), ("eltdx", "12:CNY0")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="AS51",
        ticker="AS51",
        name="澳大利亚标普 200 指数",
        exchange="ASX",
        market_region="GLOBAL",
        currency="AUD",
        aliases=(("tushare", "AS51"), ("yahoo", "^AXJO")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="SENSEX",
        ticker="SENSEX",
        name="印度孟买 Sensex 指数",
        exchange="BSE",
        market_region="GLOBAL",
        currency="INR",
        aliases=(("tushare", "SENSEX"), ("yahoo", "^BSESN")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="SPTSX",
        ticker="SPTSX",
        name="加拿大 S&P/TSX 综合指数",
        exchange="TSX",
        market_region="GLOBAL",
        currency="CAD",
        aliases=(("tushare", "SPTSX"), ("yahoo", "^GSPTSE")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="IBOVESPA",
        ticker="IBOVESPA",
        name="巴西圣保罗 IBOVESPA 指数",
        exchange="B3",
        market_region="GLOBAL",
        currency="BRL",
        aliases=(("tushare", "IBOVESPA"), ("yahoo", "^BVSP")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="RTS",
        ticker="RTS",
        name="俄罗斯 RTS 指数",
        exchange="MOEX",
        market_region="GLOBAL",
        currency="USD",
        aliases=(("tushare", "RTS"),),
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="CKLSE",
        ticker="CKLSE",
        name="马来西亚吉隆坡综合指数",
        exchange="MYX",
        market_region="GLOBAL",
        currency="MYR",
        aliases=(("tushare", "CKLSE"), ("yahoo", "^KLSE")),
    ),
    # Domestic CN spot indices required for CFFEX futures_product.spot_instrument_id
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="000300.SH",
        ticker="000300",
        name="沪深300",
        exchange="SSE",
        market_region="CN",
        currency="CNY",
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="000016.SH",
        ticker="000016",
        name="上证50",
        exchange="SSE",
        market_region="CN",
        currency="CNY",
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="000905.SH",
        ticker="000905",
        name="中证500",
        exchange="SSE",
        market_region="CN",
        currency="CNY",
    ),
    CrossMarketInstrumentSeed(
        asset_class="index",
        vendor_code="000852.SH",
        ticker="000852",
        name="中证1000",
        exchange="SSE",
        market_region="CN",
        currency="CNY",
    ),
)

_FUTURES_SEEDS: Final[tuple[CrossMarketInstrumentSeed, ...]] = (
    # Global Continuous Dominant Futures
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="ES",
        ticker="ES",
        name="标普 500 股指期货",
        exchange="CME",
        market_region="US",
        currency="USD",
        aliases=(("yahoo", "ES=F"), ("cnbc", "@SP.1")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="NQ",
        ticker="NQ",
        name="纳斯达克 100 股指期货",
        exchange="CME",
        market_region="US",
        currency="USD",
        aliases=(("yahoo", "NQ=F"), ("cnbc", "@ND.1")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="YM",
        ticker="YM",
        name="道琼斯股指期货",
        exchange="CBOT",
        market_region="US",
        currency="USD",
        aliases=(("yahoo", "YM=F"), ("cnbc", "@DJ.1"), ("eltdx", "18:YM00W")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="GC",
        ticker="GC",
        name="COMEX 黄金期货",
        exchange="COMEX",
        market_region="US",
        currency="USD",
        aliases=(("yahoo", "GC=F"), ("cnbc", "@GC.1"), ("eltdx", "16:GC00W")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="SI",
        ticker="SI",
        name="COMEX 白银期货",
        exchange="COMEX",
        market_region="US",
        currency="USD",
        aliases=(("yahoo", "SI=F"), ("cnbc", "@SI.1"), ("eltdx", "16:SI00W")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="HG",
        ticker="HG",
        name="COMEX 铜期货",
        exchange="COMEX",
        market_region="US",
        currency="USD",
        aliases=(("yahoo", "HG=F"), ("cnbc", "@HG.1"), ("eltdx", "16:HG00W")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="CL",
        ticker="CL",
        name="NYMEX WTI 原油期货",
        exchange="NYMEX",
        market_region="US",
        currency="USD",
        aliases=(
            ("yahoo", "CL=F"),
            ("cnbc", "@CL.1"),
            ("eltdx", "17:CL00W"),
            ("fred", "DCOILWTICO"),
            ("fred", "COMMOD_WTI"),
        ),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="BZ",
        ticker="BZ",
        name="ICE 布伦特原油期货",
        exchange="ICE",
        market_region="GLOBAL",
        currency="USD",
        aliases=(
            ("yahoo", "BZ=F"),
            ("cnbc", "@LCO.1"),
            ("eltdx", "17:BZ00W"),
            ("fred", "DCOILBRENTEU"),
            ("fred", "COMMOD_BRENT"),
        ),
    ),
    # Domestic CN Continuous Dominant Futures
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="IF",
        ticker="IF",
        name="沪深300股指期货",
        exchange="CFFEX",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "IF.CFX"),),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="IH",
        ticker="IH",
        name="上证50股指期货",
        exchange="CFFEX",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "IH.CFX"),),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="IC",
        ticker="IC",
        name="中证500股指期货",
        exchange="CFFEX",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "IC.CFX"),),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="IM",
        ticker="IM",
        name="中证1000股指期货",
        exchange="CFFEX",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "IM.CFX"),),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="AU",
        ticker="AU",
        name="上期所沪金期货",
        exchange="SHFE",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "AU.SHF"),),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="AG",
        ticker="AG",
        name="上期所沪银期货",
        exchange="SHFE",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "AG.SHF"),),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="CU",
        ticker="CU",
        name="上期所沪铜期货",
        exchange="SHFE",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "CU.SHF"),),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="SC",
        ticker="SC",
        name="上期能源原油期货",
        exchange="INE",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "SC.INE"),),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="RB",
        ticker="RB",
        name="上期所螺纹钢期货",
        exchange="SHFE",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "RB.SHF"),),
    ),
    CrossMarketInstrumentSeed(
        asset_class="futures",
        vendor_code="I",
        ticker="I",
        name="大商所铁矿石期货",
        exchange="DCE",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "I.DCE"),),
    ),
)

EXCHANGE_REPO_SEEDS: Final[tuple[CrossMarketInstrumentSeed, ...]] = (
    CrossMarketInstrumentSeed(
        asset_class="repo",
        vendor_code="204001.SH",
        ticker="204001",
        name="上交所1天国债逆回购 GC001",
        exchange="SSE",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "204001.SH"), ("tushare", "GC001")),
    ),
    CrossMarketInstrumentSeed(
        asset_class="repo",
        vendor_code="131810.SZ",
        ticker="131810",
        name="深交所1天国债逆回购 R-001",
        exchange="SZSE",
        market_region="CN",
        currency="CNY",
        aliases=(("tushare", "131810.SZ"), ("tushare", "R-001")),
    ),
)

CROSS_MARKET_INSTRUMENT_SEEDS: Final[tuple[CrossMarketInstrumentSeed, ...]] = (
    *_CRYPTO_SEEDS,
    *_RATE_SEEDS,
    *_COMMODITY_SPOT_SEEDS,
    *_FX_SEEDS,
    *_INDEX_SEEDS,
    *_FUTURES_SEEDS,
    *EXCHANGE_REPO_SEEDS,
)

CROSS_MARKET_FUTURES_SPECS: Final[tuple[CrossMarketFuturesSpec, ...]] = (
    # Global futures
    CrossMarketFuturesSpec("ES", "SPX", "CME", 50.0, 0.06),
    CrossMarketFuturesSpec("NQ", "NDX", "CME", 20.0, 0.06),
    CrossMarketFuturesSpec("YM", "DJI", "CBOT", 5.0, 0.06),
    CrossMarketFuturesSpec("GC", "XAUUSD", "COMEX", 100.0, 0.08),
    CrossMarketFuturesSpec("SI", "XAGUSD", "COMEX", 5000.0, 0.10),
    CrossMarketFuturesSpec("HG", None, "COMEX", 25000.0, 0.10),
    CrossMarketFuturesSpec("CL", None, "NYMEX", 1000.0, 0.10),
    CrossMarketFuturesSpec("BZ", None, "ICE", 1000.0, 0.10),
    # Domestic CN futures
    CrossMarketFuturesSpec("IF", "000300.SH", "CFFEX", 300.0, 0.12),
    CrossMarketFuturesSpec("IH", "000016.SH", "CFFEX", 300.0, 0.12),
    CrossMarketFuturesSpec("IC", "000905.SH", "CFFEX", 200.0, 0.14),
    CrossMarketFuturesSpec("IM", "000852.SH", "CFFEX", 200.0, 0.14),
    CrossMarketFuturesSpec("AU", "AU9999", "SHFE", 1000.0, 0.10),
    CrossMarketFuturesSpec("AG", "AGTD", "SHFE", 15.0, 0.12),
    CrossMarketFuturesSpec("CU", None, "SHFE", 5.0, 0.10),
    CrossMarketFuturesSpec("SC", None, "INE", 1000.0, 0.12),
    CrossMarketFuturesSpec("RB", None, "SHFE", 10.0, 0.10),
    CrossMarketFuturesSpec("I", None, "DCE", 100.0, 0.12),
)


def _reconcile_preexisting_alias_identities(
    reference_store: ReferenceStore,
) -> None:
    """
    Canonicalize pre-existing G5 ``vendor_code`` rows (e.g. ``HKTECH`` / ``CSX5P``).

    When an existing lake already registered an instrument under one of its
    Tushare alias codes while the canonical ``vendor_code`` (e.g. ``HSTECH`` /
    ``STOXX50E``) is absent, update that row's ``vendor_code`` in-place keeping
    its exact ``instrument_id`` so historical Parquet rows and all aliases map
    to one single canonical identity with zero split.
    """
    existing_by_code = {
        row.vendor_code: row for row in reference_store.list_instruments()
    }
    to_canonicalize: list[InstrumentMasterRow] = []
    for seed in CROSS_MARKET_INSTRUMENT_SEEDS:
        if seed.vendor_code in existing_by_code:
            continue
        for source, alias_code in seed.aliases:
            if source != "tushare" or alias_code == seed.vendor_code:
                continue
            legacy_row = existing_by_code.get(alias_code)
            if legacy_row is None or legacy_row.asset_class != seed.asset_class:
                continue
            to_canonicalize.append(
                InstrumentMasterRow(
                    instrument_id=legacy_row.instrument_id,
                    ts_code=seed.vendor_code,
                    ticker=seed.ticker,
                    name=seed.name,
                    asset_class=seed.asset_class,
                    exchange=seed.exchange,
                    board=legacy_row.board,
                    list_date=legacy_row.list_date,
                    delist_date=legacy_row.delist_date,
                    is_active=legacy_row.is_active,
                    market_region=seed.market_region,
                    currency=seed.currency,
                )
            )
            existing_by_code[seed.vendor_code] = to_canonicalize[-1]
            break
    if to_canonicalize:
        reference_store.upsert_instruments(to_canonicalize)


def seed_cross_market_instruments(
    reference_store: ReferenceStore,
    *,
    effective_from: date = DEFAULT_ALIAS_EFFECTIVE_FROM,
) -> CrossMarketSeedResult:
    """
    Idempotently register all 6 cross-market categories, aliases & futures products.

    Preserves existing ``instrument_id`` allocations on repeat runs (0 drift)
    and populates ``reference.instrument_alias`` for O(1) multi-source lookup.
    """
    _reconcile_preexisting_alias_identities(reference_store)
    reg_specs = [
        InstrumentRegistrationSpec(
            asset_class=seed.asset_class,
            vendor_code=seed.vendor_code,
            exchange=seed.exchange,
            ticker=seed.ticker,
            name=seed.name,
            market_region=seed.market_region,
            currency=seed.currency,
        )
        for seed in CROSS_MARKET_INSTRUMENT_SEEDS
    ]
    assigned = reference_store.register_instruments(reg_specs)

    alias_rows: list[tuple[int, str, str, date, date | None]] = []
    for seed in CROSS_MARKET_INSTRUMENT_SEEDS:
        iid = assigned.get(seed.vendor_code)
        if iid is None:
            continue
        for source, alias_code in seed.aliases:
            alias_rows.append((iid, source, alias_code, effective_from, None))
    aliases_written = reference_store.upsert_aliases(alias_rows)

    futures_rows: list[FuturesProductRow] = []
    for spec in CROSS_MARKET_FUTURES_SPECS:
        fut_iid = assigned.get(spec.product_code)
        if fut_iid is None:
            continue
        spot_iid = (
            assigned.get(spec.spot_vendor_code)
            if spec.spot_vendor_code is not None
            else None
        )
        futures_rows.append(
            FuturesProductRow(
                product_code=spec.product_code,
                instrument_id=fut_iid,
                spot_instrument_id=spot_iid,
                exchange=spec.exchange,
                contract_multiplier=spec.contract_multiplier,
                default_margin_ratio=spec.default_margin_ratio,
            )
        )
    futures_written = reference_store.upsert_futures_products(futures_rows)

    return CrossMarketSeedResult(
        instrument_ids=assigned,
        aliases_written=aliases_written,
        futures_products_written=futures_written,
    )


def seed_exchange_repo_instruments(
    reference_store: ReferenceStore,
    *,
    effective_from: date = DEFAULT_ALIAS_EFFECTIVE_FROM,
) -> dict[str, int]:
    """Idempotently register SSE GC001 (``204001.SH``) & SZSE R-001 (``131810.SZ``)."""
    reg_specs = [
        InstrumentRegistrationSpec(
            asset_class=seed.asset_class,
            vendor_code=seed.vendor_code,
            exchange=seed.exchange,
            ticker=seed.ticker,
            name=seed.name,
            market_region=seed.market_region,
            currency=seed.currency,
        )
        for seed in EXCHANGE_REPO_SEEDS
    ]
    assigned = reference_store.register_instruments(reg_specs)
    alias_rows: list[tuple[int, str, str, date, date | None]] = []
    for seed in EXCHANGE_REPO_SEEDS:
        iid = assigned.get(seed.vendor_code)
        if iid is None:
            continue
        for source, alias_code in seed.aliases:
            alias_rows.append((iid, source, alias_code, effective_from, None))
    if alias_rows:
        reference_store.upsert_aliases(alias_rows)
    return assigned
