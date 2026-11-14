"""Replay-bound signal suggestions for one strategy Paper session (票 local-006)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from typing import Literal, cast

from ditto_execution.paper.session import PaperSessionStorePort
from ditto_strategy.governance.protocols import StrategyVersionStateReader
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)

from ditto_application.exceptions import AppConflictError, AppQueryError
from ditto_application.signal_package_contract import (
    canonical_signal_package_metadata,
    verify_signal_package_metadata,
)
from ditto_application.strategy_paper_contracts import (
    strategy_paper_session_strategy_id,
)

__all__ = [
    "StrategySignalSuggestion",
    "StrategySignalSuggestionQuery",
    "StrategySignalSuggestions",
    "SuggestionReason",
]

SuggestionReason = Literal[
    "ok",
    "no_rebalance",
    "signal_package_absent",
    "package_integrity_invalid",
    "package_ambiguous",
]


@dataclass(frozen=True)
class StrategySignalSuggestion:
    """One replayable intent as an order suggestion; never executes itself."""

    intent_id: str
    instrument_id: int
    direction: str
    target_weight: float
    current_weight: float
    delta_weight: float
    rounded_quantity: int | None
    lot_size: int | None
    reference_price: float | None
    cash_impact: float | None
    sizing_readiness: str | None
    sizing_reason: str | None


@dataclass(frozen=True)
class StrategySignalSuggestions:
    """Honest read model: suggestions plus the package evidence they came from."""

    session_id: str
    strategy_id: str
    version: int
    signal_date: str
    reason: SuggestionReason
    package_artifact_id: str | None
    package_checksum: str | None
    suggestions: tuple[StrategySignalSuggestion, ...]


class StrategySignalSuggestionQuery:
    """
    Replay one bound strategy version's signals for a signal date, or none.

    The suggestions are advisory only: submission stays per-order human
    confirmation through the existing Paper operate channel (票 774/775).
    """

    def __init__(
        self,
        *,
        sessions: PaperSessionStorePort,
        governance: StrategyVersionStateReader,
        artifacts: StrategyArtifactService,
    ) -> None:
        self._sessions = sessions
        self._governance = governance
        self._artifacts = artifacts

    def for_session(
        self, *, session_id: str, signal_date: str
    ) -> StrategySignalSuggestions:
        """Return the replayed suggestions or an honest empty state."""
        session = self._sessions.get_session(session_id)
        if session is None:
            raise AppQueryError(
                "paper session not found",
                code="PAPER_SESSION_NOT_FOUND",
                session_id=session_id,
            )
        try:
            date.fromisoformat(signal_date)
        except ValueError as exc:
            raise AppQueryError(
                "signal date is invalid",
                code="SIGNAL_DATE_INVALID",
                signal_date=signal_date,
            ) from exc
        strategy_id, version = _bound_strategy_version(session.strategy_id)
        if self._governance.get_state(strategy_id, version) is None:
            raise AppQueryError(
                f"strategy version not found: {strategy_id} v{version}",
                code="STRATEGY_VERSION_NOT_FOUND",
                strategy_id=strategy_id,
                version=version,
            )
        return self._replay(
            session_id=session_id,
            strategy_id=strategy_id,
            version=version,
            signal_date=signal_date,
        )

    def _replay(
        self,
        *,
        session_id: str,
        strategy_id: str,
        version: int,
        signal_date: str,
    ) -> StrategySignalSuggestions:
        candidates = [
            artifact
            for artifact in self._artifacts.list_by_strategy(strategy_id)
            if artifact.artifact_type is ArtifactKind.SIGNAL_PACKAGE
            and artifact.status == "active"
            and artifact.metadata.get("signal_date") == signal_date
            and artifact.metadata.get("strategy_version") == str(version)
        ]
        empty = StrategySignalSuggestions(
            session_id=session_id,
            strategy_id=strategy_id,
            version=version,
            signal_date=signal_date,
            reason="signal_package_absent",
            package_artifact_id=None,
            package_checksum=None,
            suggestions=(),
        )
        if not candidates:
            return empty
        if len(candidates) > 1:
            # 同一 (版本, 信号日) 出现多个 active 包是待人工复核的冲突；
            # 任意挑选都会虚构建议，诚实空态 fail closed。
            return replace(empty, reason="package_ambiguous")
        artifact = candidates[0]
        if not verify_signal_package_metadata(artifact.metadata):
            return replace(empty, reason="package_integrity_invalid")
        suggestions = _project_intents(artifact)
        if suggestions is None:
            return replace(empty, reason="package_integrity_invalid")
        checksum = artifact.metadata.get("checksum")
        return StrategySignalSuggestions(
            session_id=session_id,
            strategy_id=strategy_id,
            version=version,
            signal_date=signal_date,
            reason="no_rebalance" if not suggestions else "ok",
            package_artifact_id=artifact.artifact_id,
            package_checksum=checksum if isinstance(checksum, str) else None,
            suggestions=suggestions,
        )


def _bound_strategy_version(namespace: str) -> tuple[str, int]:
    """Split the governed session namespace; fail closed on any other shape."""

    def not_bound() -> AppConflictError:
        return AppConflictError(
            "paper session is not bound to a strategy version",
            code="PAPER_SESSION_NOT_STRATEGY_BOUND",
            strategy_id=namespace,
        )

    prefix = "strategy:"
    if not namespace.startswith(prefix):
        raise not_bound()
    candidate, _, raw_version = namespace.rpartition(":v")
    strategy_id = candidate.removeprefix(prefix)
    if (
        not raw_version.isdigit()
        or int(raw_version) < 1
        or not strategy_id
        # Round-trip guards against ids that themselves contain ":v" segments.
        or strategy_paper_session_strategy_id(strategy_id, int(raw_version))
        != namespace
    ):
        raise not_bound()
    return strategy_id, int(raw_version)


def _project_intents(  # noqa: PLR0911 - malformed evidence fails closed
    artifact: StrategyArtifactRecord,
) -> tuple[StrategySignalSuggestion, ...] | None:
    metadata = canonical_signal_package_metadata(artifact.metadata)
    raw_intents = metadata.get("intents")
    if not isinstance(raw_intents, list):
        return None
    suggestions: list[StrategySignalSuggestion] = []
    seen: set[str] = set()
    for raw_item in cast(list[object], raw_intents):
        if not isinstance(raw_item, dict):
            return None
        raw_intent = cast(dict[str, object], raw_item)
        intent_id = raw_intent.get("intent_id")
        instrument_id = raw_intent.get("instrument_id")
        direction = raw_intent.get("direction")
        if (
            not isinstance(intent_id, str)
            or not intent_id
            or intent_id in seen
            or not isinstance(instrument_id, int)
            or isinstance(instrument_id, bool)
            or not isinstance(direction, str)
        ):
            return None
        seen.add(intent_id)
        weights: dict[str, float] = {}
        for field in ("target_weight", "current_weight", "delta_weight"):
            value = raw_intent.get(field)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                return None
            weights[field] = float(value)
        sizing_readiness = _optional_str(raw_intent.get("sizing_readiness"))
        if sizing_readiness is None and "sizing_readiness" in raw_intent:
            return None
        sizing_reason = _optional_str(raw_intent.get("sizing_reason"))
        if sizing_reason is None and "sizing_reason" in raw_intent:
            return None
        suggestions.append(
            StrategySignalSuggestion(
                intent_id=intent_id,
                instrument_id=instrument_id,
                direction=direction,
                target_weight=weights["target_weight"],
                current_weight=weights["current_weight"],
                delta_weight=weights["delta_weight"],
                rounded_quantity=_optional_int(raw_intent.get("rounded_quantity")),
                lot_size=_optional_int(raw_intent.get("lot_size")),
                reference_price=_optional_float(raw_intent.get("reference_price")),
                cash_impact=_optional_float(raw_intent.get("cash_impact")),
                sizing_readiness=sizing_readiness,
                sizing_reason=sizing_reason,
            )
        )
    # 卖出先于买入呈现：与 ETF 执行链同序，先释放现金再占用。
    ordered = sorted(
        suggestions,
        key=lambda item: (item.direction != "sell", item.instrument_id),
    )
    return tuple(ordered)


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _optional_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _optional_float(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None
