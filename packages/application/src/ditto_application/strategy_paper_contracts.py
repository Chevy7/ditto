"""Exact strategy-version Paper handoff identities and session binding."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StrategyPaperAuthorizationRequest:
    """Separate operator consent to send one published version to Paper."""

    strategy_id: str
    version: int
    account_id: str
    session_id: str
    intended_trade_date: str
    actor: str
    reason: str
    idempotency_key: str


@dataclass(frozen=True)
class StrategyPaperHandoffRequest:
    """Exact target, account and retry identity for one strategy handoff."""

    strategy_id: str
    version: int
    authorization_id: str
    account_id: str
    session_id: str
    intended_trade_date: str
    idempotency_key: str


def strategy_paper_session_strategy_id(strategy_id: str, version: int) -> str:
    """
    Encode the governed Paper session identity for one strategy version.

    Mirrors the ``etf-allocation:`` prefix contract: the marker lets readers
    distinguish handoff-created sessions from free-text manual sessions
    without parsing the version out of the string.
    """
    return f"strategy:{strategy_id}:v{version}"


def bound_strategy_paper_version(namespace: str) -> tuple[str, int] | None:
    """
    Decode one governed session identity back to (strategy_id, version).

    The inverse of :func:`strategy_paper_session_strategy_id`, kept beside it
    so the namespace grammar has one authority. Returns ``None`` for any
    other shape (free-text or ETF-managed sessions); the round-trip check
    makes ids that themselves contain ``:v`` segments unambiguous because
    the version is always the trailing segment.
    """
    prefix = "strategy:"
    if not namespace.startswith(prefix):
        return None
    candidate, separator, raw_version = namespace.rpartition(":v")
    strategy_id = candidate.removeprefix(prefix)
    if not separator or not raw_version.isdigit():
        return None
    version = int(raw_version)
    if version < 1 or not strategy_id:
        return None
    if strategy_paper_session_strategy_id(strategy_id, version) != namespace:
        return None
    return strategy_id, version


def strategy_paper_authorization_id_prefix(strategy_id: str, version: int) -> str:
    """Namespace authorization artifacts under the same governed identity."""
    return f"{strategy_paper_session_strategy_id(strategy_id, version)}:paper"
