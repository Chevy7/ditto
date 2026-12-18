"""参数验证工具单元测试."""

from datetime import UTC, date, datetime, tzinfo

import pytest
import typer
from ditto_apps.cli.utils import validation
from ditto_apps.cli.utils.validation import (
    shanghai_today,
    validate_date_format,
    validate_instrument_params,
)


class TestShanghaiToday:
    """CLI 默认日期跟随上海墙钟."""

    @pytest.mark.unit
    def test_follows_shanghai_wall_clock(self, monkeypatch):
        """测试 UTC 仍是 17 日 17:30 时, 上海已是 18 日"""
        frozen = datetime(2026, 12, 17, 17, 30, tzinfo=UTC)

        class _FrozenClock:
            @staticmethod
            def now(tz: tzinfo | None = None) -> datetime:
                return (
                    frozen.astimezone(tz)
                    if tz is not None
                    else frozen.replace(tzinfo=None)
                )

        monkeypatch.setattr(validation, "datetime", _FrozenClock)
        assert shanghai_today() == date(2026, 12, 18)


class TestValidateDateFormat:
    """日期格式验证测试."""

    @pytest.mark.unit
    def test_valid(self):
        """测试有效日期格式"""
        validate_date_format("2024-01-02")

    @pytest.mark.unit
    def test_invalid_separator(self):
        """测试无效日期分隔符"""
        with pytest.raises(typer.Exit):
            validate_date_format("2024/01/02")

    @pytest.mark.unit
    def test_invalid_format(self):
        """测试无效日期格式"""
        with pytest.raises(typer.Exit):
            validate_date_format("20240102")

    @pytest.mark.unit
    def test_invalid_date(self):
        """测试无效日期"""
        with pytest.raises(typer.Exit):
            validate_date_format("2024-13-01")  # 无效月份

        with pytest.raises(typer.Exit):
            validate_date_format("2024-01-32")  # 无效日期

    @pytest.mark.unit
    def test_leap_year(self):
        """测试闰年日期"""
        validate_date_format("2024-02-29")  # 2024 是闰年

        with pytest.raises(typer.Exit):
            validate_date_format("2023-02-29")  # 2023 不是闰年


class TestValidateInstrumentParams:
    """标识符参数验证测试."""

    @pytest.mark.unit
    def test_date_range_valid(self):
        """测试有效的日期范围（start <= end）"""
        # 不应抛出异常
        validate_instrument_params(
            date=None,
            ticker="000001",
            standard_ticker=None,
            instrument_id=None,
            start="2024-01-01",
            end="2024-01-31",
        )

    @pytest.mark.unit
    def test_date_range_equal(self):
        """测试相等的日期范围（start == end）"""
        # 不应抛出异常
        validate_instrument_params(
            date=None,
            ticker="000001",
            standard_ticker=None,
            instrument_id=None,
            start="2024-01-15",
            end="2024-01-15",
        )

    @pytest.mark.unit
    def test_date_range_invalid(self):
        """测试无效的日期范围（start > end）"""
        with pytest.raises(typer.BadParameter, match="不能晚于"):
            validate_instrument_params(
                date=None,
                ticker="000001",
                standard_ticker=None,
                instrument_id=None,
                start="2024-12-31",
                end="2024-01-01",
            )
