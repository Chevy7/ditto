"""事前定量：引擎版本到定量价来源的映射，以及行情行到参考价的转换。"""

from __future__ import annotations

import dataclasses

import polars as pl
import pytest
from ditto_backtest.config import (
    EngineConfig,
    funded_buys_only_for,
    same_batch_proceeds_for,
    sizing_price_field_for,
)
from ditto_backtest.data_feed import ProviderBackedDataFeed, _row_to_snapshot
from ditto_kernel.identity import InstrumentId
from ditto_kernel.trading import SizingReference

_IID = InstrumentId(1)

pytestmark = pytest.mark.pit


def _row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "close": 10.5,
        "open": 10.5,
        "high": 10.5,
        "low": 10.5,
        "volume": 1_000.0,
        "amount": 10_500.0,
    }
    row.update(overrides)
    return row


class TestSizingPriceFieldForEngineVersion:
    def test_reference_from_0_2_0(self) -> None:
        """自 0.2.0 起的版本都按提交前可见的参考价定量。"""
        assert sizing_price_field_for("0.2.0") == "sizing_reference"
        assert sizing_price_field_for("0.3.1") == "sizing_reference"
        assert sizing_price_field_for("1.0.0") == "sizing_reference"

    def test_close_for_older_and_unversioned_runs(self) -> None:
        """0.1.0 归档和不带版本的旧清单仍按执行日收盘定量。"""
        assert sizing_price_field_for("0.1.0") == "close"
        assert sizing_price_field_for("0.1.9") == "close"
        assert sizing_price_field_for("") == "close"

    @pytest.mark.parametrize("version", ["0.2", "0.2.0.1", "0.-1.0", "abc"])
    def test_malformed_version_is_rejected(self, version: str) -> None:
        with pytest.raises(ValueError, match="engine_version"):
            sizing_price_field_for(version)

    def test_new_runs_default_to_the_reference_engine(self) -> None:
        default = next(
            field.default
            for field in dataclasses.fields(EngineConfig)
            if field.name == "engine_version"
        )
        assert isinstance(default, str)
        assert default == "0.3.0"
        assert sizing_price_field_for(default) == "sizing_reference"
        assert funded_buys_only_for(default) is True
        assert same_batch_proceeds_for(default) is True

    def test_funded_buys_follow_the_same_version_threshold(self) -> None:
        """事前定量有资金缺口，买单只成交买得起的数量与它自同一版本起生效。"""
        assert funded_buys_only_for("0.2.0") is True
        assert funded_buys_only_for("0.1.0") is False
        assert funded_buys_only_for("") is False


class TestSameBatchProceedsForEngineVersion:
    def test_from_0_3_0(self) -> None:
        """自 0.3.0 起的版本都把同批次卖出款项计入买单验资。"""
        assert same_batch_proceeds_for("0.3.0") is True
        assert same_batch_proceeds_for("0.3.1") is True
        assert same_batch_proceeds_for("1.0.0") is True

    def test_off_for_older_and_unversioned_runs(self) -> None:
        """0.2.0 及更早的归档、不带版本的旧清单仍只看批次开始时的现金。"""
        assert same_batch_proceeds_for("0.2.0") is False
        assert same_batch_proceeds_for("0.2.9") is False
        assert same_batch_proceeds_for("0.1.0") is False
        assert same_batch_proceeds_for("") is False

    @pytest.mark.parametrize("version", ["0.3", "0.3.0.1", "0.-1.0", "abc"])
    def test_malformed_version_is_rejected(self, version: str) -> None:
        with pytest.raises(ValueError, match="engine_version"):
            same_batch_proceeds_for(version)


class TestRowToSizingReference:
    def test_exchange_reference_previous_close_becomes_the_reference(self) -> None:
        """交易日：交易所参考昨收就是事前参考价，执行日收盘另行保留。"""
        snapshot = _row_to_snapshot(
            "2026-03-02", _IID, _row(close=10.5, pre_close=10.0, prev_close=10.0)
        )

        assert snapshot.sizing_reference == SizingReference(
            price=10.0, known_on="2026-03-02"
        )
        assert snapshot.close == 10.5

    def test_ex_rights_day_uses_the_adjusted_exchange_reference(self) -> None:
        """拆股日：前一根原始收盘 20 是拆股前旧价，参考昨收 10 才是新的股数基准。"""
        snapshot = _row_to_snapshot(
            "2026-03-03", _IID, _row(close=10.5, pre_close=10.0, prev_close=20.0)
        )

        assert snapshot.sizing_reference is not None
        assert snapshot.sizing_reference.price == 10.0

    @pytest.mark.parametrize("pre_close", [0.0, -1.0, float("nan"), float("inf"), None])
    def test_invalid_exchange_reference_is_unusable(self, pre_close: object) -> None:
        """参考昨收缺失、非正或非有限：都不提供可用的事前价。"""
        snapshot = _row_to_snapshot("2026-03-02", _IID, _row(pre_close=pre_close))

        assert snapshot.sizing_price("2026-03-02") is None

    def test_first_row_filled_from_own_close_has_no_reference(self) -> None:
        """行情首行没有 pre_close：prev_close 由当日收盘补出，不算事前价。"""
        frame = pl.DataFrame(
            {"instrument_id": [1], "trade_date": ["2026-03-02"], "close": [9.5]}
        )

        filled = ProviderBackedDataFeed._ensure_prev_close(frame)
        snapshot = _row_to_snapshot("2026-03-02", _IID, filled.to_dicts()[0])

        # 补值只动 prev_close；消费行不加列，旧运行的输入哈希不变。
        assert filled.columns == ["instrument_id", "trade_date", "close", "prev_close"]
        assert snapshot.prev_close == 9.5
        assert snapshot.sizing_reference is None

    def test_raw_prior_close_is_not_promoted_to_a_reference(self) -> None:
        """没有 pre_close 时，shift(1) 得到的前期收盘缺少公司行为基准依据，不采用。"""
        frame = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": ["2026-03-02", "2026-03-03"],
                "close": [20.0, 10.5],
            }
        )

        filled = ProviderBackedDataFeed._ensure_prev_close(frame)
        second = _row_to_snapshot("2026-03-03", _IID, filled.to_dicts()[1])

        assert second.prev_close == 20.0
        assert second.sizing_reference is None

    def test_integer_exchange_reference_is_accepted(self) -> None:
        snapshot = _row_to_snapshot("2026-03-02", _IID, _row(pre_close=10))

        assert snapshot.sizing_reference == SizingReference(
            price=10.0, known_on="2026-03-02"
        )

    def test_suspension_carry_row_keeps_a_reference_and_the_suspension_flag(
        self,
    ) -> None:
        """停牌估值行：参考昨收沿用前期收盘，当日能否成交由停牌标记单独决定。"""
        snapshot = _row_to_snapshot(
            "2026-03-03", _IID, _row(close=10.0, pre_close=10.0, is_suspended=True)
        )

        assert snapshot.is_suspended is True
        assert snapshot.sizing_reference == SizingReference(
            price=10.0, known_on="2026-03-03"
        )
