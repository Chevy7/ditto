"""Declarative 6-group catalog for the Tier 2 live global market dashboard."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "BINANCE_DASHBOARD_SYMBOLS",
    "CNBC_DASHBOARD_SYMBOLS",
    "ELTDX_ENHANCE_SYMBOLS",
    "LIVE_INSTRUMENT_SPECS",
    "LIVE_MARKET_GROUPS",
    "PAIRED_SPREAD_RULES",
    "LiveInstrumentSpec",
    "LiveMarketGroupKey",
    "LiveQuoteFreshnessState",
    "PairedSpreadRule",
    "PairedSpreadUnit",
    "TradingSessionKind",
]

type LiveMarketGroupKey = Literal[
    "crypto",
    "us_treasury_yield",
    "precious_metal",
    "fx_and_dxy",
    "global_index",
    "us_index_futures",
]

type LiveQuoteFreshnessState = Literal[
    "live",
    "delayed_10m",
    "stale",
    "market_closed",
]

type TradingSessionKind = Literal[
    "crypto_24x7",
    "cme_23x5",
    "cn_sge_fx",
    "us_cash",
    "hk_cash",
    "jp_cash",
    "kr_cash",
    "eu_cash",
]

type PairedSpreadUnit = Literal["bps", "points"]


@dataclass(frozen=True, slots=True)
class LiveInstrumentSpec:
    """Declarative mapping for one symbol on the 6-group Tier 2 live dashboard."""

    group_key: LiveMarketGroupKey
    ticker: str
    name: str
    asset_class: str
    currency: str
    session_kind: TradingSessionKind
    is_yield_rate: bool = False
    binance_symbol: str | None = None
    cnbc_symbol: str | None = None
    eltdx_symbol: str | None = None
    is_eltdx_enhance: bool = False
    can_eltdx_upgrade_delayed: bool = False
    yahoo_symbol: str | None = None
    is_yahoo_yield_percent: bool = False


@dataclass(frozen=True, slots=True)
class PairedSpreadRule:
    """Pairwise live spread rule (e.g. 10Y-2Y yield curve, futures-spot basis)."""

    target_ticker: str
    reference_ticker: str
    unit: PairedSpreadUnit
    label: str
    multiplier: float = 1.0
    decimals: int = 2


LIVE_MARKET_GROUPS: Final[tuple[tuple[LiveMarketGroupKey, str], ...]] = (
    ("crypto", "加密核心"),
    ("us_treasury_yield", "美债收益率"),
    ("precious_metal", "黄金白银期现"),
    ("fx_and_dxy", "美元指数与外汇"),
    ("global_index", "全球核心指数"),
    ("us_index_futures", "美股期指与 A50"),
)

LIVE_INSTRUMENT_SPECS: Final[tuple[LiveInstrumentSpec, ...]] = (
    # Group 1: Crypto Core (3) — Binance Vision primary (0 delay, 24x7)
    LiveInstrumentSpec(
        group_key="crypto",
        ticker="BTCUSDT",
        name="比特币 BTC",
        asset_class="crypto",
        currency="USDT",
        session_kind="crypto_24x7",
        binance_symbol="BTCUSDT",
        yahoo_symbol="BTC-USD",
    ),
    LiveInstrumentSpec(
        group_key="crypto",
        ticker="ETHUSDT",
        name="以太坊 ETH",
        asset_class="crypto",
        currency="USDT",
        session_kind="crypto_24x7",
        binance_symbol="ETHUSDT",
        yahoo_symbol="ETH-USD",
    ),
    LiveInstrumentSpec(
        group_key="crypto",
        ticker="SOLUSDT",
        name="索拉纳 SOL",
        asset_class="crypto",
        currency="USDT",
        session_kind="crypto_24x7",
        binance_symbol="SOLUSDT",
        yahoo_symbol="SOL-USD",
    ),
    # Group 2: US Treasury Yields (3 + 10Y-2Y spread)
    LiveInstrumentSpec(
        group_key="us_treasury_yield",
        ticker="US2Y",
        name="美债 2Y",
        asset_class="rate",
        currency="USD",
        session_kind="cme_23x5",
        is_yield_rate=True,
        cnbc_symbol="US2Y",
    ),
    LiveInstrumentSpec(
        group_key="us_treasury_yield",
        ticker="US10Y",
        name="美债 10Y",
        asset_class="rate",
        currency="USD",
        session_kind="cme_23x5",
        is_yield_rate=True,
        cnbc_symbol="US10Y",
        yahoo_symbol="^TNX",
        is_yahoo_yield_percent=True,
    ),
    LiveInstrumentSpec(
        group_key="us_treasury_yield",
        ticker="US30Y",
        name="美债 30Y",
        asset_class="rate",
        currency="USD",
        session_kind="cme_23x5",
        is_yield_rate=True,
        cnbc_symbol="US30Y",
        yahoo_symbol="^TYX",
        is_yahoo_yield_percent=True,
    ),
    # Group 3: Precious Metals — Spot + Futures + SGE (5)
    LiveInstrumentSpec(
        group_key="precious_metal",
        ticker="XAUUSD",
        name="伦敦现货金",
        asset_class="commodity",
        currency="USD",
        session_kind="cme_23x5",
        cnbc_symbol="XAU=",
    ),
    LiveInstrumentSpec(
        group_key="precious_metal",
        ticker="GC",
        name="COMEX 期金",
        asset_class="futures",
        currency="USD",
        session_kind="cme_23x5",
        cnbc_symbol="@GC.1",
        eltdx_symbol="16:GC00W",
        is_eltdx_enhance=True,
        can_eltdx_upgrade_delayed=True,
        yahoo_symbol="GC=F",
    ),
    LiveInstrumentSpec(
        group_key="precious_metal",
        ticker="XAGUSD",
        name="伦敦现货银",
        asset_class="commodity",
        currency="USD",
        session_kind="cme_23x5",
        cnbc_symbol="XAG=",
    ),
    LiveInstrumentSpec(
        group_key="precious_metal",
        ticker="SI",
        name="COMEX 期银",
        asset_class="futures",
        currency="USD",
        session_kind="cme_23x5",
        cnbc_symbol="@SI.1",
        eltdx_symbol="16:SI00W",
        is_eltdx_enhance=True,
        can_eltdx_upgrade_delayed=True,
        yahoo_symbol="SI=F",
    ),
    LiveInstrumentSpec(
        group_key="precious_metal",
        ticker="AU9999",
        name="上金所 Au99.99",
        asset_class="commodity",
        currency="CNY",
        session_kind="cn_sge_fx",
        eltdx_symbol="46:Au99.99",
        is_eltdx_enhance=True,
    ),
    # Group 4: DXY & Core FX (7)
    LiveInstrumentSpec(
        group_key="fx_and_dxy",
        ticker="DXY",
        name="美元指数 DXY",
        asset_class="fx",
        currency="USD",
        session_kind="cme_23x5",
        cnbc_symbol=".DXY",
        yahoo_symbol="DX-Y.NYB",
    ),
    LiveInstrumentSpec(
        group_key="fx_and_dxy",
        ticker="USDCNH",
        name="离岸人民币",
        asset_class="fx",
        currency="CNH",
        session_kind="cme_23x5",
        cnbc_symbol="CNH=",
        eltdx_symbol="10:USDCNH",
        is_eltdx_enhance=True,
    ),
    LiveInstrumentSpec(
        group_key="fx_and_dxy",
        ticker="USDCNY",
        name="在岸人民币",
        asset_class="fx",
        currency="CNY",
        session_kind="cn_sge_fx",
        cnbc_symbol="CNY=",
        eltdx_symbol="10:USDCNY",
        is_eltdx_enhance=True,
        yahoo_symbol="CNY=X",
    ),
    LiveInstrumentSpec(
        group_key="fx_and_dxy",
        ticker="EURUSD",
        name="欧元/美元",
        asset_class="fx",
        currency="USD",
        session_kind="cme_23x5",
        cnbc_symbol="EUR=",
        yahoo_symbol="EURUSD=X",
    ),
    LiveInstrumentSpec(
        group_key="fx_and_dxy",
        ticker="USDJPY",
        name="美元/日元",
        asset_class="fx",
        currency="JPY",
        session_kind="cme_23x5",
        cnbc_symbol="JPY=",
        yahoo_symbol="JPY=X",
    ),
    LiveInstrumentSpec(
        group_key="fx_and_dxy",
        ticker="GBPUSD",
        name="英镑/美元",
        asset_class="fx",
        currency="USD",
        session_kind="cme_23x5",
        cnbc_symbol="GBP=",
        yahoo_symbol="GBPUSD=X",
    ),
    LiveInstrumentSpec(
        group_key="fx_and_dxy",
        ticker="AUDUSD",
        name="澳元/美元",
        asset_class="fx",
        currency="USD",
        session_kind="cme_23x5",
        cnbc_symbol="AUD=",
        yahoo_symbol="AUDUSD=X",
    ),
    # Group 5: Global Core Indices (12)
    LiveInstrumentSpec(
        group_key="global_index",
        ticker="SPX",
        name="标普 500",
        asset_class="index",
        currency="USD",
        session_kind="us_cash",
        cnbc_symbol=".SPX",
        yahoo_symbol="^GSPC",
    ),
    LiveInstrumentSpec(
        group_key="global_index",
        ticker="NDX",
        name="纳指 100",
        asset_class="index",
        currency="USD",
        session_kind="us_cash",
        cnbc_symbol=".NDX",
        eltdx_symbol="12:A_NDX",
        yahoo_symbol="^NDX",
    ),
    LiveInstrumentSpec(
        group_key="global_index",
        ticker="DJI",
        name="道琼斯",
        asset_class="index",
        currency="USD",
        session_kind="us_cash",
        cnbc_symbol=".DJI",
        yahoo_symbol="^DJI",
    ),
    LiveInstrumentSpec(
        group_key="global_index",
        ticker="SOX",
        name="费城半导体",
        asset_class="index",
        currency="USD",
        session_kind="us_cash",
        cnbc_symbol=".SOX",
        eltdx_symbol="12:A_SOX",
        yahoo_symbol="^SOX",
    ),
    LiveInstrumentSpec(
        group_key="global_index",
        ticker="VIX",
        name="恐慌指数 VIX",
        asset_class="index",
        currency="USD",
        session_kind="us_cash",
        cnbc_symbol=".VIX",
        yahoo_symbol="^VIX",
    ),
    LiveInstrumentSpec(
        group_key="global_index",
        ticker="HSI",
        name="恒生指数",
        asset_class="index",
        currency="HKD",
        session_kind="hk_cash",
        cnbc_symbol=".HSI",
        yahoo_symbol="^HSI",
    ),
    LiveInstrumentSpec(
        group_key="global_index",
        ticker="HSTECH",
        name="恒生科技",
        asset_class="index",
        currency="HKD",
        session_kind="hk_cash",
        cnbc_symbol=".HSTECH",
        eltdx_symbol="27:HZ5017",
    ),
    LiveInstrumentSpec(
        group_key="global_index",
        ticker="N225",
        name="日经 225",
        asset_class="index",
        currency="JPY",
        session_kind="jp_cash",
        cnbc_symbol=".N225",
        yahoo_symbol="^N225",
    ),
    LiveInstrumentSpec(
        group_key="global_index",
        ticker="KS11",
        name="韩国 KOSPI",
        asset_class="index",
        currency="KRW",
        session_kind="kr_cash",
        cnbc_symbol=".KS11",
        yahoo_symbol="^KS11",
    ),
    LiveInstrumentSpec(
        group_key="global_index",
        ticker="GDAXI",
        name="德国 DAX",
        asset_class="index",
        currency="EUR",
        session_kind="eu_cash",
        cnbc_symbol=".GDAXI",
        yahoo_symbol="^GDAXI",
    ),
    LiveInstrumentSpec(
        group_key="global_index",
        ticker="FTSE",
        name="英国富时 100",
        asset_class="index",
        currency="GBP",
        session_kind="eu_cash",
        cnbc_symbol=".FTSE",
        yahoo_symbol="^FTSE",
    ),
    LiveInstrumentSpec(
        group_key="global_index",
        ticker="STOXX50E",
        name="欧洲斯托克 50",
        asset_class="index",
        currency="EUR",
        session_kind="eu_cash",
        cnbc_symbol=".STOXX50E",
        yahoo_symbol="^STOXX50E",
    ),
    # Group 6: US Core Equity Index Futures + FTSE China A50 (4)
    LiveInstrumentSpec(
        group_key="us_index_futures",
        ticker="ES",
        name="标普 500 期指",
        asset_class="futures",
        currency="USD",
        session_kind="cme_23x5",
        cnbc_symbol="@SP.1",
        yahoo_symbol="ES=F",
    ),
    LiveInstrumentSpec(
        group_key="us_index_futures",
        ticker="NQ",
        name="纳指 100 期指",
        asset_class="futures",
        currency="USD",
        session_kind="cme_23x5",
        cnbc_symbol="@ND.1",
        yahoo_symbol="NQ=F",
    ),
    LiveInstrumentSpec(
        group_key="us_index_futures",
        ticker="YM",
        name="道指期指",
        asset_class="futures",
        currency="USD",
        session_kind="cme_23x5",
        cnbc_symbol="@DJ.1",
        eltdx_symbol="18:YM00W",
        is_eltdx_enhance=True,
        can_eltdx_upgrade_delayed=True,
        yahoo_symbol="YM=F",
    ),
    LiveInstrumentSpec(
        group_key="us_index_futures",
        ticker="XIN9",
        name="富时中国 A50 期指",
        asset_class="index",
        currency="USD",
        session_kind="cn_sge_fx",
        eltdx_symbol="12:CNY0",
        is_eltdx_enhance=True,
    ),
)

BINANCE_DASHBOARD_SYMBOLS: Final[tuple[str, ...]] = tuple(
    spec.binance_symbol
    for spec in LIVE_INSTRUMENT_SPECS
    if spec.binance_symbol is not None
)

CNBC_DASHBOARD_SYMBOLS: Final[tuple[str, ...]] = tuple(
    spec.cnbc_symbol for spec in LIVE_INSTRUMENT_SPECS if spec.cnbc_symbol is not None
)

# Zero-delay enhancement & primary extended-market symbols queried concurrently
# within a 1.5s budget so GC/SI/YM upgrade 10m-delayed CNBC quotes and Au99.99/A50
# populate directly without blocking the main response.
ELTDX_ENHANCE_SYMBOLS: Final[tuple[str, ...]] = tuple(
    spec.eltdx_symbol
    for spec in LIVE_INSTRUMENT_SPECS
    if spec.is_eltdx_enhance and spec.eltdx_symbol is not None
)

PAIRED_SPREAD_RULES: Final[dict[str, PairedSpreadRule]] = {
    "US10Y": PairedSpreadRule(
        target_ticker="US10Y",
        reference_ticker="US2Y",
        unit="bps",
        label="10Y-2Y",
        multiplier=10_000.0,
        decimals=1,
    ),
    "GC": PairedSpreadRule(
        target_ticker="GC",
        reference_ticker="XAUUSD",
        unit="points",
        label="期现",
        multiplier=1.0,
        decimals=2,
    ),
    "SI": PairedSpreadRule(
        target_ticker="SI",
        reference_ticker="XAGUSD",
        unit="points",
        label="期现",
        multiplier=1.0,
        decimals=3,
    ),
    "USDCNH": PairedSpreadRule(
        target_ticker="USDCNH",
        reference_ticker="USDCNY",
        unit="bps",
        label="CNH-CNY",
        multiplier=10_000.0,
        decimals=0,
    ),
    "ES": PairedSpreadRule(
        target_ticker="ES",
        reference_ticker="SPX",
        unit="points",
        label="期现",
        multiplier=1.0,
        decimals=2,
    ),
    "NQ": PairedSpreadRule(
        target_ticker="NQ",
        reference_ticker="NDX",
        unit="points",
        label="期现",
        multiplier=1.0,
        decimals=2,
    ),
    "YM": PairedSpreadRule(
        target_ticker="YM",
        reference_ticker="DJI",
        unit="points",
        label="期现",
        multiplier=1.0,
        decimals=1,
    ),
}
