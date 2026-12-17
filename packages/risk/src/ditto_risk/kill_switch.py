"""Kill Switch — 实盘安全前置，三级熔断机制."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "KillSwitchDecision",
    "KillSwitchLevel",
    "KillSwitchPolicy",
]


class KillSwitchLevel(StrEnum):
    """Kill Switch 三级熔断级别."""

    ALERT_ONLY = "alert_only"
    HALT_NEW_ORDERS = "halt_new_orders"
    LIQUIDATE_ALL = "liquidate_all"


@dataclass(frozen=True)
class KillSwitchDecision:
    """Kill Switch 决策记录 — 可审计的风控熔断决策."""

    level: KillSwitchLevel
    reason: str
    triggered_at: str
    order_ids: tuple[str, ...] = ()


def _validate_optional_ratio(value: float | None, name: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not math.isfinite(value) or not (0.0 < value <= 1.0):
        raise ValueError(f"{name} must be finite and in (0, 1]")


@dataclass(frozen=True, slots=True)
class KillSwitchPolicy:
    """纯函数三级风险断路器策略 — 按严重程度由高到低评估熔断级别."""

    alert_drawdown: float | None = None
    halt_drawdown: float | None = None
    liquidate_drawdown: float | None = None
    halt_concentration: float | None = None
    halt_industry_concentration: float | None = None

    def __post_init__(self) -> None:
        """Validate finite thresholds and non-decreasing drawdown ordering."""
        for name, value in (
            ("alert_drawdown", self.alert_drawdown),
            ("halt_drawdown", self.halt_drawdown),
            ("liquidate_drawdown", self.liquidate_drawdown),
            ("halt_concentration", self.halt_concentration),
            ("halt_industry_concentration", self.halt_industry_concentration),
        ):
            _validate_optional_ratio(value, name)
        pairs = (
            (
                "alert_drawdown",
                self.alert_drawdown,
                "halt_drawdown",
                self.halt_drawdown,
            ),
            (
                "halt_drawdown",
                self.halt_drawdown,
                "liquidate_drawdown",
                self.liquidate_drawdown,
            ),
            (
                "alert_drawdown",
                self.alert_drawdown,
                "liquidate_drawdown",
                self.liquidate_drawdown,
            ),
        )
        for low_name, low_val, high_name, high_val in pairs:
            if low_val is not None and high_val is not None and low_val > high_val:
                raise ValueError(
                    f"kill switch drawdown thresholds must be ordered: "
                    f"{low_name}={low_val} > {high_name}={high_val}"
                )

    def evaluate(
        self,
        *,
        drawdown: float,
        triggered_at: str,
        max_concentration: float = 0.0,
        max_industry_weight: float = 0.0,
        max_industry_name: str | None = None,
        external_reasons: tuple[str, ...] = (),
        order_ids: tuple[str, ...] = (),
    ) -> KillSwitchDecision | None:
        """Evaluate metrics and return highest-severity decision if breached."""
        if (
            self.liquidate_drawdown is not None
            and math.isfinite(drawdown)
            and drawdown > self.liquidate_drawdown
        ):
            return KillSwitchDecision(
                level=KillSwitchLevel.LIQUIDATE_ALL,
                reason=(
                    f"kill_switch:liquidate_all:drawdown="
                    f"{drawdown:.2%}>{self.liquidate_drawdown:.2%}"
                ),
                triggered_at=triggered_at,
                order_ids=order_ids,
            )

        halt_reasons: list[str] = []
        if (
            self.halt_drawdown is not None
            and math.isfinite(drawdown)
            and drawdown > self.halt_drawdown
        ):
            halt_reasons.append(f"drawdown={drawdown:.2%}>{self.halt_drawdown:.2%}")
        if (
            self.halt_concentration is not None
            and math.isfinite(max_concentration)
            and max_concentration > self.halt_concentration
        ):
            halt_reasons.append(
                f"concentration={max_concentration:.2%}>{self.halt_concentration:.2%}"
            )
        if (
            self.halt_industry_concentration is not None
            and math.isfinite(max_industry_weight)
            and max_industry_weight > self.halt_industry_concentration
        ):
            ind_label = f"({max_industry_name})" if max_industry_name else ""
            halt_reasons.append(
                f"industry_concentration{ind_label}="
                f"{max_industry_weight:.2%}>{self.halt_industry_concentration:.2%}"
            )
        if external_reasons:
            halt_reasons.extend(external_reasons)
        if halt_reasons:
            return KillSwitchDecision(
                level=KillSwitchLevel.HALT_NEW_ORDERS,
                reason="kill_switch:halt_new_orders:" + ";".join(halt_reasons),
                triggered_at=triggered_at,
                order_ids=order_ids,
            )

        if (
            self.alert_drawdown is not None
            and math.isfinite(drawdown)
            and drawdown > self.alert_drawdown
        ):
            return KillSwitchDecision(
                level=KillSwitchLevel.ALERT_ONLY,
                reason=(
                    f"kill_switch:alert_only:drawdown="
                    f"{drawdown:.2%}>{self.alert_drawdown:.2%}"
                ),
                triggered_at=triggered_at,
                order_ids=order_ids,
            )
        return None
