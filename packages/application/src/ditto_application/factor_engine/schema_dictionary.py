"""Schema dictionary, operator cheat sheet, and cold-start presets for Factor Lab v2."""

from __future__ import annotations

from dataclasses import dataclass

from ditto_features.expression.registry import P0_OPERATOR_SPECS

__all__ = [
    "FactorLabPreset",
    "OperatorDoc",
    "SchemaFieldDoc",
    "build_factor_lab_presets",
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
    SchemaFieldDoc(
        "eq.open",
        "eq",
        "复权开盘价",
        "CNY",
        "equity_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.high",
        "eq",
        "复权最高价",
        "CNY",
        "equity_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.low",
        "eq",
        "复权最低价",
        "CNY",
        "equity_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.close",
        "eq",
        "复权收盘价",
        "CNY",
        "equity_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.raw_open",
        "eq",
        "未复权真实开盘价",
        "CNY",
        "equity_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.raw_close",
        "eq",
        "未复权真实收盘价",
        "CNY",
        "equity_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.vwap",
        "eq",
        "日均成交均价",
        "CNY",
        "equity_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.volume",
        "eq",
        "成交量",
        "股",
        "equity_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.amount",
        "eq",
        "成交额",
        "CNY",
        "equity_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.adv_20d",
        "eq",
        "20日日均成交额",
        "CNY",
        "equity_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.pe_ttm",
        "eq",
        "滚动市盈率 PE-TTM",
        "倍",
        "equity_daily_basic",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.pb",
        "eq",
        "市净率 PB",
        "倍",
        "equity_daily_basic",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.ps_ttm",
        "eq",
        "滚动市销率 PS-TTM",
        "倍",
        "equity_daily_basic",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.dv_ttm",
        "eq",
        "滚动股息率",
        "小数",
        "equity_daily_basic",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.total_mv",
        "eq",
        "总市值",
        "CNY",
        "equity_daily_basic",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.circ_mv",
        "eq",
        "流通市值",
        "CNY",
        "equity_daily_basic",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.log_circ_mv",
        "eq",
        "对数流通市值",
        "log(CNY)",
        "equity_daily_basic",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.turnover_rate_f",
        "eq",
        "自由流通换手率",
        "小数",
        "equity_daily_basic",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.volume_ratio",
        "eq",
        "量比",
        "倍",
        "equity_daily_basic",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.net_amount",
        "eq",
        "主力净流入额",
        "CNY",
        "equity_moneyflow",
        "Wave 2 (20:15)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.net_amount_rate",
        "eq",
        "主力净流入占比",
        "小数",
        "equity_moneyflow",
        "Wave 2 (20:15)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.winner_rate",
        "eq",
        "筹码胜率",
        "小数",
        "equity_cyq_perf",
        "Wave 2 (20:15)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.cost_50pct",
        "eq",
        "筹码中位成本",
        "CNY",
        "equity_cyq_perf",
        "Wave 2 (20:15)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.weight_avg",
        "eq",
        "筹码加权平均成本 (未复权, 需配 eq.raw_close)",
        "CNY",
        "equity_cyq_perf",
        "Wave 2 (20:15)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.weighted_avg_cost",
        "eq",
        "筹码加权平均成本别名 (未复权, 需配 eq.raw_close)",
        "CNY",
        "equity_cyq_perf",
        "Wave 2 (20:15)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.delayed_disclosure_flag",
        "eq",
        "财报逾期未发或推迟预约>=7天预警标志",
        "布尔",
        "equity_earnings_events",
        "Wave 2 (20:15)",
        "PRE_OPEN(next_open(ann_date))",
    ),
    SchemaFieldDoc(
        "eq.margin_buy_balance",
        "eq",
        "融资余额",
        "CNY",
        "smart_pledge_margin",
        "Wave 4 (08:45)",
        "PRE_OPEN(D+1)",
    ),
    SchemaFieldDoc(
        "eq.pledge_ratio",
        "eq",
        "质押比例",
        "小数",
        "smart_pledge_margin",
        "Wave 3 (22:15)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "eq.industry",
        "eq",
        "申万一级行业",
        "分类",
        "ref_industry_member",
        "Wave 3 (22:15)",
        "half-open [from,to)",
    ),
    SchemaFieldDoc(
        "eq.industry_net_amount",
        "eq",
        "申万行业主力净流入",
        "CNY",
        "smart_industry_flow",
        "Wave 2 (20:15)",
        "POST_CLOSE(D)",
    ),
    # fin.* — PIT quarterly & TTM fundamentals
    SchemaFieldDoc(
        "fin.roe_ttm",
        "fin",
        "TTM 净资产收益率",
        "小数",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.roa_ttm",
        "fin",
        "TTM 总资产收益率",
        "小数",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.gross_margin",
        "fin",
        "毛利率",
        "小数",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.net_margin",
        "fin",
        "净利率",
        "小数",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.debt_to_assets",
        "fin",
        "资产负债率",
        "小数",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.current_ratio",
        "fin",
        "流动比率",
        "倍",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.revenue_yoy_q",
        "fin",
        "单季营收同比",
        "小数",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.net_profit_yoy_q",
        "fin",
        "单季净利同比",
        "小数",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.profit_dedt_yoy_q",
        "fin",
        "单季扣非净利同比",
        "小数",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.roe_delta_yoy",
        "fin",
        "单季 ROE 同比变化",
        "小数",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.roe_stability_8q",
        "fin",
        "8季 ROE 稳定性",
        "比率",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.fcff_ttm",
        "fin",
        "TTM 自由现金流",
        "CNY",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.ocf_ttm",
        "fin",
        "TTM 经营现金流",
        "CNY",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.eps_ttm",
        "fin",
        "TTM 每股收益",
        "CNY",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    SchemaFieldDoc(
        "fin.bps",
        "fin",
        "每股净资产",
        "CNY",
        "equity_financial_ttm",
        "Wave 3 (22:15)",
        "POST_CLOSE(f_ann_date)",
    ),
    # etf.* — ETF daily price, NAV, premium, share flows
    SchemaFieldDoc(
        "etf.open",
        "etf",
        "ETF 复权开盘价",
        "CNY",
        "etf_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "etf.high",
        "etf",
        "ETF 复权最高价",
        "CNY",
        "etf_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "etf.low",
        "etf",
        "ETF 复权最低价",
        "CNY",
        "etf_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "etf.close",
        "etf",
        "ETF 复权收盘价",
        "CNY",
        "etf_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "etf.raw_open",
        "etf",
        "ETF 未复权真实开盘价",
        "CNY",
        "etf_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "etf.raw_close",
        "etf",
        "ETF 未复权真实收盘价",
        "CNY",
        "etf_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "etf.vwap",
        "etf",
        "ETF 日均成交价",
        "CNY",
        "etf_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "etf.volume",
        "etf",
        "ETF 成交量",
        "份",
        "etf_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "etf.amount",
        "etf",
        "ETF 成交额",
        "CNY",
        "etf_daily",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "etf.nav_premium_rate",
        "etf",
        "ETF 折溢价率",
        "小数",
        "etf_daily",
        "Wave 2 (20:15)",
        "POST_CLOSE(nav_avail)",
    ),
    SchemaFieldDoc(
        "etf.lagged_premium_rate",
        "etf",
        "跨境 QDII 滞后折溢价率",
        "小数",
        "etf_daily",
        "Wave 2 (20:15)",
        "POST_CLOSE(D+lag)",
    ),
    SchemaFieldDoc(
        "etf.fund_share",
        "etf",
        "ETF 场内份额",
        "份",
        "etf_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(D+1)",
    ),
    SchemaFieldDoc(
        "etf.share_change_1d",
        "etf",
        "ETF 日份额变动",
        "份",
        "etf_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(D+1)",
    ),
    SchemaFieldDoc(
        "etf.est_net_flow_cny",
        "etf",
        "ETF 估算净申赎额",
        "CNY",
        "etf_daily",
        "Wave 4 (08:45)",
        "PRE_OPEN(D+1)",
    ),
    # macro.* — CN rates/macro, US FRED ALFRED, ERP, futures basis
    SchemaFieldDoc(
        "macro.cn_10y",
        "macro",
        "中国10年期国债收益率",
        "小数",
        "macro_cn_macro",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "macro.us_10y",
        "macro",
        "美国10年期国债收益率",
        "小数",
        "macro_us_fred",
        "Wave 4 (08:45)",
        "PRE_OPEN(first_cn>U)",
    ),
    SchemaFieldDoc(
        "macro.csi300_erp",
        "macro",
        "沪深300股债风险溢价 ERP",
        "小数",
        "index_valuation",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "macro.im_basis_ann",
        "macro",
        "IM 中证1000期货年化贴水率",
        "小数",
        "index_futures_basis",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
    ),
    SchemaFieldDoc(
        "macro.ic_basis_ann",
        "macro",
        "IC 中证500期货年化贴水率",
        "小数",
        "index_futures_basis",
        "Wave 1 (17:30)",
        "POST_CLOSE(D)",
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
            "size_score = -cs_zscore(eq.log_circ_mv);\n"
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
            "cs_neutralize(cs_winsorize_mad(raw, 3.0), eq.industry, eq.log_circ_mv)"
        ),
        description=(
            "5 日反转经 20 日波动率缩放后做行业+市值中性化, 检验纯多头扣费后超额。"
        ),
        holding_period=5,
        n_quantiles=5,
    ),
)


def build_schema_dictionary() -> tuple[SchemaFieldDoc, ...]:
    """Return the complete schema field dictionary for Factor Lab."""
    return _SCHEMA_FIELDS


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
