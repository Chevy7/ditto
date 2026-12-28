"""SQLite persistence for StrategySpec, Screener v2 snapshots, and Wave 2 signals."""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol, cast

from ditto_platform.foundation import SQLiteClient, SQLitePool, json_dumps, json_loads
from ditto_platform.foundation.storage.sqlite_client import is_sqlite_int64

from ditto_strategy.specs._schema import (
    EOD_SIGNAL_PACKAGES_DDL,
    SCREENER_SAVED_RUNS_DDL,
    SCREENER_WATCHED_FILTERS_DDL,
    STRATEGY_SPECS_DDL,
)
from ditto_strategy.specs.lifecycle import (
    StrategyLifecycleError,
    activate_strategy,
    archive_strategy,
    clone_to_draft,
)
from ditto_strategy.specs.models import (
    AllocationMethodV3,
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    AssetClassV3,
    CombineMethodV3,
    ExecutionAssumptionsBlock,
    FilterOperator,
    ImpactModelV3,
    MacroRegimeFilterV3,
    PaperPriceModeV3,
    PriceModeV3,
    RebalanceFreqV3,
    RegimeExitBlock,
    ScreenerFilterRule,
    StandardizeMethodV3,
    StrategyLifecycleState,
    StrategySpec,
    StrategySpecValidationError,
    TrailingStopModeV3,
    UniverseMaskBlock,
    matches_spec_hash,
)
from ditto_strategy.specs.screener import (
    ScreenerCandidate,
    ScreenerRunSnapshot,
    ScreenerSpec,
    ScreenerTemporalContext,
)

__all__ = [
    "EodDataLineageSummary",
    "EodSignalItem",
    "EodSignalPackage",
    "EodSignalStorePort",
    "SQLiteEodSignalStore",
    "SQLiteScreenerStore",
    "SQLiteStrategySpecStore",
    "ScreenerStorePort",
    "StrategySpecStorePort",
    "deserialize_strategy_spec",
    "serialize_strategy_spec",
]

_STRATEGY_V3_SCHEMA = STRATEGY_SPECS_DDL
_SCREENER_WATCHED_FILTERS_SCHEMA = SCREENER_WATCHED_FILTERS_DDL
_SCREENER_SAVED_RUNS_SCHEMA = SCREENER_SAVED_RUNS_DDL
_SCREENER_V2_SCHEMA = SCREENER_WATCHED_FILTERS_DDL + SCREENER_SAVED_RUNS_DDL
_EOD_SIGNAL_V3_SCHEMA = EOD_SIGNAL_PACKAGES_DDL


@dataclass(frozen=True, slots=True)
class EodSignalItem:
    """One target position/order signal produced after Wave 2 close."""

    signal_id: str
    instrument_id: int
    ticker: str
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


type SourceAuthorityTier = Literal[
    "statutory_exchange", "official_macro", "vendor_modeled"
]


@dataclass(frozen=True, slots=True)
class EodDataLineageSummary:
    """AST-scoped data credibility and provenance snapshot attached to a signal."""

    aligned_business_date: date | None
    max_lake_generation_id: int
    referenced_dataset_count: int
    authority_tiers: tuple[SourceAuthorityTier, ...] = ()
    emergency_provenance_datasets: tuple[str, ...] = ()
    emergency_provenance_sources: tuple[str, ...] = ()
    degraded_datasets: tuple[str, ...] = ()
    has_core_degradation: bool = False
    macro_carry_forward_days: int | None = None


@dataclass(frozen=True, slots=True)
class EodSignalPackage:
    """One deterministic Wave 2 EOD signal package for an Active StrategySpec."""

    package_id: str
    strategy_id: str
    strategy_version: int
    strategy_name: str
    signal_date: date
    intended_trade_date: date
    spec_hash: str
    created_at: datetime
    items: tuple[EodSignalItem, ...]
    regime_active: bool = True
    regime_note: str = ""
    degraded_datasets: tuple[str, ...] = ()
    data_provenance: tuple[tuple[str, str], ...] = ()
    dataset_generations: tuple[tuple[str, int], ...] = ()
    data_lineage_summary: EodDataLineageSummary | None = None


