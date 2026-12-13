"""MAN-08 fresh-journal rebuild acceptance evidence."""

from __future__ import annotations

from apps.backend.tests.fixtures.manual_account_rebuild import build_evidence


def test_manual_account_rebuild_evidence_passes_all_checks() -> None:
    evidence = build_evidence()

    assert evidence["result"] == "PASS"
    assert evidence["expected"] == evidence["observed"]
    assert evidence["ledger_hash"] == (
        "account-ledger:sha256:"
        "e6426e90ff2fe63037d47786692e2e97f6413fc26e171bd04bb84bd73ea854c4"
    )
    assert evidence["evidence_hash"] == (
        "sha256:5c777bdaac99b2b9fbe611c820a2dfd8170d342964ed98e515c10d40f6faf4a5"
    )
