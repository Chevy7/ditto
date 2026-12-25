"""Research judgment recording bound to explicit compared run identities."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from ditto_analysis.research.judgments import ResearchJudgment
from ditto_application.exceptions import AppCommandError
from ditto_application.processes.research.record_research_judgment import (
    RecordResearchJudgment,
    RecordResearchJudgmentRequest,
)
from ditto_strategy.specs.models import (
    AlphaFactorTerm,
    AlphaRankingBlock,
    StrategySpec,
    UniverseMaskBlock,
)

_CREATED = datetime(2026, 11, 10, 15, 5, tzinfo=UTC)


def _make_spec(*, version: int = 1) -> StrategySpec:
    return StrategySpec(
        strategy_id="sys-fx-etf-rotation",
        version=version,
        name="ETF 轮动",
        universe=UniverseMaskBlock(),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="mom", expression="close"),)
        ),
        created_at=_CREATED,
        updated_at=_CREATED,
    )


_STRATEGY_SPEC = _make_spec(version=1)


class _Recorder:
    def __init__(self) -> None:
        self.saved: list[ResearchJudgment] = []

    def save(self, judgment: ResearchJudgment) -> ResearchJudgment:
        self.saved.append(judgment)
        return judgment


class _StrategyVersionReader:
    """Reader port stub exposing exactly one cataloged strategy version."""

    def __init__(self, *specs: StrategySpec) -> None:
        self._specs = {(spec.strategy_id, spec.version): spec for spec in specs}
        self.requested: list[tuple[str, int]] = []

    def get(
        self, strategy_id: str, *, version: int | None = None
    ) -> StrategySpec | None:
        assert version is not None
        self.requested.append((strategy_id, version))
        return self._specs.get((strategy_id, version))


def _request() -> RecordResearchJudgmentRequest:
    return RecordResearchJudgmentRequest(
        run_ids=("sys-fx-nav-001", "sys-fx-nav-002"),
        judgment="同口径可比; 001 回撤更浅, 次日观察放量修复是否延续",
    )


def test_record_stamps_the_server_clock_and_persists_the_view() -> None:
    recorder = _Recorder()
    process = RecordResearchJudgment(
        recorder=recorder,
        clock=lambda: _CREATED,
        strategy_version_reader=_StrategyVersionReader(_STRATEGY_SPEC),
    )

    view = process.record(_request())

    assert view.run_ids == ("sys-fx-nav-001", "sys-fx-nav-002")
    assert view.judgment == "同口径可比; 001 回撤更浅, 次日观察放量修复是否延续"
    assert view.strategy_id is None
    assert view.strategy_version is None
    assert view.created_at == _CREATED
    assert recorder.saved == [view]


def test_record_carries_the_optional_follow_up_strategy_reference() -> None:
    recorder = _Recorder()
    process = RecordResearchJudgment(
        recorder=recorder,
        clock=lambda: _CREATED,
        strategy_version_reader=_StrategyVersionReader(_make_spec(version=2)),
    )

    view = process.record(
        RecordResearchJudgmentRequest(
            run_ids=("sys-fx-nav-001",),
            judgment="单 run 结论成立, 转入策略版本验证",
            strategy_id="sys-fx-etf-rotation",
            strategy_version=2,
        )
    )

    assert view.strategy_id == "sys-fx-etf-rotation"
    assert view.strategy_version == 2
    assert recorder.saved == [view]


def test_record_rejects_a_follow_up_strategy_version_that_does_not_exist() -> None:
    recorder = _Recorder()
    reader = _StrategyVersionReader()
    process = RecordResearchJudgment(
        recorder=recorder,
        clock=lambda: _CREATED,
        strategy_version_reader=reader,
    )

    with pytest.raises(AppCommandError, match="Strategy version not found") as exc_info:
        process.record(
            RecordResearchJudgmentRequest(
                run_ids=("sys-fx-nav-001",),
                judgment="转入不存在的策略版本验证",
                strategy_id="ghost-strategy",
                strategy_version=7,
            )
        )

    assert exc_info.value.details["reason"] == "strategy_version_not_found"
    assert reader.requested == [("ghost-strategy", 7)]
    assert recorder.saved == []


@pytest.mark.parametrize(
    "mutation",
    [
        lambda r: replace(r, run_ids=()),
        lambda r: replace(r, run_ids=("sys-fx-nav-001", "sys-fx-nav-001")),
        lambda r: replace(r, run_ids=(" ",)),
        lambda r: replace(r, run_ids=(" padded ",)),
        lambda r: replace(r, judgment=" "),
        lambda r: replace(r, judgment=" padded "),
        lambda r: replace(r, strategy_id="sys-fx-etf-rotation"),
        lambda r: replace(r, strategy_version=2),
        lambda r: replace(r, strategy_id=" ", strategy_version=2),
        lambda r: replace(r, strategy_id="sys-fx-etf-rotation", strategy_version=0),
    ],
)
def test_record_rejects_invalid_user_input(
    mutation: Callable[[RecordResearchJudgmentRequest], RecordResearchJudgmentRequest],
) -> None:
    process = RecordResearchJudgment(
        recorder=_Recorder(),
        clock=lambda: _CREATED,
        strategy_version_reader=_StrategyVersionReader(_STRATEGY_SPEC),
    )

    with pytest.raises(AppCommandError):
        process.record(mutation(_request()))
