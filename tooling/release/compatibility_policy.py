"""Validate the checked-in current/previous cohort policy consumed by the Web build."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple, cast

__all__ = [
    "CompatibilityPolicy",
    "CompatibilityPolicyError",
    "load_compatibility_policy",
    "main",
]

POLICY_SCHEMA, POLICY_SCHEMA_VERSION, SUPPORTED_API_CONTRACT_VERSION = (
    "ditto.cohort-compatibility-policy",
    1,
    "v1",
)
_P_FIELDS = frozenset(
    {"api_contract_version", "current", "previous", "schema", "schema_version"}
)
_ID_FIELDS = (
    "product_version",
    "git_sha",
    "api_contract_version",
    "api_contract_sha256",
)
_SEMVER = re.compile(
    r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
_GIT_SHA, _SHA256 = re.compile(r"^[0-9a-f]{40}$"), re.compile(r"^[0-9a-f]{64}$")


class CompatibilityPolicyError(ValueError):
    """Raised when compatibility evidence is malformed or unverifiable."""


class CompatibilityPolicy(NamedTuple):
    """Validated policy plus its checked-in byte identity."""

    schema_version: int
    api_contract_version: str
    previous: tuple[dict[str, str], ...]
    sha256: str
    document: dict[str, object]


def _read_regular(path: Path, label: str) -> bytes:
    if path.is_symlink():
        raise CompatibilityPolicyError(f"{label} cannot be a symlink")
    try:
        res = path.expanduser().resolve(strict=True)
        if not res.is_file():
            raise CompatibilityPolicyError(f"{label} must be a regular file")
        return res.read_bytes()
    except OSError as err:
        raise CompatibilityPolicyError(f"{label} unreadable: {path}") from err


def _obj(val: object, label: str, fields: frozenset[str]) -> dict[str, object]:
    if (
        not isinstance(val, dict)
        or set(val) != fields
        or not all(isinstance(k, str) for k in val)
    ):
        raise CompatibilityPolicyError(f"{label} object/fields invalid")
    return cast("dict[str, object]", val)


def _cohort_id(val: object) -> dict[str, str]:
    raw = _obj(val, "previous cohort", frozenset(_ID_FIELDS))
    if any(not isinstance(raw[k], str) for k in _ID_FIELDS):
        raise CompatibilityPolicyError("previous cohort fields must be strings")
    d = {k: str(raw[k]) for k in _ID_FIELDS}
    ok = (
        bool(_SEMVER.fullmatch(d["product_version"]))
        and bool(_GIT_SHA.fullmatch(d["git_sha"]))
        and d["api_contract_version"] == SUPPORTED_API_CONTRACT_VERSION
        and bool(_SHA256.fullmatch(d["api_contract_sha256"]))
    )
    if not ok:
        raise CompatibilityPolicyError("previous cohort SemVer/SHA/version invalid")
    return d


def load_compatibility_policy(
    policy_path: Path, digest_path: Path
) -> CompatibilityPolicy:
    """Load a canonical policy only when its sidecar proves the exact bytes."""
    payload = _read_regular(policy_path, "compatibility policy")
    sha = hashlib.sha256(payload).hexdigest()
    if (
        _read_regular(digest_path, "policy digest")
        != f"{sha}  {policy_path.name}\n".encode()
    ):
        raise CompatibilityPolicyError("policy SHA-256 sidecar is malformed or stale")
    try:
        loaded: object = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as err:
        raise CompatibilityPolicyError(
            "compatibility policy is not valid JSON"
        ) from err
    raw = _obj(loaded, "compatibility policy", _P_FIELDS)
    cur = _obj(raw["current"], "current source", frozenset({"source"}))
    prev = raw["previous"]
    ok = (
        raw["schema"] == POLICY_SCHEMA
        and type(raw["schema_version"]) is int
        and raw["schema_version"] == 1
        and raw["api_contract_version"] == SUPPORTED_API_CONTRACT_VERSION
        and cur["source"] == "web_build"
        and isinstance(prev, list)
        and len(prev) <= 1
    )
    if not ok:
        raise CompatibilityPolicyError("compatibility policy header/previous invalid")
    prev_list = [_cohort_id(v) for v in prev]
    doc: dict[str, object] = {
        "api_contract_version": SUPPORTED_API_CONTRACT_VERSION,
        "current": {"source": "web_build"},
        "previous": prev_list,
        "schema": POLICY_SCHEMA,
        "schema_version": POLICY_SCHEMA_VERSION,
    }
    canon = (
        json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True).encode() + b"\n"
    )
    if payload != canon:
        raise CompatibilityPolicyError("policy must use canonical sorted JSON with LF")
    return CompatibilityPolicy(
        1, SUPPORTED_API_CONTRACT_VERSION, tuple(prev_list), sha, doc
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Validate the checked-in compatibility policy and its digest sidecar."""
    root = Path(__file__).resolve().parents[2] / "contracts/cohorts"
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--policy", type=Path, default=root / "compatibility-policy.json")
    p.add_argument("--digest", type=Path, default=root / "compatibility-policy.sha256")
    a = p.parse_args(argv)
    load_compatibility_policy(a.policy, a.digest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
