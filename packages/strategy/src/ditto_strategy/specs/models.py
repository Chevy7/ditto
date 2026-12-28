"""Unified 5-block StrategySpec v3 models with canonical SHA-256 hashing."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from hashlib import sha256
from math import isfinite
from typing import Literal, cast

from ditto_platform.foundation import json_dumps_bytes, legacy_orjson_compat_bytes

from ditto_strategy.errors import StrategySpecError

__all__ = [
    "DEFAULT_ALLOWED_BOARDS_V3",
    "AllocationMethodV3",
    "AllocationRebalanceBlock",
    "AlphaFactorTerm",
    "AlphaRankingBlock",
    "AssetClassV3",
    "CombineMethodV3",
    "ExecutionAssumptionsBlock",
    "FilterOperator",
    "ImpactModelV3",
    "MacroRegimeFilterV3",
    "PaperPriceModeV3",
    "PriceModeV3",
    "RebalanceFreqV3",
    "RegimeExitBlock",
    "ScreenerFilterRule",
    "StandardizeMethodV3",
    "StrategyDraftPatch",
    "StrategyLifecycleState",
    "StrategySpec",
    "StrategySpecValidationError",
    "TrailingStopModeV3",
    "UniverseMaskBlock",
    "compute_spec_hash",
    "matches_spec_hash",
]

type StrategyLifecycleState = Literal["draft", "active", "archived"]
type AssetClassV3 = Literal["stock", "etf"]
type CombineMethodV3 = Literal["equal_weight", "ic_weighted", "ic_ir_weighted"]
type StandardizeMethodV3 = Literal["zscore", "rank", "none"]
type MacroRegimeFilterV3 = Literal["none", "risk_on_only", "defensive_cash"]
type TrailingStopModeV3 = Literal["none", "hwm_pct", "atr_multiple"]
type AllocationMethodV3 = Literal[
    "equal_weight",
    "inverse_vol",
    "score_weight",
    "risk_parity",
    "cvxpy_turnover_penalized",
    "cvxpy_cvar",
    "cvxpy_risk_parity",
]
type RebalanceFreqV3 = Literal["daily", "weekly", "monthly"]
type PriceModeV3 = Literal["next_open", "next_vwap", "close"]
type PaperPriceModeV3 = Literal["next_open", "next_vwap"]
type ImpactModelV3 = Literal["none", "square_root"]
type FilterOperator = Literal["gt", "gte", "lt", "lte"]

DEFAULT_ALLOWED_BOARDS_V3: tuple[str, ...] = ("MAIN", "CHINEXT", "STAR", "BSE")
_MAX_BREADTH_RATIO = 1.0
_MIN_MA_WINDOW = 2


class StrategySpecValidationError(StrategySpecError):
    """Raised when a 5-block StrategySpec v3 violates domain invariants."""


def _require_non_empty(value: str, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise StrategySpecValidationError(f"{field_name} must be non-empty")
    return stripped


def _require_finite(value: float, field_name: str) -> float:
    if not isfinite(value):
        raise StrategySpecValidationError(f"{field_name} must be finite")
    return float(value)


def _require_aware(value: datetime, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise StrategySpecValidationError(f"{field_name} must be timezone-aware")
    return value


@dataclass(frozen=True, slots=True)
class UniverseMaskBlock:
    """Block 1 · Universe & Mask (reused verbatim by Screener v2)."""

    asset_class: AssetClassV3 = "stock"
    universe_id: str | None = None
    instrument_ids: tuple[int, ...] | None = None
    exclude_st: bool = True
    exclude_suspended: bool = True
    min_listing_days: int = 60
    exclude_one_word_limit: bool = True
    allowed_boards: tuple[str, ...] | None = DEFAULT_ALLOWED_BOARDS_V3
    min_adv_20d: float = 0.0
    exclude_recent_unlock_30d: bool = False
    exclude_recent_holder_reduce_30d: bool = False
    exclude_recent_earnings_loss_30d: bool = False
    exclude_non_standard_audit: bool = False
    exclude_face_value_delisting_risk: bool = False
    min_market_cap: float | None = None
    max_market_cap: float | None = None

    def __post_init__(self) -> None:
        """Validate universe & tradable mask constraints."""
        if self.asset_class not in ("stock", "etf"):
            raise StrategySpecValidationError(
                f"unsupported asset_class: {self.asset_class!r}"
            )
        if self.min_listing_days < 0:
            raise StrategySpecValidationError("min_listing_days must be non-negative")
        _require_finite(self.min_adv_20d, "min_adv_20d")
        if self.min_adv_20d < 0.0:
            raise StrategySpecValidationError("min_adv_20d must be non-negative")
        self._normalize_collections()
        _validate_market_cap_bounds(self.min_market_cap, self.max_market_cap)

    def _normalize_collections(self) -> None:
        if self.instrument_ids is not None:
            normalized_ids = tuple(int(i) for i in self.instrument_ids)
            if any(i <= 0 for i in normalized_ids):
                raise StrategySpecValidationError(
                    "instrument_ids must contain positive ints"
                )
            object.__setattr__(self, "instrument_ids", normalized_ids)
        if self.allowed_boards is not None:
            object.__setattr__(
                self,
                "allowed_boards",
                tuple(str(b).strip().upper() for b in self.allowed_boards),
            )

    def to_canonical_dict(self) -> dict[str, object]:
        """Serialize deterministically for hashing and persistence."""
        out: dict[str, object] = {
            "asset_class": self.asset_class,
            "universe_id": self.universe_id,
            "instrument_ids": (
                list(self.instrument_ids) if self.instrument_ids is not None else None
            ),
            "exclude_st": self.exclude_st,
            "exclude_suspended": self.exclude_suspended,
            "min_listing_days": self.min_listing_days,
            "exclude_one_word_limit": self.exclude_one_word_limit,
            "allowed_boards": (
                list(self.allowed_boards) if self.allowed_boards is not None else None
            ),
            "min_adv_20d": self.min_adv_20d,
            "exclude_recent_unlock_30d": self.exclude_recent_unlock_30d,
            "exclude_recent_holder_reduce_30d": self.exclude_recent_holder_reduce_30d,
            "exclude_recent_earnings_loss_30d": self.exclude_recent_earnings_loss_30d,
            "min_market_cap": self.min_market_cap,
            "max_market_cap": self.max_market_cap,
        }
        if self.exclude_non_standard_audit:
            out["exclude_non_standard_audit"] = True
        if self.exclude_face_value_delisting_risk:
            out["exclude_face_value_delisting_risk"] = True
        return out


def _validate_market_cap_bounds(min_cap: float | None, max_cap: float | None) -> None:
    if min_cap is not None:
        _require_finite(min_cap, "min_market_cap")
        if min_cap < 0.0:
            raise StrategySpecValidationError("min_market_cap must be non-negative")
    if max_cap is not None:
        _require_finite(max_cap, "max_market_cap")
        if max_cap <= 0.0:
            raise StrategySpecValidationError("max_market_cap must be positive")
    if min_cap is not None and max_cap is not None and min_cap > max_cap:
        raise StrategySpecValidationError("min_market_cap cannot exceed max_market_cap")


@dataclass(frozen=True, slots=True)
class AlphaFactorTerm:
    """One named factor expression inside Block 2."""

    name: str
    expression: str
    weight: float = 1.0
    direction: Literal["desc", "asc"] = "desc"

    def __post_init__(self) -> None:
        """Validate factor name, expression, weight, and direction."""
        object.__setattr__(self, "name", _require_non_empty(self.name, "factor name"))
        object.__setattr__(
            self,
            "expression",
            _require_non_empty(self.expression, "factor expression"),
        )
        _require_finite(self.weight, "factor weight")
        if self.direction not in ("desc", "asc"):
            raise StrategySpecValidationError(
                f"unsupported factor direction: {self.direction!r}"
            )

    def to_canonical_dict(self) -> dict[str, object]:
        """Serialize deterministically."""
        return {
            "name": self.name,
            "expression": self.expression,
            "weight": round(float(self.weight), 8),
            "direction": self.direction,
        }


@dataclass(frozen=True, slots=True)
class ScreenerFilterRule:
    """Optional threshold predicate over a scored or feature column."""

    column: str
    operator: FilterOperator
    threshold: float
    label: str = ""

    def __post_init__(self) -> None:
        """Validate filter column, operator, and finite threshold."""
        if not self.column.strip():
            raise StrategySpecValidationError("filter rule column must be non-empty")
        if self.operator not in ("gt", "gte", "lt", "lte"):
            raise StrategySpecValidationError(
                f"unsupported filter operator: {self.operator!r}"
            )
        if not isfinite(self.threshold):
            raise StrategySpecValidationError("filter rule threshold must be finite")

    def to_canonical_dict(self) -> dict[str, object]:
        """Serialize deterministically."""
        return {
            "column": self.column.strip(),
            "operator": self.operator,
            "threshold": float(self.threshold),
            "label": self.label.strip(),
        }


@dataclass(frozen=True, slots=True)
class AlphaRankingBlock:
    """Block 2 · Alpha / Ranking (directly accepts Factor Lab v2 Block 2 drafts)."""

    factors: tuple[AlphaFactorTerm, ...] = ()
    composite_expression: str = ""
    combine_method: CombineMethodV3 = "equal_weight"
    holding_period: int = 5
    winsorize_mad: float | None = 3.0
    standardize: StandardizeMethodV3 = "zscore"
    neutralize_industry: bool = False
    neutralize_size: bool = False
    top_k: int = 20
    filter_rules: tuple[ScreenerFilterRule, ...] = ()

    def __post_init__(self) -> None:
        """Validate Block 2 factors and build default composite expression."""
        if not self.factors and not self.composite_expression.strip():
            raise StrategySpecValidationError(
                "AlphaRankingBlock requires at least one factor or composite_expression"
            )
        names = [f.name for f in self.factors]
        if len(set(names)) != len(names):
            raise StrategySpecValidationError(
                "duplicate factor names in AlphaRankingBlock"
            )
        if self.combine_method not in ("equal_weight", "ic_weighted", "ic_ir_weighted"):
            raise StrategySpecValidationError(
                f"unsupported combine_method: {self.combine_method!r}"
            )
        if self.holding_period <= 0:
            raise StrategySpecValidationError("holding_period must be positive")
        if self.winsorize_mad is not None:
            _require_finite(self.winsorize_mad, "winsorize_mad")
            if self.winsorize_mad <= 0.0:
                raise StrategySpecValidationError("winsorize_mad must be positive")
        if self.standardize not in ("zscore", "rank", "none"):
            raise StrategySpecValidationError(
                f"unsupported standardize: {self.standardize!r}"
            )
        if self.top_k <= 0:
            raise StrategySpecValidationError("top_k must be positive")
        resolved_expr = self.composite_expression.strip()
        if not resolved_expr and self.factors:
            resolved_expr = _build_composite_expression(self.factors)
        object.__setattr__(self, "composite_expression", resolved_expr)

    @classmethod
    def from_factor_lab_block2(
        cls,
        *,
        combine_method: CombineMethodV3,
        factors: tuple[dict[str, object], ...],
        holding_period: int,
        composite_expression: str,
        top_k: int = 20,
    ) -> AlphaRankingBlock:
        """Construct Block 2 losslessly from Factor Lab v2 StrategyBlock2Draft."""
        terms = tuple(
            AlphaFactorTerm(
                name=str(item["name"]),
                expression=str(item["expression"]),
                weight=float(cast(float | int | str, item.get("weight", 1.0))),
            )
            for item in factors
        )
        return cls(
            factors=terms,
            composite_expression=composite_expression,
            combine_method=combine_method,
            holding_period=holding_period,
            top_k=top_k,
        )

    def to_canonical_dict(self) -> dict[str, object]:
        """Serialize deterministically."""
        out: dict[str, object] = {
            "factors": [f.to_canonical_dict() for f in self.factors],
            "composite_expression": self.composite_expression,
            "combine_method": self.combine_method,
            "holding_period": self.holding_period,
            "winsorize_mad": self.winsorize_mad,
            "standardize": self.standardize,
            "neutralize_industry": self.neutralize_industry,
            "neutralize_size": self.neutralize_size,
            "top_k": self.top_k,
        }
        if self.filter_rules:
            out["filter_rules"] = [r.to_canonical_dict() for r in self.filter_rules]
        return out


def _build_composite_expression(factors: tuple[AlphaFactorTerm, ...]) -> str:
    if len(factors) == 1:
        f = factors[0]
        sign = "-" if f.direction == "asc" else ""
        return f"{sign}({f.expression})" if sign else f.expression
    terms: list[str] = []
    for f in factors:
        signed_w = -f.weight if f.direction == "asc" else f.weight
        terms.append(f"({signed_w:.6f}) * cs_zscore(({f.expression}))")
    return " + ".join(terms)


@dataclass(frozen=True, slots=True)
class RegimeExitBlock:
    """Block 3 · Regime & Exit Overlay."""

    macro_regime_filter: MacroRegimeFilterV3 = "none"
    breadth_min_ratio: float | None = None
    trailing_stop_rate: float | None = None
    april_small_cap_empty: bool = False
    benchmark_ma_window: int | None = None
    trailing_stop_mode: TrailingStopModeV3 = "none"
    trailing_stop_value: float | None = None
    target_vol_annual: float | None = None
    defensive_asset_instrument_id: int | None = None

    def __post_init__(self) -> None:
        """Validate Block 3 regime filter, trailing stop, vol target & defense ETF."""
        if self.macro_regime_filter not in ("none", "risk_on_only", "defensive_cash"):
            raise StrategySpecValidationError(
                f"unsupported macro_regime_filter: {self.macro_regime_filter!r}"
            )
        if self.breadth_min_ratio is not None:
            _require_finite(self.breadth_min_ratio, "breadth_min_ratio")
            if not (0.0 <= self.breadth_min_ratio <= _MAX_BREADTH_RATIO):
                raise StrategySpecValidationError("breadth_min_ratio must be in [0, 1]")
            object.__setattr__(
                self,
                "breadth_min_ratio",
                round(float(self.breadth_min_ratio), 10),
            )
        if self.trailing_stop_rate is not None:
            _require_finite(self.trailing_stop_rate, "trailing_stop_rate")
            if not (0.0 < self.trailing_stop_rate < 1.0):
                raise StrategySpecValidationError(
                    "trailing_stop_rate must be in (0, 1)"
                )
        if (
            self.benchmark_ma_window is not None
            and self.benchmark_ma_window < _MIN_MA_WINDOW
        ):
            raise StrategySpecValidationError("benchmark_ma_window must be >= 2")
        self._validate_defense_extensions()

    def _validate_defense_extensions(self) -> None:
        self._validate_trailing_stop()
        if self.target_vol_annual is not None:
            _require_finite(self.target_vol_annual, "target_vol_annual")
            if self.target_vol_annual <= 0.0:
                raise StrategySpecValidationError("target_vol_annual must be positive")
        if self.defensive_asset_instrument_id is not None:
            if (
                isinstance(self.defensive_asset_instrument_id, bool)
                or int(self.defensive_asset_instrument_id) <= 0
            ):
                raise StrategySpecValidationError(
                    "defensive_asset_instrument_id must be a positive int"
                )
            object.__setattr__(
                self,
                "defensive_asset_instrument_id",
                int(self.defensive_asset_instrument_id),
            )

    def _validate_trailing_stop(self) -> None:
        if self.trailing_stop_mode not in ("none", "hwm_pct", "atr_multiple"):
            raise StrategySpecValidationError(
                f"unsupported trailing_stop_mode: {self.trailing_stop_mode!r}"
            )
        if self.trailing_stop_mode == "none":
            if self.trailing_stop_value is not None:
                raise StrategySpecValidationError(
                    "trailing_stop_value cannot be set when trailing_stop_mode='none'"
                )
            return
        if self.trailing_stop_value is None:
            raise StrategySpecValidationError(
                f"trailing_stop_value is required when "
                f"trailing_stop_mode={self.trailing_stop_mode!r}"
            )
        _require_finite(self.trailing_stop_value, "trailing_stop_value")
        if self.trailing_stop_mode == "hwm_pct":
            if not (0.0 < self.trailing_stop_value < 1.0):
                raise StrategySpecValidationError(
                    "trailing_stop_value must be in (0, 1) for hwm_pct"
                )
        elif self.trailing_stop_value <= 0.0:
            raise StrategySpecValidationError(
                "trailing_stop_value must be positive for atr_multiple"
            )

    def to_canonical_dict(self) -> dict[str, object]:
        """Serialize deterministically in 0..1 ratio/rate units."""
        out: dict[str, object] = {
            "macro_regime_filter": self.macro_regime_filter,
            "breadth_min_ratio": self.breadth_min_ratio,
            "trailing_stop_rate": self.trailing_stop_rate,
            "april_small_cap_empty": self.april_small_cap_empty,
            "benchmark_ma_window": self.benchmark_ma_window,
        }
        if self.trailing_stop_mode != "none":
            out["trailing_stop_mode"] = self.trailing_stop_mode
        if self.trailing_stop_value is not None:
            out["trailing_stop_value"] = self.trailing_stop_value
        if self.target_vol_annual is not None:
            out["target_vol_annual"] = self.target_vol_annual
        if self.defensive_asset_instrument_id is not None:
            out["defensive_asset_instrument_id"] = self.defensive_asset_instrument_id
        return out

    def _to_hash_dict(self) -> dict[str, object]:
        """Project into schema_version=3 digest keys for stable spec_hash."""
        out: dict[str, object] = {
            "macro_regime_filter": self.macro_regime_filter,
            "breadth_min_pct": (
                None
                if self.breadth_min_ratio is None
                else round(self.breadth_min_ratio * 100.0, 8)
            ),
            "trailing_stop_pct": self.trailing_stop_rate,
            "april_small_cap_empty": self.april_small_cap_empty,
            "benchmark_ma_window": self.benchmark_ma_window,
        }
        if self.trailing_stop_mode != "none":
            out["trailing_stop_mode"] = self.trailing_stop_mode
        if self.trailing_stop_value is not None:
            out["trailing_stop_value"] = self.trailing_stop_value
        if self.target_vol_annual is not None:
            out["target_vol_annual"] = self.target_vol_annual
        if self.defensive_asset_instrument_id is not None:
            out["defensive_asset_instrument_id"] = self.defensive_asset_instrument_id
        return out


@dataclass(frozen=True, slots=True)
class AllocationRebalanceBlock:
    """Block 4 · Allocation & Rebalance (including RiskParity & Buffer K_1/K_2)."""

    allocation_method: AllocationMethodV3 = "equal_weight"
    rebalance_freq: RebalanceFreqV3 = "weekly"
    rebalance_interval_days: int | None = None
    cash_target: float = 0.0
    max_single_weight: float = 0.25
    min_weight: float = 0.0
    enter_rank: int = 20
    exit_rank: int = 30
    turnover_penalty_lambda: float | None = None
    max_industry_weight: float | None = None

    def __post_init__(self) -> None:
        """Validate Block 4 allocation weights and Buffer K_1/K_2 bounds."""
        if self.allocation_method not in (
            "equal_weight",
            "inverse_vol",
            "score_weight",
            "risk_parity",
            "cvxpy_turnover_penalized",
            "cvxpy_cvar",
            "cvxpy_risk_parity",
        ):
            raise StrategySpecValidationError(
                f"unsupported allocation_method: {self.allocation_method!r}"
            )
        if self.rebalance_freq not in ("daily", "weekly", "monthly"):
            raise StrategySpecValidationError(
                f"unsupported rebalance_freq: {self.rebalance_freq!r}"
            )
        if (
            self.rebalance_interval_days is not None
            and self.rebalance_interval_days <= 0
        ):
            raise StrategySpecValidationError(
                "rebalance_interval_days must be positive"
            )
        _require_finite(self.cash_target, "cash_target")
        if not (0.0 <= self.cash_target < 1.0):
            raise StrategySpecValidationError("cash_target must be in [0, 1)")
        _require_finite(self.max_single_weight, "max_single_weight")
        if not (0.0 < self.max_single_weight <= 1.0):
            raise StrategySpecValidationError("max_single_weight must be in (0, 1]")
        _require_finite(self.min_weight, "min_weight")
        if not (0.0 <= self.min_weight <= self.max_single_weight):
            raise StrategySpecValidationError(
                "min_weight must be in [0, max_single_weight]"
            )
        if self.enter_rank <= 0:
            raise StrategySpecValidationError("enter_rank must be positive")
        if self.exit_rank < self.enter_rank:
            raise StrategySpecValidationError(
                "exit_rank (K_2) must be >= enter_rank (K_1)"
            )
        self._validate_optimizer_extensions()

    def _validate_optimizer_extensions(self) -> None:
        if self.turnover_penalty_lambda is not None:
            _require_finite(self.turnover_penalty_lambda, "turnover_penalty_lambda")
            if self.turnover_penalty_lambda < 0.0:
                raise StrategySpecValidationError(
                    "turnover_penalty_lambda must be non-negative"
                )
        if self.max_industry_weight is not None:
            _require_finite(self.max_industry_weight, "max_industry_weight")
            if not (0.0 < self.max_industry_weight <= 1.0):
                raise StrategySpecValidationError(
                    "max_industry_weight must be in (0, 1]"
                )

    def to_canonical_dict(self) -> dict[str, object]:
        """Serialize deterministically, omitting new optional fields at None."""
        out: dict[str, object] = {
            "allocation_method": self.allocation_method,
            "rebalance_freq": self.rebalance_freq,
            "rebalance_interval_days": self.rebalance_interval_days,
            "cash_target": self.cash_target,
            "max_single_weight": self.max_single_weight,
            "min_weight": self.min_weight,
            "enter_rank": self.enter_rank,
            "exit_rank": self.exit_rank,
        }
        if self.turnover_penalty_lambda is not None:
            out["turnover_penalty_lambda"] = self.turnover_penalty_lambda
        if self.max_industry_weight is not None:
            out["max_industry_weight"] = self.max_industry_weight
        return out


@dataclass(frozen=True, slots=True)
class ExecutionAssumptionsBlock:
    """Block 5 · Execution Assumptions (price mode, impact, ADV cap, fees)."""

    price_mode: PriceModeV3 = "next_open"
    commission_rate: float = 0.0003
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001
    base_slippage_bps: float = 2.0
    impact_model: ImpactModelV3 = "square_root"
    impact_y: float = 0.25
    max_adv_participation: float = 0.05

    def __post_init__(self) -> None:
        """Validate Block 5 execution assumptions and fee rates."""
        if self.price_mode not in ("next_open", "next_vwap", "close"):
            raise StrategySpecValidationError(
                f"unsupported price_mode: {self.price_mode!r}"
            )
        for name, val in (
            ("commission_rate", self.commission_rate),
            ("stamp_duty_rate", self.stamp_duty_rate),
            ("transfer_fee_rate", self.transfer_fee_rate),
            ("base_slippage_bps", self.base_slippage_bps),
            ("impact_y", self.impact_y),
        ):
            _require_finite(val, name)
            if val < 0.0:
                raise StrategySpecValidationError(f"{name} must be non-negative")
        if self.impact_model not in ("none", "square_root"):
            raise StrategySpecValidationError(
                f"unsupported impact_model: {self.impact_model!r}"
            )
        _require_finite(self.max_adv_participation, "max_adv_participation")
        if not (0.0 < self.max_adv_participation <= 1.0):
            raise StrategySpecValidationError("max_adv_participation must be in (0, 1]")

    def to_canonical_dict(self) -> dict[str, object]:
        """Serialize deterministically."""
        return {
            "price_mode": self.price_mode,
            "commission_rate": self.commission_rate,
            "stamp_duty_rate": self.stamp_duty_rate,
            "transfer_fee_rate": self.transfer_fee_rate,
            "base_slippage_bps": self.base_slippage_bps,
            "impact_model": self.impact_model,
            "impact_y": self.impact_y,
            "max_adv_participation": self.max_adv_participation,
        }


def _canonical_spec_payload(
    *,
    name: str,
    description: str,
    universe: UniverseMaskBlock,
    alpha: AlphaRankingBlock,
    regime: RegimeExitBlock,
    allocation: AllocationRebalanceBlock,
    execution: ExecutionAssumptionsBlock,
) -> dict[str, object]:
    return {
        "schema_version": 3,
        "name": name.strip(),
        "description": description.strip(),
        "universe": universe.to_canonical_dict(),
        "alpha": alpha.to_canonical_dict(),
        "regime": regime._to_hash_dict(),
        "allocation": allocation.to_canonical_dict(),
        "execution": execution.to_canonical_dict(),
    }


def matches_spec_hash(spec: StrategySpec, stored_hash: str) -> bool:
    """Return True if ``stored_hash`` matches canonical or legacy ryu spec_hash."""
    if not stored_hash:
        return False
    if stored_hash == spec.spec_hash:
        return True
    payload = _canonical_spec_payload(
        name=spec.name,
        description=spec.description,
        universe=spec.universe,
        alpha=spec.alpha,
        regime=spec.regime,
        allocation=spec.allocation,
        execution=spec.execution,
    )
    legacy_hash = (
        "strategy-spec-v3:sha256:"
        f"{sha256(legacy_orjson_compat_bytes(payload)).hexdigest()}"
    )
    return stored_hash == legacy_hash


def compute_spec_hash(
    *,
    name: str,
    description: str,
    universe: UniverseMaskBlock,
    alpha: AlphaRankingBlock,
    regime: RegimeExitBlock,
    allocation: AllocationRebalanceBlock,
    execution: ExecutionAssumptionsBlock,
) -> str:
    """Compute canonical SHA-256 hash over the 5 blocks and business metadata."""
    payload = _canonical_spec_payload(
        name=name,
        description=description,
        universe=universe,
        alpha=alpha,
        regime=regime,
        allocation=allocation,
        execution=execution,
    )
    encoded = json_dumps_bytes(payload, sort_keys=True)
    return f"strategy-spec-v3:sha256:{sha256(encoded).hexdigest()}"


@dataclass(frozen=True, slots=True)
class StrategyDraftPatch:
    """Partial updates applied in place to a Draft StrategySpec."""

    name: str | None = None
    description: str | None = None
    universe: UniverseMaskBlock | None = None
    alpha: AlphaRankingBlock | None = None
    regime: RegimeExitBlock | None = None
    allocation: AllocationRebalanceBlock | None = None
    execution: ExecutionAssumptionsBlock | None = None
    auto_follow_paper: bool | None = None
    paper_price_mode: PaperPriceModeV3 | None = None


@dataclass(frozen=True, slots=True)
class StrategySpec:
    """Immutable 5-block unified strategy specification with 3-state lifecycle."""

    strategy_id: str
    version: int
    name: str
    universe: UniverseMaskBlock
    alpha: AlphaRankingBlock
    created_at: datetime
    updated_at: datetime
    description: str = ""
    regime: RegimeExitBlock = field(default_factory=RegimeExitBlock)
    allocation: AllocationRebalanceBlock = field(
        default_factory=AllocationRebalanceBlock
    )
    execution: ExecutionAssumptionsBlock = field(
        default_factory=ExecutionAssumptionsBlock
    )
    state: StrategyLifecycleState = "draft"
    parent_version: int | None = None
    parent_spec_hash: str | None = None
    auto_follow_paper: bool = False
    paper_price_mode: PaperPriceModeV3 = "next_open"
    source_screener_id: str | None = None
    spec_hash: str = field(init=False)

    @property
    def revision(self) -> tuple[int, str]:
        """A Draft can change content without increasing its version."""
        return self.version, self.spec_hash

    def __post_init__(self) -> None:
        """Validate StrategySpec invariants and compute canonical SHA-256."""
        object.__setattr__(
            self, "strategy_id", _require_non_empty(self.strategy_id, "strategy_id")
        )
        if self.version <= 0:
            raise StrategySpecValidationError("version must be positive")
        object.__setattr__(self, "name", _require_non_empty(self.name, "name"))
        object.__setattr__(self, "description", self.description.strip())
        if self.state not in ("draft", "active", "archived"):
            raise StrategySpecValidationError(
                f"unsupported lifecycle state: {self.state!r}"
            )
        if self.paper_price_mode not in ("next_open", "next_vwap"):
            raise StrategySpecValidationError(
                f"unsupported paper_price_mode: {self.paper_price_mode!r}"
            )
        _require_aware(self.created_at, "created_at")
        _require_aware(self.updated_at, "updated_at")
        if self.parent_version is not None and self.parent_version <= 0:
            raise StrategySpecValidationError(
                "parent_version must be positive when set"
            )
        computed = compute_spec_hash(
            name=self.name,
            description=self.description,
            universe=self.universe,
            alpha=self.alpha,
            regime=self.regime,
            allocation=self.allocation,
            execution=self.execution,
        )
        object.__setattr__(self, "spec_hash", computed)

    def canonical_blocks(self) -> dict[str, dict[str, object]]:
        """Return canonical dictionary keyed by the 5 named blocks."""
        return {
            "universe": self.universe.to_canonical_dict(),
            "alpha": self.alpha.to_canonical_dict(),
            "regime": self.regime.to_canonical_dict(),
            "allocation": self.allocation.to_canonical_dict(),
            "execution": self.execution.to_canonical_dict(),
        }

    def with_updates(
        self,
        patch: StrategyDraftPatch,
        *,
        updated_at: datetime,
    ) -> StrategySpec:
        """Return a new draft version preserving immutable fields and new hash."""
        if self.state != "draft":
            raise StrategySpecValidationError(
                f"only draft strategies can be edited in place; state={self.state}"
            )
        return replace(
            self,
            name=self.name if patch.name is None else patch.name,
            description=(
                self.description if patch.description is None else patch.description
            ),
            universe=self.universe if patch.universe is None else patch.universe,
            alpha=self.alpha if patch.alpha is None else patch.alpha,
            regime=self.regime if patch.regime is None else patch.regime,
            allocation=(
                self.allocation if patch.allocation is None else patch.allocation
            ),
            execution=self.execution if patch.execution is None else patch.execution,
            auto_follow_paper=(
                self.auto_follow_paper
                if patch.auto_follow_paper is None
                else patch.auto_follow_paper
            ),
            paper_price_mode=(
                self.paper_price_mode
                if patch.paper_price_mode is None
                else patch.paper_price_mode
            ),
            updated_at=updated_at,
        )
