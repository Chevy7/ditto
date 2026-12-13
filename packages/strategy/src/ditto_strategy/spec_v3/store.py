"""SQLite persistence for StrategySpecV3, Screener v2 snapshots, and Wave 2 signals."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, cast

import orjson
from ditto_platform.foundation import SQLiteClient, SQLitePool

from ditto_strategy.spec_v3.models import (
    AllocationMethodV3,
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    AssetClassV3,
    CombineMethodV3,
    ExecutionAssumptionsBlock,
    ImpactModelV3,
    MacroRegimeFilterV3,
    PaperPriceModeV3,
    PriceModeV3,
    RebalanceFreqV3,
    RegimeExitBlock,
    StandardizeMethodV3,
    StrategyLifecycleState,
    StrategySpecV3,
    StrategySpecV3Error,
    UniverseMaskBlock,
)
from ditto_strategy.spec_v3.screener import (
    FilterOperator,
    ScreenerCandidate,
    ScreenerFilterRule,
    ScreenerRunSnapshot,
    ScreenerSpec,
)

__all__ = [
    "EodSignalItemV3",
    "EodSignalPackageV3",
    "SQLiteEodSignalV3Store",
    "SQLiteScreenerV2Store",
    "SQLiteStrategySpecV3Store",
]

_STRATEGY_V3_SCHEMA = """
CREATE TABLE IF NOT EXISTS strategy_specs_v3 (
    strategy_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('draft', 'active', 'archived')),
    spec_hash TEXT NOT NULL,
    auto_follow_paper INTEGER NOT NULL DEFAULT 0 CHECK (auto_follow_paper IN (0, 1)),
    paper_price_mode TEXT NOT NULL DEFAULT 'next_open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (strategy_id, version)
);

CREATE INDEX IF NOT EXISTS idx_strategy_specs_v3_state
    ON strategy_specs_v3 (state, updated_at DESC);
