"""Tests for the checked-in current/previous cohort compatibility policy."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tooling.release.compatibility_policy import (
    CompatibilityPolicyError,
    load_compatibility_policy,
)

ROOT = Path(__file__).resolve().parents[3]


def _id(
    *, v: str = "1.1.0", sha: str = "a" * 40, csha: str = "b" * 64
) -> dict[str, str]:
    return {
        "product_version": v,
        "git_sha": sha,
        "api_contract_version": "v1",
        "api_contract_sha256": csha,
    }


def _doc(prev: list[dict[str, str]] | None = None) -> dict[str, object]:
    return {
        "api_contract_version": "v1",
        "current": {"source": "web_build"},
        "previous": prev or [],
        "schema": "ditto.cohort-compatibility-policy",
        "schema_version": 1,
    }


def _write(root: Path, doc: dict[str, object]) -> tuple[Path, Path]:
    pol, dig = root / "compatibility-policy.json", root / "compatibility-policy.sha256"
    raw = json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True).encode() + b"\n"
    pol.write_bytes(raw)
    dig.write_text(f"{hashlib.sha256(raw).hexdigest()}  {pol.name}\n", "utf-8")
    return pol, dig


def test_checked_in_policy_and_fail_closed_mutations(tmp_path: Path) -> None:
    loaded = load_compatibility_policy(
        ROOT / "contracts/cohorts/compatibility-policy.json",
        ROOT / "contracts/cohorts/compatibility-policy.sha256",
    )
    assert (
        loaded.schema_version,
        loaded.api_contract_version,
        loaded.previous,
        len(loaded.sha256),
    ) == (1, "v1", (), 64)

    for doc, msg in (
        ({**_doc(), "schema": "ditto.same-major"}, "header/previous"),
        ({**_doc(), "schema_version": 2}, "header/previous"),
        ({**_doc(), "api_contract_version": "v2"}, "header/previous"),
        ({**_doc(), "unexpected": True}, "fields"),
        (_doc([_id(sha="short")]), "SemVer/SHA/version"),
        (_doc([_id(csha="short")]), "SemVer/SHA/version"),
        (_doc([_id(), _id(v="1.0.0")]), "header/previous"),
    ):
        with pytest.raises(CompatibilityPolicyError, match=msg):
            load_compatibility_policy(*_write(tmp_path, doc))

    pol, dig = _write(tmp_path, _doc())
    dig.write_text(f"{'0' * 64}  {pol.name}\n", "utf-8")
    with pytest.raises(CompatibilityPolicyError, match="SHA-256"):
        load_compatibility_policy(pol, dig)
