"""
OverrideFeeModel — 使用 CostConfig 费率覆盖 FeeSchedule 对应字段.

build_fee_model 工厂: CostConfig | None → FeeModel
build_slippage_model 工厂: CostConfig | None → SlippageModel
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from ditto_backtest.simulation.slippage import (
    FixedBpsSlippage,
    SquareRootImpactSlippage,
    VolumeShareSlippage,
)
from ditto_execution.orders.model import Order
from ditto_execution.reality.fee import AShareFeeModel
from ditto_kernel.order import OrderSide
from ditto_kernel.trading import FeeModel, FeeSchedule

from ditto_application.contracts.core import CostConfig
from ditto_application.exceptions import AppProcessError

__all__ = ["OverrideFeeModel", "build_fee_model", "build_slippage_model"]


@dataclass(frozen=True)
class OverrideFeeModel:
    """覆盖费率的 FeeModel — 用 CostConfig 费率替换 FeeSchedule 对应字段."""

    _inner: AShareFeeModel
    _commission_rate: float
    _min_commission: float
    _stamp_duty_rate: float | None = None
    _transfer_fee_rate: float | None = None
    _etf_instrument_ids: frozenset[int] = frozenset()

    def calculate(
        self,
        order: Order,
        fill_price: float,
        fill_quantity: int,
        fee_schedule: FeeSchedule,
    ) -> float:
        """计算实际成交手续费 — 使用覆盖后费率."""
        overridden = self._override(fee_schedule)
        return self._inner.calculate(order, fill_price, fill_quantity, overridden)

    def estimate(
        self,
        order: Order,
        estimated_price: float,
        fee_schedule: FeeSchedule,
    ) -> float:
        """估算手续费（预交易）— 使用覆盖后费率."""
        overridden = self._override(fee_schedule)
        return self._inner.estimate(order, estimated_price, overridden)

    def effective_schedule(self, fee_schedule: FeeSchedule) -> FeeSchedule:
        """返回应用覆盖费率后的 FeeSchedule。"""
        return self._override(fee_schedule)

    def components(
        self,
        price: float,
        quantity: int,
        direction: OrderSide,
        fee_schedule: FeeSchedule,
    ) -> tuple[float, float, float]:
        """返回覆盖费率下的 (佣金, 印花税, 过户费) 三元组。"""
        return self._inner.components(
            price, quantity, direction, self._override(fee_schedule)
        )

    def _override(self, fee_schedule: FeeSchedule) -> FeeSchedule:
        """替换 FeeSchedule 中佣金/印花税/过户费字段."""
        if int(fee_schedule.instrument_id) in self._etf_instrument_ids:
            return dataclasses.replace(
                fee_schedule,
                commission_rate=self._commission_rate,
                min_commission=0.0,
                stamp_duty_rate=0.0,
                transfer_fee_rate=0.0,
                transfer_fee_per_share=0.0,
            )
        effective_stamp = (
            self._stamp_duty_rate
            if self._stamp_duty_rate is not None
            else fee_schedule.stamp_duty_rate
        )
        if self._transfer_fee_rate is not None:
            return dataclasses.replace(
                fee_schedule,
                commission_rate=self._commission_rate,
                min_commission=self._min_commission,
                stamp_duty_rate=effective_stamp,
                transfer_fee_rate=self._transfer_fee_rate,
                transfer_fee_per_share=0.0,
            )
        return dataclasses.replace(
            fee_schedule,
            commission_rate=self._commission_rate,
            min_commission=self._min_commission,
            stamp_duty_rate=effective_stamp,
        )


def build_fee_model(cost_config: CostConfig | None) -> FeeModel:
    """
    根据 CostConfig 构建 FeeModel.

    - cost_config=None → AShareFeeModel（默认费率）
    - cost_config=CostConfig(...) → OverrideFeeModel（覆盖费率）
    """
    if cost_config is None:
        return AShareFeeModel()
    return OverrideFeeModel(
        _inner=AShareFeeModel(),
        _commission_rate=cost_config.commission_rate,
        _min_commission=cost_config.commission_min,
        _stamp_duty_rate=cost_config.stamp_duty_rate,
    )


def build_slippage_model(
    cost_config: CostConfig | None,
) -> FixedBpsSlippage | VolumeShareSlippage | SquareRootImpactSlippage:
    """
    根据 CostConfig 构建 SlippageModel.

    - cost_config=None 或 impact_model='none' → FixedBpsSlippage
    - impact_model='square_root' → SquareRootImpactSlippage (校准平方根冲击模型)
    - impact_model='volume_share' → VolumeShareSlippage
    - 其他 → AppProcessError
    """
    eff_price_mode = (
        cost_config.price_mode
        if (cost_config is not None and cost_config.price_mode is not None)
        else "close"
    )
    if cost_config is None or cost_config.impact_model == "none":
        return FixedBpsSlippage(
            bps=cost_config.slippage_bps if cost_config else 2.0,
            price_mode=eff_price_mode,
        )
    if cost_config.impact_model == "square_root":
        return SquareRootImpactSlippage(
            base_bps=cost_config.slippage_bps,
            impact_y=(
                cost_config.impact_y if cost_config.impact_y is not None else 0.25
            ),
            price_mode=eff_price_mode,
        )
    if cost_config.impact_model == "volume_share":
        return VolumeShareSlippage(
            base_bps=cost_config.slippage_bps,
            impact_factor=0.1,
            price_mode=eff_price_mode,
        )
    msg = f"Unknown impact model: {cost_config.impact_model}"
    raise AppProcessError(
        msg,
        field="impact_model",
        value=cost_config.impact_model,
    )
