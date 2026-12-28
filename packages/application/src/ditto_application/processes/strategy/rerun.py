"""Check saved Track 2 instructions and the data the worker can actually open."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from hashlib import sha256
from typing import Literal

import polars as pl
from ditto_backtest.errors import BacktestError
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock
from ditto_platform.foundation import json_dumps_bytes
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.runs.artifact_evidence import (
    ArtifactFileLayout,
    ParticipationEvidenceError,
    RerunDecision,
    RerunVersions,
    backtest_report_source,
    execution_version,
    participation_summary,
    saved_execution_version,
    saved_track2_spec,
)
from ditto_strategy.runs.models import StrategyRunRecord
from ditto_strategy.services.strategy_artifact_service import StrategyArtifactService
from ditto_strategy.specs.models import StrategySpec

from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppProcessError,
    AppValidationError,
)
from ditto_application.processes.strategy.spec_resolution import canonical_spec_hex64
from ditto_application.processes.strategy.track2_reference import (
    AcceptedBacktestInputs,
    current_reference_inputs,
    track2_asset_class,
    track2_input_digest,
)
from ditto_application.runtime.mutation_idempotency import (
    canonical_request_hash,
    without_validated_mutation_receipt,
)


def _legacy_input_limit(
    record: StrategyRunRecord, inputs: StrategyArtifactRecord
) -> RerunDecision:
    # The current worker cannot read the retired historical-scope format.
    if (
        inputs.run_id != record.run_id
        or inputs.strategy_id != record.strategy_id
        or inputs.artifact_type is not ArtifactKind.HISTORICAL_INPUTS
        or inputs.metadata.get("input_status") != "ready"
        or inputs.metadata.get("restricted_suspension_valuation", False) is not False
    ):
        return RerunDecision("历史输入受限或身份不符。保留原报告。")
    return RerunDecision("旧版历史输入无法由当前执行器复核。保留原报告。")


def _invalid_replay() -> AppConflictError:
    return AppConflictError(
        "原复算输入或版本已失效。请回到原报告重新核对。",
        error_code="BACKTEST_RERUN_CHANGED",
    )


def workbench_request_digest(
    config: Mapping[str, object], *, run_id: str, parent_run_id: str
) -> str:
    """Bind each workbench run, including plain retries, to its own request."""
    # The worker hydrates IDs from the row on claim. The worker's separately
    # recorded execution version is not a submitted field.
    submitted = without_validated_mutation_receipt(config)
    for key in (
        "submission_digest",
        "child_request_digest",
        "run_id",
        "strategy_id",
        "parent_run_id",
        "execution_code_version",
    ):
        submitted.pop(key, None)
    return canonical_request_hash(
        {"run_id": run_id, "parent_run_id": parent_run_id, "inputs": submitted}
    )


def _execution_terms(config: Mapping[str, object]) -> bytes:
    # Only provenance can differ between the authorized parent and its replay.
    terms = without_validated_mutation_receipt(config)
    for key in (
        "input_diff",
        "submission_digest",
        "accepted_inputs",
        "child_request_digest",
        "rerun_mode",
        "workbench_code_version",
        "execution_code_version",
        "expected_generation",
        "expected_input_digest",
        "reviewed_rerun_fingerprint",
    ):
        terms.pop(key, None)
    return json_dumps_bytes(terms, sort_keys=True)


@dataclass(frozen=True, slots=True)
class SavedRerun:
    source_id: str
    versions: RerunVersions
    digest: str
    fingerprint: str

    @property
    def generation(self) -> int:
        return self.versions.generation

    @property
    def mode(self) -> Literal["reproduce", "modified_rerun"]:
        return self.versions.mode

    @classmethod
    def parse(
        cls, config: Mapping[str, object], record: StrategyRunRecord | None = None
    ) -> SavedRerun | None:
        # Determine whether a child needs evidence from the row, independently
        # of the editable payload. Replacing the entire payload must not turn a
        # child request into an ordinary root submission.
        parent = record.parent_run_id if record else config.get("parent_run_id")
        run_id = record.run_id if record else config.get("run_id")
        root = "submission_digest" in config or (
            not parent and "accepted_inputs" in config
        )
        child = (
            (parent and (record is not None or "workbench_code_version" in config))
            or "child_request_digest" in config
            or "input_diff" in config
            or "rerun_mode" in config
        )
        if root and (
            parent
            or not isinstance(run_id, str)
            or not run_id
            or config.get("submission_digest")
            != workbench_request_digest(config, run_id=run_id, parent_run_id="")
        ):
            raise AppConflictError("受理时的回测请求已损坏。")
        if child and (
            not isinstance(run_id, str)
            or not run_id
            or not isinstance(parent, str)
            or not parent
            or config.get("child_request_digest")
            != workbench_request_digest(config, run_id=run_id, parent_run_id=parent)
        ):
            raise _invalid_replay()
        if not RerunVersions.required(config):
            return None
        diff = config.get("input_diff")
        if not isinstance(diff, dict):
            raise _invalid_replay()
        fingerprint = config.get("reviewed_rerun_fingerprint")
        source = diff.get("parent_run_id")
        versions = RerunVersions.verified(config)
        digest = config.get("expected_input_digest")
        if (
            not isinstance(fingerprint, str)
            or not re.fullmatch(r"[0-9a-f]{64}", fingerprint)
            or not isinstance(source, str)
            or not source.strip()
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or versions is None
        ):
            raise _invalid_replay()
        return cls(source, versions, digest, fingerprint)

    def verify_source(
        self, source: StrategyRunRecord | None, child: StrategyRunRecord
    ) -> StrategyRunRecord:
        return self.source_inputs(source, child)[0]

    def source_inputs(
        self, source: StrategyRunRecord | None, child: StrategyRunRecord
    ) -> tuple[StrategyRunRecord, Mapping[str, object]]:
        if (
            source is None
            or source.run_id != self.source_id
            or source.status != "completed"
            or source.strategy_id != child.strategy_id
            or source.strategy_version != child.strategy_version
        ):
            raise _invalid_replay()
        try:
            before: object = json.loads(source.config_json)
            after: object = json.loads(child.config_json)
        except ValueError as exc:
            raise _invalid_replay() from exc
        reviewed = RerunDecision(
            self.versions.reason,
            self.mode,
            self.versions.original_generation,
            self.generation,
            input_digest=self.digest,
        )
        if (
            not isinstance(before, dict)
            or not isinstance(after, dict)
            or self.versions.original_code != saved_execution_version(before)
            or reviewed.fingerprint(source, self.versions.current_code)
            != self.fingerprint
            or _execution_terms(before) != _execution_terms(after)
        ):
            raise _invalid_replay()
        return source, before

    def matches_report(
        self, spec: StrategySpec, report: Mapping[str, object], generation: int
    ) -> bool:
        # Compare the archived read set to the reviewed inputs. A later
        # generation can legitimately have different partition checksums.
        reference = report.get("reference_digest")
        sessions = report.get("planned_sessions")
        partitions = report.get("input_partitions")
        return (
            self.generation == generation
            and isinstance(reference, str)
            and isinstance(sessions, list)
            and isinstance(partitions, dict)
            and track2_input_digest(spec, reference, sessions, partitions)
            == self.digest
        )


@dataclass(frozen=True, slots=True)
class Track2RerunEvidence:
    """One reader for the request view and the command immediately before dispatch."""

    artifacts: StrategyArtifactService
    layout: ArtifactFileLayout
    market: LakeMarketReader
    read_run: Callable[[str], StrategyRunRecord | None]

    def _report(
        self,
        record: StrategyRunRecord,
        spec: StrategySpec,
        config: Mapping[str, object],
    ) -> tuple[dict[str, object], int, SavedRerun | None] | None:
        stored = self.artifacts.get_artifact(f"artifact-{record.run_id}")
        if (
            stored is None
            or stored.artifact_id != f"artifact-{record.run_id}"
            or stored.status != "active"
            or stored.strategy_id != record.strategy_id
            or stored.run_id != record.run_id
            or stored.artifact_type is not ArtifactKind.BACKTEST_REPORT
        ):
            return None
        resolved = self.layout.resolve(stored)
        if resolved is None:
            return None
        raw = backtest_report_source(resolved, "backtest_report.json")
        if not isinstance(raw, bytes):
            return None
        try:
            payload: object = json.loads(raw)
        except (UnicodeError, ValueError):
            return None
        if (
            not isinstance(payload, dict)
            or payload.get("run_id") != record.run_id
            or payload.get("verified_spec_hash") != spec.spec_hash
            or payload.get("restricted_suspension_valuation", False) is not False
            or type(generation := payload.get("lake_generation_id")) is not int
            or generation <= 0
            or payload.get("run_config_hash")
            != sha256(record.config_json.encode()).hexdigest()
        ):
            return None
        replay = SavedRerun.parse(config, record)
        if replay is not None and not replay.matches_report(spec, payload, generation):
            return None
        if "accepted_inputs" in config:
            accepted = AcceptedBacktestInputs.parse(config["accepted_inputs"])
            if accepted.generation != generation or accepted.reference != payload.get(
                "reference_digest"
            ):
                return None
        return payload, generation, replay

    def _input_digest(
        self,
        spec: StrategySpec,
        config: Mapping[str, object],
        report: Mapping[str, object],
        sessions: list[str],
        *,
        same_generation: bool,
    ) -> str | None:
        start, end = config.get("start_date"), config.get("end_date")
        if not isinstance(start, str) or not isinstance(end, str):
            return None
        first, cutoff = date.fromisoformat(start), date.fromisoformat(end)
        reference, ids = current_reference_inputs(self.market, spec, first, cutoff)
        if reference != report.get("reference_digest"):
            return None
        dates = [date.fromisoformat(day) for day in sessions]
        if dates != list(self.market.open_trading_dates(first, cutoff)):
            return None
        saved = report.get("input_partitions")
        if not isinstance(saved, dict):
            return None
        partitions: dict[str, list[str]] = {}
        for key, parts in saved.items():
            if (
                not isinstance(key, str)
                or not isinstance(parts, dict)
                or not parts
                or not all(
                    isinstance(part, str)
                    and isinstance(digest, str)
                    and len(digest) == 64
                    for part, digest in parts.items()
                )
            ):
                return None
            partitions[key] = list(parts)
        dataset = (
            "etf_bar_daily" if track2_asset_class(spec) == "etf" else "eq_bar_daily"
        )
        if not {day[:4] for day in sessions}.issubset(partitions.get(dataset, [])):
            return None
        query = self.market.lake_query
        verified = query.recheck_partition_windows(
            report.get("input_partition_windows")
        )
        if (
            verified is None
            or any(
                not set(parts).issubset(verified.get(key, {}))
                for key, parts in partitions.items()
            )
            or (same_generation and verified != saved)
        ):
            return None
        bars = query.query(
            dataset,
            clock=QueryClock.post_close(dates[-1]),
            start_date=dates[0],
            end_date=dates[-1],
            columns=["trade_date"],
            instrument_ids=ids,
        )
        if dates != bars.get_column("trade_date").unique().sort().to_list():
            return None
        return track2_input_digest(spec, reference, sessions, verified)

    def for_execution(
        self,
        record: StrategyRunRecord,
        config: Mapping[str, object],
        code_version: str | None,
    ) -> RerunDecision:
        """Check the same participation evidence at submission and dispatch."""
        indexed = self.artifacts.get_artifact(f"{record.run_id}:daily_participation")
        if indexed is not None:
            try:
                resolved = self.layout.resolve(indexed)
                if (
                    resolved is None
                    or indexed.run_id != record.run_id
                    or indexed.strategy_id != record.strategy_id
                    or indexed.artifact_type is not ArtifactKind.DAILY_PARTICIPATION
                ):
                    return RerunDecision("原始参与凭证不匹配。")
                participation_summary(resolved)
            except (
                OSError,
                ParticipationEvidenceError,
                ValueError,
                pl.exceptions.PolarsError,
            ):
                return RerunDecision("原始参与凭证无法读取。")
        original = self.artifacts.get_artifact(f"{record.run_id}:historical_inputs")
        return self.decide(record, config, original, code_version)

    def check_dispatch(
        self,
        parent: StrategyRunRecord,
        replay: SavedRerun,
        code_version: str,
    ) -> str:
        """Recheck the parent after queueing, before reading even a warm bar."""
        config: object = json.loads(parent.config_json)
        if parent.status != "completed" or not isinstance(config, dict):
            raise AppProcessError("原运行或输入条件已失效。")
        decision = self.for_execution(parent, config, code_version)
        if (
            parent.run_id != replay.source_id
            or decision.fingerprint(parent, code_version) != replay.fingerprint
            or decision.input_digest is None
        ):
            raise AppProcessError(f"复算排队期间输入或代际发生变化。{decision.reason}")

        return decision.input_digest

    def decide(
        self,
        record: StrategyRunRecord,
        config: Mapping[str, object],
        inputs: StrategyArtifactRecord | None,
        code_version: str | None,
    ) -> RerunDecision:
        if record.status != "completed":
            return self._recoverable_source(record, config)
        if inputs is not None:
            return _legacy_input_limit(record, inputs)
        spec = saved_track2_spec(record, config)
        if spec is None or canonical_spec_hex64(spec.spec_hash) != config.get(
            "spec_hash"
        ):
            return RerunDecision("缺少可核对的策略快照、版本或运行条件。")
        try:
            verified = self._report(record, spec, config)
            if verified is None:
                return RerunDecision("报告与运行条件的凭证缺失、受限或不匹配。")
            report, generation, replay = verified
            if replay is not None:
                self._verify_origin(replay, record, spec)
        except AppCommandError:
            return RerunDecision("复算条件或原运行无法核实。保留原报告。")
        decision = self._current_inputs(spec, config, report, code_version, generation)
        if replay is not None:
            return replace(decision, verified_origin="system")
        if config.get("rerun_mode") == "modified_rerun":
            # The report pins the complete submitted configuration, including
            # the original comparison run and the user's own change note.
            return replace(decision, verified_origin="user")
        return decision

    def _verify_origin(
        self,
        replay: SavedRerun,
        record: StrategyRunRecord,
        spec: StrategySpec,
    ) -> None:
        source, original = replay.source_inputs(self.read_run(replay.source_id), record)
        verified = self._report(source, spec, original)
        if verified is None or verified[1] != replay.versions.original_generation:
            raise _invalid_replay()

    def _recoverable_source(
        self, record: StrategyRunRecord, config: Mapping[str, object]
    ) -> RerunDecision:
        """A retry's direct parent can be another attempt with no report."""
        unknown = RerunDecision("")
        if record.status not in {"failed", "cancelled"}:
            return unknown
        try:
            replay = SavedRerun.parse(config, record)
            if replay is None:
                return unknown
            spec = saved_track2_spec(record, config)
            if spec is None:
                return unknown
            self._verify_origin(replay, record, spec)
        except AppCommandError:
            return unknown
        return RerunDecision("", verified_origin="system")

    def _current_inputs(
        self,
        spec: StrategySpec,
        config: Mapping[str, object],
        report: Mapping[str, object],
        code_version: str | None,
        generation: int,
    ) -> RerunDecision:
        if report.get("external_signals") is not False:
            return RerunDecision("外部信号缺少固定的输入凭证。保留原报告。")
        sessions = report.get("planned_sessions")
        if (
            not isinstance(sessions, list)
            or not sessions
            or not all(isinstance(day, str) for day in sessions)
        ):
            return RerunDecision("缺少有效的原交易日窗口。")
        window = (sessions[0], sessions[-1])
        current = self.market.lake_query.latest_generation_id()
        original_code = saved_execution_version(config)
        if (
            not code_version
            or execution_version(code_version) is None
            or not original_code
            or current <= 0
        ):
            return RerunDecision(
                "解释规则或当前行情代际不可核实。", original=generation, window=window
            )
        try:
            digest = self._input_digest(
                spec, config, report, sessions, same_generation=generation == current
            )
        except (
            OSError,
            AppCommandError,
            AppValidationError,
            BacktestError,
            LookupError,
            ValueError,
            pl.exceptions.PolarsError,
        ):
            digest = None
        if not digest or current != self.market.lake_query.latest_generation_id():
            return RerunDecision(
                "行情、证券池、交易规则或交易日凭证已变化或无法核实。",
                original=generation,
                window=window,
            )
        versions = RerunVersions(generation, current, original_code, code_version)
        return RerunDecision(
            versions.reason, versions.mode, generation, current, window, digest
        )
