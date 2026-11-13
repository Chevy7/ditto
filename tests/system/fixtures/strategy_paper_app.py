"""Production strategy/Paper app over an isolated governance seed.

The fixture installs only invisible, deterministic prerequisites: one strategy
with a draft v1 and a published/approved v2 (walked through the real
governance lifecycle), plus one PAPER account. Every authorization, handoff
and session read-back in the acceptance spec goes through the production
routes (票 775).
"""

from __future__ import annotations

import importlib
import os
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from ditto_application.commands.paper_account import (
    CreatePaperAccountCommand,
    CreatePaperAccountHandler,
)
from ditto_application.strategy_spec_deserialization import (
    canonical_spec_hash_for_record,
)
from ditto_apps.registry.fresh_runtime import create_fresh_runtime
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_platform.foundation import SQLitePool
from ditto_strategy.alpha.seeds import SEED_STRATEGY_SPECS
from ditto_strategy.governance.service import GovernanceService
from ditto_strategy.models import StrategySpecRecord
from ditto_strategy.storage.sqlite.strategy_governance_store import (
    SQLiteStrategyGovernanceStore,
)
from ditto_strategy.storage.sqlite.strategy_spec_store import SQLiteStrategySpecWriter

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("Strategy Paper fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("Strategy Paper fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "SQLITE_PATH": str(_state / "metadata/metadata.sqlite"),
        "DITTO_TRADING_SQLITE_PATH": str(_state / "trading/trading.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

STRATEGY_ID = "paper-handoff-strategy"
DRAFT_VERSION = 1
PUBLISHED_VERSION = 2
ACCOUNT_ID = "strategy-paper-browser"
TRADE = date(2026, 9, 2)
_BASE = datetime(2026, 9, 1, 8, tzinfo=UTC)


def _spec(strategy_id: str, version: int) -> StrategySpecRecord:
    seed = next(iter(SEED_STRATEGY_SPECS.values()))
    record = StrategySpecRecord(
        strategy_id=strategy_id,
        name=seed.name,
        spec_json=asdict(seed),
        tags=seed.tags,
        version=version,
        created_at=_BASE.isoformat(),
    )
    return replace(record, spec_hash=canonical_spec_hash_for_record(record))


def _seed() -> dict[str, object]:
    create_fresh_runtime(_state)
    pool = SQLitePool(str(_state / "metadata/metadata.sqlite"))
    try:
        SQLiteStrategySpecWriter(pool).init_schema()
        governance_store = SQLiteStrategyGovernanceStore(pool)
        governance_store.init_schema()
        governance = GovernanceService(governance_store)
        governance.create_draft(
            strategy_id=STRATEGY_ID,
            version=DRAFT_VERSION,
            spec_record=_spec(STRATEGY_ID, DRAFT_VERSION),
            created_at=_BASE.isoformat(),
        )
        governance.create_draft(
            strategy_id=STRATEGY_ID,
            version=PUBLISHED_VERSION,
            spec_record=_spec(STRATEGY_ID, PUBLISHED_VERSION),
            created_at=(_BASE + timedelta(milliseconds=1)).isoformat(),
        )
        # v2 walks the real lifecycle: submit → approve → publish (approved).
        steps = (
            _BASE + timedelta(milliseconds=2),
            _BASE + timedelta(milliseconds=3),
            _BASE + timedelta(milliseconds=4),
        )
        for at, decision in (
            (steps[0], "submit_review"),
            (steps[1], "approve"),
            (steps[2], "publish"),
        ):
            getattr(governance, decision)(
                STRATEGY_ID,
                PUBLISHED_VERSION,
                event_id=f"{STRATEGY_ID}:{PUBLISHED_VERSION}:{decision}:{at.isoformat()}",
                actor="fixture reviewer",
                reason="deterministic published version for acceptance",
                decided_at=at.isoformat(),
            )
    finally:
        pool.close_all()
    with SqliteAccountEventJournal(str(_state / "trading/trading.sqlite")) as journal:
        CreatePaperAccountHandler(journal=journal, clock=lambda: _BASE).handle(
            CreatePaperAccountCommand(
                account_id=ACCOUNT_ID,
                name="策略 Paper 浏览器验收",
                opened_at=_BASE,
                trade_date=TRADE.isoformat(),
                initial_cash=Decimal("100000"),
                idempotency_key="strategy-browser-opening",
            )
        )
    return {
        "strategy_id": STRATEGY_ID,
        "draft_version": DRAFT_VERSION,
        "published_version": PUBLISHED_VERSION,
        "account_id": ACCOUNT_ID,
        "intended_trade_date": TRADE.isoformat(),
    }


_identity = _seed()
app = importlib.import_module("ditto_apps.main").app


@app.get("/system-fixture/strategy-paper")
async def fixture_identity() -> dict[str, object]:
    """Expose only fixed test identities; requests use production routes."""
    return _identity
