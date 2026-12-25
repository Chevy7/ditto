"""
BacktestReportSerializer — 将 BacktestReport 序列化为 JSON + Parquet.

纯计算模块（零 I/O）：
  - serialize_report() 返回 JSON bytes + Parquet DataFrame 字典
  - 文件写入由 App 层负责
"""

from __future__ import annotations

import dataclasses
from collections import Counter
from collections.abc import Mapping
from typing import NoReturn, cast

import polars as pl
from ditto_kernel.identity import InstrumentId
from ditto_strategy.alpha.selection_evidence import (
    ExclusionEvidence,
    FactorContributionEvidence,
    InitialUniverseEvidence,
    SelectionEvidence,
    SelectionEvidenceLog,
    SelectionExposureDeclaration,
    SelectionExposureEvidence,
    SelectionExposureSizeBucket,
)
from ditto_strategy.errors import StrategySpecError

from ditto_backtest._json_codec import backtest_json_dumps_bytes
from ditto_backtest.errors import BacktestError
from ditto_backtest.manifest import RunManifest
from ditto_backtest.result import BacktestAccountStateSnapshot
from ditto_backtest.statistics import BacktestReport

__all__ = ["serialize_report", "serialize_selection_evidence"]

_INITIAL_UNIVERSE_SCHEMA = pl.Schema(
    {
        "run_id": pl.String,
        "trade_date": pl.String,
        "instrument_id": pl.String,
        "instrument_id_kind": pl.String,
        "ordinal": pl.Int64,
    },
)
_EXCLUSION_SCHEMA = pl.Schema(
    {
        "run_id": pl.String,
        "trade_date": pl.String,
        "instrument_id": pl.String,
        "instrument_id_kind": pl.String,
        "stage": pl.String,
        "reason_code": pl.String,
        "message": pl.String,
    },
)
_SELECTION_SCHEMA = pl.Schema(
    {
        "run_id": pl.String,
        "trade_date": pl.String,
        "instrument_id": pl.String,
        "instrument_id_kind": pl.String,
        "score": pl.Float64,
        "rank": pl.Int64,
        "selected": pl.Boolean,
    },
)
_FACTOR_CONTRIBUTION_SCHEMA = pl.Schema(
    {
        "run_id": pl.String,
        "trade_date": pl.String,
        "instrument_id": pl.String,
        "instrument_id_kind": pl.String,
        "factor_name": pl.String,
        "raw_value": pl.Float64,
        "processed_value": pl.Float64,
        "normalized_value": pl.Float64,
        "weight": pl.Float64,
        "contribution": pl.Float64,
        "factor_signal_score": pl.Float64,
        "rank": pl.Int64,
        "selected": pl.Boolean,
    },
)
_SELECTION_EXPOSURE_SCHEMA = pl.Schema(
    {
        "run_id": pl.String,
        "trade_date": pl.String,
        "applicability": pl.String,
        "lane": pl.String,
        "industry_column": pl.String,
        "size_column": pl.String,
        "size_bucket_method": pl.String,
        "instrument_id": pl.String,
        "instrument_id_kind": pl.String,
        "selected_weight": pl.Float64,
        "industry_id": pl.String,
        "industry_id_kind": pl.String,
        "size_value": pl.Float64,
        "size_bucket": pl.String,
    },
)


