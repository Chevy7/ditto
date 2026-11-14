"""Strategy signal suggestion query unit tests (票 local-006)."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

import pytest
from ditto_application.exceptions import AppConflictError, AppQueryError
from ditto_application.processes.execution.manual_sizing import (
    AShareTradeDateResolver,
    ManualSizingContext,
    ManualSizingService,
)
from ditto_application.processes.execution.signal_package import SignalPackagePublisher
from ditto_application.processes.execution.signal_package_models import (
    SignalPackagePublishRequest,
)
from ditto_application.processes.execution.signal_snapshot import SignalSnapshotProcess
from ditto_application.queries.strategy_signal_suggestions import (
    StrategySignalSuggestionQuery,
)
from ditto_execution.models import FillAdjustmentRecord, FillRecord, SignalRecord
from ditto_execution.paper.session import (
    InMemoryPaperSessionStore,
    PaperSession,
    PaperSessionStatus,
)
from ditto_kernel.identity import InstrumentId
from ditto_strategy.alpha.models import TargetPortfolio
from ditto_strategy.governance.models import (
    ReviewOutcome,
    StrategyVersionState,
    StrategyVersionStateRecord,
)
from ditto_strategy.models import StrategyArtifactRecord
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)

STRATEGY_ID = "stock-selection"
VERSION = 7
SIGNAL_DATE = "2026-01-30"
SESSION_ID = "strategy-paper-one"
NAMESPACED = f"strategy:{STRATEGY_ID}:v{VERSION}"


class _Governance:
    """窄 get_state fake：仅回显已登记的 (strategy, version)。"""

    def __init__(self, known: set[tuple[str, int]]) -> None:
        self._known = known

    def get_state(
        self, strategy_id: str, version: int
    ) -> StrategyVersionStateRecord | None:
        if (strategy_id, version) not in self._known:
            return None
        return StrategyVersionStateRecord(
            strategy_id=strategy_id,
            version=version,
            state=StrategyVersionState.PUBLISHED,
            state_revision=1,
            review_outcome=ReviewOutcome.APPROVED,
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

    def transition_with_receipt(
        self,
        artifact_id: str,
        status: str,
        expected_current: str,
        receipt: StrategyArtifactRecord,
    ) -> bool:
        raise AssertionError("receipt transitions are not exercised here")

    def claim_replacement(
        self,
        candidate_artifact_id: str,
        replaced_artifact_id: str,
    ) -> bool:
        raise AssertionError("replacement claiming is not exercised here")


@dataclass
class _IdlePositionReader:
    """sized 路径不读取持仓；占位以满足构造契约。"""

    def get_current_positions(self, strategy_id: str) -> dict[int, float]:
        raise AssertionError("sized publication must not read manual positions")


@dataclass
class _IntentPort:
    saved: list[SignalRecord] = field(default_factory=list)

    def save_intent(self, record: SignalRecord) -> None:
        self.saved.append(record)

    def get_intent(self, intent_id: str) -> SignalRecord | None:
        return next((row for row in self.saved if row.intent_id == intent_id), None)

    def list_intents(
        self,
        strategy_id: str,
        signal_date: str | None = None,
        status: str | None = None,
    ) -> list[SignalRecord]:
        return [
            row
            for row in self.saved
            if row.strategy_id == strategy_id
            and (signal_date is None or row.signal_date == signal_date)
            and (status is None or row.status == status)
        ]

    def update_intent_status(
        self, intent_id: str, status: str, *, expected_current: tuple[str, ...]
    ) -> bool:
        for index, row in enumerate(self.saved):
            if row.intent_id == intent_id and row.status in expected_current:
                self.saved[index] = replace(row, status=status)
                return True
        return False


@dataclass
class _FillPort:
    """回放语义不触达成交账本；占位以满足 FillDataPort 构造契约。"""

    def ledger_transaction(self) -> AbstractContextManager[None]:
        raise AssertionError("fill ledger writes are not exercised here")

    def save_fill(self, record: FillRecord) -> bool:
        raise AssertionError("fill ledger writes are not exercised here")

    def get_fill(self, fill_id: str) -> FillRecord | None:
        raise AssertionError("fill lookups are not exercised here")

    def list_fills(
        self,
        strategy_id: str,
        trade_date: str | None = None,
        intent_id: str | None = None,
        end_date: str | None = None,
    ) -> list[FillRecord]:
        return []

    def list_effective_fills(
        self,
        strategy_id: str,
        trade_date: str | None = None,
        intent_id: str | None = None,
        end_date: str | None = None,
    ) -> list[FillRecord]:
        return []

    def get_fill_adjustment(
        self,
        adjustment_id: str,
    ) -> FillAdjustmentRecord | None:
        raise AssertionError("fill adjustments are not exercised here")

    def list_fill_adjustments(
        self,
        strategy_id: str,
        *,
        fill_id: str | None = None,
        intent_id: str | None = None,
    ) -> list[FillAdjustmentRecord]:
        raise AssertionError("fill adjustments are not exercised here")

    def apply_fill_adjustment(
        self,
        record: FillAdjustmentRecord,
        *,
        replacement_fill: FillRecord | None = None,
    ) -> bool:
        raise AssertionError("fill adjustments are not exercised here")


def _session_store(strategy_id: str = NAMESPACED) -> InMemoryPaperSessionStore:
    store = InMemoryPaperSessionStore()
    now = datetime(2026, 1, 30, 15, 30, tzinfo=UTC)
    store.create_session(
        PaperSession(
            session_id=SESSION_ID,
            account_id="paper-a",
            strategy_id=strategy_id,
            trade_date="2026-02-02",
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
        governance=_Governance(
            known if known is not None else {(STRATEGY_ID, VERSION)}
        ),
        artifacts=artifacts,
    )


def _publish_package(
    artifacts: StrategyArtifactService, *, current_quantities: dict[int, int]
) -> None:
    # sized intents 的当前权重来自 sizing context（数量×参考价/NAV），
    # 与 EOD 生产链同源；这里按 10 元 × 100,000 NAV 折算权重。
    publisher = SignalPackagePublisher(
        snapshot_process=SignalSnapshotProcess(
            position_reader=_IdlePositionReader(),
            sizing_service=ManualSizingService(),
        ),
        intent_port=_IntentPort(),
        fill_port=_FillPort(),
        date_resolver=AShareTradeDateResolver(trading_days=(SIGNAL_DATE, "2026-02-02")),
        artifact_service=artifacts,
    )
    contexts = {
        instrument_id: ManualSizingContext(
            nav=100_000.0,
            current_quantity=quantity,
            available_quantity=quantity,
            cash_available=50_000.0,
            reference_price=10.0,
        )
        for instrument_id, quantity in current_quantities.items()
    }
    package = publisher.publish(
        SignalPackagePublishRequest(
            target=TargetPortfolio(
                trade_date=SIGNAL_DATE,
                strategy_id=STRATEGY_ID,
                run_id=f"eod-{SIGNAL_DATE}-{STRATEGY_ID}-{VERSION}",
                positions={InstrumentId(1): 0.3, InstrumentId(2): 0.2},
                cash_target=0.5,
            ),
            strategy_version=str(VERSION),
            account_id="paper-a",
            sleeve_id=f"manual-paper-a-{STRATEGY_ID}",
            sizing_contexts=contexts,
            decision_date=SIGNAL_DATE,
            intended_trade_date="2026-02-02",
            required_datasets=("stock_daily",),
            required_dataset_states=(),
        )
    )
    publisher.finalize(package)


def test_replays_package_as_sell_first_suggestions() -> None:
    artifacts_store = _ArtifactStore()
    artifacts = StrategyArtifactService(artifacts_store, artifacts_store)
    # 权重持仓 {1: 0.4, 3: 0.2} 对目标 {1: 0.3, 2: 0.2}：
    # 1 减仓卖出、3 清仓卖出、2 新建买入。
    _publish_package(artifacts, current_quantities={1: 4_000, 2: 0, 3: 2_000})
    store = _session_store()
    result = _query(store, artifacts).for_session(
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
    # 当前持仓与目标一致 → 无意图 → no_rebalance 空态（包证据仍呈现）。
    _publish_package(artifacts, current_quantities={1: 3_000, 2: 2_000})
    result = _query(_session_store(), artifacts).for_session(
        session_id=SESSION_ID, signal_date=SIGNAL_DATE
    )
    assert result.reason == "no_rebalance"
    assert result.suggestions == ()
    assert result.package_artifact_id is not None


def test_absent_package_is_an_honest_empty_state() -> None:
    artifacts_store = _ArtifactStore()
    artifacts = StrategyArtifactService(artifacts_store, artifacts_store)
    _publish_package(artifacts, current_quantities={1: 4_000, 2: 0, 3: 2_000})
    result = _query(_session_store(), artifacts).for_session(
        session_id=SESSION_ID, signal_date="2026-02-27"
    )
    assert result.reason == "signal_package_absent"
    assert result.suggestions == ()
    assert result.package_artifact_id is None


def test_tampered_package_fails_closed_to_integrity_reason() -> None:
    artifacts_store = _ArtifactStore()
    artifacts = StrategyArtifactService(artifacts_store, artifacts_store)
    _publish_package(artifacts, current_quantities={1: 4_000, 2: 0, 3: 2_000})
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
    _publish_package(artifacts, current_quantities={1: 4_000, 2: 0, 3: 2_000})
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
    _publish_package(artifacts, current_quantities={1: 4_000, 2: 0, 3: 2_000})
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
    # rsplit 取最后一段为版本：解析为 ("alpha:v2", 3)；版本登记后正常诚实空态。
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
