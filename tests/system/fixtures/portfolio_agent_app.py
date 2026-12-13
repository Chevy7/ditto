"""Production app and DI over synthetic MODEL/PAPER/MANUAL comparison inputs."""

from __future__ import annotations

import hashlib
import importlib
import os
import sqlite3
from pathlib import Path

from ditto_apps.registry.fresh_runtime import create_fresh_runtime
from scripts.evidence.portfolio_comparison_live_fixture import seed

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("portfolio comparison fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("portfolio comparison fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "SQLITE_PATH": str(_state / "metadata/metadata.sqlite"),
        "DITTO_TRADING_SQLITE_PATH": str(_state / "trading/trading.sqlite"),
        "ENVIRONMENT": "testing",
    }
)
create_fresh_runtime(_state)
_identity = seed(_state)

app = importlib.import_module("ditto_apps.main").app


@app.get("/system-fixture/portfolio")
async def fixture_evidence() -> dict[str, object]:
    """Expose input identities and immutable business row hashes."""
    business_hashes: dict[str, str] = {}
    for name in ("metadata", "trading"):
        connection = sqlite3.connect(
            f"file:{_state / name / (name + '.sqlite')}?mode=ro", uri=True
        )
        try:
            rows = "\n".join(
                line for line in connection.iterdump() if line.startswith("INSERT INTO")
            )
            business_hashes[name] = hashlib.sha256(rows.encode()).hexdigest()
        finally:
            connection.close()
    return {
        "identity": _identity,
        "business_hashes": business_hashes,
    }
