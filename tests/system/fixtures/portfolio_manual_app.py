"""Production app over an isolated MANUAL ledger for the account journey.

Seeds one pre-existing MANUAL account (cash only, no positions) so the
workspace entry selector has a real discoverable object, and exposes a
one-shot injected failure so the journey can prove a mid-way opening-cash
write failure never duplicates the account on retry. No market data is
seeded: the journey establishes facts through opening cash only.
"""

from __future__ import annotations

import importlib
import os
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from fastapi.responses import JSONResponse

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("portfolio manual fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("portfolio manual fixture requires isolated /tmp state")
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
from ditto_execution.storage.sqlite.account_journal import (  # noqa: E402
    SqliteAccountEventJournal,
)
from ditto_portfolio.account_ledger import (  # noqa: E402
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)

EXISTING_ACCOUNT_ID = "manual-existing-769"
EXISTING_ACCOUNT_NAME = "存量实际账户"
OPENING_DATE = date(2026, 6, 1)
OPENING_CASH = Decimal("250000")
RECORDED_AT = datetime(2026, 6, 2, tzinfo=UTC)
# 固定读取口径：期初事件之后、旅程当日之前的任一日皆可。
AS_OF = "2026-06-30"


def _seed() -> dict[str, str]:
    create_fresh_runtime(_state)
    trading = _state / "trading" / "trading.sqlite"
    with SqliteAccountEventJournal(str(trading)) as journal:
        journal.create_account(
            AccountDefinition(
                account_id=EXISTING_ACCOUNT_ID,
                kind=AccountKind.MANUAL,
                name=EXISTING_ACCOUNT_NAME,
                opened_at=RECORDED_AT,
            )
        )
        account = journal.get_account(EXISTING_ACCOUNT_ID)
        if account is None:
            raise RuntimeError("portfolio manual fixture failed to seed account")
        journal.append(
            create_account_event(
                account=account,
                draft=AccountEventDraft(
                    event_type=AccountEventType.OPENING_CASH,
                    event_id="manual-769-existing-opening",
                    trade_date=OPENING_DATE.isoformat(),
                    settlement_date=OPENING_DATE.isoformat(),
                    recorded_at=RECORDED_AT,
                    idempotency_key=f"{EXISTING_ACCOUNT_ID}:opening-cash:v1",
                    actor="user:fixture",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=None,
                    quantity=Decimal("0"),
                    price=Decimal("0"),
                    gross_amount=OPENING_CASH,
                ),
            )
        )
    return {
        "existing_account_id": EXISTING_ACCOUNT_ID,
        "existing_account_name": EXISTING_ACCOUNT_NAME,
        "as_of": AS_OF,
    }


_identity = _seed()
app = importlib.import_module("ditto_apps.main").app

_failure_armed = {"active": False}
# 冲正专用一次性失败（票 773）：证明同一冲正草稿重试复用同一幂等键。
_reversal_failure_armed = {"active": False}


@app.middleware("http")
async def _one_shot_opening_failure(request, call_next):
    """Serve exactly one injected 500 on an armed manual write path."""
    path = request.url.path
    if (
        _failure_armed["active"]
        and request.method == "POST"
        and path.startswith("/api/v1/manual/accounts/")
        and path.endswith("/events")
    ):
        _failure_armed["active"] = False
        # Echo the browser origin so the injected failure stays a plain HTTP
        # 500 instead of degrading into a CORS console error.
        return JSONResponse(
            {"detail": "fixture injected opening write failure"},
            status_code=500,
            headers={"Access-Control-Allow-Origin": request.headers.get("origin", "*")},
        )
    if (
        _reversal_failure_armed["active"]
        and request.method == "POST"
        and path.startswith("/api/v1/manual/accounts/")
        and path.endswith("/reversals")
    ):
        _reversal_failure_armed["active"] = False
        return JSONResponse(
            {"detail": "fixture injected reversal write failure"},
            status_code=500,
            headers={"Access-Control-Allow-Origin": request.headers.get("origin", "*")},
        )
    return await call_next(request)


@app.post("/system-fixture/portfolio-manual/arm-opening-failure")
async def arm_opening_failure() -> dict[str, bool]:
    """Arm the next manual event POST to fail once."""
    _failure_armed["active"] = True
    return {"armed": True}


@app.post("/system-fixture/portfolio-manual/arm-reversal-failure")
async def arm_reversal_failure() -> dict[str, bool]:
    """Arm the next manual reversal POST to fail once."""
    _reversal_failure_armed["active"] = True
    return {"armed": True}


@app.get("/system-fixture/portfolio-manual")
async def fixture_identity() -> dict[str, str]:
    """Expose only fixed test identities; requests use production routes."""
    return _identity
