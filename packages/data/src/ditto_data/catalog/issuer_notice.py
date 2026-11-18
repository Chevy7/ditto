"""Authenticated issuer documents used by historical data rules."""

import hashlib
import json
import re
from importlib.resources import files


def verify_issuer_notice(digest: str) -> None:
    """Verify the bundled original used to adjudicate a historical market fact."""
    if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise ValueError("invalid issuer notice digest")
    path = files("ditto_data.services").joinpath("issuer_notices", f"{digest}.pdf")
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("issuer restructuring notice missing or checksum mismatch")


def verify_publication_notices(sources: tuple[str, ...]) -> None:
    """Verify selected disclosures and their paired end-of-suspension notices."""
    prefix = "cninfo:issuer-disclosure:sha256:"
    selected = {
        source.removeprefix(prefix) for source in sources if source.startswith(prefix)
    }
    if selected:
        rules = files("ditto_data.services").joinpath("issuer_suspensions.json")
        endings = {
            rule["end_notice_sha256"]
            for rule in json.loads(rules.read_bytes())
            if rule["notice_sha256"] in selected
        }
        for digest in sorted(selected | endings):
            verify_issuer_notice(digest)
