"""Schema dictionary, operator cheat sheet, and cold-start presets for Factor Lab v2."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypedDict, Unpack

from ditto_features.expression.registry import P0_OPERATOR_SPECS
from ditto_features.panel.ports import FieldDimensionLookup

_DIMENSION_UNIT_LABELS: dict[str, str] = {
    "id": "ID",
    "code": "代码",
    "date": "日期",
    "enum": "分类",
    "text": "文本",
    "boolean": "布尔",
    "price_cny": "CNY",
    "currency_cny": "CNY",
    "price_native": "原币",
    "shares": "股",
    "count": "次",
    "decimal_rate": "小数",
    "multiple": "倍",
    "index_level": "点",
}

_DEFAULT_FIELD_UNITS: dict[str, str] = {
    "eq.adv_20d": "CNY",
    "eq.amount": "CNY",
    "eq.chip_cost_p50": "CNY",
    "eq.close": "CNY",
    "eq.delayed_disclosure_flag": "布尔",
    "eq.dividend_yield_ttm": "小数",
    "eq.float_market_cap": "CNY",
    "eq.free_float_turnover_rate": "小数",
    "eq.high": "CNY",
    "eq.industry": "分类",
    "eq.industry_net_amount": "CNY",
    "eq.log_float_market_cap": "log(CNY)",
    "eq.low": "CNY",
    "eq.margin_buy_balance": "CNY",
    "eq.net_amount": "CNY",
    "eq.net_amount_rate": "小数",
    "eq.open": "CNY",
    "eq.pb": "倍",
    "eq.pe_ttm": "倍",
    "eq.pledge_ratio": "小数",
    "eq.ps_ttm": "倍",
    "eq.raw_close": "CNY",
    "eq.raw_open": "CNY",
    "eq.total_market_cap": "CNY",
    "eq.volume": "股",
    "eq.volume_ratio": "倍",
    "eq.vwap": "CNY",
    "eq.weighted_avg_cost": "CNY",
    "eq.winner_rate": "小数",
    "etf.amount": "CNY",
    "etf.close": "CNY",
    "etf.est_net_flow_cny": "CNY",
    "etf.fund_shares": "份",
    "etf.high": "CNY",
    "etf.lagged_premium_rate": "小数",
    "etf.low": "CNY",
    "etf.nav_premium_rate": "小数",
    "etf.open": "CNY",
    "etf.raw_close": "CNY",
    "etf.raw_open": "CNY",
    "etf.share_change_1d": "份",
    "etf.volume": "份",
    "etf.vwap": "CNY",
    "fin.bps": "CNY",
    "fin.current_ratio": "倍",
    "fin.debt_to_assets": "小数",
    "fin.deducted_net_profit_yoy_q": "小数",
    "fin.eps_ttm": "CNY",
    "fin.fcff_ttm": "CNY",
    "fin.gross_margin": "小数",
    "fin.net_margin": "小数",
    "fin.net_profit_yoy_q": "小数",
    "fin.ocf_ttm": "CNY",
    "fin.revenue_yoy_q": "小数",
    "fin.roa_ttm": "小数",
    "fin.roe_delta_yoy": "小数",
    "fin.roe_stability_8q": "比率",
    "fin.roe_ttm": "小数",
    "macro.cn_10y": "小数",
    "macro.csi300_erp": "小数",
    "macro.ic_basis_ann": "小数",
    "macro.im_basis_ann": "小数",
    "macro.us_10y": "小数",
    "fx.close": "原币",
    "fx.change_rate": "小数",
    "cmdty.close": "原币",
    "cmdty.change_rate": "小数",
    "fut.close": "CNY",
    "fut.settle": "CNY",
    "fut.open_interest": "手",
    "fut.change_rate": "小数",
    "fut.is_roll_day": "布尔",
    "fut.global_close": "原币",
    "fut.global_change_rate": "小数",
    "crypto.close": "原币",
    "crypto.volume": "枚",
    "crypto.quote_amount": "原币",
    "crypto.trade_count": "次",
    "crypto.change_rate": "小数",
    "rate.cn_yield": "小数",
    "rate.us_yield": "小数",
    "rate.repo_weighted_avg": "小数",
    "cb.raw_close": "CNY",
    "cb.conversion_value": "CNY",
    "cb.conversion_premium_rate": "小数",
    "cb.pure_bond_value": "CNY",
    "cb.pure_bond_premium_rate": "小数",
    "cb.double_low": "点",
    "cb.call_trigger_days_30d": "次",
    "gidx.close": "点",
    "gidx.change_rate": "小数",
}


class _ContractDocOverrides(TypedDict, total=False):
    contract_column: str | None
    unit_override: str | None


_CONTRACT_BINDINGS: dict[str, tuple[str, str, str | None]] = {}


def _contract_field_doc(
    name: str,
    namespace: str,
    label: str,
    dataset: str,
    wave: str,
    pit_rule: str,
    **overrides: Unpack[_ContractDocOverrides],
) -> SchemaFieldDoc:
    col_key = overrides.get("contract_column") or name.split(".", maxsplit=1)[-1]
    unit_override = overrides.get("unit_override")
    _CONTRACT_BINDINGS[name] = (dataset, col_key, unit_override)
    unit = unit_override or _DEFAULT_FIELD_UNITS[name]
    return SchemaFieldDoc(name, namespace, label, unit, dataset, wave, pit_rule)


__all__ = [
    "FactorLabPreset",
    "OperatorDoc",
    "SchemaFieldDoc",
    "build_factor_lab_presets",
    "build_field_to_dataset_map",
    "build_operator_dictionary",
    "build_schema_dictionary",
]


@dataclass(frozen=True, slots=True)
class SchemaFieldDoc:
    """Metadata for one queryable DSL column."""

    name: str
    namespace: str
    label: str
    unit: str
    dataset: str
    wave: str
    pit_rule: str


@dataclass(frozen=True, slots=True)
class OperatorDoc:
    """Metadata for one registered DSL operator."""

    name: str
    category: str
    signature: str
    min_args: int
    max_args: int
    description: str


@dataclass(frozen=True, slots=True)
class FactorLabPreset:
    """Built-in cold-start Factor Lab preset recipe."""

    preset_id: str
    name: str
    asset_class: str
    expression: str
    description: str
    holding_period: int
    n_quantiles: int


_SCHEMA_FIELDS: tuple[SchemaFieldDoc, ...] = (
    # eq.* — A-share equity daily, valuation, flow, chip, margin, industry
    _contract_field_doc(
        "eq.open",
        "eq",
        "复权开盘价",
        "eq_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.high",
        "eq",
        "复权最高价",
        "eq_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.low",
        "eq",
        "复权最低价",
        "eq_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.close",
        "eq",
        "复权收盘价",
        "eq_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.raw_open",
        "eq",
        "未复权真实开盘价",
        "eq_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="open",
    ),
    _contract_field_doc(
        "eq.raw_close",
        "eq",
        "未复权真实收盘价",
        "eq_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="close",
    ),
    _contract_field_doc(
        "eq.vwap",
        "eq",
        "日均成交均价",
        "eq_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="close",
    ),
    _contract_field_doc(
        "eq.volume",
        "eq",
        "成交量",
        "eq_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.amount",
        "eq",
        "成交额",
        "eq_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.adv_20d",
        "eq",
        "20日日均成交额",
        "eq_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="amount",
    ),
    _contract_field_doc(
        "eq.pe_ttm",
        "eq",
        "滚动市盈率 PE-TTM",
        "eq_valuation_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.pb",
        "eq",
        "市净率 PB",
        "eq_valuation_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.ps_ttm",
        "eq",
        "滚动市销率 PS-TTM",
        "eq_valuation_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.dividend_yield_ttm",
        "eq",
        "滚动股息率",
        "eq_valuation_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.total_market_cap",
        "eq",
        "总市值",
        "eq_valuation_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.float_market_cap",
        "eq",
        "流通市值",
        "eq_valuation_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.log_float_market_cap",
        "eq",
        "对数流通市值",
        "eq_valuation_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="float_market_cap",
        unit_override="log(CNY)",
    ),
    _contract_field_doc(
        "eq.free_float_turnover_rate",
        "eq",
        "自由流通换手率",
        "eq_valuation_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.volume_ratio",
        "eq",
        "量比",
        "eq_valuation_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.net_amount",
        "eq",
        "主力净流入额",
        "eq_moneyflow_daily",
        "Wave 2 (20:15)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.net_amount_rate",
        "eq",
        "主力净流入占比",
        "eq_moneyflow_daily",
        "Wave 2 (20:15)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.winner_rate",
        "eq",
        "筹码胜率",
        "eq_chip_distribution_daily",
        "Wave 2 (20:15)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.chip_cost_p50",
        "eq",
        "筹码中位成本",
        "eq_chip_distribution_daily",
        "Wave 2 (20:15)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "eq.weighted_avg_cost",
        "eq",
        "筹码加权平均成本 (未复权, 需配 eq.raw_close)",
        "eq_chip_distribution_daily",
        "Wave 2 (20:15)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.delayed_disclosure_flag",
        "eq",
        "财报逾期未发或推迟预约>=7天预警标志",
        "布尔",
        "fin_earnings_events",
        "Wave 2 (20:15)",
        "PRE_OPEN(next_open(ann_date))",
    ),
    _contract_field_doc(
        "eq.margin_buy_balance",
        "eq",
        "融资余额",
        "eq_margin_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(D+1)",
    ),
    _contract_field_doc(
        "eq.pledge_ratio",
        "eq",
        "质押比例",
        "corp_equity_pledge_weekly",
        "Weekly (Sat 07:00)",
        "PRE_OPEN(next_open(D))",
    ),
    _contract_field_doc(
        "eq.industry",
        "eq",
        "申万一级行业",
        "ref_industry_intervals",
        "Monthly (First Sat 04:00)",
        "half-open [from,to)",
        contract_column="l1_code",
        unit_override="分类",
    ),
    _contract_field_doc(
        "eq.industry_net_amount",
        "eq",
        "申万行业主力净流入",
        "idx_sector_moneyflow_daily",
        "Wave 2 (20:15)",
        "POST_CLOSE(D)",
        contract_column="net_amount",
    ),
    # fin.* — PIT quarterly & TTM fundamentals
    _contract_field_doc(
        "fin.roe_ttm",
        "fin",
        "TTM 净资产收益率",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    _contract_field_doc(
        "fin.roa_ttm",
        "fin",
        "TTM 总资产收益率",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    _contract_field_doc(
        "fin.gross_margin",
        "fin",
        "毛利率",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    _contract_field_doc(
        "fin.net_margin",
        "fin",
        "净利率",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    _contract_field_doc(
        "fin.debt_to_assets",
        "fin",
        "资产负债率",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    _contract_field_doc(
        "fin.current_ratio",
        "fin",
        "流动比率",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    _contract_field_doc(
        "fin.revenue_yoy_q",
        "fin",
        "单季营收同比",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    _contract_field_doc(
        "fin.net_profit_yoy_q",
        "fin",
        "单季净利同比",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    _contract_field_doc(
        "fin.deducted_net_profit_yoy_q",
        "fin",
        "单季扣非净利同比",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    _contract_field_doc(
        "fin.roe_delta_yoy",
        "fin",
        "单季 ROE 同比变化",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    _contract_field_doc(
        "fin.roe_stability_8q",
        "fin",
        "8季 ROE 稳定性",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
        unit_override="比率",
    ),
    _contract_field_doc(
        "fin.fcff_ttm",
        "fin",
        "TTM 自由现金流",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    _contract_field_doc(
        "fin.ocf_ttm",
        "fin",
        "TTM 经营现金流",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    _contract_field_doc(
        "fin.eps_ttm",
        "fin",
        "TTM 每股收益",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    _contract_field_doc(
        "fin.bps",
        "fin",
        "每股净资产",
        "fin_metric_vintages",
        "Wave 2 (20:15)",
        "POST_CLOSE(first_ann_date)",
    ),
    # etf.* — ETF daily price, NAV, premium, share flows
    _contract_field_doc(
        "etf.open",
        "etf",
        "ETF 复权开盘价",
        "etf_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "etf.high",
        "etf",
        "ETF 复权最高价",
        "etf_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "etf.low",
        "etf",
        "ETF 复权最低价",
        "etf_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "etf.close",
        "etf",
        "ETF 复权收盘价",
        "etf_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "etf.raw_open",
        "etf",
        "ETF 未复权真实开盘价",
        "etf_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="open",
    ),
    _contract_field_doc(
        "etf.raw_close",
        "etf",
        "ETF 未复权真实收盘价",
        "etf_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="close",
    ),
    _contract_field_doc(
        "etf.vwap",
        "etf",
        "ETF 日均成交价",
        "etf_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="close",
    ),
    _contract_field_doc(
        "etf.volume",
        "etf",
        "ETF 成交量",
        "etf_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        unit_override="份",
    ),
    _contract_field_doc(
        "etf.amount",
        "etf",
        "ETF 成交额",
        "etf_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "etf.nav_premium_rate",
        "etf",
        "ETF 折溢价率",
        "小数",
        "etf_nav_daily",
        "Wave 3 (22:15)",
        "PRE_OPEN(available_date)",
    ),
    SchemaFieldDoc(
        "etf.lagged_premium_rate",
        "etf",
        "跨境 QDII 滞后折溢价率",
        "小数",
        "etf_nav_daily",
        "Wave 3 (22:15)",
        "PRE_OPEN(available_date)",
    ),
    _contract_field_doc(
        "etf.fund_shares",
        "etf",
        "ETF 场内份额",
        "etf_nav_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(D+1)",
        unit_override="份",
    ),
    SchemaFieldDoc(
        "etf.share_change_1d",
        "etf",
        "ETF 日份额变动",
        "份",
        "etf_nav_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(D+1)",
    ),
    SchemaFieldDoc(
        "etf.est_net_flow_cny",
        "etf",
        "ETF 估算净申赎额",
        "CNY",
        "etf_nav_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(D+1)",
    ),
    # macro.* — CN rates/macro, US FRED ALFRED, ERP, futures basis
    _contract_field_doc(
        "macro.cn_10y",
        "macro",
        "中国10年期国债收益率",
        "rate_cn_yield_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="yield_rate",
    ),
    _contract_field_doc(
        "macro.us_10y",
        "macro",
        "美国10年期国债收益率",
        "rate_us_yield_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>U)",
        contract_column="yield_rate",
    ),
    SchemaFieldDoc(
        "macro.csi300_erp",
        "macro",
        "沪深300股债风险溢价 ERP",
        "小数",
        "idx_valuation_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "macro.im_basis_ann",
        "macro",
        "IM 中证1000期货年化贴水率",
        "fut_index_basis_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="annualized_basis_rate",
    ),
    _contract_field_doc(
        "macro.ic_basis_ann",
        "macro",
        "IC 中证500期货年化贴水率",
        "fut_index_basis_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="annualized_basis_rate",
    ),
    # fx.* — DXY & FX benchmarks (fx_bar_daily)
    _contract_field_doc(
        "fx.close",
        "fx",
        "外汇/美元指数收盘价",
        "fx_bar_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
    ),
    _contract_field_doc(
        "fx.change_rate",
        "fx",
        "外汇/美元指数日涨跌幅",
        "fx_bar_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
    ),
    # cmdty.* — Spot precious metals & SGE spot (commodity_spot_bar_daily)
    _contract_field_doc(
        "cmdty.close",
        "cmdty",
        "现货大宗/贵金属收盘价",
        "commodity_spot_bar_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
    ),
    _contract_field_doc(
        "cmdty.change_rate",
        "cmdty",
        "现货大宗/贵金属日涨跌幅",
        "commodity_spot_bar_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
    ),
    # fut.* — Domestic CN & global continuous dominant futures
    _contract_field_doc(
        "fut.close",
        "fut",
        "境内主力期货收盘价",
        "fut_cn_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "fut.settle",
        "fut",
        "境内主力期货结算价",
        "fut_cn_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "fut.open_interest",
        "fut",
        "境内主力期货持仓量",
        "fut_cn_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        unit_override="手",
    ),
    _contract_field_doc(
        "fut.change_rate",
        "fut",
        "境内主力期货日涨跌幅",
        "fut_cn_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "fut.is_roll_day",
        "fut",
        "境内主力期货换月标记",
        "fut_cn_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "fut.global_close",
        "fut",
        "全球主力期货收盘价 (ES/NQ/YM/GC/SI/HG/CL/BZ)",
        "fut_global_bar_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
        contract_column="close",
    ),
    _contract_field_doc(
        "fut.global_change_rate",
        "fut",
        "全球主力期货日涨跌幅",
        "fut_global_bar_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
        contract_column="change_rate",
    ),
    # crypto.* — Whitelisted BTC/ETH/SOL daily bars (crypto_bar_daily)
    _contract_field_doc(
        "crypto.close",
        "crypto",
        "主流加密资产收盘价 (BTC/ETH/SOL)",
        "crypto_bar_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
    ),
    _contract_field_doc(
        "crypto.volume",
        "crypto",
        "主流加密资产成交量",
        "crypto_bar_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
        unit_override="枚",
    ),
    _contract_field_doc(
        "crypto.quote_amount",
        "crypto",
        "主流加密资产计价成交额 (USDT)",
        "crypto_bar_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
    ),
    _contract_field_doc(
        "crypto.trade_count",
        "crypto",
        "主流加密资产成交笔数",
        "crypto_bar_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
    ),
    _contract_field_doc(
        "crypto.change_rate",
        "crypto",
        "主流加密资产日涨跌幅",
        "crypto_bar_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
    ),
    # rate.* — CN & US sovereign yield curves
    _contract_field_doc(
        "rate.cn_yield",
        "rate",
        "中债国债到期收益率",
        "rate_cn_yield_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="yield_rate",
    ),
    _contract_field_doc(
        "rate.us_yield",
        "rate",
        "美债到期收益率",
        "rate_us_yield_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
        contract_column="yield_rate",
    ),
    # gidx.* — Global equity & volatility indices (idx_global_bar_daily)
    _contract_field_doc(
        "gidx.close",
        "gidx",
        "全球基准指数收盘点位",
        "idx_global_bar_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
    ),
    _contract_field_doc(
        "gidx.change_rate",
        "gidx",
        "全球基准指数日涨跌幅",
        "idx_global_bar_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>D)",
    ),
    _contract_field_doc(
        "cb.raw_close",
        "cb",
        "可转债未复权收盘价",
        "cb_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="close",
    ),
    _contract_field_doc(
        "cb.conversion_value",
        "cb",
        "可转债转股价值",
        "cb_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "cb.conversion_premium_rate",
        "cb",
        "可转债转股溢价率 (0..1 小数)",
        "cb_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "cb.pure_bond_value",
        "cb",
        "可转债纯债价值",
        "cb_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "cb.pure_bond_premium_rate",
        "cb",
        "可转债纯债溢价率 (0..1 小数)",
        "cb_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    _contract_field_doc(
        "cb.double_low",
        "cb",
        "可转债双低指标 (收盘价 + 100 * 转股溢价率)",
        "cb_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="close",
        unit_override="点",
    ),
    _contract_field_doc(
        "cb.call_trigger_days_30d",
        "cb",
        "可转债近 30 交易日强赎触发天数 (因果门控不强赎承诺期)",
        "cb_bar_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="call_status",
        unit_override="次",
    ),
    _contract_field_doc(
        "rate.repo_weighted_avg",
        "rate",
        "交易所质押式逆回购加权年化利率 (0..1 小数)",
        "rate_exchange_repo_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
        contract_column="weighted_avg_rate",
    ),
)

_OPERATOR_DESCRIPTIONS: dict[str, tuple[str, str]] = {
    "ts_slope": ("ts_slope(x, w)", "滚动 OLS 线性回归斜率 (零 UDF 向量化)"),
    "ts_r2": ("ts_r2(x, w)", "滚动 OLS 决定系数 R2 (趋势平滑度)"),
    "ts_skew": ("ts_skew(x, w)", "滚动偏度"),
    "ts_zscore": ("ts_zscore(x, w)", "滚动时间序列标准化 (零标准差安全保护)"),
    "ts_mean": ("ts_mean(x, w)", "滚动均值"),
    "ts_std": ("ts_std(x, w)", "滚动标准差"),
    "ts_sum": ("ts_sum(x, w)", "滚动求和"),
    "ts_var": ("ts_var(x, w)", "滚动方差"),
    "ts_max": ("ts_max(x, w)", "滚动最大值"),
    "ts_min": ("ts_min(x, w)", "滚动最小值"),
    "ts_median": ("ts_median(x, w)", "滚动中位数"),
    "ts_count": ("ts_count(x, w)", "滚动有效样本数"),
    "ts_delay": ("ts_delay(x, k)", "滞后 k 期"),
    "ts_delta": ("ts_delta(x, k)", "k 期差分 x[t] - x[t-k]"),
    "ts_pct_change": ("ts_pct_change(x, k)", "k 期收益率"),
    "ts_rank": ("ts_rank(x, w)", "滚动分位秩"),
    "ts_argmax": ("ts_argmax(x, w)", "滚动最大值相对位置"),
    "ts_argmin": ("ts_argmin(x, w)", "滚动最小值相对位置"),
    "ts_corr": ("ts_corr(x, y, w)", "滚动皮尔逊相关系数"),
    "ts_cov": ("ts_cov(x, y, w)", "滚动协方差"),
    "ts_ema": ("ts_ema(x, span)", "指数移动平均"),
    "ts_decay_linear": ("ts_decay_linear(x, w)", "线性衰减加权均值"),
    "cs_rank": ("cs_rank(x)", "截面百分位秩 (0..1]"),
    "cs_zscore": ("cs_zscore(x)", "截面标准化"),
    "cs_demean": ("cs_demean(x)", "截面去均值"),
    "cs_scale": ("cs_scale(x)", "截面 L1 归一化"),
    "cs_winsorize": ("cs_winsorize(x, n)", "截面标准差/分位数缩尾"),
    "cs_winsorize_mad": ("cs_winsorize_mad(x, n=3.0)", "截面 MAD 稳健去极值"),
    "cs_fill_industry_median": (
        "cs_fill_industry_median(x, industry)",
        "行业中位数填充 (回退全市场中位数)",
    ),
    "cs_neutralize": (
        "cs_neutralize(x, industry, log_mcap)",
        "申万行业 + 对数市值 OLS 中性化残差",
    ),
    "group_rank": ("group_rank(x, group)", "行业内百分位秩"),
    "group_zscore": ("group_zscore(x, group)", "行业内标准化"),
}

_PRESETS: tuple[FactorLabPreset, ...] = (
    FactorLabPreset(
        preset_id="etf_slope_r2_momentum",
        name="ETF 斜率 R2 趋势动量",
        asset_class="etf",
        expression="lp = log(etf.close);\nts_slope(lp, 20) * ts_r2(lp, 20)",
        description=(
            "对数价格 20 日 OLS 斜率乘以 R2 决定系数, "
            "过滤锯齿震荡并偏好平滑上升趋势 ETF。"
        ),
        holding_period=5,
        n_quantiles=5,
    ),
    FactorLabPreset(
        preset_id="a_share_small_cap_quality",
        name="A 股小市值质量复合因子",
        asset_class="stock",
        expression=(
            "roe_clean = cs_winsorize_mad("
            "cs_fill_industry_median(fin.roe_ttm, eq.industry), 3.0);\n"
            "size_score = -cs_zscore(eq.log_float_market_cap);\n"
            "0.6 * size_score + 0.4 * cs_zscore(roe_clean)"
        ),
        description=(
            "结合小流通市值暴露与 MAD 清洗后的 PIT ROE-TTM, 适配可交易池与排雷掩码。"
        ),
        holding_period=10,
        n_quantiles=5,
    ),
    FactorLabPreset(
        preset_id="a_share_vol_adjusted_reversal",
        name="A 股波动率调整短期反转",
        asset_class="stock",
        expression=(
            "ret5 = ts_pct_change(eq.close, 5);\n"
            "vol20 = ts_std(ts_pct_change(eq.close, 1), 20);\n"
            "raw = -ret5 / (vol20 + 1e-6);\n"
            "cs_neutralize(\n"
            "    cs_winsorize_mad(raw, 3.0), eq.industry, eq.log_float_market_cap\n"
            ")"
        ),
        description=(
            "5 日反转经 20 日波动率缩放后做行业+市值中性化, 检验纯多头扣费后超额。"
        ),
        holding_period=5,
        n_quantiles=5,
    ),
)


def build_field_to_dataset_map() -> dict[str, str]:
    """Return canonical ``namespace.column -> dataset_key`` authority mapping."""
    return {doc.name: doc.dataset for doc in _SCHEMA_FIELDS}


def build_schema_dictionary(
    field_dimension_lookup: FieldDimensionLookup | None = None,
) -> tuple[SchemaFieldDoc, ...]:
    """Return the complete schema field dictionary for Factor Lab."""
    if field_dimension_lookup is None:
        return _SCHEMA_FIELDS
    resolved: list[SchemaFieldDoc] = []
    for doc in _SCHEMA_FIELDS:
        binding = _CONTRACT_BINDINGS.get(doc.name)
        if binding is None:
            resolved.append(doc)
            continue
        dataset, col_key, unit_override = binding
        if unit_override is not None:
            resolved.append(doc)
            continue
        dim = field_dimension_lookup(dataset, col_key)
        unit = _DIMENSION_UNIT_LABELS.get(dim, doc.unit)
        resolved.append(
            SchemaFieldDoc(
                doc.name,
                doc.namespace,
                doc.label,
                unit,
                doc.dataset,
                doc.wave,
                doc.pit_rule,
            )
        )
    return tuple(resolved)


def build_operator_dictionary() -> tuple[OperatorDoc, ...]:
    """Return metadata for all registered DSL operators."""
    docs: list[OperatorDoc] = []
    for name, spec in P0_OPERATOR_SPECS.items():
        if name.startswith("ts_"):
            category = "time_series"
        elif name.startswith(("cs_", "group_")):
            category = "cross_section"
        else:
            category = "scalar"
        sig, desc = _OPERATOR_DESCRIPTIONS.get(
            name, (f"{name}(...)", f"标量算子 {name}")
        )
        docs.append(
            OperatorDoc(
                name=name,
                category=category,
                signature=sig,
                min_args=spec.min_args,
                max_args=spec.max_args,
                description=desc,
            )
        )
    return tuple(docs)


def build_factor_lab_presets() -> tuple[FactorLabPreset, ...]:
    """Return the 3 built-in cold-start Factor Lab presets."""
    return _PRESETS