def serialize_report(
    report: BacktestReport,
    *,
    rebalance_freq: str = "daily",
    manifest: RunManifest | None = None,
    resume_provenance: Mapping[str, object] | None = None,
    strategy_promotion: Mapping[str, object] | None = None,
    risk_report: Mapping[str, object] | None = None,
    selection_evidence: SelectionEvidenceLog | None = None,
) -> tuple[bytes, dict[str, pl.DataFrame]]:
    """
    将 BacktestReport 序列化为 JSON bytes + Parquet DataFrame 字典.

    Args:
        report: 回测报告.
        rebalance_freq: 调仓频率 (daily / weekly / monthly).
            写入 JSON 供 replay 反序列化时恢复配置，默认 "daily".
        manifest: 可选运行清单，用于将 PIT policy 等审计字段写入报告 JSON。
        resume_provenance: 可选 checkpoint 恢复来源证据。
        strategy_promotion: 可选策略晋级证据 block，写入报告 JSON。
        risk_report: 可选最小 launch risk report block，写入报告 JSON。
        selection_evidence: 可选策略选择证据；仅增加独立列式表，不改变 JSON。

    Returns:
        (json_bytes, parquet_tables) 二元组.
        json_bytes: 报告元数据的 JSON 字节.
        parquet_tables: 名称到 DataFrame 的映射.
            既有键: nav / portfolio_stats / trade_log / fill_log.
            ``selection_evidence`` 非 None 时另含 initial_universe_evidence /
            exclusion_evidence / selection_evidence /
            factor_contribution_evidence；四表均以 trade_date 区分调仓日。

    """
    json_data = _serialize_json_data(
        report,
        rebalance_freq=rebalance_freq,
        manifest=manifest,
        resume_provenance=resume_provenance,
        strategy_promotion=strategy_promotion,
        risk_report=risk_report,
    )
    if report.benchmark_gap is not None:
        json_data["benchmark_gap"] = dataclasses.asdict(report.benchmark_gap)
    if report.decision_coverage is not None:
        json_data["decision_coverage"] = [
            dataclasses.asdict(item) for item in report.decision_coverage
        ]
    if report.order_execution_gaps is not None:
        json_data["order_execution_gaps"] = [
            dataclasses.asdict(item) for item in report.order_execution_gaps
        ]
    if report.skipped_sessions is not None:
        json_data["skipped_sessions"] = report.skipped_sessions
    if report.target_turnover:
        json_data["target_turnover_by_decision_date"] = dict(report.target_turnover)
    if report.delisting_valuation is not None:
        json_data["delisting_valuation"] = dataclasses.asdict(
            report.delisting_valuation
        )
    if report.paid_rights:
        json_data["paid_rights"] = [
            dataclasses.asdict(decision) for decision in report.paid_rights
        ]
    if report.tearsheet_analytics is not None:
        ts = report.tearsheet_analytics
        json_data["tearsheet_analytics"] = {
            "top_drawdowns": [dataclasses.asdict(d) for d in ts.top_drawdowns],
            "monthly_returns": [
                {
                    "year": m.year,
                    "months": {str(k): v for k, v in m.months.items()},
                    "ytd_rate": m.ytd_rate,
                }
                for m in ts.monthly_returns
            ],
            "rolling_metrics": [dataclasses.asdict(r) for r in ts.rolling_metrics],
            "regime_performance": [
                dataclasses.asdict(g) for g in ts.regime_performance
            ],
            "capacity_curve": [dataclasses.asdict(c) for c in ts.capacity_curve],
        }
    json_bytes = backtest_json_dumps_bytes(json_data, indent=2)
    parquet_tables = _serialize_report_tables(report)
    if selection_evidence is not None:
        _append_selection_evidence_tables(
            parquet_tables,
            run_id=report.run_id,
            evidence=selection_evidence,
        )
    return json_bytes, parquet_tables


