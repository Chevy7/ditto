"""Read-only, side-effect-free Active strategy generation recompute diff (D5)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Final, Literal

from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    LakeCatalogStore,
)
from ditto_data.lake.lineage import (
    DataLineageSummary,
    build_dataset_lineage_summary,
    expand_dataset_hard_dependencies,
)
from ditto_features.panel.strategy_dependencies import (
    extract_strategy_ast_datasets,
)
from ditto_strategy.specs.models import StrategySpec, matches_spec_hash
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    EodSignalStorePort,
    StrategySpecStorePort,
)

from ditto_application.exceptions import AppNotFoundError
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2EodSignalAutomation,
)

__all__ = [
    "RECOMPUTE_SEMANTICS_NOTE",
    "REWEIGHT_MATERIAL_THRESHOLD",
    "ActiveStrategyGenerationDiffService",
    "ActiveStrategyGenerationDiffView",
    "GenerationDiffItem",
]

REWEIGHT_MATERIAL_THRESHOLD: Final[float] = 0.01
RECOMPUTE_SEMANTICS_NOTE: Final[str] = (
    "同决策时钟最新代际修正重算对照 "
    "(原快照仅保留信号记录与代际编号, 非旧分区原字节重放)"
)


@dataclass(frozen=True, slots=True)
class GenerationDiffItem:
    """One instrument delta between persisted EOD signal snapshot and recompute."""

    instrument_id: int
    ticker: str
    name: str
    industry: str
    original_weight: float
    recomputed_weight: float
    weight_delta: float
    original_direction: Literal["buy", "sell", "hold"] | None
    recomputed_direction: Literal["buy", "sell", "hold"] | None
    original_rank: int | None
    recomputed_rank: int | None


@dataclass(frozen=True, slots=True)
class _HoldingsDiffSummary:
    added: tuple[GenerationDiffItem, ...]
    removed: tuple[GenerationDiffItem, ...]
    reweighted: tuple[GenerationDiffItem, ...]
    max_abs_weight_delta: float
    original_item_count: int
    recomputed_item_count: int


@dataclass(frozen=True, slots=True)
class ActiveStrategyGenerationDiffView:
    """Side-effect-free diff comparing original EOD snapshot vs latest lake gen."""

    strategy_id: str
    strategy_name: str
    strategy_version: int
    original_package_id: str
    signal_date: date
    intended_trade_date: date
    clock_as_of_date: date
    clock_phase: Literal["PRE_OPEN", "POST_CLOSE"]
    recompute_semantics_note: str
    original_max_lake_generation_id: int
    current_max_lake_generation_id: int
    referenced_datasets: tuple[str, ...]
    changed_candidate_datasets: tuple[str, ...]
    added_items: tuple[GenerationDiffItem, ...]
    removed_items: tuple[GenerationDiffItem, ...]
    reweighted_items: tuple[GenerationDiffItem, ...]
    has_material_diff: bool
    max_abs_weight_delta: float
    original_item_count: int
    recomputed_item_count: int
    data_lineage_summary: DataLineageSummary


def _to_utc_datetime(raw: str | datetime) -> datetime | None:
    if isinstance(raw, datetime):
        dt = raw
    else:
        try:
            dt = datetime.fromisoformat(str(raw))
        except ValueError:
            return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class ActiveStrategyGenerationDiffService:
    """
    Re-evaluate an Active strategy at its persisted signal QueryClock.

    Runs strictly in memory against the latest lake generation without mutating
    signal packages or ledgers, and attributes candidate dataset changes inside
    the strategy's AST dependency domain (including transitive hard dependencies).
    """

    def __init__(
        self,
        *,
        strategy_store: StrategySpecStorePort,
        signal_store: EodSignalStorePort,
        catalog_store: LakeCatalogStore,
        wave2_automation: Wave2EodSignalAutomation,
    ) -> None:
        self._strategy_store = strategy_store
        self._signal_store = signal_store
        self._catalog_store = catalog_store
        self._wave2_automation = wave2_automation

    def compute_diff(
        self,
        strategy_id: str,
        *,
        signal_date: date | None = None,
    ) -> ActiveStrategyGenerationDiffView:
        """Compute read-only generation recompute diff for ``strategy_id``."""
        original_pkg = self._load_original_package(strategy_id, signal_date=signal_date)
        spec = self._resolve_spec(original_pkg)
        # Unified AST + transitive hard-dependency domain across all fields.
        req_datasets = expand_dataset_hard_dependencies(
            tuple(sorted(extract_strategy_ast_datasets(spec)))
        )

        # Snapshot watermarks BEFORE recompute to avoid stamping post-read gens.
        watermarks = {
            wm.dataset_key: wm for wm in self._catalog_store.list_watermarks()
        }

        # Pure in-memory recompute at original QueryClock(signal_date, POST_CLOSE),
        # applying the exact same read-only KillSwitch / concentration precheck.
        recomputed_pkg = self._wave2_automation.preview_signal_package(
            spec,
            signal_date=original_pkg.signal_date,
            apply_precheck=True,
            watermarks_override=watermarks,
        )

        lineage = build_dataset_lineage_summary(
            req_datasets,
            watermarks,
            as_of_date=original_pkg.signal_date,
            extra_degraded_datasets=recomputed_pkg.degraded_datasets,
            extra_provenance=recomputed_pkg.data_provenance,
        )

        changed_candidates, orig_max_gen, cur_max_gen = (
            self._detect_changed_datasets_in_ast_scope(
                original_pkg=original_pkg,
                req_datasets=req_datasets,
                watermarks=watermarks,
            )
        )

        diff = _diff_holdings(original_pkg.items, recomputed_pkg.items)

        return ActiveStrategyGenerationDiffView(
            strategy_id=original_pkg.strategy_id,
            strategy_name=original_pkg.strategy_name,
            strategy_version=original_pkg.strategy_version,
            original_package_id=original_pkg.package_id,
            signal_date=original_pkg.signal_date,
            intended_trade_date=original_pkg.intended_trade_date,
            clock_as_of_date=original_pkg.signal_date,
            clock_phase="POST_CLOSE",
            recompute_semantics_note=RECOMPUTE_SEMANTICS_NOTE,
            original_max_lake_generation_id=orig_max_gen,
            current_max_lake_generation_id=cur_max_gen,
            referenced_datasets=req_datasets,
            changed_candidate_datasets=changed_candidates,
            added_items=diff.added,
            removed_items=diff.removed,
            reweighted_items=diff.reweighted,
            has_material_diff=bool(diff.added or diff.removed or diff.reweighted),
            max_abs_weight_delta=diff.max_abs_weight_delta,
            original_item_count=diff.original_item_count,
            recomputed_item_count=diff.recomputed_item_count,
            data_lineage_summary=lineage,
        )

    def _load_original_package(
        self,
        strategy_id: str,
        *,
        signal_date: date | None,
    ) -> EodSignalPackage:
        if signal_date is not None:
            matches = self._signal_store.list_by_date(
                signal_date, strategy_id=strategy_id
            )
            pkg = matches[0] if matches else None
        else:
            pkg = self._signal_store.latest_for_strategy(strategy_id)
        if pkg is None:
            raise AppNotFoundError(
                f"no persisted EOD signal package found for strategy {strategy_id}",
                code="SIGNAL_PACKAGE_NOT_FOUND",
                strategy_id=strategy_id,
            )
        return pkg

    def _resolve_spec(self, pkg: EodSignalPackage) -> StrategySpec:
        """Fail closed unless the exact spec_hash/version of ``pkg`` is found."""
        spec = self._strategy_store.get_by_spec_hash(pkg.strategy_id, pkg.spec_hash)
        if spec is None:
            by_ver = self._strategy_store.get_version(
                pkg.strategy_id, pkg.strategy_version
            )
            if by_ver is not None and (
                not pkg.spec_hash or matches_spec_hash(by_ver, pkg.spec_hash)
            ):
                spec = by_ver
        if spec is None:
            raise AppNotFoundError(
                f"exact strategy spec version not found for {pkg.strategy_id}"
                f"@v{pkg.strategy_version}",
                code="STRATEGY_VERSION_NOT_FOUND",
                strategy_id=pkg.strategy_id,
            )
        return spec

    def _detect_changed_datasets_in_ast_scope(
        self,
        *,
        original_pkg: EodSignalPackage,
        req_datasets: tuple[str, ...],
        watermarks: Mapping[str, DatasetWatermarkRow],
    ) -> tuple[tuple[str, ...], int, int]:
        orig_gens = dict(original_pkg.dataset_generations)
        orig_max_gen = max(orig_gens.values(), default=0)
        if orig_max_gen == 0 and original_pkg.data_lineage_summary is not None:
            orig_max_gen = original_pkg.data_lineage_summary.max_lake_generation_id

        created_utc = _to_utc_datetime(original_pkg.created_at)
        changed: set[str] = set()
        cur_max_gen = 0

        for ds in req_datasets:
            wm = watermarks.get(ds)
            cur_gen = (
                wm.lake_generation_id
                if wm is not None
                else self._catalog_store.latest_generation_id(ds)
            )
            cur_max_gen = max(cur_max_gen, cur_gen)

            if ds in orig_gens:
                # Exact monotonic generation comparison is immune to clock skew.
                if cur_gen > orig_gens[ds]:
                    changed.add(ds)
                continue

            if orig_max_gen > 0 and cur_gen > orig_max_gen:
                changed.add(ds)
                continue
            if created_utc is not None and (
                self._catalog_store.has_generation_committed_after(
                    ds, committed_after=created_utc
                )
            ):
                changed.add(ds)
                continue

            if created_utc is not None:
                for drift in self._catalog_store.list_drift_logs(
                    dataset_key=ds, limit=20
                ):
                    drift_utc = _to_utc_datetime(drift.recorded_at)
                    if (
                        drift_utc is not None
                        and drift_utc > created_utc
                        and (
                            drift.business_date_min is None
                            or drift.business_date_min <= original_pkg.signal_date
                        )
                    ):
                        changed.add(ds)
                        break

        return tuple(sorted(changed)), orig_max_gen, cur_max_gen


def _diff_holdings(
    original_items: tuple[EodSignalItem, ...],
    recomputed_items: tuple[EodSignalItem, ...],
) -> _HoldingsDiffSummary:
    orig_by_id = {
        item.instrument_id: item for item in original_items if item.target_weight > 0.0
    }
    recomp_by_id = {
        item.instrument_id: item
        for item in recomputed_items
        if item.target_weight > 0.0
    }

    added: list[GenerationDiffItem] = []
    removed: list[GenerationDiffItem] = []
    reweighted: list[GenerationDiffItem] = []
    max_delta = 0.0

    for iid in sorted(set(orig_by_id) | set(recomp_by_id)):
        orig = orig_by_id.get(iid)
        recomp = recomp_by_id.get(iid)
        orig_w = float(orig.target_weight) if orig is not None else 0.0
        recomp_w = float(recomp.target_weight) if recomp is not None else 0.0
        delta = round(recomp_w - orig_w, 6)
        abs_delta = abs(delta)
        max_delta = max(max_delta, abs_delta)

        ref = recomp if recomp is not None else orig
        if ref is None:
            continue
        diff_item = GenerationDiffItem(
            instrument_id=iid,
            ticker=ref.ts_code,
            name=ref.name,
            industry=ref.industry,
            original_weight=round(orig_w, 6),
            recomputed_weight=round(recomp_w, 6),
            weight_delta=delta,
            original_direction=orig.direction if orig is not None else None,
            recomputed_direction=recomp.direction if recomp is not None else None,
            original_rank=orig.rank if orig is not None else None,
            recomputed_rank=recomp.rank if recomp is not None else None,
        )
        if orig is None and recomp is not None:
            added.append(diff_item)
        elif orig is not None and recomp is None:
            removed.append(diff_item)
        elif abs_delta > REWEIGHT_MATERIAL_THRESHOLD:
            reweighted.append(diff_item)

    added.sort(key=lambda item: (-item.recomputed_weight, item.instrument_id))
    removed.sort(key=lambda item: (-item.original_weight, item.instrument_id))
    reweighted.sort(key=lambda item: (-abs(item.weight_delta), item.instrument_id))
    return _HoldingsDiffSummary(
        added=tuple(added),
        removed=tuple(removed),
        reweighted=tuple(reweighted),
        max_abs_weight_delta=round(max_delta, 6),
        original_item_count=len(orig_by_id),
        recomputed_item_count=len(recomp_by_id),
    )
