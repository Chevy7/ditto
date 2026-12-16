"""Unit & Hypothesis stateful tests for multi-fill signal execution plans."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from ditto_portfolio.signal_execution_plan import (
    ConfirmedPendingLeg,
    CreateSignalPlanSpec,
    ResizeSignalPlanSpec,
    SignalExecutionPlan,
    SignalExecutionPlanError,
    assert_share_conservation,
    book_confirmed_pending_leg,
    compute_plan_progress,
    confirm_pending_leg,
    create_signal_execution_plan,
    preview_draft_remaining,
    resize_signal_execution_plan,
    undo_last_active_leg,
    unveto_signal_execution_plan,
    veto_signal_execution_plan,
    withdraw_pending_confirmation,
)
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

_T0 = datetime(2026, 12, 15, 9, 30, tzinfo=UTC)


def _sample_plan(
    *, planned_shares: int = 700, side: str = "sell"
) -> SignalExecutionPlan:
    return create_signal_execution_plan(
        CreateSignalPlanSpec(
            plan_id="plan-will-20261215",
            account_id="manual-1",
            signal_date="2026-12-14",
            basis_close_date="2026-12-14",
            earliest_executable_date="2026-12-15",
            instrument_id=603501,
            side="sell" if side == "sell" else "buy",
            planned_shares=planned_shares,
            plan_price=Decimal("106.90"),
            stop_price=Decimal("98.00"),
            target_price=Decimal("125.00"),
            risk_1r=Decimal("6230.00"),
        ),
        now=_T0,
    )


def test_confirm_withdraw_and_confirmation_isolation() -> None:
    """Confirming a pending leg isolates veto, resize, double-confirm, and undo."""
    plan = _sample_plan(planned_shares=700)
    progress = compute_plan_progress(plan)
    assert progress.booked_shares == 0
    assert progress.confirmed_pending_shares == 0
    assert progress.remaining_shares == 700
    assert progress.progress_label == "未登记 0 / 700 股 · 余 700 股"

    confirmed = confirm_pending_leg(
        plan,
        shares=300,
        price=Decimal("106.90"),
        executed_at="10:15:00",
        confirmed_at=_T0 + timedelta(minutes=1),
    )
    assert confirmed.status == "pending"
    assert confirmed.confirmed_pending == ConfirmedPendingLeg(
        shares=300,
        price=Decimal("106.90"),
        executed_at="10:15:00",
        confirmed_at=_T0 + timedelta(minutes=1),
    )
    p_conf = compute_plan_progress(confirmed)
    assert p_conf.booked_shares == 0
    assert p_conf.confirmed_pending_shares == 300
    assert p_conf.remaining_shares == 400
    assert p_conf.progress_label == "待登记 300 股"
    assert_share_conservation(confirmed)

    # Confirmation isolation: veto, resize, undo_last_leg, and second confirm rejected
    with pytest.raises(SignalExecutionPlanError) as veto_err:
        veto_signal_execution_plan(confirmed, updated_at=_T0 + timedelta(minutes=2))
    assert veto_err.value.details.get("code") == "CONFIRMATION_ISOLATION_VIOLATION"

    with pytest.raises(SignalExecutionPlanError) as resize_err:
        resize_signal_execution_plan(
            confirmed,
            ResizeSignalPlanSpec(planned_shares=600),
            updated_at=_T0 + timedelta(minutes=2),
        )
    assert resize_err.value.details.get("code") == "CONFIRMATION_ISOLATION_VIOLATION"

    with pytest.raises(SignalExecutionPlanError) as confirm2_err:
        confirm_pending_leg(
            confirmed,
            shares=100,
            price=Decimal("107.00"),
            executed_at="10:20:00",
            confirmed_at=_T0 + timedelta(minutes=2),
        )
    assert confirm2_err.value.details.get("code") == "CONFIRMED_PENDING_ALREADY_EXISTS"

    with pytest.raises(SignalExecutionPlanError) as undo_err:
        undo_last_active_leg(
            confirmed,
            reversal_entry_id="rev-1",
            updated_at=_T0 + timedelta(minutes=2),
        )
    assert undo_err.value.details.get("code") == "CONFIRMATION_ISOLATION_VIOLATION"

    # Withdraw confirmation clears confirmed_pending with zero fill legs created
    withdrawn, cleared = withdraw_pending_confirmation(
        confirmed,
        updated_at=_T0 + timedelta(minutes=3),
    )
    assert withdrawn.confirmed_pending is None
    assert withdrawn.legs == ()
    assert cleared.shares == 300
    assert compute_plan_progress(withdrawn).remaining_shares == 700
    assert_share_conservation(withdrawn)


def test_book_two_legs_and_undo_last_booked_leg_preserves_first_leg() -> None:
    """US 3-5: Book 400 @ 10:15, book 200 @ 10:25, undo 2nd -> 400, 1st intact."""
    plan = _sample_plan(planned_shares=700)

    # Leg 1: 400 shares @ 10:15:00
    c1 = confirm_pending_leg(
        plan,
        shares=400,
        price=Decimal("106.90"),
        executed_at="10:15:00",
        confirmed_at=_T0 + timedelta(minutes=1),
    )
    b1, leg1 = book_confirmed_pending_leg(
        c1,
        leg_id="leg-1",
        manual_entry_id="evt-manual-1",
        booked_at=_T0 + timedelta(minutes=2),
    )
    assert b1.status == "partially_booked"
    assert b1.confirmed_pending is None
    assert leg1.leg_seq == 1
    assert leg1.status == "active"
    p1 = compute_plan_progress(b1)
    assert p1.booked_shares == 400
    assert p1.remaining_shares == 300
    assert p1.progress_label == "已登记 400 / 700 股 · 余 300 股"

    # Preview second draft of 200 shares: current remaining 300 -> after draft 100
    current_rem, after_draft_rem = preview_draft_remaining(b1, draft_shares=200)
    assert current_rem == 300
    assert after_draft_rem == 100

    # Confirm Leg 2: 200 shares @ 10:25:00
    c2 = confirm_pending_leg(
        b1,
        shares=200,
        price=Decimal("107.20"),
        executed_at="10:25:00",
        confirmed_at=_T0 + timedelta(minutes=3),
    )
    assert compute_plan_progress(c2).progress_label == "待登记 200 股"

    # Cannot undo Leg 1 while Leg 2 is confirmed pending!
    with pytest.raises(SignalExecutionPlanError) as err:
        undo_last_active_leg(
            c2,
            reversal_entry_id="rev-blocked",
            updated_at=_T0 + timedelta(minutes=4),
        )
    assert err.value.details.get("code") == "CONFIRMATION_ISOLATION_VIOLATION"

    # Book Leg 2 -> 600 booked, 100 remaining
    b2, leg2 = book_confirmed_pending_leg(
        c2,
        leg_id="leg-2",
        manual_entry_id="evt-manual-2",
        booked_at=_T0 + timedelta(minutes=5),
    )
    assert b2.status == "partially_booked"
    assert leg2.leg_seq == 2
    assert compute_plan_progress(b2).progress_label == "已登记 600 / 700 股 · 余 100 股"

    # Undo last booked leg (Leg 2): Leg 2 marked reversed (not deleted!), Leg 1 intact
    after_undo, reversed_leg, restored = undo_last_active_leg(
        b2,
        reversal_entry_id="evt-rev-2",
        updated_at=_T0 + timedelta(minutes=6),
    )
    assert len(after_undo.legs) == 2
    assert after_undo.legs[0].leg_id == "leg-1"
    assert after_undo.legs[0].status == "active"
    assert after_undo.legs[0].executed_at == "10:15:00"
    assert after_undo.legs[0].shares == 400
    assert reversed_leg.leg_id == "leg-2"
    assert reversed_leg.status == "reversed"
    assert reversed_leg.reversal_entry_id == "evt-rev-2"
    assert restored.shares == 200
    assert restored.price == Decimal("107.20")
    assert restored.executed_at == "10:25:00"
    assert restored.reversed_leg_id == "leg-2"
    assert restored.reversal_entry_id == "evt-rev-2"
    assert after_undo.status == "partially_booked"
    assert (
        compute_plan_progress(after_undo).progress_label
        == "已登记 400 / 700 股 · 余 300 股"
    )
    assert_share_conservation(after_undo)

    # Book remaining 300 -> fully_booked (leg_seq monotonically increments to 3)
    c3 = confirm_pending_leg(
        after_undo,
        shares=300,
        price=Decimal("107.50"),
        executed_at="10:40:00",
        confirmed_at=_T0 + timedelta(minutes=7),
    )
    b3, leg3 = book_confirmed_pending_leg(
        c3,
        leg_id="leg-3",
        manual_entry_id="evt-manual-3",
        booked_at=_T0 + timedelta(minutes=8),
    )
    assert leg3.leg_seq == 3
    assert b3.status == "fully_booked"
    assert compute_plan_progress(b3).progress_label == "已登记 700 / 700 股 · 已完成"


def test_veto_unveto_and_resize_boundaries() -> None:
    """Whole-plan veto/unveto and 1R share resizing preserve plan invariants."""
    plan = _sample_plan(planned_shares=700)
    resized = resize_signal_execution_plan(
        plan,
        ResizeSignalPlanSpec(planned_shares=900, plan_price=Decimal("108.00")),
        updated_at=_T0 + timedelta(minutes=1),
    )
    assert resized.planned_shares == 900
    assert resized.plan_version == 2
    assert resized.plan_price == Decimal("108.00")

    vetoed = veto_signal_execution_plan(resized, updated_at=_T0 + timedelta(minutes=2))
    assert vetoed.status == "vetoed"
    assert compute_plan_progress(vetoed).progress_label == "已否决"

    # Cannot confirm on vetoed plan
    with pytest.raises(SignalExecutionPlanError):
        confirm_pending_leg(
            vetoed,
            shares=100,
            price=Decimal("108.00"),
            executed_at="10:00:00",
            confirmed_at=_T0 + timedelta(minutes=3),
        )

    restored = unveto_signal_execution_plan(
        vetoed,
        updated_at=_T0 + timedelta(minutes=4),
    )
    assert restored.status == "pending"
    assert compute_plan_progress(restored).remaining_shares == 900


class _SignalPlanStateMachine(RuleBasedStateMachine):
    """Hypothesis stateful model checking share conservation & isolation invariants."""

    def __init__(self) -> None:
        super().__init__()
        self.plan = _sample_plan(planned_shares=700)
        self.step = 0
        self.leg_counter = 0
        self.rev_counter = 0

    def _next_ts(self) -> datetime:
        self.step += 1
        return _T0 + timedelta(seconds=self.step)

    @rule(
        shares=st.integers(min_value=100, max_value=700).map(
            lambda n: (n // 100) * 100
        ),
        price_cents=st.integers(min_value=1000, max_value=20000),
        minute=st.integers(min_value=0, max_value=59),
    )
    def confirm(self, shares: int, price_cents: int, minute: int) -> None:
        price = Decimal(price_cents) / Decimal("100")
        executed_at = f"10:{minute:02d}:00"
        progress = compute_plan_progress(self.plan)
        if (
            self.plan.status in {"fully_booked", "vetoed", "blocked"}
            or self.plan.confirmed_pending is not None
            or shares <= 0
            or shares > progress.remaining_shares
        ):
            with pytest.raises(SignalExecutionPlanError):
                confirm_pending_leg(
                    self.plan,
                    shares=shares,
                    price=price,
                    executed_at=executed_at,
                    confirmed_at=self._next_ts(),
                )
        else:
            self.plan = confirm_pending_leg(
                self.plan,
                shares=shares,
                price=price,
                executed_at=executed_at,
                confirmed_at=self._next_ts(),
            )

    @rule()
    def withdraw(self) -> None:
        if self.plan.confirmed_pending is None:
            with pytest.raises(SignalExecutionPlanError):
                withdraw_pending_confirmation(self.plan, updated_at=self._next_ts())
        else:
            prev_legs = self.plan.legs
            self.plan, _cleared = withdraw_pending_confirmation(
                self.plan, updated_at=self._next_ts()
            )
            assert self.plan.legs == prev_legs

    @rule()
    def book(self) -> None:
        if self.plan.confirmed_pending is None:
            with pytest.raises(SignalExecutionPlanError):
                book_confirmed_pending_leg(
                    self.plan,
                    leg_id="no-leg",
                    manual_entry_id="no-entry",
                    booked_at=self._next_ts(),
                )
        else:
            self.leg_counter += 1
            prev_count = len(self.plan.legs)
            self.plan, leg = book_confirmed_pending_leg(
                self.plan,
                leg_id=f"leg-{self.leg_counter}",
                manual_entry_id=f"evt-{self.leg_counter}",
                booked_at=self._next_ts(),
            )
            assert len(self.plan.legs) == prev_count + 1
            assert leg.status == "active"

    @rule()
    def undo_last(self) -> None:
        active = [leg for leg in self.plan.legs if leg.status == "active"]
        if self.plan.confirmed_pending is not None or not active:
            with pytest.raises(SignalExecutionPlanError) as exc_info:
                undo_last_active_leg(
                    self.plan,
                    reversal_entry_id="rev-reject",
                    updated_at=self._next_ts(),
                )
            if self.plan.confirmed_pending is not None:
                assert (
                    exc_info.value.details.get("code")
                    == "CONFIRMATION_ISOLATION_VIOLATION"
                )
        else:
            self.rev_counter += 1
            prev_count = len(self.plan.legs)
            rev_id = f"rev-{self.rev_counter}"
            self.plan, rev_leg, restored = undo_last_active_leg(
                self.plan,
                reversal_entry_id=rev_id,
                updated_at=self._next_ts(),
            )
            assert len(self.plan.legs) == prev_count  # zero deletions!
            assert rev_leg.status == "reversed"
            assert rev_leg.reversal_entry_id == rev_id
            assert restored.shares == rev_leg.shares

    @rule(
        new_shares=st.integers(min_value=100, max_value=1200).map(
            lambda n: (n // 100) * 100
        )
    )
    def resize(self, new_shares: int) -> None:
        progress = compute_plan_progress(self.plan)
        if (
            self.plan.confirmed_pending is not None
            or self.plan.status in {"vetoed", "blocked"}
            or new_shares < progress.booked_shares
            or new_shares <= 0
        ):
            with pytest.raises(SignalExecutionPlanError):
                resize_signal_execution_plan(
                    self.plan,
                    ResizeSignalPlanSpec(planned_shares=new_shares),
                    updated_at=self._next_ts(),
                )
        else:
            self.plan = resize_signal_execution_plan(
                self.plan,
                ResizeSignalPlanSpec(planned_shares=new_shares),
                updated_at=self._next_ts(),
            )

    @rule()
    def veto(self) -> None:
        progress = compute_plan_progress(self.plan)
        if (
            self.plan.confirmed_pending is not None
            or progress.booked_shares > 0
            or self.plan.status in {"vetoed", "blocked", "fully_booked"}
        ):
            with pytest.raises(SignalExecutionPlanError):
                veto_signal_execution_plan(self.plan, updated_at=self._next_ts())
        else:
            self.plan = veto_signal_execution_plan(
                self.plan, updated_at=self._next_ts()
            )

    @rule()
    def unveto(self) -> None:
        if self.plan.status != "vetoed":
            with pytest.raises(SignalExecutionPlanError):
                unveto_signal_execution_plan(self.plan, updated_at=self._next_ts())
        else:
            self.plan = unveto_signal_execution_plan(
                self.plan, updated_at=self._next_ts()
            )

    @invariant()
    def conservation_always_holds(self) -> None:
        assert_share_conservation(self.plan)
        progress = compute_plan_progress(self.plan)
        assert (
            progress.booked_shares
            + progress.confirmed_pending_shares
            + progress.remaining_shares
            == self.plan.planned_shares
        )
        assert progress.booked_shares >= 0
        assert progress.confirmed_pending_shares >= 0
        assert progress.remaining_shares >= 0
        # Leg sequences strictly increasing
        seqs = [leg.leg_seq for leg in self.plan.legs]
        assert seqs == sorted(seqs)
        assert len(seqs) == len(set(seqs))


TestSignalPlanStateMachine = _SignalPlanStateMachine.TestCase
TestSignalPlanStateMachine.settings = settings(
    max_examples=60,
    stateful_step_count=30,
    deadline=None,
)