def _serialize_json_data(
    report: BacktestReport,
    *,
    rebalance_freq: str,
    manifest: RunManifest | None,
    resume_provenance: Mapping[str, object] | None,
    strategy_promotion: Mapping[str, object] | None,
    risk_report: Mapping[str, object] | None,
) -> dict[str, object]:
    """Serialize JSON-owned report metadata without columnar artifacts."""
    json_data: dict[str, object] = {
        "run_id": report.run_id,
        "period": {"start": report.period[0], "end": report.period[1]},
        "initial_cash": report.initial_cash,
        "final_nav": report.final_nav,
        "aggregated_trade_stats": dataclasses.asdict(report.aggregated_trade_stats),
        "alpha_stats": dataclasses.asdict(report.alpha_stats),
        "rebalance_freq": rebalance_freq,
        "strategy_decision_dates": report.strategy_decision_dates,
        "nav_series": (
            [v for _, v in report.nav_series] if report.nav_series else None
        ),
    }
    if manifest is not None:
        json_data["usage_context"] = {
            "intended_use": (
                "research_protocol"
                if manifest.research_snapshot_id
                else "limited_historical_research"
            ),
            "historical_availability": "not_certified",
            "sample_pool": "recorded_input_union",
            "input_instrument_ids": list(manifest.input_refs),
            "limitations": [
                "严格历史可得性未认证。"
                + "完成状态与 PIT fail_closed 策略均不构成来源认证。",
                "标的清单汇总整个运行期间的输入。",
                "结果不自动授予策略晋级、信号启用或 Paper 授权。"
                + "严格研究须沿原资格入口另验。",
            ],
        }
        json_data["pit_policy"] = {
            "time_column": manifest.pit_time_column,
            "policy": manifest.pit_policy,
            "unsafe_time_policy": manifest.unsafe_time_policy,
            "knowledge_lag_days": manifest.knowledge_lag_days,
        }
        # 引擎版本决定订单定量口径；不带版本的旧清单记为未记录。
        json_data["engine_version"] = manifest.engine_version or None
    if resume_provenance is not None:
        json_data["resume_provenance"] = dict(resume_provenance)
    if strategy_promotion is not None:
        json_data["strategy_promotion"] = dict(strategy_promotion)
        pool = strategy_promotion.get("sample_pool")
        if manifest is not None and isinstance(pool, Mapping):
            pool = cast(Mapping[str, object], pool)
            usage = cast(dict[str, object], json_data["usage_context"])
            limitations = cast(list[str], usage["limitations"])
            if pool.get("universe_id"):
                limitations.append(f"样本池: {pool['universe_id']}")
            if pool.get("description"):
                limitations.append(str(pool["description"]))
            if pool.get("source_ref"):
                limitations.append(f"样本池来源: {pool['source_ref']}")
    if risk_report is not None:
        json_data["risk_report"] = dict(risk_report)
    if report.final_account_state is not None:
        json_data["dividend_statement"] = _dividend_statement(report)
        json_data["final_account_state"] = (
            BacktestAccountStateSnapshot.from_account_view(
                report.final_account_state,
            ).to_payload()
        )
    return json_data


def _serialize_report_tables(report: BacktestReport) -> dict[str, pl.DataFrame]:
    """Serialize the established backtest columnar tables."""
    parquet_tables: dict[str, pl.DataFrame] = {}
    if report.nav_series:
        parquet_tables["nav"] = pl.DataFrame(
            [{"trade_date": d, "nav": v} for d, v in report.nav_series],
            infer_schema_length=None,
        )

    if report.benchmark_series:
        benchmark = dict(report.benchmark_series)
        parquet_tables["nav"] = parquet_tables["nav"].with_columns(
            pl.Series("benchmark_nav", [benchmark[day] for day, _ in report.nav_series])
        )

    if report.portfolio_stats:
        parquet_tables["portfolio_stats"] = pl.DataFrame(
            [dataclasses.asdict(r) for r in report.portfolio_stats],
            infer_schema_length=None,
        )

    if report.trade_log:
        parquet_tables["trade_log"] = pl.DataFrame(
            [dataclasses.asdict(r) for r in report.trade_log],
            infer_schema_length=None,
        )

    if report.fill_log:
        parquet_tables["fill_log"] = pl.DataFrame(
            [dataclasses.asdict(r) for r in report.fill_log],
            infer_schema_length=None,
        )
    return parquet_tables


def _append_selection_evidence_tables(
    tables: dict[str, pl.DataFrame],
    *,
    run_id: str,
    evidence: SelectionEvidenceLog,
) -> None:
    """Append evidence tables while refusing any existing-table collision."""
    evidence_tables = serialize_selection_evidence(run_id, evidence)
    for table_name, table in evidence_tables.items():
        if table_name in tables:
            raise BacktestError(
                "selection evidence table collides with report artifact",
                details={"table_name": table_name},
            )
        tables[table_name] = table


