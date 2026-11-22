"""Interpretation versions and row evidence of canonical derived publications."""

from collections.abc import Mapping

DECISION_MEMBERSHIP_VERSION = "time-v4-decision-membership"
CANONICAL_AVAILABILITY_VERSION = "time-v4-canonical-availability"

MEMBERSHIP_EXPIRES_AT = "membership_expires_at"
REFUSED_MEMBERSHIP_INPUT = "__ditto_refused_membership_input"


def requires_membership_evidence(manifest: Mapping[str, object]) -> bool:
    """Refuse legacy canonical inputs for a new qualified computation."""
    version = manifest.get("time_semantics_version")
    if version == DECISION_MEMBERSHIP_VERSION:
        return True
    if version == CANONICAL_AVAILABILITY_VERSION:
        return False
    raise ValueError("factor requires rebuilt membership and availability evidence")
