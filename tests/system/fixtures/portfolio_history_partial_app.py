"""Production app and DI over the two-leg (no MANUAL account) journey fixture.

票 777：种子与 portfolio_history_app 相同，但不创建任何 MANUAL 账户，
浏览器旅程断言「缺第三类账本不阻止已有账户查看与比较」。只读。
"""

from __future__ import annotations

import hashlib
import importlib
import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from scripts.evidence.portfolio_history_comparison_live_fixture import seed

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("partial history fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("partial history fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "SQLITE_PATH": str(_state / "metadata/metadata.sqlite"),
        "DITTO_TRADING_SQLITE_PATH": str(_state / "trading/trading.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

from ditto_apps.registry.fresh_runtime import create_fresh_runtime  # noqa: E402

create_fresh_runtime(_state)
_identity = seed(_state, include_manual=False)

app = importlib.import_module("ditto_apps.main").app
_lifespan = app.router.lifespan_context


@asynccontextmanager
async def _wrapped_lifespan(application: FastAPI) -> AsyncIterator[None]:
    async with _lifespan(application):
        yield


app.router.lifespan_context = _wrapped_lifespan


@app.get("/system-fixture/portfolio-history-partial")
async def fixture_evidence() -> dict[str, object]:
    """Expose the two-leg journey identity and immutable business-row hashes."""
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
        "identity": jsonable_encoder(_identity),
        "business_hashes": business_hashes,
    }
