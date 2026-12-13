"""Minimal 3-state strategy lifecycle: Draft -> Active -> Archived + Clone."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from ditto_strategy.spec_v3.models import (
    PaperPriceModeV3,
    StrategyLifecycleState,
    StrategySpecV3,
    StrategySpecV3Error,
)

__all__ = [
    "ALLOWED_TRANSITIONS",
    "StrategyLifecycleError",
    "activate_strategy",
    "archive_strategy",
    "clone_to_draft",
]

ALLOWED_TRANSITIONS: dict[StrategyLifecycleState, frozenset[StrategyLifecycleState]] = {
    "draft": frozenset({"active", "archived"}),
    "active": frozenset({"archived"}),
    "archived": frozenset(),
}


class StrategyLifecycleError(StrategySpecV3Error):
    """Raised when an invalid 3-state strategy transition is requested."""


def activate_strategy(
    spec: StrategySpecV3,
    *,
    now: datetime,
    auto_follow_paper: bool | None = None,
    paper_price_mode: PaperPriceModeV3 | None = None,
) -> StrategySpecV3:
    """Transition a Draft strategy into Active (idempotent if already Active)."""
    if spec.state == "archived":
        raise StrategyLifecycleError(
            "archived strategy cannot be activated directly; clone to draft first"
        )
    if spec.state == "active":
        return replace(
            spec,
            auto_follow_paper=(
                spec.auto_follow_paper
                if auto_follow_paper is None
                else auto_follow_paper
            ),
            paper_price_mode=(
                spec.paper_price_mode if paper_price_mode is None else paper_price_mode
            ),
            updated_at=now,
        )
    return replace(
        spec,
        state="active",
        auto_follow_paper=(
            spec.auto_follow_paper if auto_follow_paper is None else auto_follow_paper
        ),
        paper_price_mode=(
            spec.paper_price_mode if paper_price_mode is None else paper_price_mode
        ),
        updated_at=now,
    )


def archive_strategy(
    spec: StrategySpecV3,
    *,
    now: datetime,
) -> StrategySpecV3:
    """Transition a Draft or Active strategy into Archived (stops auto-follow)."""
    if spec.state == "archived":
        return spec
    return replace(
        spec,
        state="archived",
        auto_follow_paper=False,
        updated_at=now,
    )


def clone_to_draft(
    spec: StrategySpecV3,
    *,
    now: datetime,
    new_strategy_id: str | None = None,
    new_version: int | None = None,
    new_name: str | None = None,
) -> StrategySpecV3:
    """Clone any strategy state (Draft/Active/Archived) into a fresh Draft."""
    target_id = spec.strategy_id if new_strategy_id is None else new_strategy_id
    target_version = (
        (spec.version + 1 if target_id == spec.strategy_id else 1)
        if new_version is None
        else new_version
    )
    target_name = spec.name if new_name is None else new_name
    return StrategySpecV3(
        strategy_id=target_id,
        version=target_version,
        name=target_name,
        description=spec.description,
        universe=spec.universe,
        alpha=spec.alpha,
        regime=spec.regime,
        allocation=spec.allocation,
        execution=spec.execution,
        state="draft",
        parent_version=spec.version if target_id == spec.strategy_id else None,
        parent_spec_hash=spec.spec_hash,
        auto_follow_paper=False,
        paper_price_mode=spec.paper_price_mode,
        source_screener_id=spec.source_screener_id,
        created_at=now,
        updated_at=now,
    )
