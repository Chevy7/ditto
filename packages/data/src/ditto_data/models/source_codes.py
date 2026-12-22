"""
数据源符号清单常量（零硬编码整数 instrument_id）.

所有跨市场与多资产标的的 ``instrument_id: Int64`` 统一由 ``reference.sqlite``
（``ReferenceStore`` + ``seed_cross_market_instruments``）确定性分配与解析；
本模块仅保留纯符号集合与字符串别名表（用于宏观域区分与 Tushare 端点白名单）。
"""

from __future__ import annotations

# 贵金属旧代码到 Tushare FXCM 符号的纯字符串别名归一化表（非整数 ID）。
METAL_CODE_ALIASES: dict[str, str] = {
    "COMMOD_GOLD": "XAUUSD.FXCM",
    "GOLD": "XAUUSD.FXCM",
    "XAUUSD": "XAUUSD.FXCM",
    "COMMOD_SILVER": "XAGUSD.FXCM",
    "SILVER": "XAGUSD.FXCM",
    "XAGUSD": "XAGUSD.FXCM",
}

# FRED 指标代码全集：sources/fred/indicators.py 注册键 ∪ 已退役旧代码。
# 用于将美国 FRED 宏观指标与境内 CN 宏观指标区分开；application 层经本模块
# 读取，避免直接导入 concrete sources。
FRED_INDICATOR_CODES: frozenset[str] = frozenset(
    {
        "US_GDP_QOQ",
        "US_CPI_INDEX",
        "US_CORE_CPI_INDEX",
        "US_PCE_INDEX",
        "US_CORE_PCE_INDEX",
        "US_UNRATE",
        "US_PAYEMS",
        "US_M2",
        "US_BOND_YIELD_1Y",
        "US_BOND_YIELD_2Y",
        "US_BOND_YIELD_5Y",
        "US_BOND_YIELD_10Y",
        "US_BOND_YIELD_30Y",
        "US_BOND_SPREAD_10Y2Y",
        "US_FEDFUNDS_M",
        "US_FEDFUNDS_D",
        "COMMOD_WTI",
        "COMMOD_BRENT",
        "VIX_30D",
        "US_DOLLAR_INDEX_BROAD",
        "US_DOLLAR_INDEX_AFE_GOODS",
        "FX_JPYUSD_H10",
        "FX_EURUSD_H10",
        "FX_USDCNY_H10",
        "FX_GBPUSD_H10",
        "US_BOND_YIELD_1MO",
        "US_BOND_YIELD_3MO",
        "US_BOND_YIELD_3Y",
        "US_BOND_YIELD_7Y",
        "US_BOND_YIELD_20Y",
        "US_BOND_SPREAD_10Y3M",
        "US_BREAKEVEN_10Y",
        "US_BREAKEVEN_5Y",
        "US_SOFR",
        "US_EFFR",
        "US_CREDIT_IG_OAS",
        "US_CREDIT_HY_OAS",
        "US_CORP_YIELD_AAA",
        "US_CORP_YIELD_BAA_D",
        "US_CORP_YIELD_BAA_M",
        "US_BOND_SPREAD_BAA10Y",
        "VIX_NASDAQ",
        "VIX_RUSSELL",
        "COMMOD_HH_NATGAS",
        "COMMOD_GASREGW",
        "COMMOD_COPPER_IMF",
        "COMMOD_ALUMINUM_IMF",
        "COMMOD_IRONORE_IMF",
        "COMMOD_WTI_IMF",
        "COMMOD_NATGAS_EU_IMF",
        "COMMOD_ALLFNF_IMF",
        # Data Layer v2 macro liquidity & real yield extensions
        "US_FED_BALANCE_SHEET",
        "US_TREASURY_TGA",
        "US_FED_ON_RRP",
        "US_TIPS_REAL_YIELD_10Y",
        "US_CHICAGO_NFCI",
        "US_INITIAL_CLAIMS",
        "US_BREAKEVEN_5Y5Y",
        "US_INDPRO",
        "US_RETAIL_SALES",
        # 已退役旧代码（保持历史行归属识别）
        "US_CPI_YOY",
        "US_CPI_CORE_YOY",
        "US_PCE_YOY",
        "US_PCE_CORE_YOY",
        "US_M2_YOY",
    }
)

# Tushare 官方 index_global 21 指数代码清单（doc_id=211）。
# 官方表无 NDX；NDX/SOX/VIX/STOXX50E 由 Yahoo Finance v8 补齐并在
# reference.sqlite 中与 Tushare 指数统一分配一等公民 instrument_id。
GLOBAL_INDEX_CODES: tuple[str, ...] = (
    "XIN9",
    "HSI",
    "HKTECH",
    "HKAH",
    "DJI",
    "SPX",
    "IXIC",
    "FTSE",
    "FCHI",
    "GDAXI",
    "N225",
    "KS11",
    "AS51",
    "SENSEX",
    "IBOVESPA",
    "RTS",
    "TWII",
    "CKLSE",
    "SPTSX",
    "CSX5P",
    "RUT",
)


__all__ = [
    "FRED_INDICATOR_CODES",
    "GLOBAL_INDEX_CODES",
    "METAL_CODE_ALIASES",
]
