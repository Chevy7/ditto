"""Centralized canonical v6 STRICT DDL fragments for analysis research review tables."""

from __future__ import annotations

from typing import Final

__all__ = [
    "ACCOUNT_PERIOD_REVIEWS_DDL",
    "NEXT_DAY_PLANS_DDL",
    "RESEARCH_JUDGMENTS_DDL",
]

NEXT_DAY_PLANS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS next_day_plans (
    plan_id TEXT PRIMARY KEY,
    observation_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_next_day_plans_recent
    ON next_day_plans(created_at DESC, plan_id DESC);
CREATE INDEX IF NOT EXISTS idx_next_day_plans_observation
    ON next_day_plans(observation_date DESC, created_at DESC, plan_id DESC);
"""

RESEARCH_JUDGMENTS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS research_judgments (
    judgment_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_research_judgments_recent
    ON research_judgments(created_at DESC, judgment_id DESC);
"""

ACCOUNT_PERIOD_REVIEWS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS account_period_reviews (
    review_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_account_period_reviews_recent
    ON account_period_reviews(created_at DESC, review_id DESC);
"""