def _serialize_spec(spec: StrategySpec) -> str:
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
    return json_dumps(payload, sort_keys=True)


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
        exclude_non_standard_audit=bool(data.get("exclude_non_standard_audit", False)),
        exclude_face_value_delisting_risk=bool(
            data.get("exclude_face_value_delisting_risk", False)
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
    raw_rules = cast(list[dict[str, object]], data.get("filter_rules", []))
    filter_rules = tuple(
        ScreenerFilterRule(
            column=str(r["column"]),
            operator=cast(FilterOperator, str(r["operator"])),
            threshold=float(cast(float | int, r["threshold"])),
            label=str(r.get("label", "")),
        )
        for r in raw_rules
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
        filter_rules=filter_rules,
    )


def _deserialize_regime_ratios(
    reg: dict[str, object],
) -> tuple[float | None, float | None]:
    if "breadth_min_ratio" in reg:
        raw_breadth = reg.get("breadth_min_ratio")
        breadth_min_ratio = (
            float(cast(float | int, raw_breadth)) if raw_breadth is not None else None
        )
    else:
        legacy_breadth = reg.get("breadth_min_pct")
        breadth_min_ratio = (
            round(float(cast(float | int, legacy_breadth)) / 100.0, 10)
            if legacy_breadth is not None
            else None
        )
    raw_stop = (
        reg.get("trailing_stop_rate")
        if "trailing_stop_rate" in reg
        else reg.get("trailing_stop_pct")
    )
    trailing_stop_rate = (
        float(cast(float | int, raw_stop)) if raw_stop is not None else None
    )
    return breadth_min_ratio, trailing_stop_rate


def serialize_strategy_spec(spec: StrategySpec) -> str:
    """Serialize one 5-block StrategySpec into deterministic canonical JSON."""
    return _serialize_spec(spec)


def deserialize_strategy_spec(payload_json: str) -> StrategySpec:
    """Deserialize one 5-block StrategySpec from canonical JSON."""
    return _deserialize_spec(payload_json)


def _deserialize_spec(
    payload_json: str, *, indexed: Mapping[str, object] | None = None
) -> StrategySpec:
    data = cast(dict[str, object], json_loads(payload_json))
    # Compare indexed fields before legacy defaults or ID trimming can make
    # a damaged row look like a different valid strategy.
    if indexed is not None and (
        not isinstance(data, dict)
        or not data.get("spec_hash")
        or type(data.get("version")) is not int
        or type(data.get("auto_follow_paper")) is not bool
        or any(
            data.get(key) != value
            for key, value in indexed.items()
            if key != "payload_json"
        )
    ):
        raise StrategyLifecycleError("策略记录与其索引不一致。请核对后再保存。")
    reg = cast(dict[str, object], data.get("regime", {}))
    alloc = cast(dict[str, object], data.get("allocation", {}))
    exe = cast(dict[str, object], data.get("execution", {}))
    breadth_min_ratio, trailing_stop_rate = _deserialize_regime_ratios(reg)
    spec = StrategySpec(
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
            breadth_min_ratio=breadth_min_ratio,
            trailing_stop_rate=trailing_stop_rate,
            april_small_cap_empty=bool(reg.get("april_small_cap_empty", False)),
            benchmark_ma_window=(
                int(cast(int, reg["benchmark_ma_window"]))
                if reg.get("benchmark_ma_window") is not None
                else None
            ),
            trailing_stop_mode=cast(
                TrailingStopModeV3, str(reg.get("trailing_stop_mode", "none"))
            ),
            trailing_stop_value=(
                float(cast(float | int, reg["trailing_stop_value"]))
                if reg.get("trailing_stop_value") is not None
                else None
            ),
            target_vol_annual=(
                float(cast(float | int, reg["target_vol_annual"]))
                if reg.get("target_vol_annual") is not None
                else None
            ),
            defensive_asset_instrument_id=(
                int(cast(int, reg["defensive_asset_instrument_id"]))
                if reg.get("defensive_asset_instrument_id") is not None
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
            turnover_penalty_lambda=(
                float(cast(float | int, alloc["turnover_penalty_lambda"]))
                if alloc.get("turnover_penalty_lambda") is not None
                else None
            ),
            max_industry_weight=(
                float(cast(float | int, alloc["max_industry_weight"]))
                if alloc.get("max_industry_weight") is not None
                else None
            ),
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
    if indexed is not None and spec.strategy_id != indexed["strategy_id"]:
        raise StrategyLifecycleError("策略标识与记录不一致。请核对后再操作。")
    stored_hash = str(data.get("spec_hash", ""))
    if stored_hash and not matches_spec_hash(spec, stored_hash):
        raise StrategySpecValidationError(
            f"persisted StrategySpec hash mismatch for {spec.strategy_id}"
        )
    return spec


class StrategySpecStorePort(Protocol):
    """Protocol port for versioned 5-block StrategySpec persistence."""

    def save(self, spec: StrategySpec) -> StrategySpec:
        """Persist one StrategySpec version."""
        ...

    def create_draft(self, spec: StrategySpec) -> StrategySpec:
        """Atomically create a new Draft strategy."""
        ...

    def update_draft(
        self, spec: StrategySpec, *, expected: StrategySpec | None = None
    ) -> StrategySpec:
        """Replace the latest draft only while its source still matches."""
        ...

    def activate_version(
        self,
        strategy_id: str,
        *,
        now: datetime,
        expected_revision: tuple[int, str] | None = None,
        auto_follow_paper: bool | None = None,
        paper_price_mode: PaperPriceModeV3 | None = None,
    ) -> StrategySpec | None:
        """Atomically activate latest Draft and archive prior active versions."""
        ...

    def archive_strategy(
        self,
        strategy_id: str,
        *,
        now: datetime,
    ) -> StrategySpec | None:
        """Atomically archive latest version and any remaining active versions."""
        ...

    def clone_latest(
        self,
        strategy_id: str,
        *,
        now: datetime,
        new_strategy_id: str | None = None,
        new_name: str | None = None,
    ) -> StrategySpec | None:
        """Atomically clone latest version into a new sequential Draft."""
        ...

    def get(
        self, strategy_id: str, *, version: int | None = None
    ) -> StrategySpec | None:
        """Read latest or exact StrategySpec version."""
        ...

    def get_active(self, strategy_id: str) -> StrategySpec | None:
        """Read the Active StrategySpec version for ``strategy_id``, if any."""
        ...

    def get_version(self, strategy_id: str, version: int) -> StrategySpec | None:
        """Read one exact StrategySpec version."""
        ...

    def get_by_spec_hash(self, strategy_id: str, spec_hash: str) -> StrategySpec | None:
        """Read the StrategySpec version matching ``(strategy_id, spec_hash)``."""
        ...

    def list_versions(self, strategy_id: str) -> tuple[StrategySpec, ...]:
        """List all versions for one strategy newest first."""
        ...

    def list_latest(
        self, *, state: StrategyLifecycleState | None = None
    ) -> tuple[StrategySpec, ...]:
        """List latest version of each strategy optionally filtered by state."""
        ...

    def list_active(self) -> tuple[StrategySpec, ...]:
        """List all Active strategy versions deterministically."""
        ...

    def next_version(self, strategy_id: str) -> int:
        """Return next sequential version integer for ``strategy_id``."""
        ...


class ScreenerStorePort(Protocol):
    """Protocol port for Screener v2 watched filters and saved snapshots."""

    def upsert_watched_filter(
        self,
        spec: ScreenerSpec,
        *,
        updated_at: datetime,
        enabled: bool = True,
    ) -> ScreenerSpec:
        """Create or update a daily watched screener."""
        ...

    def list_watched_filters(
        self, *, enabled_only: bool = True
    ) -> tuple[ScreenerSpec, ...]:
        """List watched screeners deterministically."""
        ...

    def save_run(self, snapshot: ScreenerRunSnapshot) -> ScreenerRunSnapshot:
        """Persist one Screener v2 snapshot idempotently."""
        ...

    def get_run(
        self,
        screener_id: str,
        *,
        spec_hash: str,
        trade_date: date,
        as_of_phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
    ) -> ScreenerRunSnapshot | None:
        """Read one exact saved screener snapshot."""
        ...

    def get_latest_prior_same_spec_run(
        self,
        screener_id: str,
        *,
        spec_hash: str,
        before_date: date,
        as_of_phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
    ) -> ScreenerRunSnapshot | None:
        """Read latest prior snapshot strictly before ``before_date``."""
        ...

    def list_recent_prior_same_spec_runs(
        self,
        screener_id: str,
        *,
        spec_hash: str,
        before_date: date,
        as_of_phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
        limit: int = 30,
    ) -> tuple[ScreenerRunSnapshot, ...]:
        """List recent prior snapshots strictly before ``before_date`` newest first."""
        ...

    def list_runs_on_or_before(
        self,
        trade_date: date,
        *,
        as_of_phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
        limit: int = 20,
    ) -> tuple[ScreenerRunSnapshot, ...]:
        """List latest saved runs across screeners on or before ``trade_date``."""
        ...


class EodSignalStorePort(Protocol):
    """Protocol port for persisted Wave 2 EodSignalPackage records."""

    def save_package(self, package: EodSignalPackage) -> EodSignalPackage:
        """Persist one Wave 2 EodSignalPackage."""
        ...

    def previous_package_date(
        self, before: date, *, strategy_id: str | None = None
    ) -> date | None:
        """Latest signal day strictly before the cutoff, including empty packages."""
        ...

    def list_by_date(
        self,
        signal_date: date,
        *,
        strategy_id: str | None = None,
    ) -> tuple[EodSignalPackage, ...]:
        """List all signal packages generated on ``signal_date``."""
        ...

    def latest_for_strategy(
        self,
        strategy_id: str,
        *,
        on_or_before: date | None = None,
    ) -> EodSignalPackage | None:
        """Read latest signal package for a strategy on or before cutoff."""
        ...

    def list_for_strategy_range(
        self,
        strategy_id: str,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[EodSignalPackage, ...]:
        """List signal packages for a strategy in ascending ``signal_date`` order."""
        ...


def _spec_from_row(row: Mapping[str, object]) -> StrategySpec:
    """All persisted reads use the row identity, including inside writes."""
    try:
        return _deserialize_spec(str(row["payload_json"]), indexed=row)
    except (
        StrategySpecValidationError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        OverflowError,
    ) as exc:
        raise StrategyLifecycleError("策略记录校验失败。请核对后再操作。") from exc


_INSERT_SPEC = """
INSERT INTO strategy_spec (
    strategy_id, version, state, spec_hash, auto_follow_paper,
    paper_price_mode, created_at, updated_at, payload_json
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
_UPSERT_SPEC = (
    _INSERT_SPEC
    + """
ON CONFLICT(strategy_id, version) DO UPDATE SET
    state = excluded.state,
    spec_hash = excluded.spec_hash,
    auto_follow_paper = excluded.auto_follow_paper,
    paper_price_mode = excluded.paper_price_mode,
    updated_at = excluded.updated_at,
    payload_json = excluded.payload_json
"""
)


def _spec_parameters(spec: StrategySpec) -> tuple[str | int, ...]:
    return (
        spec.strategy_id,
        spec.version,
        spec.state,
        spec.spec_hash,
        int(spec.auto_follow_paper),
        spec.paper_price_mode,
        spec.created_at.isoformat(),
        spec.updated_at.isoformat(),
        _serialize_spec(spec),
    )


class SQLiteStrategySpecStore:
    """SQLite store for 5-block StrategySpec versions and 3-state governance."""

    def __init__(self, pool: SQLitePool) -> None:
        self._client = SQLiteClient(pool)

    def init_schema(self) -> None:
        """Create strategy_spec table and indexes."""
        self._client.executescript(_STRATEGY_V3_SCHEMA)
        self._client.commit()

    @contextmanager
    def _immediate_tx(self) -> Generator[None]:
        conn = self._client.conn
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()

    def _upsert_row(self, spec: StrategySpec) -> None:
        self._client.execute(_UPSERT_SPEC, _spec_parameters(spec))

    def _insert_draft(self, spec: StrategySpec, *, is_new_strategy: bool) -> None:
        """Check the final model ID in the caller's transaction."""
        if (
            is_new_strategy
            and self._client.fetchone(
                "SELECT 1 FROM strategy_spec WHERE strategy_id = ? LIMIT 1",
                (spec.strategy_id,),
            )
            is not None
        ):
            raise StrategyLifecycleError(
                f"strategy_id already exists: {spec.strategy_id}"
            )
        if not is_sqlite_int64(spec.version):
            raise StrategyLifecycleError("策略版本号超出可用范围。")
        inserted = self._client.execute(
            _INSERT_SPEC + " ON CONFLICT(strategy_id, version) DO NOTHING",
            _spec_parameters(spec),
        )
        if inserted.rowcount != 1:
            raise StrategyLifecycleError("目标策略版本已存在。请核对后再操作。")

    def save(self, spec: StrategySpec) -> StrategySpec:
        """Insert or update a strategy spec version."""
        self._upsert_row(spec)
        self._client.commit()
        return spec

    def create_draft(self, spec: StrategySpec) -> StrategySpec:
        """Atomically insert a brand-new draft strategy without overwriting."""
        if spec.state != "draft":
            raise StrategyLifecycleError("create_draft requires state='draft'")
        with self._immediate_tx():
            self._insert_draft(spec, is_new_strategy=True)
        return spec

    def update_draft(
        self, spec: StrategySpec, *, expected: StrategySpec | None = None
    ) -> StrategySpec:
        """Check the version and source in the same write transaction as the edit."""
        if spec.state != "draft":
            raise StrategyLifecycleError("update_draft requires state='draft'")
        with self._immediate_tx():
            current = self.get(spec.strategy_id)
            if current is None:
                raise StrategyLifecycleError(
                    f"strategy version not found: {spec.strategy_id}@v{spec.version}"
                )
            if current.state != "draft":
                raise StrategyLifecycleError(
                    f"cannot update {current.state} strategy "
                    + f"{spec.strategy_id}@v{spec.version}; clone to draft first"
                )
            if current.version != spec.version or (
                expected is not None and current != expected
            ):
                raise StrategyLifecycleError("保存前草稿已变化。请重新读取后核对。")
            self._upsert_row(spec)
        return spec

    def activate_version(
        self,
        strategy_id: str,
        *,
        now: datetime,
        expected_revision: tuple[int, str] | None = None,
        auto_follow_paper: bool | None = None,
        paper_price_mode: PaperPriceModeV3 | None = None,
    ) -> StrategySpec | None:
        """Atomically activate latest version and archive any prior active version."""
        with self._immediate_tx():
            current = self.get(strategy_id)
            if current is None:
                return None
            if expected_revision is not None and current.revision != expected_revision:
                raise StrategyLifecycleError("激活前草稿已变化。请重新读取后核对。")
            activated = activate_strategy(
                current,
                now=now,
                auto_follow_paper=auto_follow_paper,
                paper_price_mode=paper_price_mode,
            )
            prior_actives = self._client.fetchall(
                """
                SELECT * FROM strategy_spec
                WHERE strategy_id = ? AND state = 'active' AND version != ?
                """,
                (strategy_id, activated.version),
            )
            for active_row in prior_actives:
                prior_spec = _spec_from_row(active_row)
                self._upsert_row(archive_strategy(prior_spec, now=now))
            self._upsert_row(activated)
        return activated

    def archive_strategy(
        self,
        strategy_id: str,
        *,
        now: datetime,
    ) -> StrategySpec | None:
        """Atomically archive latest version AND any prior active versions."""
        with self._immediate_tx():
            current = self.get(strategy_id)
            if current is None:
                return None
            archived = archive_strategy(current, now=now)
            self._upsert_row(archived)
            other_actives = self._client.fetchall(
                """
                SELECT * FROM strategy_spec
                WHERE strategy_id = ? AND state = 'active' AND version != ?
                """,
                (strategy_id, archived.version),
            )
            for active_row in other_actives:
                prior_spec = _spec_from_row(active_row)
                self._upsert_row(archive_strategy(prior_spec, now=now))
        return archived

    def delete_draft_strategy(self, strategy_id: str) -> bool:
        """Delete a draft-only strategy; refuse if any version was active/archived."""
        with self._immediate_tx():
            rows = self._client.fetchall(
                "SELECT * FROM strategy_spec WHERE strategy_id = ?",
                (strategy_id,),
            )
            if not rows:
                return False
            states = {_spec_from_row(row).state for row in rows}
            non_draft = states - {"draft"}
            if non_draft:
                raise StrategyLifecycleError(
                    f"cannot delete non-draft strategy {strategy_id} "
                    f"(states={sorted(non_draft)}); archive it instead"
                )
            self._client.execute(
                "DELETE FROM strategy_spec WHERE strategy_id = ?",
                (strategy_id,),
            )
        return True

    def clone_latest(
        self,
        strategy_id: str,
        *,
        now: datetime,
        new_strategy_id: str | None = None,
        new_name: str | None = None,
    ) -> StrategySpec | None:
        """Atomically clone latest version into a brand-new sequential draft."""
        with self._immediate_tx():
            current = self.get(strategy_id)
            if current is None:
                return None
            cloned = clone_to_draft(
                current,
                now=now,
                new_strategy_id=new_strategy_id,
                new_name=new_name,
            )
            self._insert_draft(cloned, is_new_strategy=new_strategy_id is not None)
        return cloned

    def get(
        self, strategy_id: str, *, version: int | None = None
    ) -> StrategySpec | None:
        """Fetch latest or exact version of ``strategy_id``."""
        if version is None:
            row = self._client.fetchone(
                """
                SELECT * FROM strategy_spec
                WHERE strategy_id = ?
                ORDER BY version DESC LIMIT 1
                """,
                (strategy_id,),
            )
        else:
            if version < 1 or not is_sqlite_int64(version):
                return None
            row = self._client.fetchone(
                """
                SELECT * FROM strategy_spec
                WHERE strategy_id = ? AND version = ?
                """,
                (strategy_id, version),
            )
        return _spec_from_row(row) if row is not None else None

    def get_active(self, strategy_id: str) -> StrategySpec | None:
        """Fetch the Active version of ``strategy_id`` (never an unactivated Draft)."""
        row = self._client.fetchone(
            """
            SELECT * FROM strategy_spec
            WHERE strategy_id = ? AND state = 'active'
            ORDER BY version DESC LIMIT 1
            """,
            (strategy_id,),
        )
        return _spec_from_row(row) if row is not None else None

    def get_version(self, strategy_id: str, version: int) -> StrategySpec | None:
        """Fetch one exact StrategySpec version."""
        return self.get(strategy_id, version=version)

    def get_by_spec_hash(self, strategy_id: str, spec_hash: str) -> StrategySpec | None:
        """Fetch the StrategySpec version matching canonical or legacy ``spec_hash``."""
        if not spec_hash:
            return None
        row = self._client.fetchone(
            """
            SELECT * FROM strategy_spec
            WHERE strategy_id = ? AND spec_hash = ?
            ORDER BY version DESC LIMIT 1
            """,
            (strategy_id, spec_hash),
        )
        if row is not None:
            return _spec_from_row(row)
        for candidate in self.list_versions(strategy_id):
            if matches_spec_hash(candidate, spec_hash):
                return candidate
        return None

    def list_versions(self, strategy_id: str) -> tuple[StrategySpec, ...]:
        """List all versions of one strategy ordered newest first."""
        rows = self._client.fetchall(
            """
            SELECT * FROM strategy_spec
            WHERE strategy_id = ?
            ORDER BY version DESC
            """,
            (strategy_id,),
        )
        return tuple(_spec_from_row(r) for r in rows)

    def list_latest(
        self,
        *,
        state: StrategyLifecycleState | None = None,
    ) -> tuple[StrategySpec, ...]:
        """List the latest version of every strategy, optionally filtered by state."""
        rows = self._client.fetchall(
            """
            SELECT s.*
            FROM strategy_spec s
            INNER JOIN (
                SELECT strategy_id, MAX(version) AS max_ver
                FROM strategy_spec
                GROUP BY strategy_id
            ) latest
              ON s.strategy_id = latest.strategy_id AND s.version = latest.max_ver
            WHERE (? IS NULL OR s.state = ?)
            ORDER BY s.updated_at DESC, s.strategy_id ASC
            """,
            (state, state),
        )
        return tuple(_spec_from_row(r) for r in rows)

    def list_active(self) -> tuple[StrategySpec, ...]:
        """List all Active strategy versions (ordered deterministically)."""
        rows = self._client.fetchall(
            """
            SELECT * FROM strategy_spec
            WHERE state = 'active'
            ORDER BY strategy_id ASC, version DESC
            """
        )
        return tuple(_spec_from_row(r) for r in rows)

    def next_version(self, strategy_id: str) -> int:
        """Return next sequential version number for ``strategy_id``."""
        row = self._client.fetchone(
            "SELECT MAX(version) AS max_v FROM strategy_spec WHERE strategy_id = ?",
            (strategy_id,),
        )
        if row is None or row["max_v"] is None:
            return 1
        return int(row["max_v"]) + 1


class SQLiteScreenerStore:
    """SQLite store for watched Screener v2 definitions and daily post-close runs."""

    def __init__(
        self,
        pool: SQLitePool,
        *,
        filters_pool: SQLitePool | None = None,
    ) -> None:
        self._client = SQLiteClient(pool)
        self._filters_client = (
            SQLiteClient(filters_pool) if filters_pool is not None else self._client
        )

    def init_schema(self) -> None:
        """Create screener_watched_filter and screener_saved_run tables."""
        self._filters_client.executescript(_SCREENER_WATCHED_FILTERS_SCHEMA)
        self._filters_client.commit()
        self._client.executescript(_SCREENER_SAVED_RUNS_SCHEMA)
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
        self._filters_client.execute(
            """
            INSERT INTO screener_watched_filter (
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
                json_dumps(payload, sort_keys=True),
            ),
        )
        self._filters_client.commit()
        return spec

    def get_watched_filter(self, screener_id: str) -> ScreenerSpec | None:
        """Read one watched screener definition."""
        row = self._filters_client.fetchone(
            "SELECT payload_json FROM screener_watched_filter WHERE screener_id = ?",
            (screener_id,),
        )
        return (
            _deserialize_screener(str(row["payload_json"])) if row is not None else None
        )

    def delete_watched_filter(self, screener_id: str) -> bool:
        """Delete one watched screener definition by id."""
        cur = self._filters_client.execute(
            "DELETE FROM screener_watched_filter WHERE screener_id = ?",
            (screener_id,),
        )
        self._filters_client.commit()
        return cur.rowcount > 0

    def list_watched_filters(
        self, *, enabled_only: bool = True
    ) -> tuple[ScreenerSpec, ...]:
        """List watched screeners in deterministic id order."""
        if enabled_only:
            rows = self._filters_client.fetchall(
                """
                SELECT payload_json FROM screener_watched_filter
                WHERE enabled = 1
                ORDER BY screener_id ASC
                """
            )
        else:
            rows = self._filters_client.fetchall(
                """
                SELECT payload_json FROM screener_watched_filter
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
            "entry_rank_threshold": snapshot.entry_rank_threshold,
            "exit_rank_threshold": snapshot.exit_rank_threshold,
            "temporal_context": (
                {
                    "observation_date": (
                        snapshot.temporal_context.observation_date.isoformat()
                    ),
                    "basis_close_date": (
                        snapshot.temporal_context.basis_close_date.isoformat()
                    ),
                    "earliest_executable_date": (
                        snapshot.temporal_context.earliest_executable_date.isoformat()
                    ),
                }
                if snapshot.temporal_context is not None
                else None
            ),
            "candidates": [
                {
                    "instrument_id": c.instrument_id,
                    "ticker": c.ticker,
                    "name": c.name,
                    "rank": c.rank,
                    "score": c.score,
                    "hit_value": c.hit_value,
                    "threshold": c.threshold,
                    "metric_label": c.metric_label,
                    "is_tradable": c.is_tradable,
                    "close": c.close,
                    "sparkline_10d": list(c.sparkline_10d),
                    "prev_rank": c.prev_rank,
                    "stay_days": c.stay_days,
                    "entry_rank_threshold": c.entry_rank_threshold,
                    "exit_rank_threshold": c.exit_rank_threshold,
                }
                for c in snapshot.candidates
            ],
        }
        self._client.execute(
            """
            INSERT INTO screener_saved_run (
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
                json_dumps(payload, sort_keys=True),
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
            SELECT payload_json FROM screener_saved_run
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
            SELECT payload_json FROM screener_saved_run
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

    def list_recent_prior_same_spec_runs(
        self,
        screener_id: str,
        *,
        spec_hash: str,
        before_date: date,
        as_of_phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
        limit: int = 30,
    ) -> tuple[ScreenerRunSnapshot, ...]:
        """List recent prior runs strictly before ``before_date`` newest first."""
        rows = self._client.fetchall(
            """
            SELECT payload_json FROM screener_saved_run
            WHERE screener_id = ? AND spec_hash = ? AND trade_date < ?
              AND as_of_phase = ?
            ORDER BY trade_date DESC
            LIMIT ?
            """,
            (
                screener_id,
                spec_hash,
                before_date.isoformat(),
                as_of_phase,
                max(1, limit),
            ),
        )
        return tuple(_deserialize_screener_run(str(r["payload_json"])) for r in rows)

    def list_runs_on_or_before(
        self,
        trade_date: date,
        *,
        as_of_phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
        limit: int = 20,
    ) -> tuple[ScreenerRunSnapshot, ...]:
        """List latest saved runs across screeners on or before ``trade_date``."""
        rows = self._client.fetchall(
            """
            SELECT payload_json FROM screener_saved_run
            WHERE trade_date <= ? AND as_of_phase = ?
            ORDER BY trade_date DESC, created_at DESC
            LIMIT ?
            """,
            (trade_date.isoformat(), as_of_phase, max(1, limit)),
        )
        return tuple(_deserialize_screener_run(str(r["payload_json"])) for r in rows)


def _deserialize_screener(payload_json: str) -> ScreenerSpec:
    data = cast(dict[str, object], json_loads(payload_json))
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
    data = cast(dict[str, object], json_loads(payload_json))
    raw_cands = cast(list[dict[str, object]], data.get("candidates", []))
    candidates = tuple(
        ScreenerCandidate(
            instrument_id=int(cast(int, c["instrument_id"])),
            ticker=str(c.get("ticker") or c["ts_code"]),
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
            prev_rank=(
                int(cast(int, c["prev_rank"]))
                if c.get("prev_rank") is not None
                else None
            ),
            stay_days=int(cast(int, c.get("stay_days", 1))),
            entry_rank_threshold=(
                int(cast(int, c["entry_rank_threshold"]))
                if c.get("entry_rank_threshold") is not None
                else None
            ),
            exit_rank_threshold=(
                int(cast(int, c["exit_rank_threshold"]))
                if c.get("exit_rank_threshold") is not None
                else None
            ),
        )
        for c in raw_cands
    )
    raw_ctx = data.get("temporal_context")
    temporal_context: ScreenerTemporalContext | None = None
    if isinstance(raw_ctx, dict):
        ctx_d = cast(dict[str, object], raw_ctx)
        temporal_context = ScreenerTemporalContext(
            observation_date=date.fromisoformat(str(ctx_d["observation_date"])),
            basis_close_date=date.fromisoformat(str(ctx_d["basis_close_date"])),
            earliest_executable_date=date.fromisoformat(
                str(ctx_d["earliest_executable_date"])
            ),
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
        entry_rank_threshold=(
            int(cast(int, data["entry_rank_threshold"]))
            if data.get("entry_rank_threshold") is not None
            else None
        ),
        exit_rank_threshold=(
            int(cast(int, data["exit_rank_threshold"]))
            if data.get("exit_rank_threshold") is not None
            else None
        ),
        temporal_context=temporal_context,
    )


class SQLiteEodSignalStore:
    """SQLite persistence for Wave 2 Active-strategy EOD signal packages."""

    def __init__(self, pool: SQLitePool) -> None:
        self._client = SQLiteClient(pool)

    def init_schema(self) -> None:
        """Create eod_signal_package table and indexes."""
        self._client.executescript(_EOD_SIGNAL_V3_SCHEMA)
        self._client.commit()

    def save_package(self, package: EodSignalPackage) -> EodSignalPackage:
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
            "degraded_datasets": list(package.degraded_datasets),
            "data_provenance": dict(package.data_provenance),
            "dataset_generations": dict(package.dataset_generations),
            "data_lineage_summary": (
                {
                    "aligned_business_date": (
                        package.data_lineage_summary.aligned_business_date.isoformat()
                        if package.data_lineage_summary.aligned_business_date
                        is not None
                        else None
                    ),
                    "max_lake_generation_id": (
                        package.data_lineage_summary.max_lake_generation_id
                    ),
                    "referenced_dataset_count": (
                        package.data_lineage_summary.referenced_dataset_count
                    ),
                    "authority_tiers": list(
                        package.data_lineage_summary.authority_tiers
                    ),
                    "emergency_provenance_datasets": list(
                        package.data_lineage_summary.emergency_provenance_datasets
                    ),
                    "emergency_provenance_sources": list(
                        package.data_lineage_summary.emergency_provenance_sources
                    ),
                    "degraded_datasets": list(
                        package.data_lineage_summary.degraded_datasets
                    ),
                    "has_core_degradation": (
                        package.data_lineage_summary.has_core_degradation
                    ),
                    "macro_carry_forward_days": (
                        package.data_lineage_summary.macro_carry_forward_days
                    ),
                }
                if package.data_lineage_summary is not None
                else None
            ),
            "items": [
                {
                    "signal_id": i.signal_id,
                    "instrument_id": i.instrument_id,
                    "ticker": i.ticker,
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
            INSERT INTO eod_signal_package (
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
                json_dumps(payload, sort_keys=True),
            ),
        )
        self._client.commit()
        return package

    def previous_package_date(
        self, before: date, *, strategy_id: str | None = None
    ) -> date | None:
        """Read only the day, then let list_by_date load every package on that day."""
        row = self._client.fetchone(
            """SELECT signal_date FROM eod_signal_package
               WHERE signal_date < ? AND (? IS NULL OR strategy_id = ?)
               ORDER BY signal_date DESC LIMIT 1""",
            (before.isoformat(), strategy_id, strategy_id),
        )
        if row is None:
            return None
        value = row["signal_date"]
        if not isinstance(value, str):
            raise StrategySpecValidationError("invalid stored signal date")
        try:
            parsed = date.fromisoformat(value)
        except ValueError as exc:
            raise StrategySpecValidationError("invalid stored signal date") from exc
        if parsed.isoformat() != value:
            raise StrategySpecValidationError("expected canonical stored signal date")
        return parsed

    def list_by_date(
        self,
        signal_date: date,
        *,
        strategy_id: str | None = None,
    ) -> tuple[EodSignalPackage, ...]:
        """List all persisted EOD signal packages for ``signal_date``."""
        rows = self._client.fetchall(
            """
            SELECT payload_json FROM eod_signal_package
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
    ) -> EodSignalPackage | None:
        """Read latest EOD signal package for ``strategy_id`` on or before cutoff."""
        if on_or_before is None:
            row = self._client.fetchone(
                """
                SELECT payload_json FROM eod_signal_package
                WHERE strategy_id = ?
                ORDER BY signal_date DESC, strategy_version DESC LIMIT 1
                """,
                (strategy_id,),
            )
        else:
            row = self._client.fetchone(
                """
                SELECT payload_json FROM eod_signal_package
                WHERE strategy_id = ? AND signal_date <= ?
                ORDER BY signal_date DESC, strategy_version DESC LIMIT 1
                """,
                (strategy_id, on_or_before.isoformat()),
            )
        return (
            _deserialize_eod_pkg(str(row["payload_json"])) if row is not None else None
        )

    def list_for_strategy_range(
        self,
        strategy_id: str,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[EodSignalPackage, ...]:
        """List latest-version EOD signal packages per date within date bounds."""
        start_s = start_date.isoformat() if start_date is not None else None
        end_s = end_date.isoformat() if end_date is not None else None
        rows = self._client.fetchall(
            """
            SELECT signal_date, payload_json FROM eod_signal_package
            WHERE strategy_id = ?
              AND (? IS NULL OR signal_date >= ?)
              AND (? IS NULL OR signal_date <= ?)
            ORDER BY signal_date ASC, strategy_version DESC
            """,
            (strategy_id, start_s, start_s, end_s, end_s),
        )
        seen_dates: set[str] = set()
        out: list[EodSignalPackage] = []
        for row in rows:
            s_day = str(row["signal_date"])
            if s_day in seen_dates:
                continue
            seen_dates.add(s_day)
            out.append(_deserialize_eod_pkg(str(row["payload_json"])))
        return tuple(out)


def _deserialize_eod_pkg(payload_json: str) -> EodSignalPackage:
    data = cast(dict[str, object], json_loads(payload_json))
    raw_items = cast(list[dict[str, object]], data.get("items", []))
    items = tuple(
        EodSignalItem(
            signal_id=str(i["signal_id"]),
            instrument_id=int(cast(int, i["instrument_id"])),
            ticker=str(i.get("ticker") or i["ts_code"]),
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
    return EodSignalPackage(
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
        degraded_datasets=tuple(
            str(ds) for ds in cast(list[object], data.get("degraded_datasets", ()))
        ),
        data_provenance=tuple(
            sorted(
                (str(k), str(v))
                for k, v in cast(
                    dict[object, object], data.get("data_provenance", {})
                ).items()
            )
        ),
        dataset_generations=tuple(
            sorted(
                (str(k), int(cast(int, v)))
                for k, v in cast(
                    dict[object, object], data.get("dataset_generations", {})
                ).items()
            )
        ),
        data_lineage_summary=_deserialize_eod_lineage_summary(
            data.get("data_lineage_summary")
        ),
    )


def _deserialize_eod_lineage_summary(raw: object) -> EodDataLineageSummary | None:
    if not isinstance(raw, dict):
        return None
    raw_d = cast(dict[str, object], raw)
    raw_date = raw_d.get("aligned_business_date")
    aligned_date = (
        date.fromisoformat(str(raw_date))
        if isinstance(raw_date, str) and raw_date
        else None
    )
    raw_macro_lag = raw_d.get("macro_carry_forward_days")
    macro_lag = int(cast(int, raw_macro_lag)) if raw_macro_lag is not None else None
    return EodDataLineageSummary(
        aligned_business_date=aligned_date,
        max_lake_generation_id=int(cast(int, raw_d.get("max_lake_generation_id", 0))),
        referenced_dataset_count=int(
            cast(int, raw_d.get("referenced_dataset_count", 0))
        ),
        authority_tiers=tuple(
            cast(SourceAuthorityTier, str(tier))
            for tier in cast(list[object], raw_d.get("authority_tiers", ()))
        ),
        emergency_provenance_datasets=tuple(
            str(ds)
            for ds in cast(list[object], raw_d.get("emergency_provenance_datasets", ()))
        ),
        emergency_provenance_sources=tuple(
            str(src)
            for src in cast(list[object], raw_d.get("emergency_provenance_sources", ()))
        ),
        degraded_datasets=tuple(
            str(ds) for ds in cast(list[object], raw_d.get("degraded_datasets", ()))
        ),
        has_core_degradation=bool(raw_d.get("has_core_degradation", False)),
        macro_carry_forward_days=macro_lag,
    )