"""

_SCREENER_V2_SCHEMA = """
CREATE TABLE IF NOT EXISTS screener_watched_filters (
    screener_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS screener_saved_runs (
    run_id TEXT PRIMARY KEY,
    screener_id TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    as_of_phase TEXT NOT NULL CHECK (as_of_phase IN ('PRE_OPEN', 'POST_CLOSE')),
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE (screener_id, spec_hash, trade_date, as_of_phase)
);

CREATE INDEX IF NOT EXISTS idx_screener_saved_runs_lookup
    ON screener_saved_runs (screener_id, spec_hash, trade_date DESC);
"""

_EOD_SIGNAL_V3_SCHEMA = """
CREATE TABLE IF NOT EXISTS eod_signal_packages_v3 (
    package_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    strategy_version INTEGER NOT NULL,
    signal_date TEXT NOT NULL,
    intended_trade_date TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE (strategy_id, strategy_version, signal_date)
);

CREATE INDEX IF NOT EXISTS idx_eod_signal_packages_v3_date
    ON eod_signal_packages_v3 (signal_date DESC, strategy_id);
"""


@dataclass(frozen=True, slots=True)
class EodSignalItemV3:
    """One target position/order signal produced after Wave 2 close."""

    signal_id: str
    instrument_id: int
    ts_code: str
    name: str
    direction: Literal["buy", "sell", "hold"]
    target_weight: float
    score: float
    rank: int
    reference_price: float
    is_one_word_limit: bool = False
    is_suspended: bool = False
    has_recent_unlock_30d: bool = False
    industry: str = "Unclassified"


@dataclass(frozen=True, slots=True)
class EodSignalPackageV3:
    """One deterministic Wave 2 EOD signal package for an Active StrategySpecV3."""

    package_id: str
    strategy_id: str
    strategy_version: int
    strategy_name: str
    signal_date: date
    intended_trade_date: date
    spec_hash: str
    created_at: datetime
    items: tuple[EodSignalItemV3, ...]
    regime_active: bool = True
    regime_note: str = ""


def _serialize_spec(spec: StrategySpecV3) -> str:
    payload = {
        "strategy_id": spec.strategy_id,
        "version": spec.version,
        "name": spec.name,
        "description": spec.description,
        "state": spec.state,
        "parent_version": spec.parent_version,
        "parent_spec_hash": spec.parent_spec_hash,
        "auto_follow_paper": spec.auto_follow_paper,
        "paper_price_mode": spec.paper_price_mode,
        "source_screener_id": spec.source_screener_id,
        "created_at": spec.created_at.isoformat(),
        "updated_at": spec.updated_at.isoformat(),
        "universe": spec.universe.to_canonical_dict(),
        "alpha": spec.alpha.to_canonical_dict(),
        "regime": spec.regime.to_canonical_dict(),
        "allocation": spec.allocation.to_canonical_dict(),
        "execution": spec.execution.to_canonical_dict(),
        "spec_hash": spec.spec_hash,
    }
    return orjson.dumps(payload, option=orjson.OPT_SORT_KEYS).decode()


def _deserialize_universe(data: dict[str, object]) -> UniverseMaskBlock:
    raw_ids = data.get("instrument_ids")
    raw_boards = data.get("allowed_boards")
    return UniverseMaskBlock(
        asset_class=cast(AssetClassV3, str(data.get("asset_class", "stock"))),
        universe_id=(
            str(data["universe_id"]) if data.get("universe_id") is not None else None
        ),
        instrument_ids=(
            tuple(int(x) for x in cast(list[int], raw_ids))
            if isinstance(raw_ids, list)
            else None
        ),
        exclude_st=bool(data.get("exclude_st", True)),
        exclude_suspended=bool(data.get("exclude_suspended", True)),
        min_listing_days=int(cast(int, data.get("min_listing_days", 60))),
        exclude_one_word_limit=bool(data.get("exclude_one_word_limit", True)),
        allowed_boards=(
            tuple(str(b) for b in cast(list[str], raw_boards))
            if isinstance(raw_boards, list)
            else None
        ),
        min_adv_20d=float(cast(float | int, data.get("min_adv_20d", 0.0))),
        exclude_recent_unlock_30d=bool(data.get("exclude_recent_unlock_30d", False)),
        exclude_recent_holder_reduce_30d=bool(
            data.get("exclude_recent_holder_reduce_30d", False)
        ),
        exclude_recent_earnings_loss_30d=bool(
            data.get("exclude_recent_earnings_loss_30d", False)
        ),
        min_market_cap=(
            float(cast(float | int, data["min_market_cap"]))
            if data.get("min_market_cap") is not None
            else None
        ),
        max_market_cap=(
            float(cast(float | int, data["max_market_cap"]))
            if data.get("max_market_cap") is not None
            else None
        ),
    )


def _deserialize_alpha(data: dict[str, object]) -> AlphaRankingBlock:
    raw_factors = cast(list[dict[str, object]], data.get("factors", []))
    factors = tuple(
        AlphaFactorTerm(
            name=str(f["name"]),
            expression=str(f["expression"]),
            weight=float(cast(float | int, f.get("weight", 1.0))),
            direction=cast(Literal["desc", "asc"], str(f.get("direction", "desc"))),
        )
        for f in raw_factors
    )
    return AlphaRankingBlock(
        factors=factors,
        composite_expression=str(data.get("composite_expression", "")),
        combine_method=cast(
            CombineMethodV3, str(data.get("combine_method", "equal_weight"))
        ),
        holding_period=int(cast(int, data.get("holding_period", 5))),
        winsorize_mad=(
            float(cast(float | int, data["winsorize_mad"]))
            if data.get("winsorize_mad") is not None
            else None
        ),
        standardize=cast(StandardizeMethodV3, str(data.get("standardize", "zscore"))),
        neutralize_industry=bool(data.get("neutralize_industry", False)),
        neutralize_size=bool(data.get("neutralize_size", False)),
        top_k=int(cast(int, data.get("top_k", 20))),
    )


def _deserialize_spec(payload_json: str) -> StrategySpecV3:
    data = cast(dict[str, object], orjson.loads(payload_json))
    reg = cast(dict[str, object], data.get("regime", {}))
    alloc = cast(dict[str, object], data.get("allocation", {}))
    exe = cast(dict[str, object], data.get("execution", {}))
    spec = StrategySpecV3(
        strategy_id=str(data["strategy_id"]),
        version=int(cast(int, data["version"])),
        name=str(data["name"]),
        description=str(data.get("description", "")),
        universe=_deserialize_universe(cast(dict[str, object], data["universe"])),
        alpha=_deserialize_alpha(cast(dict[str, object], data["alpha"])),
        regime=RegimeExitBlock(
            macro_regime_filter=cast(
                MacroRegimeFilterV3, str(reg.get("macro_regime_filter", "none"))
            ),
            breadth_min_pct=(
                float(cast(float | int, reg["breadth_min_pct"]))
                if reg.get("breadth_min_pct") is not None
                else None
            ),
            trailing_stop_pct=(
                float(cast(float | int, reg["trailing_stop_pct"]))
                if reg.get("trailing_stop_pct") is not None
                else None
            ),
            april_small_cap_empty=bool(reg.get("april_small_cap_empty", False)),
            benchmark_ma_window=(
                int(cast(int, reg["benchmark_ma_window"]))
                if reg.get("benchmark_ma_window") is not None
                else None
            ),
        ),
        allocation=AllocationRebalanceBlock(
            allocation_method=cast(
                AllocationMethodV3, str(alloc.get("allocation_method", "equal_weight"))
            ),
            rebalance_freq=cast(
                RebalanceFreqV3, str(alloc.get("rebalance_freq", "weekly"))
            ),
            rebalance_interval_days=(
                int(cast(int, alloc["rebalance_interval_days"]))
                if alloc.get("rebalance_interval_days") is not None
                else None
            ),
            cash_target=float(cast(float | int, alloc.get("cash_target", 0.0))),
            max_single_weight=float(
                cast(float | int, alloc.get("max_single_weight", 0.25))
            ),
            min_weight=float(cast(float | int, alloc.get("min_weight", 0.0))),
            enter_rank=int(cast(int, alloc.get("enter_rank", 20))),
            exit_rank=int(cast(int, alloc.get("exit_rank", 30))),
        ),
        execution=ExecutionAssumptionsBlock(
            price_mode=cast(PriceModeV3, str(exe.get("price_mode", "next_open"))),
            commission_rate=float(
                cast(float | int, exe.get("commission_rate", 0.0003))
            ),
            stamp_duty_rate=float(
                cast(float | int, exe.get("stamp_duty_rate", 0.0005))
            ),
            transfer_fee_rate=float(
                cast(float | int, exe.get("transfer_fee_rate", 0.00001))
            ),
            base_slippage_bps=float(
                cast(float | int, exe.get("base_slippage_bps", 2.0))
            ),
            impact_model=cast(
                ImpactModelV3, str(exe.get("impact_model", "square_root"))
            ),
            impact_y=float(cast(float | int, exe.get("impact_y", 0.25))),
            max_adv_participation=float(
                cast(float | int, exe.get("max_adv_participation", 0.05))
            ),
        ),
        state=cast(StrategyLifecycleState, str(data.get("state", "draft"))),
        parent_version=(
            int(cast(int, data["parent_version"]))
            if data.get("parent_version") is not None
            else None
        ),
        parent_spec_hash=(
            str(data["parent_spec_hash"])
            if data.get("parent_spec_hash") is not None
            else None
        ),
        auto_follow_paper=bool(data.get("auto_follow_paper", False)),
        paper_price_mode=cast(
            PaperPriceModeV3, str(data.get("paper_price_mode", "next_open"))
        ),
        source_screener_id=(
            str(data["source_screener_id"])
            if data.get("source_screener_id") is not None
            else None
        ),
        created_at=datetime.fromisoformat(str(data["created_at"])),
        updated_at=datetime.fromisoformat(str(data["updated_at"])),
    )
    stored_hash = str(data.get("spec_hash", ""))
    if stored_hash and stored_hash != spec.spec_hash:
        raise StrategySpecV3Error(
            f"persisted StrategySpecV3 hash mismatch for {spec.strategy_id}"
        )
    return spec


class SQLiteStrategySpecV3Store:
    """SQLite store for 5-block StrategySpecV3 versions and 3-state governance."""

    def __init__(self, pool: SQLitePool) -> None:
        self._client = SQLiteClient(pool)

    def init_schema(self) -> None:
        """Create strategy_specs_v3 table and indexes."""
        self._client.executescript(_STRATEGY_V3_SCHEMA)
        self._client.commit()

    def save(self, spec: StrategySpecV3) -> StrategySpecV3:
        """Insert or update a strategy spec version."""
        self._client.execute(
            """
            INSERT INTO strategy_specs_v3 (
                strategy_id, version, state, spec_hash, auto_follow_paper,
                paper_price_mode, created_at, updated_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(strategy_id, version) DO UPDATE SET
                state = excluded.state,
                spec_hash = excluded.spec_hash,
                auto_follow_paper = excluded.auto_follow_paper,
                paper_price_mode = excluded.paper_price_mode,
                updated_at = excluded.updated_at,
                payload_json = excluded.payload_json
            """,
            (
                spec.strategy_id,
                spec.version,
                spec.state,
                spec.spec_hash,
                1 if spec.auto_follow_paper else 0,
                spec.paper_price_mode,
                spec.created_at.isoformat(),
                spec.updated_at.isoformat(),
                _serialize_spec(spec),
            ),
        )
        self._client.commit()
        return spec

    def get(
        self, strategy_id: str, *, version: int | None = None
    ) -> StrategySpecV3 | None:
        """Fetch latest or exact version of ``strategy_id``."""
        if version is None:
            row = self._client.fetchone(
                """
                SELECT payload_json FROM strategy_specs_v3
                WHERE strategy_id = ?
                ORDER BY version DESC LIMIT 1
                """,
                (strategy_id,),
            )
        else:
            row = self._client.fetchone(
                """
                SELECT payload_json FROM strategy_specs_v3
                WHERE strategy_id = ? AND version = ?
                """,
                (strategy_id, version),
            )
        return _deserialize_spec(str(row["payload_json"])) if row is not None else None

    def list_versions(self, strategy_id: str) -> tuple[StrategySpecV3, ...]:
        """List all versions of one strategy ordered newest first."""
        rows = self._client.fetchall(
            """
            SELECT payload_json FROM strategy_specs_v3
            WHERE strategy_id = ?
            ORDER BY version DESC
            """,
            (strategy_id,),
        )
        return tuple(_deserialize_spec(str(r["payload_json"])) for r in rows)

    def list_latest(
        self,
        *,
        state: StrategyLifecycleState | None = None,
    ) -> tuple[StrategySpecV3, ...]:
        """List the latest version of every strategy, optionally filtered by state."""
        rows = self._client.fetchall(
            """
            SELECT s.payload_json
            FROM strategy_specs_v3 s
            INNER JOIN (
                SELECT strategy_id, MAX(version) AS max_ver
                FROM strategy_specs_v3
                GROUP BY strategy_id
            ) latest
              ON s.strategy_id = latest.strategy_id AND s.version = latest.max_ver
            WHERE (? IS NULL OR s.state = ?)
            ORDER BY s.updated_at DESC, s.strategy_id ASC
            """,
            (state, state),
        )
        return tuple(_deserialize_spec(str(r["payload_json"])) for r in rows)

    def list_active(self) -> tuple[StrategySpecV3, ...]:
        """List all Active strategy versions (ordered deterministically)."""
        rows = self._client.fetchall(
            """
            SELECT payload_json FROM strategy_specs_v3
            WHERE state = 'active'
            ORDER BY strategy_id ASC, version DESC
            """
        )
        return tuple(_deserialize_spec(str(r["payload_json"])) for r in rows)

    def next_version(self, strategy_id: str) -> int:
        """Return next sequential version number for ``strategy_id``."""
        row = self._client.fetchone(
            "SELECT MAX(version) AS max_v FROM strategy_specs_v3 WHERE strategy_id = ?",
            (strategy_id,),
        )
        if row is None or row["max_v"] is None:
            return 1
        return int(row["max_v"]) + 1


class SQLiteScreenerV2Store:
    """SQLite store for watched Screener v2 definitions and daily post-close runs."""

    def __init__(self, pool: SQLitePool) -> None:
        self._client = SQLiteClient(pool)

    def init_schema(self) -> None:
        """Create screener_watched_filters and screener_saved_runs tables."""
        self._client.executescript(_SCREENER_V2_SCHEMA)
        self._client.commit()

    def upsert_watched_filter(
        self,
        spec: ScreenerSpec,
        *,
        updated_at: datetime,
        enabled: bool = True,
    ) -> ScreenerSpec:
        """Persist or update a watched screener definition."""
        payload = {
            "screener_id": spec.screener_id,
            "name": spec.name,
            "description": spec.description,
            "universe": spec.universe.to_canonical_dict(),
            "alpha": spec.alpha.to_canonical_dict(),
            "filter_rules": [r.to_canonical_dict() for r in spec.filter_rules],
        }
        self._client.execute(
            """
            INSERT INTO screener_watched_filters (
                screener_id, name, spec_hash, enabled, updated_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(screener_id) DO UPDATE SET
                name = excluded.name,
                spec_hash = excluded.spec_hash,
                enabled = excluded.enabled,
                updated_at = excluded.updated_at,
                payload_json = excluded.payload_json
            """,
            (
                spec.screener_id,
                spec.name,
                spec.spec_hash,
                1 if enabled else 0,
                updated_at.isoformat(),
                orjson.dumps(payload, option=orjson.OPT_SORT_KEYS).decode(),
            ),
        )
        self._client.commit()
        return spec

    def get_watched_filter(self, screener_id: str) -> ScreenerSpec | None:
        """Read one watched screener definition."""
        row = self._client.fetchone(
            "SELECT payload_json FROM screener_watched_filters WHERE screener_id = ?",
            (screener_id,),
        )
        return (
            _deserialize_screener(str(row["payload_json"])) if row is not None else None
        )

    def list_watched_filters(
        self, *, enabled_only: bool = True
    ) -> tuple[ScreenerSpec, ...]:
        """List watched screeners in deterministic id order."""
        if enabled_only:
            rows = self._client.fetchall(
                """
                SELECT payload_json FROM screener_watched_filters
                WHERE enabled = 1
                ORDER BY screener_id ASC
                """
            )
        else:
            rows = self._client.fetchall(
                """
                SELECT payload_json FROM screener_watched_filters
                ORDER BY screener_id ASC
                """
            )
        return tuple(_deserialize_screener(str(r["payload_json"])) for r in rows)

    def save_run(self, snapshot: ScreenerRunSnapshot) -> ScreenerRunSnapshot:
        """Persist a daily screener run snapshot (idempotent on key)."""
        payload = {
            "run_id": snapshot.run_id,
            "screener_id": snapshot.screener_id,
            "screener_name": snapshot.screener_name,
            "spec_hash": snapshot.spec_hash,
            "trade_date": snapshot.trade_date.isoformat(),
            "as_of_phase": snapshot.as_of_phase,
            "created_at": snapshot.created_at.isoformat(),
            "candidates": [
                {
                    "instrument_id": c.instrument_id,
                    "ts_code": c.ts_code,
                    "name": c.name,
                    "rank": c.rank,
                    "score": c.score,
                    "hit_value": c.hit_value,
                    "threshold": c.threshold,
                    "metric_label": c.metric_label,
                    "is_tradable": c.is_tradable,
                    "close": c.close,
                    "sparkline_10d": list(c.sparkline_10d),
                }
                for c in snapshot.candidates
            ],
        }
        self._client.execute(
            """
            INSERT INTO screener_saved_runs (
                run_id, screener_id, spec_hash, trade_date, as_of_phase,
                created_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(screener_id, spec_hash, trade_date, as_of_phase)
            DO UPDATE SET
                run_id = excluded.run_id,
                created_at = excluded.created_at,
                payload_json = excluded.payload_json
            """,
            (
                snapshot.run_id,
                snapshot.screener_id,
                snapshot.spec_hash,
                snapshot.trade_date.isoformat(),
                snapshot.as_of_phase,
                snapshot.created_at.isoformat(),
                orjson.dumps(payload, option=orjson.OPT_SORT_KEYS).decode(),
            ),
        )
        self._client.commit()
        return snapshot

    def get_run(
        self,
        screener_id: str,
        *,
        spec_hash: str,
        trade_date: date,
        as_of_phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
    ) -> ScreenerRunSnapshot | None:
        """Read exact screener run for ``(screener_id, spec_hash, trade_date)``."""
        row = self._client.fetchone(
            """
            SELECT payload_json FROM screener_saved_runs
            WHERE screener_id = ? AND spec_hash = ? AND trade_date = ?
              AND as_of_phase = ?
            """,
            (screener_id, spec_hash, trade_date.isoformat(), as_of_phase),
        )
        return (
            _deserialize_screener_run(str(row["payload_json"]))
            if row is not None
            else None
        )

    def get_latest_prior_same_spec_run(
        self,
        screener_id: str,
        *,
        spec_hash: str,
        before_date: date,
        as_of_phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
    ) -> ScreenerRunSnapshot | None:
        """Read latest prior run strictly before ``before_date`` with matching hash."""
        row = self._client.fetchone(
            """
            SELECT payload_json FROM screener_saved_runs
            WHERE screener_id = ? AND spec_hash = ? AND trade_date < ?
              AND as_of_phase = ?
            ORDER BY trade_date DESC LIMIT 1
            """,
            (screener_id, spec_hash, before_date.isoformat(), as_of_phase),
        )
        return (
            _deserialize_screener_run(str(row["payload_json"]))
            if row is not None
            else None
        )


def _deserialize_screener(payload_json: str) -> ScreenerSpec:
    data = cast(dict[str, object], orjson.loads(payload_json))
    raw_rules = cast(list[dict[str, object]], data.get("filter_rules", []))
    rules = tuple(
        ScreenerFilterRule(
            column=str(r["column"]),
            operator=cast(FilterOperator, str(r["operator"])),
            threshold=float(cast(float | int, r["threshold"])),
            label=str(r.get("label", "")),
        )
        for r in raw_rules
    )
    return ScreenerSpec(
        screener_id=str(data["screener_id"]),
        name=str(data["name"]),
        description=str(data.get("description", "")),
        universe=_deserialize_universe(cast(dict[str, object], data["universe"])),
        alpha=_deserialize_alpha(cast(dict[str, object], data["alpha"])),
        filter_rules=rules,
    )


def _deserialize_screener_run(payload_json: str) -> ScreenerRunSnapshot:
    data = cast(dict[str, object], orjson.loads(payload_json))
    raw_cands = cast(list[dict[str, object]], data.get("candidates", []))
    candidates = tuple(
        ScreenerCandidate(
            instrument_id=int(cast(int, c["instrument_id"])),
            ts_code=str(c["ts_code"]),
            name=str(c["name"]),
            rank=int(cast(int, c["rank"])),
            score=float(cast(float | int, c["score"])),
            hit_value=(
                float(cast(float | int, c["hit_value"]))
                if c.get("hit_value") is not None
                else None
            ),
            threshold=(
                float(cast(float | int, c["threshold"]))
                if c.get("threshold") is not None
                else None
            ),
            metric_label=str(c.get("metric_label", "")),
            is_tradable=bool(c.get("is_tradable", True)),
            close=(
                float(cast(float | int, c["close"]))
                if c.get("close") is not None
                else None
            ),
            sparkline_10d=tuple(
                float(x) for x in cast(list[float | int], c.get("sparkline_10d", []))
            ),
        )
        for c in raw_cands
    )
    return ScreenerRunSnapshot(
        run_id=str(data["run_id"]),
        screener_id=str(data["screener_id"]),
        screener_name=str(data["screener_name"]),
        spec_hash=str(data["spec_hash"]),
        trade_date=date.fromisoformat(str(data["trade_date"])),
        as_of_phase=cast(Literal["PRE_OPEN", "POST_CLOSE"], str(data["as_of_phase"])),
        candidates=candidates,
        created_at=datetime.fromisoformat(str(data["created_at"])),
    )


class SQLiteEodSignalV3Store:
    """SQLite persistence for Wave 2 Active-strategy EOD signal packages."""

    def __init__(self, pool: SQLitePool) -> None:
        self._client = SQLiteClient(pool)

    def init_schema(self) -> None:
        """Create eod_signal_packages_v3 table and indexes."""
        self._client.executescript(_EOD_SIGNAL_V3_SCHEMA)
        self._client.commit()

    def save_package(self, package: EodSignalPackageV3) -> EodSignalPackageV3:
        """Save or replace a deterministic EOD signal package."""
        payload = {
            "package_id": package.package_id,
            "strategy_id": package.strategy_id,
            "strategy_version": package.strategy_version,
            "strategy_name": package.strategy_name,
            "signal_date": package.signal_date.isoformat(),
            "intended_trade_date": package.intended_trade_date.isoformat(),
            "spec_hash": package.spec_hash,
            "created_at": package.created_at.isoformat(),
            "regime_active": package.regime_active,
            "regime_note": package.regime_note,
            "items": [
                {
                    "signal_id": i.signal_id,
                    "instrument_id": i.instrument_id,
                    "ts_code": i.ts_code,
                    "name": i.name,
                    "direction": i.direction,
                    "target_weight": i.target_weight,
                    "score": i.score,
                    "rank": i.rank,
                    "reference_price": i.reference_price,
                    "is_one_word_limit": i.is_one_word_limit,
                    "is_suspended": i.is_suspended,
                    "has_recent_unlock_30d": i.has_recent_unlock_30d,
                    "industry": i.industry,
                }
                for i in package.items
            ],
        }
        self._client.execute(
            """
            INSERT INTO eod_signal_packages_v3 (
                package_id, strategy_id, strategy_version, signal_date,
                intended_trade_date, spec_hash, created_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(strategy_id, strategy_version, signal_date)
            DO UPDATE SET
                package_id = excluded.package_id,
                intended_trade_date = excluded.intended_trade_date,
                spec_hash = excluded.spec_hash,
                created_at = excluded.created_at,
                payload_json = excluded.payload_json
            """,
            (
                package.package_id,
                package.strategy_id,
                package.strategy_version,
                package.signal_date.isoformat(),
                package.intended_trade_date.isoformat(),
                package.spec_hash,
                package.created_at.isoformat(),
                orjson.dumps(payload, option=orjson.OPT_SORT_KEYS).decode(),
            ),
        )
        self._client.commit()
        return package

    def list_by_date(
        self,
        signal_date: date,
        *,
        strategy_id: str | None = None,
    ) -> tuple[EodSignalPackageV3, ...]:
        """List all persisted EOD signal packages for ``signal_date``."""
        rows = self._client.fetchall(
            """
            SELECT payload_json FROM eod_signal_packages_v3
            WHERE signal_date = ?
              AND (? IS NULL OR strategy_id = ?)
            ORDER BY strategy_id ASC, strategy_version DESC
            """,
            (signal_date.isoformat(), strategy_id, strategy_id),
        )
        return tuple(_deserialize_eod_pkg(str(r["payload_json"])) for r in rows)

    def latest_for_strategy(
        self,
        strategy_id: str,
        *,
        on_or_before: date | None = None,
    ) -> EodSignalPackageV3 | None:
        """Read latest EOD signal package for ``strategy_id`` on or before cutoff."""
        if on_or_before is None:
            row = self._client.fetchone(
                """
                SELECT payload_json FROM eod_signal_packages_v3
                WHERE strategy_id = ?
                ORDER BY signal_date DESC, strategy_version DESC LIMIT 1
                """,
                (strategy_id,),
            )
        else:
            row = self._client.fetchone(
                """
                SELECT payload_json FROM eod_signal_packages_v3
                WHERE strategy_id = ? AND signal_date <= ?
                ORDER BY signal_date DESC, strategy_version DESC LIMIT 1
                """,
                (strategy_id, on_or_before.isoformat()),
            )
        return (
            _deserialize_eod_pkg(str(row["payload_json"])) if row is not None else None
        )


def _deserialize_eod_pkg(payload_json: str) -> EodSignalPackageV3:
    data = cast(dict[str, object], orjson.loads(payload_json))
    raw_items = cast(list[dict[str, object]], data.get("items", []))
    items = tuple(
        EodSignalItemV3(
            signal_id=str(i["signal_id"]),
            instrument_id=int(cast(int, i["instrument_id"])),
            ts_code=str(i["ts_code"]),
            name=str(i["name"]),
            direction=cast(Literal["buy", "sell", "hold"], str(i["direction"])),
            target_weight=float(cast(float | int, i["target_weight"])),
            score=float(cast(float | int, i["score"])),
            rank=int(cast(int, i["rank"])),
            reference_price=float(cast(float | int, i["reference_price"])),
            is_one_word_limit=bool(i.get("is_one_word_limit", False)),
            is_suspended=bool(i.get("is_suspended", False)),
            has_recent_unlock_30d=bool(i.get("has_recent_unlock_30d", False)),
            industry=str(i.get("industry", "Unclassified")),
        )
        for i in raw_items
    )
    return EodSignalPackageV3(
        package_id=str(data["package_id"]),
        strategy_id=str(data["strategy_id"]),
        strategy_version=int(cast(int, data["strategy_version"])),
        strategy_name=str(data["strategy_name"]),
        signal_date=date.fromisoformat(str(data["signal_date"])),
        intended_trade_date=date.fromisoformat(str(data["intended_trade_date"])),
        spec_hash=str(data["spec_hash"]),
        created_at=datetime.fromisoformat(str(data["created_at"])),
        items=items,
        regime_active=bool(data.get("regime_active", True)),
        regime_note=str(data.get("regime_note", "")),
    )
