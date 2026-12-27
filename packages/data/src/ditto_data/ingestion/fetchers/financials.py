"""VIP financial statements, indicators, annual raw/TTM & earnings events."""

from __future__ import annotations

from collections.abc import (
    Iterable,
    Sequence,
)
from datetime import (
    date,
    timedelta,
)
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import failure_detail, logger

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _attach_available_date_next_open,
    _date_expr,
    _instrument_lookup_df,
    _opt_bool,
    _opt_date,
    _opt_float,
    _opt_int,
    _opt_str,
    _query_range_with_bisection,
    _safe_query,
    resolve_equity_instrument_ids,
)
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.financial_ttm import (
    build_financial_ttm,
    deduplicate_financial_disclosures,
)
from ditto_data.lake.schemas import LAKE_SCHEMAS, empty_lake_frame
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.proxy_probe import is_permission_denied_error

__all__ = [
    "fetch_equity_earnings_events_range",
    "fetch_equity_fina_indicator_year",
    "fetch_equity_financial_raw_year",
    "fetch_equity_financial_ttm_from_raw",
]


_FINANCIAL_REPORT_TYPES: Final[tuple[str, ...]] = ("1", "5", "4")

_INCOME_VIP_FIELDS: Final[str] = (
    "ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,"
    "comp_type,end_type,total_revenue,oper_cost,operate_profit,"
    "n_income_attr_p,basic_eps,rd_exp"
)

_BALANCESHEET_VIP_FIELDS: Final[str] = (
    "ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,"
    "comp_type,end_type,total_share,total_assets,total_liab,"
    "total_hldr_eqy_exc_min_int,money_cap,total_cur_assets,total_cur_liab"
)

_CASHFLOW_VIP_FIELDS: Final[str] = (
    "ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,"
    "comp_type,end_type,n_cashflow_act,c_pay_acq_const_fiolta,free_cashflow"
)

_FINANCIAL_RAW_NUMERIC_COLS: Final[tuple[str, ...]] = (
    "total_revenue",
    "operating_cost",
    "operating_profit",
    "net_profit_parent",
    "basic_eps",
    "rd_expense",
    "total_shares",
    "total_assets",
    "total_liabilities",
    "parent_equity",
    "cash_and_equivalents",
    "total_current_assets",
    "total_current_liabilities",
    "operating_cash_flow",
    "capex",
    "free_cashflow",
)


def _statement_frame(
    raw: pl.DataFrame,
    statement_type: str,
    *,
    value_map: dict[str, str],
) -> pl.DataFrame:
    exprs: list[pl.Expr] = [
        pl.col("ts_code").cast(pl.String),
        _date_expr("end_date").alias("period_end_date"),
        _date_expr("f_ann_date").alias("first_ann_date"),
        _date_expr("ann_date").alias("ann_date"),
        pl.lit(statement_type, dtype=pl.String).alias("statement_type"),
        _opt_int(raw, "report_type", 1).alias("report_type"),
        _opt_int(raw, "update_flag", 0).alias("update_flag"),
        _opt_str(raw, "comp_type").alias("company_type"),
        _opt_str(raw, "end_type").alias("period_type"),
    ]
    for col in _FINANCIAL_RAW_NUMERIC_COLS:
        src = value_map.get(col)
        exprs.append(
            _opt_float(raw, src).alias(col)
            if src is not None
            else pl.lit(None, dtype=pl.Float64).alias(col)
        )
    return raw.select(exprs)


_FINA_INDICATOR_VIP_FIELDS: Final[str] = (
    "ts_code,ann_date,end_date,update_flag,profit_dedt,q_dtprofit,fcff,q_roe,"
    "dt_netprofit_yoy,q_netprofit_yoy,q_sales_yoy,q_profit_yoy,roe,roe_waa,"
    "roa,roic,grossprofit_margin,netprofit_margin,debt_to_assets,"
    "current_ratio,eps,bps,ocfps"
)