def serialize_selection_evidence(
    run_id: str,
    log: SelectionEvidenceLog,
) -> dict[str, pl.DataFrame]:
    """Map strategy DTOs to application-owned stable Polars schemas."""
    trusted_log = _rebuild_selection_evidence_log(log)
    initial_rows: list[dict[str, object]] = []
    for event in trusted_log.initial_universe:
        instrument_id, instrument_id_kind = _serialize_instrument_id(
            event.instrument_id,
        )
        initial_rows.append(
            {
                "run_id": run_id,
                "trade_date": event.trade_date,
                "instrument_id": instrument_id,
                "instrument_id_kind": instrument_id_kind,
                "ordinal": event.ordinal,
            },
        )

    exclusion_rows: list[dict[str, object]] = []
    for event in trusted_log.exclusions:
        instrument_id, instrument_id_kind = _serialize_instrument_id(
            event.instrument_id,
        )
        exclusion_rows.append(
            {
                "run_id": run_id,
                "trade_date": event.trade_date,
                "instrument_id": instrument_id,
                "instrument_id_kind": instrument_id_kind,
                "stage": event.stage,
                "reason_code": event.reason_code.value,
                "message": event.message,
            },
        )

    selection_rows: list[dict[str, object]] = []
    for event in trusted_log.selections:
        instrument_id, instrument_id_kind = _serialize_instrument_id(
            event.instrument_id,
        )
        selection_rows.append(
            {
                "run_id": run_id,
                "trade_date": event.trade_date,
                "instrument_id": instrument_id,
                "instrument_id_kind": instrument_id_kind,
                "score": event.score,
                "rank": event.rank,
                "selected": event.selected,
            },
        )

    contribution_rows: list[dict[str, object]] = []
    for event in trusted_log.factor_contributions:
        instrument_id, instrument_id_kind = _serialize_instrument_id(
            event.instrument_id,
        )
        contribution_rows.append(
            {
                "run_id": run_id,
                "trade_date": event.trade_date,
                "instrument_id": instrument_id,
                "instrument_id_kind": instrument_id_kind,
                "factor_name": event.factor_name,
                "raw_value": event.raw_value,
                "processed_value": event.processed_value,
                "normalized_value": event.normalized_value,
                "weight": event.weight,
                "contribution": event.contribution,
                "factor_signal_score": event.factor_signal_score,
                "rank": event.rank,
                "selected": event.selected,
            },
        )

    exposure_rows: list[dict[str, object]] = []
    exposures_by_date: dict[str, list[SelectionExposureEvidence]] = {}
    for event in trusted_log.exposures:
        exposures_by_date.setdefault(event.trade_date, []).append(event)
    for declaration in trusted_log.exposure_declarations:
        date_exposures = exposures_by_date.get(declaration.trade_date, [])
        if not date_exposures:
            exposure_rows.append(
                _selection_exposure_row(
                    run_id=run_id,
                    declaration=declaration,
                    event=None,
                ),
            )
            continue
        exposure_rows.extend(
            _selection_exposure_row(
                run_id=run_id,
                declaration=declaration,
                event=event,
            )
            for event in date_exposures
        )

    return {
        "initial_universe_evidence": _frame_with_schema(
            initial_rows,
            _INITIAL_UNIVERSE_SCHEMA,
        ),
        "exclusion_evidence": _frame_with_schema(
            exclusion_rows,
            _EXCLUSION_SCHEMA,
        ),
        "selection_evidence": _frame_with_schema(
            selection_rows,
            _SELECTION_SCHEMA,
        ),
        "factor_contribution_evidence": _frame_with_schema(
            contribution_rows,
            _FACTOR_CONTRIBUTION_SCHEMA,
        ),
        "selection_exposure_evidence": _frame_with_schema(
            exposure_rows,
            _SELECTION_EXPOSURE_SCHEMA,
        ),
    }


def _selection_exposure_row(
    *,
    run_id: str,
    declaration: SelectionExposureDeclaration,
    event: SelectionExposureEvidence | None,
) -> dict[str, object]:
    instrument_id: str | None = None
    instrument_id_kind: str | None = None
    industry_id: str | None = None
    industry_id_kind: str | None = None
    if event is not None:
        instrument_id, instrument_id_kind = _serialize_instrument_id(
            event.instrument_id,
        )
        industry_id, industry_id_kind = _serialize_instrument_id(event.industry_id)
    return {
        "run_id": run_id,
        "trade_date": declaration.trade_date,
        "applicability": declaration.applicability.value,
        "lane": declaration.lane.value,
        "industry_column": declaration.industry_column,
        "size_column": declaration.size_column,
        "size_bucket_method": declaration.size_bucket_method,
        "instrument_id": instrument_id,
        "instrument_id_kind": instrument_id_kind,
        "selected_weight": None if event is None else event.selected_weight,
        "industry_id": industry_id,
        "industry_id_kind": industry_id_kind,
        "size_value": None if event is None else event.size_value,
        "size_bucket": None if event is None else event.size_bucket.value,
    }


