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


def strategy_paper_authorization_id_prefix(strategy_id: str, version: int) -> str:
    """Namespace authorization artifacts under the same governed identity."""
    return f"{strategy_paper_session_strategy_id(strategy_id, version)}:paper"
