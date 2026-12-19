"""PAP-08 controlled five-trading-day preacceptance evidence."""

from __future__ import annotations

from typing import cast

from apps.backend.tests.fixtures.paper_five_day_preacceptance import build_evidence


def test_paper_five_day_preacceptance_passes_without_duplicates() -> None:
    evidence = build_evidence()

    assert evidence["result"] == "PASS"
    assert evidence["run_mode"] == "controlled_deterministic_preacceptance"
    assert evidence["qualifies_as_real_soak"] is False
    assert evidence["real_trading_day_count"] == 0
    assert evidence["restart_count"] == 5

    days = cast("list[dict[str, object]]", evidence["days"])
    assert len(days) == 5
    assert {day["asset_class"] for day in days} == {"stock", "etf"}
    assert all(day["first_execution_status"] == "created" for day in days)
    assert all(day["replay_execution_status"] == "replayed" for day in days)
    assert all(day["execution_count"] == 1 for day in days)
    assert all(day["fill_count"] == 1 for day in days)
    assert all(day["ledger_fill_count"] == 1 for day in days)
    assert all(day["balanced"] is True for day in days)
    assert all(day["ledger_event_id"] for day in days)
    assert all(day["reconciliation_checksum"] for day in days)

    checks = cast("dict[str, bool]", evidence["checks"])
    assert all(checks.values())
    assert evidence["evidence_hash"] == (
        "sha256:3dd6bcea9e27c8653b8295715b19e95f6dc59a18344b6998b8013bc8b8a71aa7"
    )
