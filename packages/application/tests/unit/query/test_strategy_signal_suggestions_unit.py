"""Strategy signal suggestion query unit tests (票 local-006)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import cast

import pytest
from ditto_application.contracts.signal_package import compute_signal_package_checksum
from ditto_application.exceptions import AppConflictError, AppQueryError
from ditto_application.queries.strategy_signal_suggestions import (
    StrategySignalSuggestionQuery,
)
from ditto_execution.paper.session import (
    InMemoryPaperSessionStore,
    PaperSession,
    PaperSessionStatus,
)
from ditto_strategy.models import (
    ArtifactKind,
    StrategyArtifactRecord,
)
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.specs.models import (
    AlphaFactorTerm,
    AlphaRankingBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import StrategySpecStorePort

STRATEGY_ID = "stock-selection"
VERSION = 7
SIGNAL_DATE = "2026-01-30"
SESSION_ID = "strategy-paper-one"
NAMESPACED = f"strategy:{STRATEGY_ID}:v{VERSION}"


class _StrategyStore:
    """Narrow StrategySpecStorePort fake returning registered (strategy, version)."""

    def __init__(self, known: set[tuple[str, int]]) -> None:
        self._known = known

    def get(
        self, strategy_id: str, *, version: int | None = None
    ) -> StrategySpec | None:
        if version is None or (strategy_id, version) not in self._known:
            return None
        now = datetime(2026, 1, 30, 9, 0, tzinfo=UTC)
        return StrategySpec(
            strategy_id=strategy_id,
            version=version,
            name=strategy_id,
            universe=UniverseMaskBlock(),
            alpha=AlphaRankingBlock(
                factors=(AlphaFactorTerm(name="mom", expression="close"),)
            ),
            created_at=now,
            updated_at=now,
        )


@dataclass
class _ArtifactStore:
    rows: list[StrategyArtifactRecord] = field(default_factory=list)

    def get(self, artifact_id: str) -> StrategyArtifactRecord | None:
        return next((row for row in self.rows if row.artifact_id == artifact_id), None)

    def list_by_strategy(self, strategy_id: str) -> list[StrategyArtifactRecord]:
        return [row for row in self.rows if row.strategy_id == strategy_id]

    def list_all(self) -> list[StrategyArtifactRecord]:
        return list(self.rows)

    def save(self, record: StrategyArtifactRecord) -> bool:
        if self.get(record.artifact_id) is not None:
            return False
        self.rows.append(record)
        return True

    def update_status(
        self,
        artifact_id: str,
        status: str,
        *,
        expected_current: tuple[str, ...] | None = None,
    ) -> bool:
        for index, row in enumerate(self.rows):
            if row.artifact_id == artifact_id and (
                expected_current is None or row.status in expected_current
            ):
                self.rows[index] = replace(row, status=status)
                return True
        return False

    def transition_with_receipt(
        self,
        artifact_id: str,
        status: str,
        expected_current: str,
        receipt: StrategyArtifactRecord,
    ) -> bool:
        if not self.update_status(
            artifact_id, status, expected_current=(expected_current,)
        ):
            return False
        return self.save(receipt)

    def claim_replacement(
        self,
        candidate_artifact_id: str,
        replaced_artifact_id: str,
    ) -> bool:
        del replaced_artifact_id
        return self.update_status(
            candidate_artifact_id, "replacing", expected_current=("staged",)
        )

    def activate_candidate(
        self,
        candidate_artifact_id: str,
        *,
        replaced_artifact_id: str | None = None,
    ) -> bool:
        if replaced_artifact_id is not None:
            self.update_status(
                replaced_artifact_id, "superseded", expected_current=("active",)
            )
        return self.update_status(
            candidate_artifact_id, "active", expected_current=("staged", "replacing")
        )


def _session_store(strategy_id: str = NAMESPACED) -> InMemoryPaperSessionStore:
    store = InMemoryPaperSessionStore()
    now = datetime(2026, 1, 30, 9, 0, tzinfo=UTC)
    store.create_session(
        PaperSession(
            session_id=SESSION_ID,
            account_id="paper-a",
            strategy_id=strategy_id,
            trade_date=SIGNAL_DATE,
            status=PaperSessionStatus.RUNNING,
            revision=1,
            created_at=now,
            updated_at=now,
            pause_reason=None,
        )
    )
    return store


def _query(
    store: InMemoryPaperSessionStore,
    artifacts: StrategyArtifactService,
    *,
    known: set[tuple[str, int]] | None = None,
) -> StrategySignalSuggestionQuery:
    return StrategySignalSuggestionQuery(
        sessions=store,
        strategy_store=cast(
            StrategySpecStorePort,
            _StrategyStore(known if known is not None else {(STRATEGY_ID, VERSION)}),
        ),
        artifacts=artifacts,
    )


def _seed_package(
    artifacts_store: _ArtifactStore,
    *,
    intents: list[dict[str, object]],
) -> None:
    batch_key = f"eod-{SIGNAL_DATE}-{STRATEGY_ID}-{VERSION}"
    business_payload: dict[str, object] = {
        "strategy_id": STRATEGY_ID,
        "strategy_version": str(VERSION),
        "signal_date": SIGNAL_DATE,
        "intents": intents,
    }
    checksum = compute_signal_package_checksum(business_payload)
    revision = checksum.removeprefix("sha256:")[:12]
    persisted_intents = [
        {
            **intent,
            "intent_id": (
                f"sig-{batch_key}-{SIGNAL_DATE}-{revision}"
                f"-{intent['instrument_id']}-{intent['direction']}"
            ),
        }
        for intent in intents
    ]
    metadata: dict[str, object] = {
        "schema_version": "1.0",
        "batch_key": batch_key,
        "strategy_id": STRATEGY_ID,
        "strategy_version": str(VERSION),
        "signal_date": SIGNAL_DATE,
        "outcome": "completed" if intents else "no_rebalance",
        "no_rebalance": not intents,
        "intents": persisted_intents,
        "business_payload": business_payload,
        "checksum": checksum,
    }
    artifacts_store.save(
        StrategyArtifactRecord(
            artifact_id=f"pkg-{batch_key}",
            run_id=batch_key,
            strategy_id=STRATEGY_ID,
            artifact_type=ArtifactKind.SIGNAL_PACKAGE,
            file_path=f"artifact://{batch_key}",
            metadata=metadata,
            status="active",
        )
    )


def _rebalance_intents() -> list[dict[str, object]]:
    return [
        {
            "instrument_id": 2,
            "direction": "buy",
            "target_weight": 0.2,
            "current_weight": 0.0,
            "delta_weight": 0.2,
            "rounded_quantity": 2000,
            "lot_size": 100,
            "reference_price": 10.0,
            "cash_impact": -20_000.0,
            "sizing_readiness": "ready",
        },
        {
            "instrument_id": 1,
            "direction": "sell",
            "target_weight": 0.3,
            "current_weight": 0.4,
            "delta_weight": -0.1,
            "rounded_quantity": 1000,
            "lot_size": 100,
            "reference_price": 10.0,
            "cash_impact": 10_000.0,
            "sizing_readiness": "ready",
        },
        {
            "instrument_id": 3,
            "direction": "sell",
            "target_weight": 0.0,
            "current_weight": 0.2,
            "delta_weight": -0.2,
            "rounded_quantity": 2000,
            "lot_size": 100,
            "reference_price": 10.0,
            "cash_impact": 20_000.0,
            "sizing_readiness": "ready",
        },
    ]


def test_replays_package_as_sell_first_suggestions() -> None:
    artifacts_store = _ArtifactStore()
    artifacts = StrategyArtifactService(artifacts_store, artifacts_store)
    _seed_package(artifacts_store, intents=_rebalance_intents())
    result = _query(_session_store(), artifacts).for_session(
        session_id=SESSION_ID, signal_date=SIGNAL_DATE
    )
    assert result.reason == "ok"
    assert result.strategy_id == STRATEGY_ID
    assert result.version == VERSION
    assert result.signal_date == SIGNAL_DATE
    assert result.package_artifact_id is not None
    assert (result.package_checksum or "").startswith("sha256:")
    assert [row.instrument_id for row in result.suggestions] == [1, 3, 2]
    sell, liquidate, buy = result.suggestions
    assert sell.direction == "sell"
    assert liquidate.direction == "sell"
    assert buy.direction == "buy"
    for row in result.suggestions:
        assert row.intent_id.startswith(
            f"sig-eod-{SIGNAL_DATE}-{STRATEGY_ID}-{VERSION}-{SIGNAL_DATE}-"
        )
        assert row.rounded_quantity is not None
        assert row.rounded_quantity > 0
        assert row.reference_price == 10.0
        assert row.sizing_readiness == "ready"


def test_no_rebalance_package_reports_honest_reason() -> None:
    artifacts_store = _ArtifactStore()
    artifacts = StrategyArtifactService(artifacts_store, artifacts_store)
    _seed_package(artifacts_store, intents=[])
    result = _query(_session_store(), artifacts).for_session(
        session_id=SESSION_ID, signal_date=SIGNAL_DATE
    )
    assert result.reason == "no_rebalance"
    assert result.suggestions == ()
    assert result.package_artifact_id is not None


def test_absent_package_is_an_honest_empty_state() -> None:
    artifacts_store = _ArtifactStore()
    artifacts = StrategyArtifactService(artifacts_store, artifacts_store)
    _seed_package(artifacts_store, intents=_rebalance_intents())
    result = _query(_session_store(), artifacts).for_session(
        session_id=SESSION_ID, signal_date="2026-02-27"
    )
    assert result.reason == "signal_package_absent"
    assert result.suggestions == ()
    assert result.package_artifact_id is None


def test_tampered_package_fails_closed_to_integrity_reason() -> None:
    artifacts_store = _ArtifactStore()
    artifacts = StrategyArtifactService(artifacts_store, artifacts_store)
    _seed_package(artifacts_store, intents=_rebalance_intents())
    tampered = replace(
        artifacts_store.rows[0],
        metadata={**artifacts_store.rows[0].metadata, "outcome": "no_rebalance"},
    )
    artifacts_store.rows[0] = tampered
    result = _query(_session_store(), artifacts).for_session(
        session_id=SESSION_ID, signal_date=SIGNAL_DATE
    )
    assert result.reason == "package_integrity_invalid"
    assert result.suggestions == ()


def test_two_active_packages_are_ambiguous_not_fabricated() -> None:
    artifacts_store = _ArtifactStore()
    artifacts = StrategyArtifactService(artifacts_store, artifacts_store)
    _seed_package(artifacts_store, intents=_rebalance_intents())
    original = artifacts_store.rows[0]
    artifacts_store.rows.append(
        replace(original, artifact_id=f"{original.artifact_id}-twin")
    )
    result = _query(_session_store(), artifacts).for_session(
        session_id=SESSION_ID, signal_date=SIGNAL_DATE
    )
    assert result.reason == "package_ambiguous"
    assert result.suggestions == ()


def test_superseded_package_is_not_replayed() -> None:
    artifacts_store = _ArtifactStore()
    artifacts = StrategyArtifactService(artifacts_store, artifacts_store)
    _seed_package(artifacts_store, intents=_rebalance_intents())
    artifacts_store.rows[0] = replace(artifacts_store.rows[0], status="superseded")
    result = _query(_session_store(), artifacts).for_session(
        session_id=SESSION_ID, signal_date=SIGNAL_DATE
    )
    assert result.reason == "signal_package_absent"


@pytest.mark.parametrize(
    "strategy_id",
    [
        "free-text-session",
        "etf-allocation:target-one",
        "strategy:plain",
        "strategy:x:v",
        "strategy:x:v0",
    ],
)
def test_non_strategy_session_fails_closed(strategy_id: str) -> None:
    artifacts_store = _ArtifactStore()
    artifacts = StrategyArtifactService(artifacts_store, artifacts_store)
    with pytest.raises(AppConflictError) as excinfo:
        _query(_session_store(strategy_id), artifacts).for_session(
            session_id=SESSION_ID, signal_date=SIGNAL_DATE
        )
    assert excinfo.value.details.get("code") == "PAPER_SESSION_NOT_STRATEGY_BOUND"


def test_colon_strategy_id_round_trips() -> None:
    artifacts_store = _ArtifactStore()
    artifacts = StrategyArtifactService(artifacts_store, artifacts_store)
    store = _session_store("strategy:alpha:v2:v3")
    result = _query(store, artifacts, known={("alpha:v2", 3)}).for_session(
        session_id=SESSION_ID, signal_date=SIGNAL_DATE
    )
    assert result.strategy_id == "alpha:v2"
    assert result.version == 3
    assert result.reason == "signal_package_absent"


def test_unknown_version_fails_closed() -> None:
    artifacts_store = _ArtifactStore()
    artifacts = StrategyArtifactService(artifacts_store, artifacts_store)
    with pytest.raises(AppQueryError) as excinfo:
        _query(_session_store(), artifacts, known=set()).for_session(
            session_id=SESSION_ID, signal_date=SIGNAL_DATE
        )
    assert excinfo.value.details.get("code") == "STRATEGY_VERSION_NOT_FOUND"


def test_missing_session_and_invalid_date_fail_closed() -> None:
    artifacts_store = _ArtifactStore()
    artifacts = StrategyArtifactService(artifacts_store, artifacts_store)
    empty_store = InMemoryPaperSessionStore()
    with pytest.raises(AppQueryError) as excinfo:
        _query(empty_store, artifacts).for_session(
            session_id=SESSION_ID, signal_date=SIGNAL_DATE
        )
    assert excinfo.value.details.get("code") == "PAPER_SESSION_NOT_FOUND"
    with pytest.raises(AppQueryError) as excinfo:
        _query(_session_store(), artifacts).for_session(
            session_id=SESSION_ID, signal_date="2026-13-40"
        )
    assert excinfo.value.details.get("code") == "SIGNAL_DATE_INVALID"