def _normalize_fina_indicator_parts(
    fina_parts: Sequence[pl.DataFrame],
    inst_df: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None = None,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    if not fina_parts:
        return pl.DataFrame()
    combined = pl.concat(fina_parts, how="diagonal_relaxed")
    update_expr = (
        pl.col("update_flag")
        .cast(pl.Int64, strict=False)
        .fill_null(0)
        .alias("update_flag")
        if "update_flag" in combined.columns
        else pl.lit(0, dtype=pl.Int64).alias("update_flag")
    )
    prepared = combined.with_columns(
        pl.col("ts_code").cast(pl.String),
        _date_expr("end_date").alias("end_date"),
        _date_expr("ann_date").alias("ann_date"),
        update_expr,
    )
    if reference_store is not None:
        return resolve_equity_instrument_ids(
            prepared,
            reference_store=reference_store,
            catalog_store=catalog_store,
            inst_df=inst_df,
            dataset_key="fin_statement_vintages",
        )
    return prepared.join(inst_df, on="ts_code", how="inner")


def fetch_equity_fina_indicator_year(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    year: int,
) -> pl.DataFrame:
    """Fetch VIP ``fina_indicator`` for all 4 reporting quarters of ``year``."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return pl.DataFrame()
    quarters = (f"{year}0331", f"{year}0630", f"{year}0930", f"{year}1231")
    fina_parts: list[pl.DataFrame] = []
    for period in quarters:
        fi = _safe_query(
            client,
            "fina_indicator_vip",
            _FINA_INDICATOR_VIP_FIELDS,
            period=period,
        )
        if not fi.is_empty():
            fina_parts.append(fi)
    return _normalize_fina_indicator_parts(
        fina_parts,
        inst_df,
        reference_store=reference_store,
        catalog_store=catalog_store,
    )


_INCOME_VALUE_MAP: Final[dict[str, str]] = {
    "total_revenue": "total_revenue",
    "operating_cost": "oper_cost",
    "operating_profit": "operate_profit",
    "net_profit_parent": "n_income_attr_p",
    "basic_eps": "basic_eps",
    "rd_expense": "rd_exp",
}

_BALANCESHEET_VALUE_MAP: Final[dict[str, str]] = {
    "total_shares": "total_share",
    "total_assets": "total_assets",
    "total_liabilities": "total_liab",
    "parent_equity": "total_hldr_eqy_exc_min_int",
    "cash_and_equivalents": "money_cap",
    "total_current_assets": "total_cur_assets",
    "total_current_liabilities": "total_cur_liab",
}

_CASHFLOW_VALUE_MAP: Final[dict[str, str]] = {
    "operating_cash_flow": "n_cashflow_act",
    "capex": "c_pay_acq_const_fiolta",
    "free_cashflow": "free_cashflow",
}


def _fetch_vip_statement_for_period(
    client: TushareClient,
    *,
    api_name: str,
    fields: str,
    stmt_type: str,
    value_map: dict[str, str],
    period: str,
    report_type: str,
) -> pl.DataFrame | None:
    raw = _safe_query(
        client,
        api_name,
        fields,
        period=period,
        report_type=report_type,
    )
    if raw.is_empty():
        return None
    if "report_type" not in raw.columns:
        raw = raw.with_columns(
            pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
        )
    return _statement_frame(raw, stmt_type, value_map=value_map)


def fetch_equity_financial_raw_year(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    year: int,
    report_types: Sequence[str] = _FINANCIAL_REPORT_TYPES,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Fetch VIP income/balance/cashflow (report_type 1/5/4) + fina_indicator."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("fin_statement_vintages"), pl.DataFrame()

    quarters = (f"{year}0331", f"{year}0630", f"{year}0930", f"{year}1231")
    stmt_specs = (
        ("income_vip", _INCOME_VIP_FIELDS, "income", _INCOME_VALUE_MAP),
        (
            "balancesheet_vip",
            _BALANCESHEET_VIP_FIELDS,
            "balance",
            _BALANCESHEET_VALUE_MAP,
        ),
        ("cashflow_vip", _CASHFLOW_VIP_FIELDS, "cashflow", _CASHFLOW_VALUE_MAP),
    )
    raw_parts: list[pl.DataFrame] = []
    fina_parts: list[pl.DataFrame] = []

    for period in quarters:
        for report_type in report_types:
            for api_name, fields, stmt_type, value_map in stmt_specs:
                part = _fetch_vip_statement_for_period(
                    client,
                    api_name=api_name,
                    fields=fields,
                    stmt_type=stmt_type,
                    value_map=value_map,
                    period=period,
                    report_type=report_type,
                )
                if part is not None:
                    raw_parts.append(part)
        fi = _safe_query(
            client,
            "fina_indicator_vip",
            _FINA_INDICATOR_VIP_FIELDS,
            period=period,
        )
        if not fi.is_empty():
            fina_parts.append(fi)

    fina_df = _normalize_fina_indicator_parts(
        fina_parts,
        inst_df,
        reference_store=reference_store,
        catalog_store=catalog_store,
    )
    if not raw_parts:
        return empty_lake_frame("fin_statement_vintages"), fina_df

    raw_joined = resolve_equity_instrument_ids(
        pl.concat(raw_parts, how="diagonal_relaxed")
        .with_columns(
            pl.coalesce("first_ann_date", "ann_date").alias("first_ann_date"),
            pl.coalesce("ann_date", "first_ann_date").alias("ann_date"),
        )
        .drop_nulls(subset=["ts_code", "period_end_date", "first_ann_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="fin_statement_vintages",
    )
    if raw_joined.is_empty():
        return empty_lake_frame("fin_statement_vintages"), fina_df
    raw_joined = raw_joined.drop("ts_code")

    raw_df = deduplicate_financial_disclosures(
        raw_joined,
        catalog_store=catalog_store,
        dataset_key="fin_statement_vintages",
        include_statement_type=True,
        include_report_type=True,
    ).frame
    raw_df = _attach_statement_available_date(raw_df, reference_store=reference_store)
    return raw_df, fina_df


def _attach_statement_available_date(
    frame: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None,
) -> pl.DataFrame:
    """Attach non-null ``available_date`` (strict > eff_ann_date) & strip ``ticker``."""
    if frame.is_empty():
        return empty_lake_frame("fin_statement_vintages")
    eff_ann = (
        pl.when(
            (pl.col("update_flag").cast(pl.Int64, strict=False) == 1)
            & pl.col("first_ann_date").is_not_null()
            & pl.col("ann_date").is_not_null()
            & (pl.col("ann_date") > pl.col("first_ann_date"))
        )
        .then(pl.col("ann_date"))
        .otherwise(pl.coalesce("first_ann_date", "ann_date"))
        if "update_flag" in frame.columns
        else pl.coalesce("first_ann_date", "ann_date")
    )
    with_anchor = frame.with_columns(eff_ann.cast(pl.Date).alias("_eff_ann"))
    with_avail = _attach_available_date_next_open(
        with_anchor, date_col="_eff_ann", reference_store=reference_store
    ).drop("_eff_ann")
    target_cols = list(LAKE_SCHEMAS["fin_statement_vintages"].keys())
    return (
        with_avail.select([col for col in target_cols if col in with_avail.columns])
        .sort(
            [
                "instrument_id",
                "period_end_date",
                "available_date",
                "statement_type",
                "report_type",
                "first_ann_date",
                "ann_date",
                "update_flag",
            ]
        )
        .unique(
            subset=[
                "instrument_id",
                "period_end_date",
                "available_date",
                "statement_type",
                "report_type",
            ],
            keep="last",
        )
    )


def fetch_equity_financial_ttm_from_raw(
    *,
    raw_frames: Iterable[pl.DataFrame],
    fina_frames: Iterable[pl.DataFrame],
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    """Build causal PIT ``fin_metric_vintages`` from accumulated raw disclosures."""
    non_empty_raw = [f for f in raw_frames if not f.is_empty()]
    if not non_empty_raw:
        return empty_lake_frame("fin_metric_vintages")
    raw_all = pl.concat(non_empty_raw, how="diagonal_relaxed")
    non_empty_fina = [f for f in fina_frames if not f.is_empty()]
    fina_all = (
        pl.concat(non_empty_fina, how="diagonal_relaxed") if non_empty_fina else None
    )
    return build_financial_ttm(
        raw_all,
        fina_indicator=fina_all,
        reference_store=reference_store,
        catalog_store=catalog_store,
    ).frame


def _disclosure_quarter_ends_for_window(start_date: date, end_date: date) -> list[str]:
    """Return quarter-end dates (YYYYMMDD) whose disclosure schedules overlap window."""
    # Financial report disclosures for quarter Q happen up to ~120d after period end.
    first_year = start_date.year - 1
    last_year = end_date.year
    periods: list[str] = []
    for yr in range(first_year, last_year + 1):
        for month, day in ((3, 31), (6, 30), (9, 30), (12, 31)):
            q_end = date(yr, month, day)
            if q_end > end_date:
                continue
            if q_end + timedelta(days=150) >= start_date:
                periods.append(q_end.strftime("%Y%m%d"))
    return periods


def _fetch_disclosure_date_events(
    client: TushareClient,
    *,
    start_date: date,
    end_date: date,
) -> pl.DataFrame | None:
    disc_parts: list[pl.DataFrame] = []
    for q_end_str in _disclosure_quarter_ends_for_window(start_date, end_date):
        # Preserve source failures for the dataset's wave/permission policy.
        disc_q = client.query(
            api_name="disclosure_date",
            fields="ts_code,ann_date,end_date,pre_date,actual_date,modify_date",
            end_date=q_end_str,
        )
        if not disc_q.is_empty():
            disc_parts.append(disc_q)
    if not disc_parts:
        return None
    disc_raw = pl.concat(disc_parts, how="diagonal_relaxed")
    if not {"ts_code", "end_date"}.issubset(disc_raw.columns):
        return None
    ann_d_expr = pl.coalesce(
        [
            _opt_date(disc_raw, "ann_date"),
            _opt_date(disc_raw, "pre_date"),
            _date_expr("end_date"),
        ]
    )
    disc_shaped = disc_raw.select(
        pl.col("ts_code").cast(pl.String),
        pl.lit("disclosure", dtype=pl.String).alias("event_type"),
        _date_expr("end_date").alias("period_end_date"),
        ann_d_expr.alias("ann_date"),
        pl.lit(0, dtype=pl.Int64).alias("update_flag"),
        pl.lit(None, dtype=pl.String).alias("forecast_type"),
        pl.lit(None, dtype=pl.Date).alias("first_ann_date"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_yoy_min"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_yoy_max"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_min"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_max"),
        pl.lit(None, dtype=pl.Float64).alias("prior_year_net_profit_parent"),
        pl.lit(None, dtype=pl.Float64).alias("total_revenue"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_parent"),
        pl.lit(None, dtype=pl.Boolean).alias("is_audit"),
        pl.lit(None, dtype=pl.String).alias("audit_result"),
        pl.lit(None, dtype=pl.String).alias("audit_agency"),
        pl.lit(None, dtype=pl.Float64).alias("audit_fees"),
        _opt_date(disc_raw, "pre_date").alias("pre_date"),
        _opt_date(disc_raw, "actual_date").alias("actual_date"),
        _opt_str(disc_raw, "modify_date").alias("modify_date"),
        pl.lit(None, dtype=pl.String).alias("summary"),
    ).filter(pl.col("ann_date").is_not_null() & (pl.col("ann_date") <= end_date))
    return None if disc_shaped.is_empty() else disc_shaped


_FORECAST_MAX_WINDOW_DAYS: Final[int] = 180
_EXPRESS_MAX_WINDOW_DAYS: Final[int] = 365
_AUDIT_MAX_WINDOW_DAYS: Final[int] = 365


def _fetch_audit_opinion_events(
    client: TushareClient,
    *,
    start_date: date,
    end_date: date,
) -> pl.DataFrame | None:
    try:
        audit = _query_range_with_bisection(
            client,
            "fina_audit_vip",
            "ts_code,ann_date,end_date,audit_result,audit_fees,audit_agency",
            start_date=start_date,
            end_date=end_date,
            max_window_days=_AUDIT_MAX_WINDOW_DAYS,
        )
    except Exception as exc:
        if is_permission_denied_error(exc):
            logger.warning(
                "fina_audit_vip permission denied; degrading to empty",
                event="fina_audit_permission_denied",
                start_date=str(start_date),
                end_date=str(end_date),
                error=failure_detail(exc),
            )
            return None
        raise
    if audit.is_empty() or not {"ts_code", "end_date", "ann_date"}.issubset(
        audit.columns
    ):
        return None
    return audit.select(
        pl.col("ts_code").cast(pl.String),
        pl.lit("audit", dtype=pl.String).alias("event_type"),
        _date_expr("end_date").alias("period_end_date"),
        _date_expr("ann_date").alias("ann_date"),
        pl.lit(0, dtype=pl.Int64).alias("update_flag"),
        pl.lit(None, dtype=pl.String).alias("forecast_type"),
        pl.lit(None, dtype=pl.Date).alias("first_ann_date"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_yoy_min"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_yoy_max"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_min"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_max"),
        pl.lit(None, dtype=pl.Float64).alias("prior_year_net_profit_parent"),
        pl.lit(None, dtype=pl.Float64).alias("total_revenue"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_parent"),
        pl.lit(True, dtype=pl.Boolean).alias("is_audit"),
        _opt_str(audit, "audit_result").alias("audit_result"),
        _opt_str(audit, "audit_agency").alias("audit_agency"),
        _opt_float(audit, "audit_fees").alias("audit_fees"),
        pl.lit(None, dtype=pl.Date).alias("pre_date"),
        pl.lit(None, dtype=pl.Date).alias("actual_date"),
        pl.lit(None, dtype=pl.String).alias("modify_date"),
        _opt_str(audit, "audit_result").alias("summary"),
    )


def fetch_equity_earnings_events_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    """Fetch forecast, express, audit opinion (fina_audit_vip), and disclosure_date."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("fin_earnings_events")
    parts: list[pl.DataFrame] = []
    fc = _query_range_with_bisection(
        client,
        "forecast_vip",
        "ts_code,ann_date,end_date,type,first_ann_date,p_change_min,p_change_max,"
        + "net_profit_min,net_profit_max,last_parent_net,summary,update_flag",
        start_date=start_date,
        end_date=end_date,
        max_window_days=_FORECAST_MAX_WINDOW_DAYS,
    )
    if not fc.is_empty():
        parts.append(
            fc.select(
                pl.col("ts_code").cast(pl.String),
                pl.lit("forecast", dtype=pl.String).alias("event_type"),
                _date_expr("end_date").alias("period_end_date"),
                _date_expr("ann_date").alias("ann_date"),
                _opt_int(fc, "update_flag", 0).alias("update_flag"),
                _opt_str(fc, "type").alias("forecast_type"),
                _opt_date(fc, "first_ann_date").alias("first_ann_date"),
                _opt_float(fc, "p_change_min", 0.01).alias("net_profit_yoy_min"),
                _opt_float(fc, "p_change_max", 0.01).alias("net_profit_yoy_max"),
                _opt_float(fc, "net_profit_min", 10_000.0).alias("net_profit_min"),
                _opt_float(fc, "net_profit_max", 10_000.0).alias("net_profit_max"),
                _opt_float(fc, "last_parent_net", 10_000.0).alias(
                    "prior_year_net_profit_parent"
                ),
                pl.lit(None, dtype=pl.Float64).alias("total_revenue"),
                pl.lit(None, dtype=pl.Float64).alias("net_profit_parent"),
                pl.lit(None, dtype=pl.Boolean).alias("is_audit"),
                pl.lit(None, dtype=pl.String).alias("audit_result"),
                pl.lit(None, dtype=pl.String).alias("audit_agency"),
                pl.lit(None, dtype=pl.Float64).alias("audit_fees"),
                pl.lit(None, dtype=pl.Date).alias("pre_date"),
                pl.lit(None, dtype=pl.Date).alias("actual_date"),
                pl.lit(None, dtype=pl.String).alias("modify_date"),
                _opt_str(fc, "summary").alias("summary"),
            )
        )
    ex = _query_range_with_bisection(
        client,
        "express_vip",
        "ts_code,ann_date,end_date,revenue,n_income,n_income_attr_p,is_audit,perf_summary",
        start_date=start_date,
        end_date=end_date,
        max_window_days=_EXPRESS_MAX_WINDOW_DAYS,
    )
    if not ex.is_empty():
        n_inc_expr = pl.coalesce(
            [_opt_float(ex, "n_income_attr_p"), _opt_float(ex, "n_income")]
        )
        parts.append(
            ex.select(
                pl.col("ts_code").cast(pl.String),
                pl.lit("express", dtype=pl.String).alias("event_type"),
                _date_expr("end_date").alias("period_end_date"),
                _date_expr("ann_date").alias("ann_date"),
                _opt_int(ex, "update_flag", 0).alias("update_flag"),
                pl.lit(None, dtype=pl.String).alias("forecast_type"),
                pl.lit(None, dtype=pl.Date).alias("first_ann_date"),
                pl.lit(None, dtype=pl.Float64).alias("net_profit_yoy_min"),
                pl.lit(None, dtype=pl.Float64).alias("net_profit_yoy_max"),
                pl.lit(None, dtype=pl.Float64).alias("net_profit_min"),
                pl.lit(None, dtype=pl.Float64).alias("net_profit_max"),
                pl.lit(None, dtype=pl.Float64).alias("prior_year_net_profit_parent"),
                _opt_float(ex, "revenue").alias("total_revenue"),
                n_inc_expr.alias("net_profit_parent"),
                _opt_bool(ex, "is_audit").alias("is_audit"),
                pl.lit(None, dtype=pl.String).alias("audit_result"),
                pl.lit(None, dtype=pl.String).alias("audit_agency"),
                pl.lit(None, dtype=pl.Float64).alias("audit_fees"),
                pl.lit(None, dtype=pl.Date).alias("pre_date"),
                pl.lit(None, dtype=pl.Date).alias("actual_date"),
                pl.lit(None, dtype=pl.String).alias("modify_date"),
                _opt_str(ex, "perf_summary").alias("summary"),
            )
        )
    # 15000-credit audit opinion minefield & scheduled disclosure dates.
    audit_part = _fetch_audit_opinion_events(
        client, start_date=start_date, end_date=end_date
    )
    if audit_part is not None:
        parts.append(audit_part)
    disc_part = _fetch_disclosure_date_events(
        client, start_date=start_date, end_date=end_date
    )
    if disc_part is not None:
        parts.append(disc_part)
    if not parts:
        return empty_lake_frame("fin_earnings_events")
    resolved = resolve_equity_instrument_ids(
        pl.concat(parts, how="diagonal_relaxed").drop_nulls(
            subset=["ts_code", "period_end_date", "ann_date"]
        ),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="fin_earnings_events",
    )
    if resolved.is_empty():
        return empty_lake_frame("fin_earnings_events")
    deduped = resolved.drop("ts_code").unique(
        subset=[
            "instrument_id",
            "event_type",
            "period_end_date",
            "ann_date",
            "update_flag",
        ],
        keep="last",
    )
    return enrich_event_lifecycle_columns(
        "fin_earnings_events", deduped, reference_store=reference_store
    )