def _invalid_selection_evidence_log(error: Exception | None = None) -> NoReturn:
    app_error = BacktestError(
        "selection evidence log is invalid at the serialization boundary",
        details={
            "code": "SPEC_INVALID",
            "reason": "invalid_selection_evidence_log",
        },
    )
    if error is None:
        raise app_error
    raise app_error from error


def _require_exact_events[EventT](
    value: object,
    event_type: type[EventT],
) -> tuple[EventT, ...]:
    if type(value) is not tuple:
        _invalid_selection_evidence_log()
    if any(type(event) is not event_type for event in value):
        _invalid_selection_evidence_log()
    return cast("tuple[EventT, ...]", value)


def _rebuild_selection_evidence_log(
    value: object,
) -> SelectionEvidenceLog:
    """Reconstruct every event so frozen-instance poisoning cannot cross I/O."""
    if type(value) is not SelectionEvidenceLog:
        _invalid_selection_evidence_log()
    try:
        initial_universe = tuple(
            InitialUniverseEvidence(
                trade_date=event.trade_date,
                instrument_id=event.instrument_id,
                ordinal=event.ordinal,
            )
            for event in _require_exact_events(
                value.initial_universe,
                InitialUniverseEvidence,
            )
        )
        exclusions = tuple(
            ExclusionEvidence(
                trade_date=event.trade_date,
                instrument_id=event.instrument_id,
                stage=event.stage,
                reason_code=event.reason_code,
                message=event.message,
            )
            for event in _require_exact_events(
                value.exclusions,
                ExclusionEvidence,
            )
        )
        selections = tuple(
            SelectionEvidence(
                trade_date=event.trade_date,
                instrument_id=event.instrument_id,
                score=event.score,
                rank=event.rank,
                selected=event.selected,
            )
            for event in _require_exact_events(
                value.selections,
                SelectionEvidence,
            )
        )
        factor_contributions = tuple(
            FactorContributionEvidence(
                trade_date=event.trade_date,
                instrument_id=event.instrument_id,
                factor_name=event.factor_name,
                raw_value=event.raw_value,
                processed_value=event.processed_value,
                normalized_value=event.normalized_value,
                weight=event.weight,
                contribution=event.contribution,
                factor_signal_score=event.factor_signal_score,
                rank=event.rank,
                selected=event.selected,
            )
            for event in _require_exact_events(
                value.factor_contributions,
                FactorContributionEvidence,
            )
        )
        exposure_declarations = tuple(
            SelectionExposureDeclaration(
                trade_date=event.trade_date,
                applicability=event.applicability,
                lane=event.lane,
                industry_column=event.industry_column,
                size_column=event.size_column,
                size_bucket_method=event.size_bucket_method,
            )
            for event in _require_exact_events(
                value.exposure_declarations,
                SelectionExposureDeclaration,
            )
        )
        exposures = tuple(
            SelectionExposureEvidence(
                trade_date=event.trade_date,
                instrument_id=event.instrument_id,
                selected_weight=event.selected_weight,
                industry_id=event.industry_id,
                size_value=event.size_value,
                size_bucket=SelectionExposureSizeBucket(event.size_bucket),
            )
            for event in _require_exact_events(
                value.exposures,
                SelectionExposureEvidence,
            )
        )
        return SelectionEvidenceLog(
            initial_universe=initial_universe,
            exclusions=exclusions,
            selections=selections,
            factor_contributions=factor_contributions,
            exposure_declarations=exposure_declarations,
            exposures=exposures,
        )
    except (AttributeError, StrategySpecError, TypeError, ValueError) as error:
        _invalid_selection_evidence_log(error)


def _frame_with_schema(
    rows: list[dict[str, object]],
    schema: pl.Schema,
) -> pl.DataFrame:
    """Create the same schema for empty and populated artifact tables."""
    if not rows:
        return pl.DataFrame(schema=schema)
    return pl.DataFrame(rows, schema=schema)


