"""Real evaluation-stack factor chart fixture over a seeded isolated store.

The real POST path evaluates a materialized ETF close expression against the
same canonical ETF prices and calendar. A catalog-only factor exercises the
missing materialization response.
"""

from __future__ import annotations

import importlib
import os
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path

import polars as pl
from apps.backend.tests.fixtures.lake_v2_seed import (
    register_fixture_instrument,
    write_fixture_dataset,
)
from ditto_application.processes.materialization.orchestrator import (
    DerivedMaterializationOrchestrator,
)
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.fresh_runtime import create_fresh_runtime
from ditto_data.models.metadata import InstrumentRegistration
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.materialization.contracts import DerivedMaterializationRequest
from ditto_features.materialization.models import (
    DerivedRunMode,
    DerivedRunTrigger,
)
from ditto_features.models.derived import DerivedSpecRecord, DerivedVersionRecord
from ditto_features.services.derived_catalog_service import DerivedCatalogService
from ditto_kernel.strategy import ExecutionPolicy

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("factor series fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("factor series fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "DITTO_WORKSTATION_SQLITE_PATH": str(_state / "workstation/workstation.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

FACTOR_ID = "fx-momentum-20"
EMPTY_FACTOR_ID = "fx-empty-window"
START_DATE = "2026-01-05"
END_DATE = "2026-04-24"

# 20 只 ETF × 80 个交易日：横截面广度支撑 5 分位与秩相关。
N_INSTRUMENTS = 20
INSTRUMENT_IDS = [2_010_000 + index for index in range(N_INSTRUMENTS)]
TRADING_DAYS: list[date] = []
_cursor = date(2026, 1, 5)
while len(TRADING_DAYS) < 80:
    if _cursor.weekday() < 5:
        TRADING_DAYS.append(_cursor)
    _cursor += timedelta(days=1)


def _close_path(instrument_index: int) -> list[float]:
    """确定性价格路径：日收益与因子秩同向（因子有预测力），叠加小幅确定性噪声."""
    closes: list[float] = []
    base = 3.0 + instrument_index * 0.25
    for day_index in range(len(TRADING_DAYS)):
        noise = 0.0004 * ((day_index * 7 + instrument_index * 3) % 5 - 2)
        drift = 0.0012 * (instrument_index - N_INSTRUMENTS / 2) / 10 + noise
        previous = closes[-1] if closes else base
        closes.append(round(previous * (1 + drift), 4))
    return closes


def _bars_frame(instrument_index: int, instrument_id: int) -> pl.DataFrame:
    closes = _close_path(instrument_index)
    rows = []
    previous_close = closes[0]
    for day, close in zip(TRADING_DAYS, closes, strict=True):
        rows.append(
            {
                "instrument_id": instrument_id,
                "trade_date": day.isoformat(),
                "open": round(previous_close, 4),
                "high": round(max(previous_close, close) * 1.004, 4),
                "low": round(min(previous_close, close) * 0.996, 4),
                "close": close,
                "pre_close": previous_close,
                "volume": 500_000 + instrument_index * 1_000,
                "amount": round(close * 500_000, 2),
                "turnover_rate": 0.4,
            },
        )
        previous_close = close
    return pl.DataFrame(rows)


def _seed_empty_factor(catalog: DerivedCatalogService) -> None:
    spec = DerivedSpecRecord(
        derived_id=EMPTY_FACTOR_ID,
        version=1,
        role="factor",
        materialization_profile="series",
        spec_hash="f" * 64,
        spec_json={
            "factor_id": EMPTY_FACTOR_ID,
            "description": "fixture momentum-like rank factor",
        },
        created_at="2026-04-25T00:00:00Z",
    )
    catalog.save_spec(spec)
    catalog.save_version(
        DerivedVersionRecord(
            derived_id=EMPTY_FACTOR_ID,
            version=1,
            status="published",
            engine_version="fixture-v1",
            is_online=False,
            is_primary=True,
            created_at="2026-04-25T00:00:00Z",
            updated_at=None,
        ),
    )


def _seed_factor_spec(catalog: DerivedCatalogService) -> None:
    spec = DerivedSpec(
        id=FACTOR_ID,
        version=1,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression="etf.close",
        execution_policy=ExecutionPolicy(adj_type="none"),
    )
    catalog.save_spec(
        DerivedSpecRecord(
            derived_id=FACTOR_ID,
            version=1,
            role="factor",
            materialization_profile="SERIES",
            spec_hash="f" * 64,
            spec_json=asdict(spec),
            created_at="2026-04-25T00:00:00Z",
        )
    )
    catalog.save_version(
        DerivedVersionRecord(
            derived_id=FACTOR_ID,
            version=1,
            status="published",
            engine_version="expr-v3",
            is_online=False,
            is_primary=True,
            created_at="2026-04-25T00:00:00Z",
            updated_at=None,
        )
    )


def _seed() -> None:
    create_fresh_runtime(_state)
    for iid in INSTRUMENT_IDS:
        ticker = f"{iid % 1_000_000:06d}"
        register_fixture_instrument(
            _state,
            iid,
            InstrumentRegistration(
                source_ticker=f"{ticker}.SH",
                ticker=ticker,
                name=f"ETF-{ticker}-因子验收",
                exchange="SSE",
                asset_class="etf",
                list_date="2020-01-01",
            ),
        )
    bars = pl.concat(
        [_bars_frame(index, iid) for index, iid in enumerate(INSTRUMENT_IDS)]
    ).with_columns(pl.col("trade_date").str.to_date())
    calendar = pl.DataFrame(
        {"trade_date": pl.date_range(TRADING_DAYS[0], TRADING_DAYS[-1], eager=True)}
    ).with_columns(
        pl.col("trade_date").dt.weekday().le(5).cast(pl.Int64).alias("is_open")
    )
    write_fixture_dataset(_state, "calendar", calendar)
    write_fixture_dataset(_state, "etf_daily", bars)
    version_id = write_fixture_dataset(
        _state,
        "fund_adj",
        bars.select("instrument_id", "trade_date", pl.lit(1.0).alias("adj_factor")),
    )

    container = make_app_container()
    try:
        catalog = container.get(DerivedCatalogService)
        _seed_empty_factor(catalog)
        _seed_factor_spec(catalog)
        orchestrator = container.get(DerivedMaterializationOrchestrator)
        orchestrator.materialize(
            DerivedMaterializationRequest(
                derived_id=FACTOR_ID,
                version=1,
                mode=DerivedRunMode.FULL,
                trigger=DerivedRunTrigger.MANUAL,
                request_start=START_DATE,
                request_end=END_DATE,
                source_snapshot_id=version_id,
            )
        )
    finally:
        container.close()


_seed()

app = importlib.import_module("ditto_apps.main").app
