"""Fundamental domain SqliteTableSpec definitions."""

from ditto_data.storage.base.sqlite_table_spec import SqliteTableSpec

BALANCE_SHEET_SPEC = SqliteTableSpec(
    table="balance_sheet",
    columns=(
        "total_assets",
        "total_liabilities",
        "net_assets",
        "current_assets",
        "current_liabilities",
    ),
    id_column="instrument_id",
    date_column="report_date",
    nullable_columns=frozenset({"effective_to"}),
    verification_columns=("instrument_id", "report_date", "effective_from"),
)

INCOME_STATEMENT_SPEC = SqliteTableSpec(
    table="income_statement",
    # revenue=营业总收入（旧义，因子消费方在用）；operating_revenue=营业收入
    # （同 fuyao operating_income 科目，跨源对账可比）
    columns=("revenue", "operating_revenue", "operating_profit", "net_profit", "eps"),
    id_column="instrument_id",
    date_column="report_date",
    nullable_columns=frozenset({"effective_to"}),
    verification_columns=("instrument_id", "report_date", "effective_from"),
    version_tiebreaker="observed_at",
)

CASH_FLOW_SPEC = SqliteTableSpec(
    table="cash_flow",
    columns=(
        "operating_cash_flow",
        "investing_cash_flow",
        "financing_cash_flow",
        "net_cash_flow",
    ),
    id_column="instrument_id",
    date_column="report_date",
    nullable_columns=frozenset({"effective_to"}),
    verification_columns=("instrument_id", "report_date", "effective_from"),
)

DIVIDEND_SPEC = SqliteTableSpec(
    table="dividend",
    columns=(
        "dividend_per_share",
        "dividend_yield",
        "div_proc",
        "gross_dividend_per_share",
        "record_date",
        "pay_date",
        "implementation_date",
        "report_date",
        "stock_dividend_ratio",
        "bonus_ratio",
        "capitalization_ratio",
        "share_listing_date",
        "taxable_share_income",
        "share_tax_basis",
        "share_tax_knowledge_date",
        # fund_div 专有（票 local-022）：净值除权日/基准份额（万份）。
        # 股票 dividend 行恒 NULL——可空列，无默认值。
        "net_ex_date",
        "base_unit",
    ),
    id_column="instrument_id",
    date_column="ex_dividend_date",
    nullable_columns=frozenset(
        {
            "effective_to",
            "ex_dividend_date",
            "dividend_per_share",
            "dividend_yield",
            "div_proc",
            "gross_dividend_per_share",
            "record_date",
            "pay_date",
            "implementation_date",
            "report_date",
            "stock_dividend_ratio",
            "bonus_ratio",
            "capitalization_ratio",
            "share_listing_date",
            "taxable_share_income",
            "share_tax_basis",
            "share_tax_knowledge_date",
            "net_ex_date",
            "base_unit",
        }
    ),
    # ex_dividend_date 可 NULL（预案阶段），数据不携带事件级稳定 ID——
    # 无法区分「同一事件修订」与「不同分红事件」。事实键含 effective_from
    # （公告锚）：每次公告独立成行，不跨公告收敛（NULL 相等性会把多条
    # 预案事实误并为一条，#628 双轴评审发现）。
    fact_key_columns=("instrument_id", "ex_dividend_date", "effective_from"),
    # 表主键即冲突目标（票 local-022）：force 重取（fund_div 补列/值修正）
    # 经 KEEP_LAST 收敛存量行。ex_dividend_date 为 NULL 的预案行在 SQLite
    # 唯一索引中 NULL 互不相等、永不命中冲突子句，走插入路径——与既有
    # KEEP_FIRST 基线一致，不因本声明改变。
    conflict_columns=("instrument_id", "effective_from", "ex_dividend_date"),
)

CORPORATE_ACTION_OBSERVATION_KEY = (
    "instrument_id",
    "action_type",
    "action_date",
    "effective_from",
    "source_observation_id",
    "observation_payload",
    "observation_ordinal",
)

CORPORATE_ACTIONS_SPEC = SqliteTableSpec(
    table="corporate_actions",
    columns=(
        "action_type",
        "description",
        "source_observation_id",
        "source_available_on",
        "observation_payload",
        "observation_ordinal",
    ),
    id_column="instrument_id",
    date_column="action_date",
    nullable_columns=frozenset({"effective_to", "source_available_on"}),
    verification_columns=CORPORATE_ACTION_OBSERVATION_KEY,
)
