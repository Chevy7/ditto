"""Production ETF/Paper app over isolated Lake v2 recorded evidence."""

from __future__ import annotations

import importlib
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
from apps.backend.tests.fixtures.lake_v2_seed import (
    lake_version_id,
    register_fixture_instrument,
    write_fixture_dataset,
)
from ditto_application.commands.paper_account import (
    CreatePaperAccountCommand,
    CreatePaperAccountHandler,
)
from ditto_apps.registry.fresh_runtime import create_fresh_runtime
from ditto_data.models.metadata import InstrumentRegistration
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("ETF Paper fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("ETF Paper fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "SQLITE_PATH": str(_state / "metadata/metadata.sqlite"),
        "DITTO_TRADING_SQLITE_PATH": str(_state / "trading/trading.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

SIGNAL = date(2026, 9, 1)
TRADE = date(2026, 9, 2)
SIGNAL_VISIBLE = datetime(2026, 9, 1, 8, tzinfo=UTC)
EXECUTION_VISIBLE = datetime(2026, 9, 3, 7, tzinfo=UTC)
ETF_ID = 2_000_101
BLOCKED_ID = 2_000_102
ACCOUNT_ID = "etf-paper-browser"
_SOURCE = "recorded"
_SIGNAL_REFERENCE = "snapshot:recorded:etf-paper-signal"
_EXECUTION_REFERENCE = "snapshot:recorded:etf-paper-execution"
_RULES: dict[str, tuple[str, str]] = {
    "asset_class": ("etf", "text"),
    "trading_currency": ("CNY", "text"),
    "lot_size": ("100", "count"),
    "tick_size": ("0.001", "price"),
    "settlement_cycle": ("1", "days"),
    "price_limit_pct": ("0.1", "ratio"),
    "commission_rate": ("0.0003", "ratio"),
    "min_commission": ("5", "currency"),
    "stamp_duty_rate": ("0", "ratio"),
    "transfer_fee_rate": ("0", "ratio"),
}


def _reference_frame(
    *,
    snapshot_id: str,
    day: date,
    published_at: datetime,
) -> pl.DataFrame:
    rows: list[dict[str, object]] = []
    pub_iso = published_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    day_iso = day.isoformat()
    for instrument, restriction, tracking in (
        (ETF_ID, "none", "000300.SH"),
        (BLOCKED_ID, "suspended", "000300.SH"),
    ):
        field_values: dict[str, tuple[str, str]] = {
            "tracking_index": (tracking, "index"),
            "trading_restriction": (restriction, "text"),
            "price_close": ("10" if day == SIGNAL else "10.1", "CNY"),
            **_RULES,
        }
        for field, (value, unit) in field_values.items():
            rows.append(
                {
                    "instrument_id": instrument,
                    "field": field,
                    "value": value,
                    "unit": unit,
                    "observed_on": day_iso,
                    "published_at": pub_iso,
                    "effective_from": day_iso,
                    "effective_to": None,
                    "source": _SOURCE,
                    "source_snapshot_id": snapshot_id,
                }
            )
    return pl.DataFrame(
        rows,
        schema={
            "instrument_id": pl.Int64,
            "field": pl.String,
            "value": pl.String,
            "unit": pl.String,
            "observed_on": pl.String,
            "published_at": pl.String,
            "effective_from": pl.String,
            "effective_to": pl.String,
            "source": pl.String,
            "source_snapshot_id": pl.String,
        },
    )


def _seed() -> dict[str, str]:
    create_fresh_runtime(_state)
    for instrument, ticker, name in (
        (ETF_ID, "510300", "沪深300ETF-Paper验收"),
        (BLOCKED_ID, "510301", "受限ETF-Paper验收"),
    ):
        register_fixture_instrument(
            _state,
            instrument,
            InstrumentRegistration(
                source_ticker=f"{ticker}.SH",
                ticker=ticker,
                name=name,
                exchange="SSE",
                asset_class="etf",
                list_date="2020-01-01",
                source=_SOURCE,
            ),
            etf_category="equity",
            settlement_cycle=1,
            limit_pct=0.1,
        )

    review_day = datetime.now(UTC).date() + timedelta(days=2)
    write_fixture_dataset(
        _state,
        "calendar",
        pl.DataFrame(
            {
                "trade_date": [
                    "2026-09-01",
                    "2026-09-02",
                    "2026-09-03",
                    review_day.isoformat(),
                ],
                "is_open": [True, True, True, True],
            }
        ),
    )

    write_fixture_dataset(
        _state,
        "etf_reference",
        _reference_frame(
            snapshot_id=_SIGNAL_REFERENCE,
            day=SIGNAL,
            published_at=SIGNAL_VISIBLE,
        ),
    )
    write_fixture_dataset(
        _state,
        "etf_reference",
        _reference_frame(
            snapshot_id=_EXECUTION_REFERENCE,
            day=TRADE,
            published_at=EXECUTION_VISIBLE,
        ),
    )

    # Seed tradable Lake v2 bars for 510300.SH across signal, execution, and review
    # dates in a single committed generation so pinned Lake v2 generation checks
    # succeed while QueryClock strictly isolates each cutoff; 510301.SH is restricted
    # and carries no tradable market bar on the signal date.
    bars = pl.DataFrame(
        [
            {
                "source_ticker": "510300.SH",
                "trade_date": SIGNAL.isoformat(),
                "open": 10.0,
                "high": 10.2,
                "low": 9.9,
                "close": 10.0,
                "pre_close": 10.0,
                "volume": 1_000_000.0,
                "amount": 10_000_000.0,
                "source": _SOURCE,
            },
            {
                "source_ticker": "510300.SH",
                "trade_date": TRADE.isoformat(),
                "open": 10.0,
                "high": 10.2,
                "low": 9.9,
                "close": 10.1,
                "pre_close": 10.0,
                "volume": 1_000_000.0,
                "amount": 10_000_000.0,
                "source": _SOURCE,
            },
            {
                "source_ticker": "510300.SH",
                "trade_date": review_day.isoformat(),
                "open": 10.1,
                "high": 10.1,
                "low": 10.1,
                "close": 10.1,
                "pre_close": 10.1,
                "volume": 1_000_000.0,
                "amount": 10_100_000.0,
                "source": _SOURCE,
            },
        ]
    )
    current_version = write_fixture_dataset(_state, "etf_daily", bars)
    current_version = lake_version_id(_state, "etf_daily")

    with SqliteAccountEventJournal(str(_state / "trading/trading.sqlite")) as journal:
        CreatePaperAccountHandler(journal=journal, clock=lambda: SIGNAL_VISIBLE).handle(
            CreatePaperAccountCommand(
                account_id=ACCOUNT_ID,
                name="ETF Paper 浏览器验收",
                opened_at=SIGNAL_VISIBLE,
                trade_date=SIGNAL.isoformat(),
                initial_cash=Decimal("100000"),
                idempotency_key="etf-browser-opening",
            )
        )
    with SqliteAccountEventJournal(str(_state / "trading/trading.sqlite")) as journal:
        CreatePaperAccountHandler(journal=journal, clock=lambda: SIGNAL_VISIBLE).handle(
            CreatePaperAccountCommand(
                account_id="etf-composed-inputs",
                name="composed recorded test",
                opened_at=SIGNAL_VISIBLE,
                trade_date=SIGNAL.isoformat(),
                initial_cash=Decimal("100000"),
                idempotency_key="composed-opening",
            )
        )
    return {
        "signal_version": current_version,
        "execution_version": current_version,
        "review_version": current_version,
        "review_date": review_day.isoformat(),
        "signal_reference": _SIGNAL_REFERENCE,
        "execution_reference": _EXECUTION_REFERENCE,
        "market": current_version,
        "account_id": ACCOUNT_ID,
    }


_identity = _seed()
app = importlib.import_module("ditto_apps.main").app


@app.get("/system-fixture/etf-paper")
async def fixture_identity() -> dict[str, str]:
    """Expose only fixed test identities; requests use production routes."""
    return _identity


@app.get("/system-fixture/etf-paper/composed-rule-identity")
async def composed_rule_identity() -> dict[str, str | None]:
    """Inspect the persisted execution identity in this isolated test only."""
    with SqlitePaperSessionStore(str(_state / "trading/trading.sqlite")) as sessions:
        (record,) = sessions.list_executions("composed-session")
        return {
            "rule_snapshot_id": record.rule_snapshot_id,
            "rule_cutoff": record.rule_cutoff,
        }