def _serialize_instrument_id(instrument_id: int | str) -> tuple[str, str]:
    """Preserve numeric-versus-text identity while using one stable column dtype."""
    kind = "integer" if isinstance(instrument_id, int) else "string"
    return str(instrument_id), kind


def _dividend_statement(report: BacktestReport) -> dict[str, object] | None:
    if report.final_account_state is None or not (
        report.final_account_state.dividends.events
        or report.final_account_state.dividends.conversions
    ):
        return None
    book = report.final_account_state.dividends
    registered_quantities: Counter[str] = Counter()
    for right in book.rights:
        registered_quantities[right.event.identity] += right.quantity
    source_tickers: dict[InstrumentId, str] = {}
    for event in (*book.events, *book.conversions):
        source_tickers.setdefault(event.instrument_id, event.source_ticker)
    stock_policy = (
        "个人普通流通 A 股研究假设: 按日终净变动先进先出。"
        + "按自然月/年计税。"
        + "2013 起先扣 5%, 2015-09-08 起先扣 0%。"
        + "卖出日预留补税, 下一交易日扣款。"
        + "除息应收在派息日前不可再投资; 保留计算精度。"
        + "不模拟券商分币舍入。送转保留总成本, 除权日起计入总份额, "
        + "按公告上市日释放可卖份额; 新增股份以除权日记取得日。"
        + "非整数送转权益按本次账户口径逐笔披露。"
    )
    for event, registered, theoretical in book.fractional_share_allocations():
        booked = int(theoretical)
        stock_policy += (
            f"\n{event.source_ticker or event.instrument_id} {event.record_date}: "
            f"登记 {registered} 股, 理论送转 {theoretical} 股, "
            f"普通研究采用 {booked} 股。"
            f"实际分配可能多 1 股 ({booked + 1} 股)。"
        )
    return {
        "currency": "CNY",
        "policy": (
            (stock_policy if any(e.asset_class == "stock" for e in book.events) else "")
            + (
                "ETF 现金分红研究假设: 依据财税(2002)128号, "
                + "个人投资者基金分配收入暂免所得税。"
                + "以每份人民币金额登记权益; 除息应收在公告派息日前不可再投资。"
                + "保留计算精度, 不模拟券商分币舍入。"
                if any(e.asset_class == "etf" for e in book.events)
                else ""
            )
            + (
                "ETF 份额折算研究假设: 折算以维护者留档的发行人公告声明为准; "
                + "除权日开盘前按折算比例重计份额与可卖份额, 总成本不变、"
                + "平均成本重摊, 无现金与税; 非整数换算按声明中的公告碎份"
                + "规则取整(无规则即拒绝, 票 local-003)。"
                + "未声明的因子跳变仍被拒绝, 声明集不承诺全域完整性。"
                if book.conversions
                else ""
            )
        ),
        "events": [
            {
                **dataclasses.asdict(event),
                "event_id": event.identity,
                "registered_quantity": registered_quantities[event.identity],
            }
            for event in book.events
        ],
        "conversions": [
            {**dataclasses.asdict(conversion), "event_id": conversion.identity}
            for conversion in book.conversions
        ],
        "entries": [dataclasses.asdict(entry) for entry in book.entries],
        "balances": [
            {
                "trade_date": day,
                "cash": view.cash.total,
                "available_cash": view.cash.available,
                "receivable": view.dividends.receivable,
                "tax_payable": view.dividends.tax_payable,
                "market_value": view.exposure,
                "nav": view.nav,
                "positions": [
                    {
                        "instrument_id": int(iid),
                        "quantity": p.quantity,
                        "available_quantity": p.available_quantity,
                        "average_cost": p.average_cost,
                        "market_value": p.market_value,
                        "locked_quantity": p.quantity - p.available_quantity,
                        "total_cost": p.quantity * p.average_cost,
                        "source_ticker": source_tickers[iid],
                    }
                    for iid, p in sorted(view.positions.items())
                    if iid in source_tickers
                ],
            }
            for day, view in report.account_series
        ],
    }
