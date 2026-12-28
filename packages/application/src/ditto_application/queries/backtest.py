"""回测查询编排 facade — 统一回测结果、成交、审计查询入口."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any, Literal, cast

from ditto_data.services.lake_market import LakeMarketReader, parse_lake_version_id
from ditto_execution.audit.execution_audit_service import ExecutionAuditService
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.runs.artifact_evidence import (
    ArtifactFileLayout,
    ParticipationEvidenceError,
    RerunDecision,
    backtest_report_file,
    backtest_report_source,
    has_track2_spec_pin,
    participation_page,
    participation_summary,
    resolve_artifact,
)
from ditto_strategy.runs.models import StrategyRunRecord
from ditto_strategy.services.backtest_artifact_reader import (
    BacktestArtifactReaderProtocol,
)
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from polars.exceptions import PolarsError

from ditto_application.exceptions import AppErrorCategory, AppQueryError
from ditto_application.queries.artifact_readers import find_artifact
from ditto_application.queries.backtest_trade import (
    BacktestTradeQueryFacade,
    TradeRecord,
)
from ditto_application.queries.backtest_yearly import derive_yearly_performance
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.run import RunReadModel

__all__ = [
    "BacktestQueryEvidence",
    "BacktestQueryFacade",
    "ReplayEvidenceSummary",
    "RunSummary",
    "to_run_summary",
]

_TERMINAL_RUN_STATES = frozenset({"completed", "failed", "cancelled"})


type ReportAvailability = Literal[
    "ready",
    "missing_nav_series",
    "legacy_incompatible",
    "corrupted_artifact",
    "identity_mismatch",
    "transient_read_error",
]


@dataclass(frozen=True)
class RunSummary:
    """App 层运行摘要 DTO — 切断 interfaces -> data 直接依赖."""

    run_id: str
    strategy_id: str
    strategy_version: str = ""
    mode: str = "backtest"
    status: str = ""
    started_at: str = ""
    completed_at: str = ""
    error_message: str = ""
    parent_run_id: str = ""
    progress_pct: float = 0.0
    current_step: str = ""
    completed_days: int = 0
    total_days: int = 0
    config_json: str = ""
    report_state: Literal["available", "missing", "no_trades"] | None = None
    frequency_issue: str | None = None
    spec_hash: str | None = None
    engine_track: Literal["track1", "track2"] | None = None
    strategy_name: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    annualized_return: float | None = None
    sharpe_ratio: float | None = None
    max_drawdown: float | None = None
    turnover: float | None = None
    total_cost: float | None = None
    report_availability: ReportAvailability | None = None
    missing_artifacts: tuple[str, ...] = ()
    rerun_mode: Literal["reproduce", "modified_rerun"] | None = None


@dataclass(frozen=True)
class ReplayEvidenceSummary:
    """Restored-run replay evidence summary for backend report/API surfaces."""

    run_id: str
    original_run_id: str
    replay_run_id: str
    is_reproducible: bool
    input_data_match: bool
    fill_match: bool | None = None
    account_state_match: bool | None = None
    report_resume_provenance: dict[str, object] | None = None
    proof_resume_provenance: dict[str, object] | None = None
    resume_provenance_match: bool = False
    missing_sections: tuple[str, ...] = ()


def _opt_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    return None


def _pct_points_to_rate(value: object) -> float | None:
    """Convert AlphaStatistics percentage points (e.g. 22.4 -> 0.224) to 0..1 rates."""
    raw = _opt_float(value)
    if raw is None:
        return None
    return round(raw / 100.0, 6)


def _opt_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


@dataclass(frozen=True)
class _ReportPayloadSummary:
    annualized_return: float | None
    sharpe_ratio: float | None
    max_drawdown: float | None
    turnover: float | None
    total_cost: float | None
    strategy_name: str | None
    start_date: str | None
    end_date: str | None


@dataclass(frozen=True)
class _RunIdentity:
    spec_hash: str | None
    engine_track: Literal["track1", "track2"] | None
    strategy_name: str | None
    start_date: str | None
    end_date: str | None


def _extract_stats_cost(stats_map: dict[str, object]) -> float | None:
    fees = _opt_float(stats_map.get("total_fees"))
    slip = _opt_float(stats_map.get("total_slippage"))
    if fees is None and slip is None:
        return None
    return round((fees or 0.0) + (slip or 0.0), 4)


def _merge_report_payload_summary(
    payload: dict[str, object],
    current: _ReportPayloadSummary,
) -> _ReportPayloadSummary:
    annualized_return = current.annualized_return
    sharpe_ratio = current.sharpe_ratio
    max_drawdown = current.max_drawdown
    turnover = current.turnover
    total_cost = current.total_cost
    start_date = current.start_date
    end_date = current.end_date
    stats = payload.get("alpha_stats") or payload.get("performance")
    if isinstance(stats, dict):
        stats_map = cast("dict[str, object]", stats)
        if annualized_return is None:
            annualized_return = _pct_points_to_rate(stats_map.get("annualized_return"))
        if sharpe_ratio is None:
            sharpe_ratio = _opt_float(stats_map.get("sharpe_ratio"))
        if max_drawdown is None:
            max_drawdown = _pct_points_to_rate(stats_map.get("max_drawdown"))
        if turnover is None:
            turnover = _opt_float(stats_map.get("total_turnover"))
        if total_cost is None:
            total_cost = _extract_stats_cost(stats_map)
    cost_obj = payload.get("cost_attribution")
    if total_cost is None and isinstance(cost_obj, dict):
        total_cost = _opt_float(cast("dict[str, object]", cost_obj).get("total_cost"))
    period_obj = payload.get("period")
    if isinstance(period_obj, dict):
        period_map = cast("dict[str, object]", period_obj)
        start_date = start_date or _opt_str(period_map.get("start"))
        end_date = end_date or _opt_str(period_map.get("end"))
    return _ReportPayloadSummary(
        annualized_return=annualized_return,
        sharpe_ratio=sharpe_ratio,
        max_drawdown=max_drawdown,
        turnover=turnover,
        total_cost=total_cost,
        strategy_name=current.strategy_name or _opt_str(payload.get("strategy_name")),
        start_date=start_date or _opt_str(payload.get("start_date")),
        end_date=end_date or _opt_str(payload.get("end_date")),
    )


def _extract_run_identity(config_json: str) -> _RunIdentity:
    if not config_json:
        return _RunIdentity(None, None, None, None, None)
    try:
        decoded: object = json.loads(config_json)
    except json.JSONDecodeError:
        return _RunIdentity(None, None, None, None, None)
    if not isinstance(decoded, dict):
        return _RunIdentity(None, None, None, None, None)
    fields = cast("dict[str, object]", decoded)
    raw_hash = fields.get("verified_spec_hash") or fields.get("spec_hash")
    spec_hash = raw_hash if isinstance(raw_hash, str) and raw_hash else None
    raw_track = fields.get("engine_track")
    engine_track: Literal["track1", "track2"] | None = None
    if raw_track == "track1":
        engine_track = "track1"
    elif raw_track == "track2":
        engine_track = "track2"
    strategy_name = _opt_str(fields.get("strategy_name")) or _opt_str(
        fields.get("name")
    )
    start_date = _opt_str(fields.get("effective_start_date")) or _opt_str(
        fields.get("start_date")
    )
    end_date = _opt_str(fields.get("effective_end_date")) or _opt_str(
        fields.get("end_date")
    )
    return _RunIdentity(spec_hash, engine_track, strategy_name, start_date, end_date)


def to_run_summary(record: StrategyRunRecord) -> RunSummary:
    """将 Data Record 转换为 App DTO."""
    identity = _extract_run_identity(record.config_json)
    return RunSummary(
        run_id=record.run_id,
        strategy_id=record.strategy_id,
        strategy_version=record.strategy_version,
        mode=record.mode,
        status=record.status,
        started_at=record.started_at,
        completed_at=record.completed_at,
        error_message=record.error_message,
        parent_run_id=record.parent_run_id,
        progress_pct=record.progress_pct,
        current_step=record.current_step,
        completed_days=record.completed_days,
        total_days=record.total_days,
        config_json=record.config_json,
        spec_hash=identity.spec_hash,
        engine_track=identity.engine_track,
        strategy_name=identity.strategy_name,
        start_date=identity.start_date,
        end_date=identity.end_date,
    )


_REPORT_FILENAME = "backtest_report.json"
_NAV_FILENAME = "nav.parquet"
# Audit-confirmed records in docs/evidence/734-local-handoff/local-077-evidence.md.
# Match the original strategy version and window as well as the run ID.
_LEGACY_FREQUENCY_MISMATCHES = {
    "77ce20b4": (
        "seed_stock_selection_rotation",
        "2014-01-02",
        "2026-10-16",
        "monthly",
    ),
    "8ee0de7e": (
        "seed_stock_selection_rotation",
        "2014-01-02",
        "2026-10-16",
        "monthly",
    ),
    "issue711-limited-20261108": (
        "seed_stock_selection_rotation",
        "2026-10-01",
        "2026-11-06",
        "monthly",
    ),
    "3390c20d": ("ordinary_stock_acceptance", "2026-10-08", "2026-11-06", "monthly"),
    "59531074": ("seed_etf_industry_rotation", "2026-10-08", "2026-11-06", "monthly"),
    "3802d0ca": ("seed_etf_trend_swing", "2026-10-08", "2026-11-06", "weekly"),
}


def _legacy_frequency_issue(record: StrategyRunRecord) -> str | None:
    evidence = _LEGACY_FREQUENCY_MISMATCHES.get(record.run_id)
    if evidence is None or record.strategy_version != "1":
        return None
    strategy, start, end, frequency = evidence
    if record.strategy_id != strategy:
        return None
    try:
        request = json.loads(record.config_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(request, dict):
        return None
    fields = cast("dict[str, object]", request)
    return (
        frequency
        if (fields.get("start_date"), fields.get("end_date")) == (start, end)
        else None
    )


_REPLAY_PROOF_FILENAME = "replay_proof.json"


def _build_path(base: str, filename: str) -> str:
    """拼接产物目录与文件名，返回字符串路径."""
    return str(Path(base) / filename)


@dataclass(frozen=True)
class BacktestQueryEvidence:
    """Runtime roots for Lake v2 and saved backtest evidence."""

    lake_market: LakeMarketReader | None = None
    artifacts: ArtifactFileLayout | None = None
    reruns: (
        Callable[
            [
                StrategyRunRecord,
                Mapping[str, object],
                StrategyArtifactRecord | None,
                str | None,
            ],
            RerunDecision,
        ]
        | None
    ) = None


class BacktestQueryFacade:
    """
    回测查询编排 facade -- 统一回测结果、成交、审计查询.

    纯编排层，将查询请求委托给各子 facade / service.
    """

    def __init__(
        self,
        trade_facade: BacktestTradeQueryFacade,
        run_model: RunReadModel,
        audit_service: ExecutionAuditService,
        artifact_service: StrategyArtifactService,
        artifact_reader: BacktestArtifactReaderProtocol,
        market: MarketQueryFacade | None = None,
        evidence: BacktestQueryEvidence = BacktestQueryEvidence(),
    ) -> None:
        self._trade_facade = trade_facade
        self._run_model = run_model
        self._audit_service = audit_service
        self._artifact_service = artifact_service
        self._artifact_reader = artifact_reader
        self._market = market
        self._lake_market = evidence.lake_market
        self._evidence_layout = evidence.artifacts
        self._reruns = evidence.reruns

    # ------------------------------------------------------------------
    # 运行记录查询
    # ------------------------------------------------------------------

    def list_runs(
        self,
        *,
        strategy_id: str | None = None,
        status: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[RunSummary]:
        """查询运行记录列表."""
        records = self._run_model.list_runs(
            strategy_id=strategy_id,
            status=status,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            offset=offset,
        )
        return self._summarize_page(records)

    def list_runs_page(
        self,
        *,
        strategy_id: str | None,
        status: str | None,
        start_date: str | None,
        end_date: str | None,
        limit: int,
        offset: int,
        search: str | None = None,
    ) -> tuple[list[RunSummary], int]:
        """Summarize the requested page and return its matching catalog total."""
        records, total = self._run_model.list_runs_page(
            strategy_id=strategy_id,
            status=status,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            offset=offset,
            **({"search": search} if search is not None else {}),
        )
        return self._summarize_page(records), total

    def status_counts(
        self,
        *,
        strategy_id: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        search: str | None = None,
    ) -> dict[str, int]:
        """Return catalog-wide run counts grouped by status."""
        return self._run_model.count_runs_by_status(
            strategy_id=strategy_id,
            start_date=start_date,
            end_date=end_date,
            search=search,
        )

    def _summarize_page(self, records: list[StrategyRunRecord]) -> list[RunSummary]:
        reports: dict[str, StrategyArtifactRecord] = {}
        page_ids = tuple(
            record.run_id for record in records if record.status in _TERMINAL_RUN_STATES
        )
        for artifact in self._artifact_service.list_for_runs(
            page_ids, ArtifactKind.BACKTEST_REPORT
        ):
            reports.setdefault(artifact.run_id, artifact)
        return [
            self._summarize(record, reports.get(record.run_id)) for record in records
        ]

    def get_run(self, run_id: str) -> RunSummary | None:
        """获取单个运行记录."""
        record = self._run_model.get_run(run_id)
        if record is None:
            return None
        report = (
            find_artifact(self._artifact_service, run_id, ArtifactKind.BACKTEST_REPORT)
            if record.status in _TERMINAL_RUN_STATES
            else None
        )
        return self._summarize(record, report, check_nav=True)

    def _apply_report_summary_fields(
        self,
        summary: RunSummary,
        report: StrategyArtifactRecord | None,
        *,
        state: Literal["available", "missing", "no_trades"],
        frequency_issue: str | None,
    ) -> RunSummary:
        if report is None or state == "missing":
            return replace(summary, report_state=state, frequency_issue=frequency_issue)
        meta = report.metadata
        ann_ret = _pct_points_to_rate(meta.get("annualized_return"))
        sharpe = _opt_float(meta.get("sharpe_ratio"))
        max_dd = _pct_points_to_rate(meta.get("max_drawdown"))
        turnover = _opt_float(meta.get("total_turnover"))
        if turnover is None:
            turnover = _opt_float(meta.get("turnover"))
        total_cost = _opt_float(meta.get("total_cost"))
        start_date = (
            summary.start_date
            or _opt_str(meta.get("effective_start_date"))
            or _opt_str(meta.get("period_start"))
        )
        end_date = (
            summary.end_date
            or _opt_str(meta.get("effective_end_date"))
            or _opt_str(meta.get("period_end"))
        )
        strategy_name = summary.strategy_name
        missing_any = (
            ann_ret is None
            or sharpe is None
            or max_dd is None
            or turnover is None
            or total_cost is None
            or start_date is None
            or end_date is None
        )
        if missing_any:
            payload = self._read_report(report)
            if isinstance(payload, dict):
                merged = _merge_report_payload_summary(
                    payload,
                    _ReportPayloadSummary(
                        annualized_return=ann_ret,
                        sharpe_ratio=sharpe,
                        max_drawdown=max_dd,
                        turnover=turnover,
                        total_cost=total_cost,
                        strategy_name=strategy_name,
                        start_date=start_date,
                        end_date=end_date,
                    ),
                )
                ann_ret = merged.annualized_return
                sharpe = merged.sharpe_ratio
                max_dd = merged.max_drawdown
                turnover = merged.turnover
                total_cost = merged.total_cost
                strategy_name = merged.strategy_name
                start_date = merged.start_date
                end_date = merged.end_date
        return replace(
            summary,
            report_state=state,
            frequency_issue=frequency_issue,
            strategy_name=strategy_name,
            start_date=start_date,
            end_date=end_date,
            annualized_return=ann_ret,
            sharpe_ratio=sharpe,
            max_drawdown=max_dd,
            turnover=turnover,
            total_cost=total_cost,
        )

    @staticmethod
    def _extract_rerun_mode(
        config_json: str | None,
    ) -> Literal["reproduce", "modified_rerun"] | None:
        if not config_json:
            return None
        try:
            raw_cfg = json.loads(config_json)
        except json.JSONDecodeError:
            return None
        if not isinstance(raw_cfg, dict):
            return None
        raw_mode = cast("dict[str, object]", raw_cfg).get("rerun_mode")
        if raw_mode in {"reproduce", "modified_rerun"}:
            return cast("Literal['reproduce', 'modified_rerun']", raw_mode)
        return None

    def _classify_nav_availability(
        self,
        report: StrategyArtifactRecord,
        *,
        check_nav: bool,
    ) -> tuple[ReportAvailability, tuple[str, ...], bool]:
        nav_path = backtest_report_file(report, _NAV_FILENAME)
        if nav_path is None or not self._artifact_reader.exists(str(nav_path)):
            return "missing_nav_series", (_NAV_FILENAME,), check_nav
        if not check_nav:
            return "ready", (), False
        try:
            self._read_nav(report)
            return "ready", (), False
        except OSError:
            return "transient_read_error", (), True
        except (PolarsError, AppQueryError, ValueError):
            if self._artifact_reader.exists(str(nav_path)):
                return "corrupted_artifact", (), True
            return "missing_nav_series", (_NAV_FILENAME,), True

    def _classify_report_availability(
        self,
        *,
        record: StrategyRunRecord,
        summary: RunSummary,
        report: StrategyArtifactRecord | None,
        path: Path | None,
        check_nav: bool,
    ) -> tuple[ReportAvailability, tuple[str, ...], bool]:
        if summary.engine_track == "track1":
            return "legacy_incompatible", (), False
        if report is None:
            return "missing_nav_series", (_REPORT_FILENAME, _NAV_FILENAME), False
        meta_run_id = report.metadata.get("run_id")
        if (
            isinstance(meta_run_id, str)
            and meta_run_id
            and meta_run_id != record.run_id
        ):
            return "identity_mismatch", (), False
        has_manifest = "report_files" in report.metadata
        if path is None or not self._artifact_reader.exists(str(path)):
            missing = (_REPORT_FILENAME,)
            nav_check = backtest_report_file(report, _NAV_FILENAME)
            if nav_check is None or not self._artifact_reader.exists(str(nav_check)):
                missing = (_REPORT_FILENAME, _NAV_FILENAME)
            return "missing_nav_series", missing, False
        if check_nav or not has_manifest:
            payload = self._read_report(report)
            if payload is None:
                return "corrupted_artifact", (), True
            try:
                _saved_benchmark_id(payload, _saved_run_config(record), record.run_id)
            except AppQueryError:
                return "identity_mismatch", (), True
        return self._classify_nav_availability(report, check_nav=check_nav)

    def _summarize(
        self,
        record: StrategyRunRecord,
        report: StrategyArtifactRecord | None,
        *,
        check_nav: bool = False,
    ) -> RunSummary:
        summary = to_run_summary(record)
        if record.status not in _TERMINAL_RUN_STATES or (
            record.status != "completed" and report is None
        ):
            return summary
        report = resolve_artifact(report, self._evidence_layout)
        state: Literal["available", "missing", "no_trades"] = "available"
        path = backtest_report_file(report, _REPORT_FILENAME) if report else None
        if (
            report is None
            or path is None
            or not self._artifact_reader.exists(str(path))
        ):
            state = "missing"
        elif (
            report.metadata.get("fill_count") == 0
            and report.metadata.get("total_trades") == 0
        ):
            state = "no_trades"
        report_availability, missing_artifacts, mark_missing = (
            self._classify_report_availability(
                record=record,
                summary=summary,
                report=report,
                path=path,
                check_nav=check_nav,
            )
        )
        if mark_missing:
            state = "missing"
        return replace(
            self._apply_report_summary_fields(
                summary,
                report,
                state=state,
                frequency_issue=_legacy_frequency_issue(record),
            ),
            report_availability=report_availability,
            missing_artifacts=missing_artifacts,
            rerun_mode=self._extract_rerun_mode(record.config_json),
        )

    def get_request(
        self, run_id: str, *, code_version: str | None = None
    ) -> dict[str, object] | None:
        """Read a saved request and immutable preflight without rerunning."""
        record = self._run_model.get_run(run_id)
        if record is None:
            return None
        try:
            decoded: object = json.loads(record.config_json or "{}")
        except json.JSONDecodeError as exc:
            raise AppQueryError(
                "invalid saved backtest request",
                category=AppErrorCategory.BAD_REQUEST,
            ) from exc
        if not isinstance(decoded, dict):
            raise AppQueryError(
                "invalid saved backtest request",
                category=AppErrorCategory.BAD_REQUEST,
            )
        config = cast("dict[str, object]", decoded)
        evidence, limitations = self._request_inputs(record)
        metadata = dict(evidence.metadata) if evidence is not None else {}
        version_id = metadata.get("data_version_id") or config.get("data_version_id")
        if isinstance(version_id, str) and version_id:
            parsed = parse_lake_version_id(version_id)
            if parsed is not None and self._lake_market is not None:
                ds_key, pinned_gen = parsed
                wm = self._lake_market.catalog_store.get_watermark(ds_key)
                if (
                    wm is None
                    or wm.status == "failed"
                    or wm.lake_generation_id < pinned_gen
                ):
                    exc_msg = f"Lake v2 dataset watermark unavailable for {version_id}"
                    metadata.update(input_status="restricted", reason=exc_msg)
                    limitations.append(exc_msg)
        summary = self._request_participation(record, evidence, limitations)
        track2_pinned = has_track2_spec_pin(record, config)
        purpose = (
            "ordinary_backtest" if track2_pinned else "limited_historical_research"
        )
        if metadata.get("restricted_suspension_valuation") is True:
            purpose = "limited_historical_research"
        if config.get("research_snapshot_id"):
            purpose = "strict_snapshot_replay"
        if not config:
            purpose = "unclassified"
        decision, effective_input_status = self._rerun_decision(
            record, config, evidence, metadata, limitations, code_version
        )
        as_of = config.get("as_of_date")
        if as_of is None and config.get("phase") in ("PRE_OPEN", "POST_CLOSE"):
            as_of = config.get("requested_end_date")
        return {
            "run_id": run_id,
            "purpose": purpose,
            "start_date": config.get("requested_start_date", config.get("start_date")),
            "end_date": config.get("requested_end_date", config.get("end_date")),
            "as_of_date": as_of,
            "phase": config.get("phase")
            if config.get("phase") in ("PRE_OPEN", "POST_CLOSE")
            else None,
            "discarded_sessions": config.get("discarded_sessions"),
            "effective_start_date": decision.window[0]
            if decision.window
            else metadata.get(
                "effective_start_date", config.get("effective_start_date")
            ),
            "effective_end_date": decision.window[1]
            if decision.window
            else metadata.get("effective_end_date", config.get("effective_end_date")),
            "initial_cash": config.get("initial_cash"),
            "universe": config.get("universe", ""),
            "input_status": effective_input_status,
            "frozen_at": metadata.get("frozen_at", ""),
            "data_version_id": version_id,
            "rerun_available": decision.mode == "reproduce"
            and effective_input_status == "ready",
            "available_rerun_mode": decision.mode,
            "rerun_reason": decision.reason,
            "data_generation": decision.original,
            "current_generation": decision.current,
            "rerun_fingerprint": decision.fingerprint(record, code_version),
            "input_diff": self._input_difference(record, config, decision),
            "rebalance_freq": metadata.get("rebalance_freq")
            or config.get("rebalance_freq"),
            "decision_dates": metadata.get(
                "decision_dates", config.get("decision_dates", [])
            ),
            "financial_coverage": metadata.get("financial_coverage", []),
            "reason": metadata.get("reason", record.error_message or ""),
            "members": metadata.get("members", []),
            "sources": metadata.get("sources", []),
            "limitations": limitations,
            "participation_summary": summary,
        }

    @staticmethod
    def _input_difference(
        record: StrategyRunRecord, config: Mapping[str, object], decision: RerunDecision
    ) -> dict[str, object] | None:
        diff = config.get("input_diff")
        if not isinstance(diff, dict):
            return None
        if decision.verified_origin is None:
            # The record links the previous attempt. Neither the asserted
            # source nor a reconstructed reason is trustworthy without proof.
            return {"parent_run_id": record.parent_run_id, "origin": "unverified"}
        return {**diff, "origin": decision.verified_origin}

    def _rerun_decision(
        self,
        record: StrategyRunRecord,
        config: Mapping[str, object],
        evidence: StrategyArtifactRecord | None,
        metadata: Mapping[str, object],
        limitations: list[object],
        code_version: str | None,
    ) -> tuple[RerunDecision, object]:
        decision = RerunDecision("")
        is_track2 = config.get("engine_track") == "track2"
        if record.status == "completed":
            if is_track2:
                if self._reruns is None or (not evidence and limitations):
                    decision = RerunDecision("原始输入凭证无法读取。")
                elif metadata.get("input_status") == "restricted":
                    decision = RerunDecision("历史输入受限。保留原报告。")
                else:
                    decision = self._reruns(record, config, evidence, code_version)
            else:
                decision = RerunDecision(
                    "旧版运行缺少当前执行器可读取的原始输入。保留原报告。"
                )
        elif (
            is_track2
            and record.status in {"failed", "cancelled"}
            and self._reruns is not None
            and "input_diff" in config
        ):
            decision = self._reruns(record, config, evidence, code_version)
        effective_input_status = metadata.get("input_status", "unrecorded")
        if is_track2:
            if record.status in {"pending", "running"}:
                effective_input_status = "pending"
            elif record.status == "completed":
                effective_input_status = (
                    "ready" if decision.mode == "reproduce" else "restricted"
                )
        return decision, effective_input_status

    def _saved_run_artifact(
        self, run: StrategyRunRecord, kind: ArtifactKind
    ) -> StrategyArtifactRecord | None:
        record = self._artifact_service.get_artifact(f"{run.run_id}:{kind.value}")
        if record is not None and (
            record.run_id != run.run_id
            or record.strategy_id != run.strategy_id
            or record.artifact_type is not kind
        ):
            raise AppQueryError(
                f"saved {kind.value} evidence identity is invalid",
                category=AppErrorCategory.BAD_REQUEST,
            )
        return record

    def _request_inputs(
        self, run: StrategyRunRecord
    ) -> tuple[StrategyArtifactRecord | None, list[object]]:
        try:
            inputs = self._saved_run_artifact(run, ArtifactKind.HISTORICAL_INPUTS)
        except AppQueryError as exc:
            return None, [str(exc)]
        saved = inputs.metadata.get("limitations") if inputs is not None else None
        return inputs, list(cast(list[object], saved)) if isinstance(
            saved, list
        ) else []

    def _request_participation(
        self,
        run: StrategyRunRecord,
        historical_inputs: StrategyArtifactRecord | None,
        limitations: list[object],
    ) -> dict[str, object] | None:
        try:
            indexed = (
                self._saved_run_artifact(run, ArtifactKind.DAILY_PARTICIPATION)
                or historical_inputs
            )
            if indexed is None:
                return None
            record = resolve_artifact(indexed, self._evidence_layout)
            if record is None:
                raise ParticipationEvidenceError(
                    "daily participation evidence location is invalid"
                )
            return participation_summary(record)
        except (ParticipationEvidenceError, AppQueryError) as exc:
            limitations.append(str(exc))
            return None

    def get_participation(
        self,
        run_id: str,
        *,
        identity: str,
        trade_date: str | None = None,
        status: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, object] | None:
        """Read one explicit page, bound to the request summary's evidence identity."""
        run = self._run_model.get_run(run_id)
        if run is None:
            return None
        indexed = self._saved_run_artifact(
            run, ArtifactKind.DAILY_PARTICIPATION
        ) or self._saved_run_artifact(run, ArtifactKind.HISTORICAL_INPUTS)
        record = resolve_artifact(indexed, self._evidence_layout)
        if record is None:
            raise AppQueryError(
                "participation evidence is unavailable",
                category=AppErrorCategory.BAD_REQUEST,
            )
        return participation_page(
            record,
            identity=identity,
            trade_date=trade_date,
            status=status,
            offset=offset,
            limit=limit,
        )

    # ------------------------------------------------------------------
    # 成交查询
    # ------------------------------------------------------------------

    def get_trades(
        self,
        *,
        run_id: str,
        start_date: str | None = None,
        end_date: str | None = None,
        trade_date: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[TradeRecord]:
        """查询回测成交明细."""
        return self._trade_facade.query_trades(
            run_id=run_id,
            start_date=start_date,
            end_date=end_date,
            trade_date=trade_date,
            limit=limit,
            offset=offset,
        )

    # ------------------------------------------------------------------
    # 审计查询
    # ------------------------------------------------------------------

    def get_audit(
        self,
        run_id: str,
        *,
        record_type: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        """查询审计记录."""
        return self._audit_service.query(
            run_id,
            record_type=record_type,
            start_date=start_date,
            end_date=end_date,
        )

    # ------------------------------------------------------------------
    # 回测报告
    # ------------------------------------------------------------------

    def get_report(
        self, run_id: str, *, include_yearly: bool = False
    ) -> dict[str, Any] | None:
        """获取回测报告元数据 (从 backtest_report.json)."""
        run = self._run_model.get_run(run_id)
        if run is None:
            return None

        artifacts = self._artifact_service.list_for_runs((run_id,))
        record = resolve_artifact(
            next(
                (
                    item
                    for item in artifacts
                    if item.run_id == run_id
                    and item.artifact_type is ArtifactKind.BACKTEST_REPORT
                ),
                None,
            ),
            self._evidence_layout,
        )
        if record is None:
            return None
        report = self._read_report(record)
        if report is None:
            return None
        inputs = next(
            (
                item
                for item in artifacts
                if item.artifact_id == f"{run_id}:historical_inputs"
                and item.run_id == run_id
                and item.artifact_type is ArtifactKind.HISTORICAL_INPUTS
                and item.strategy_id == run.strategy_id
            ),
            None,
        )
        if inputs is not None:
            for key in ("decision_dates", "financial_coverage", "planned_sessions"):
                if key in inputs.metadata:
                    report[key] = inputs.metadata[key]
        config = _saved_run_config(run)
        benchmark_id = _saved_benchmark_id(report, config, run_id)
        if include_yearly:
            report["run_id"] = run_id
            report["artifact_created_at"] = record.created_at or None
            report["benchmark_instrument_id"] = benchmark_id
            nav_rows = self._read_nav(record, report)
            report["yearly_performance"] = self._yearly_from_nav(nav_rows, report)
            report["coverage"] = _saved_report_coverage(
                run, record, report, nav_rows, inputs.metadata if inputs else {}
            )
            report["benchmark_status"] = _archived_benchmark_status(
                report,
                nav_rows,
                config,
                _captured_benchmark_levels(nav_rows),
                benchmark_id=benchmark_id,
                indexed="report_files" in record.metadata,
            )
        return report

    def _read_report(self, record: StrategyArtifactRecord) -> dict[str, Any] | None:
        source = backtest_report_source(record, _REPORT_FILENAME)
        if source is None:
            return None
        try:
            payload = self._artifact_reader.read_json(source)
        except (OSError, json.JSONDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def get_yearly_performance(self, run_id: str) -> list[dict[str, Any]]:
        """
        读取时从已保存产物按日历年度派生表现汇总（不落盘、不重算引擎）.

        净值取 nav.parquet 的逐会话行；成交与费用取报告 JSON 内
        已保存的 fee_statement 逐笔账单；首年收益锚点取报告保存的
        initial_cash。产物缺失或无净值时返回空列表，
        由调用方决定展示语义；不在这里编造行。
        """
        run = self._run_model.get_run(run_id)
        if run is None:
            return []
        record = resolve_artifact(
            find_artifact(self._artifact_service, run_id, ArtifactKind.BACKTEST_REPORT),
            self._evidence_layout,
        )
        if record is None:
            return []
        report = self._read_report(record)
        if report is None:
            return []
        return self._yearly_from_nav(self._read_nav(record, report), report)

    @staticmethod
    def _yearly_from_nav(
        nav_rows: list[dict[str, object]], report: Mapping[str, Any]
    ) -> list[dict[str, Any]]:
        if not nav_rows:
            return []
        fee_statement = report.get("fee_statement")
        # 报告 JSON 是本系统写出的产物，但畸形产物按 fail-loud 读路径处理：
        # 非 dict 的 fee_statement 维持旧契约降级为无账单，而非 AttributeError。
        fills = (
            cast(
                "Sequence[Mapping[str, Any]] | None",
                cast("dict[str, Any]", fee_statement).get("fills"),
            )
            if isinstance(fee_statement, dict)
            else None
        )
        initial_cash = report.get("initial_cash")
        return derive_yearly_performance(
            nav_rows,
            fills,
            initial_cash=initial_cash
            if isinstance(initial_cash, int | float)
            else None,
        )

    def get_replay_proof(self, run_id: str) -> dict[str, Any] | None:
        """获取 replay proof 元数据 (从 replay_proof.json)."""
        run = self._run_model.get_run(run_id)
        if run is None:
            return None

        record = find_artifact(
            self._artifact_service,
            run_id,
            ArtifactKind.REPLAY_PROOF,
        )
        if record is None:
            return None

        proof_path = _build_path(record.file_path, _REPLAY_PROOF_FILENAME)
        return self._artifact_reader.read_json(proof_path)

    def get_replay_evidence_summary(
        self,
        run_id: str,
    ) -> ReplayEvidenceSummary | None:
        """组合 replay proof 与原始 restored-run report 中的恢复证据."""
        proof = self.get_replay_proof(run_id)
        if proof is None:
            return None

        original_run_id = _str_field(proof, "original_run_id")
        replay_run_id = _str_field(proof, "replay_run_id") or run_id
        report = self.get_report(original_run_id) if original_run_id else None
        report_resume = _dict_field(report, "resume_provenance")
        proof_resume = _dict_field(proof, "original_resume_provenance")
        missing_sections = _replay_evidence_missing_sections(
            original_run_id=original_run_id,
            report=report,
            report_resume=report_resume,
            proof_resume=proof_resume,
        )

        return ReplayEvidenceSummary(
            run_id=run_id,
            original_run_id=original_run_id,
            replay_run_id=replay_run_id,
            is_reproducible=bool(proof.get("is_reproducible", False)),
            input_data_match=bool(proof.get("input_data_match", False)),
            fill_match=_optional_bool_field(proof, "fill_match"),
            account_state_match=_optional_bool_field(proof, "account_state_match"),
            report_resume_provenance=report_resume,
            proof_resume_provenance=proof_resume,
            resume_provenance_match=(
                report_resume is not None
                and proof_resume is not None
                and report_resume == proof_resume
            ),
            missing_sections=missing_sections,
        )

    # ------------------------------------------------------------------
    # NAV 序列查询
    # ------------------------------------------------------------------

    def get_nav_series(self, run_id: str) -> list[dict[str, object]]:
        """获取回测 NAV 序列 (从 nav.parquet)."""
        record = self._nav_report(run_id)
        return self._read_nav(record) if record is not None else []

    def _nav_report(self, run_id: str) -> StrategyArtifactRecord | None:
        indexed = find_artifact(
            self._artifact_service, run_id, ArtifactKind.BACKTEST_REPORT
        )
        record = resolve_artifact(indexed, self._evidence_layout)
        if (
            record is None
            and indexed is not None
            and "report_files" in indexed.metadata
        ):
            raise AppQueryError(
                "stored backtest NAV location is invalid",
                category=AppErrorCategory.BAD_REQUEST,
            )
        return record

    def _read_nav(
        self,
        record: StrategyArtifactRecord,
        report: Mapping[str, object] | None = None,
    ) -> list[dict[str, object]]:
        source = backtest_report_source(record, _NAV_FILENAME)
        indexed = "report_files" in record.metadata
        if source is None and indexed:
            files = record.metadata["report_files"]
            if isinstance(files, dict) and _NAV_FILENAME not in files:
                report = report if report is not None else self._read_report(record)
                if (
                    report is not None
                    and "nav_series" in report
                    and report["nav_series"] in (None, [])
                ):
                    return []
            raise AppQueryError(
                "stored backtest NAV is missing or has changed",
                category=AppErrorCategory.BAD_REQUEST,
            )
        if source is None:
            return []
        try:
            frame = self._artifact_reader.read_parquet(source)
        except (OSError, PolarsError) as exc:
            raise AppQueryError(
                "stored backtest NAV cannot be read",
                category=AppErrorCategory.BAD_REQUEST,
            ) from exc
        if frame is None:
            if indexed:
                raise AppQueryError(
                    "stored backtest NAV is missing",
                    category=AppErrorCategory.BAD_REQUEST,
                )
            return []
        rows = frame.to_dicts()
        if indexed and (
            not {"trade_date", "nav"} <= set(frame.columns)
            or any(
                not isinstance(row["trade_date"], str)
                or isinstance(value := row["nav"], bool)
                or not isinstance(value, int | float)
                or not math.isfinite(value)
                for row in rows
            )
        ):
            raise AppQueryError(
                "stored backtest NAV is invalid",
                category=AppErrorCategory.BAD_REQUEST,
            )
        return rows

    # ------------------------------------------------------------------
    # 基准数据
    # ------------------------------------------------------------------

    def get_benchmark(
        self, run_id: str
    ) -> tuple[list[tuple[str, float]] | None, float | None]:
        """Read the curve and period return from the same verified NAV once."""
        captured, _ = self._read_saved_benchmark(run_id)
        return _normalized_benchmark(captured), _benchmark_return(captured)

    def get_benchmark_return(self, run_id: str) -> float | None:
        """Only a saved period can attest a return. Regression terms are annualized."""
        captured, _ = self._read_saved_benchmark(run_id)
        return _benchmark_return(captured)

    def get_benchmark_nav_series(self, run_id: str) -> list[tuple[str, float]] | None:
        """
        优先返回执行时冻结的基准，归一到首点 1.0。

        仅供单独研究行情。旧报告可按配置查今天的行情，不得用于运行回执或绩效。
        未配置返回 None，已配置但缺行情返回空列表。
        """
        captured, indexed = self._read_saved_benchmark(run_id)
        if indexed or captured:
            return _normalized_benchmark(captured)
        return self._legacy_benchmark_series(run_id)

    def _legacy_benchmark_series(self, run_id: str) -> list[tuple[str, float]] | None:
        run = self._run_model.get_run(run_id)
        if self._market is None or run is None:
            return None
        benchmark = _benchmark_request(run)
        if benchmark is None:
            return None
        benchmark_id, start, end = benchmark
        bars = self._market.find_bars(
            instrument_ids=[benchmark_id],
            start=start,
            end=end,
        )
        if bars.is_empty():
            return []
        closes = bars.select("trade_date", "close").sort("trade_date")
        base = float(closes["close"][0])
        if base == 0.0:
            return []
        dates = closes["trade_date"].to_list()
        navs = (closes["close"] / base).to_list()
        return [(str(date), float(nav)) for date, nav in zip(dates, navs, strict=True)]

    def _read_saved_benchmark(
        self, run_id: str
    ) -> tuple[list[tuple[str, float]] | None, bool]:
        record = self._nav_report(run_id)
        if record is None:
            return None, False
        indexed = "report_files" in record.metadata
        report = self._read_report(record)
        if report is None and indexed:
            raise AppQueryError(
                "stored backtest report is missing or has changed",
                category=AppErrorCategory.BAD_REQUEST,
            )
        rows = self._read_nav(record, report)
        captured = _captured_benchmark_levels(rows)
        if report is None:
            return None, False
        run = self._run_model.get_run(run_id)
        config = _saved_run_config(run) if run is not None else {}
        benchmark_id = _saved_benchmark_id(report, config, run_id)
        status = _archived_benchmark_status(
            report, rows, config, captured, benchmark_id=benchmark_id, indexed=indexed
        )
        return ([] if status == "unavailable" else captured), indexed


def _saved_benchmark_id(
    report: Mapping[str, object], config: Mapping[str, object], run_id: str
) -> int | None:
    if report.get("run_id") not in (None, "", run_id):
        raise AppQueryError(
            "stored backtest report run identity differs",
            category=AppErrorCategory.BAD_REQUEST,
        )
    # Track 2 records the resolved benchmark in the promotion, even for a default.
    promotion = report.get("strategy_promotion")
    captured = promotion.get("benchmark") if isinstance(promotion, Mapping) else None
    requested = config.get("benchmark_id")
    if any(
        value is not None and (type(value) is not int or value <= 0)
        for value in (requested, captured)
    ) or (captured is not None and requested is not None and captured != requested):
        raise AppQueryError(
            "stored benchmark identity differs from the request",
            category=AppErrorCategory.BAD_REQUEST,
        )
    resolved = requested if captured is None else captured
    return resolved if type(resolved) is int else None


def _saved_report_coverage(
    run: StrategyRunRecord,
    artifact: StrategyArtifactRecord,
    report: dict[str, Any],
    nav_rows: list[dict[str, object]],
    inputs: Mapping[str, object],
) -> dict[str, object]:
    """Project saved dates and provenance without consulting any current publication."""
    config = _saved_run_config(run)
    approved_start = inputs.get("effective_start_date") or config.get(
        "effective_start_date"
    )
    approved_end = inputs.get("effective_end_date") or config.get("effective_end_date")
    nav_by_day = {
        day: nav
        for row in nav_rows
        if isinstance(day := row.get("trade_date"), str)
        and isinstance(nav := row.get("nav"), int | float)
        and not isinstance(nav, bool)
        and math.isfinite(nav)
    }
    first = min(nav_by_day, default=None)
    last = max(nav_by_day, default=None)
    empty_nav_proven = not nav_rows and "report_files" in artifact.metadata
    sessions = report.get("planned_sessions", config.get("planned_sessions"))
    planned_decisions = inputs.get("decision_dates", config.get("decision_dates"))
    effective_decisions = report.get("strategy_decision_dates")
    saved_limitations = inputs.get("limitations")
    limitations = (
        list(cast("list[object]", saved_limitations))
        if isinstance(saved_limitations, list)
        else []
    )
    if config.get("resume_from_run_id"):
        limitations.append(
            "交易日含已恢复的账户前缀。调仓与订单缺口数量仅覆盖本次继续执行的区间。"
        )
    return {
        "requested_start_date": config.get(
            "requested_start_date", config.get("start_date")
        ),
        "requested_end_date": config.get("requested_end_date", config.get("end_date")),
        "effective_start_date": approved_start,
        "effective_end_date": approved_end,
        "actual_start_date": first,
        "actual_end_date": last,
        "planned_trading_days": len(sessions)
        if isinstance(sessions, list)
        else inputs.get("planned_trading_days", config.get("planned_trading_days")),
        "planned_sessions": sessions,
        "completed_trading_days": (
            len(nav_by_day) if nav_by_day or empty_nav_proven else None
        ),
        "last_trusted_nav": nav_by_day[last] if last is not None else None,
        "warmup_sessions": inputs.get("warmup_sessions", config.get("warmup_sessions")),
        "warmup_start_date": inputs.get("warmup_start_date"),
        "planned_decisions": (
            len(cast("list[object]", planned_decisions))
            if isinstance(planned_decisions, list)
            and (planned_decisions or approved_start is not None)
            else None
        ),
        "effective_decisions": (
            len(cast("list[object]", effective_decisions))
            if isinstance(effective_decisions, list)
            else None
        ),
        "data_version_id": inputs.get("data_version_id")
        or config.get("data_version_id"),
        "information_cutoff": inputs.get("frozen_at") or None,
        "discarded_sessions": config.get("discarded_sessions"),
        "terminal_status": run.status,
        "stop_reason": run.error_message or None,
        "limitations": limitations,
    }


def _normalized_benchmark(
    captured: list[tuple[str, float]] | None,
) -> list[tuple[str, float]] | None:
    if not captured:
        return captured
    first = captured[0][1]
    return [(day, value / first) for day, value in captured]


def _benchmark_return(captured: list[tuple[str, float]] | None) -> float | None:
    return (
        (captured[-1][1] / captured[0][1] - 1.0)
        if captured and len(captured) >= 2
        else None
    )


def _archived_benchmark_status(
    report: Mapping[str, Any],
    rows: list[dict[str, object]],
    config: Mapping[str, object],
    captured: list[tuple[str, float]] | None,
    *,
    benchmark_id: int | None,
    indexed: bool,
) -> Literal["unavailable", "complete", "not_configured"]:
    sessions = report.get("planned_sessions", config.get("planned_sessions"))
    if captured and sessions is not None and sessions != [day for day, _ in captured]:
        return "unavailable"
    if _has_archived_benchmark_gap(report, rows, config, benchmark_id):
        return "unavailable"
    if captured:
        return "complete"
    if benchmark_id is not None:
        if not indexed or not rows:
            return "unavailable"
        raise AppQueryError(
            "stored backtest benchmark is missing",
            category=AppErrorCategory.BAD_REQUEST,
        )
    return "not_configured"


def _has_archived_benchmark_gap(
    report: Mapping[str, Any],
    rows: list[dict[str, object]],
    config: Mapping[str, object],
    benchmark_id: int | None,
) -> bool:
    """Recognize explicitly archived missing closes on actual NAV sessions."""
    gap = report.get("benchmark_gap")
    if gap is None:
        return False
    if not isinstance(gap, dict):
        raise AppQueryError(
            "stored backtest benchmark gap is invalid",
            category=AppErrorCategory.BAD_REQUEST,
        )
    fields = cast("dict[str, object]", gap)
    iid = fields.get("benchmark_id")
    ticker = fields.get("benchmark_ticker")
    missing = fields.get("missing_dates")
    if not isinstance(missing, list):
        raise AppQueryError(
            "stored backtest benchmark gap is invalid",
            category=AppErrorCategory.BAD_REQUEST,
        )
    dates = cast("list[object]", missing)
    sessions = {row["trade_date"] for row in rows}
    if (
        type(iid) is not int
        or iid <= 0
        or (benchmark_id is not None and iid != benchmark_id)
        or (
            "benchmark_id" in config
            and (
                type(config["benchmark_id"]) is not int or iid != config["benchmark_id"]
            )
        )
        or (ticker is not None and (not isinstance(ticker, str) or not ticker.strip()))
        or fields.get("reason") != "missing_benchmark_close"
        or not dates
        or dates
        != sorted({day for day in dates if isinstance(day, str) and day in sessions})
        or any("benchmark_nav" in row for row in rows)
    ):
        raise AppQueryError(
            "stored backtest benchmark gap is invalid",
            category=AppErrorCategory.BAD_REQUEST,
        )
    return True


def _captured_benchmark_levels(
    rows: list[dict[str, object]],
) -> list[tuple[str, float]] | None:
    """Reject corrupt captured evidence instead of silently querying a newer series."""
    if not any("benchmark_nav" in row for row in rows):
        return None
    result: list[tuple[str, float]] = []
    for row in rows:
        value = row.get("benchmark_nav")
        day = row.get("trade_date")
        try:
            normalized = (
                date.fromisoformat(day).isoformat() if isinstance(day, str) else None
            )
        except ValueError:
            normalized = None
        if (
            not normalized
            or day != normalized
            or (result and normalized <= result[-1][0])
            or not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
            or value <= 0
        ):
            raise AppQueryError(
                "captured benchmark is incomplete or invalid",
                category=AppErrorCategory.BAD_REQUEST,
            )
        result.append((normalized, float(value)))
    return result


def _benchmark_request(
    run: StrategyRunRecord,
) -> tuple[int, str | None, str | None] | None:
    """
    从运行 config_json 提取 (benchmark_id, start_date, end_date).

    config_json 缺失、损坏或未配置基准时返回 None；仅接受整型 benchmark_id，
    不做字符串猜测。
    """
    config = _saved_run_config(run)
    benchmark_id = config.get("benchmark_id")
    if isinstance(benchmark_id, bool) or not isinstance(benchmark_id, int):
        return None
    start = config.get("start_date")
    end = config.get("end_date")
    return (
        benchmark_id,
        start if isinstance(start, str) else None,
        end if isinstance(end, str) else None,
    )


def _saved_run_config(run: StrategyRunRecord) -> dict[str, Any]:
    if not run.config_json:
        return {}
    try:
        loaded: object = json.loads(run.config_json)
    except json.JSONDecodeError:
        return {}
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else {}


def _str_field(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    return value if isinstance(value, str) else ""


def _optional_bool_field(payload: dict[str, Any], key: str) -> bool | None:
    """Read an optional JSON boolean field without coercing missing values."""
    value = payload.get(key)
    return value if isinstance(value, bool) else None


def _dict_field(
    payload: dict[str, Any] | None,
    key: str,
) -> dict[str, object] | None:
    """Read an optional object field and normalize keys to strings."""
    if payload is None:
        return None
    value = payload.get(key)
    if not isinstance(value, dict):
        return None
    raw = cast(dict[object, object], value)
    return {str(k): v for k, v in raw.items()}


def _replay_evidence_missing_sections(
    *,
    original_run_id: str,
    report: dict[str, Any] | None,
    report_resume: dict[str, object] | None,
    proof_resume: dict[str, object] | None,
) -> tuple[str, ...]:
    """Identify absent evidence sections without hiding the available proof."""
    missing: list[str] = []
    if not original_run_id:
        missing.append("original_run_id")
    if report is None:
        missing.append("original_report")
    elif report_resume is None:
        missing.append("report_resume_provenance")
    if proof_resume is None:
        missing.append("proof_original_resume_provenance")
    return tuple(missing)
