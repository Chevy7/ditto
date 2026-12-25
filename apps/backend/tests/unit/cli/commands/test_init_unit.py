"""CLI 初始化命令单元测试."""

from pathlib import Path

import pytest
from ditto_apps.cli.commands import init
from pytest_mock import MockerFixture
from typer import Context, Exit


@pytest.fixture
def mock_ctx():
    """创建 typer.Context mock."""
    from unittest.mock import MagicMock

    ctx = MagicMock(spec=Context)
    ctx.obj = {"data_root": None, "verbose": False}
    return ctx


@pytest.mark.unit
class TestInitConfigCommand:
    """测试 init config 命令。"""

    def test_init_config_uses_default_data_root(self, mocker: MockerFixture, mock_ctx):
        """测试使用默认数据根目录。"""
        # Arrange
        from ditto_platform.foundation import InitScope

        mocker.patch(
            "ditto_apps.cli.commands.init._load_data_root",
            return_value=Path("/mock/data"),
        )

        mock_coordinator = mocker.Mock()
        mock_coordinator.initialize.return_value = {
            "dq_config": mocker.Mock(
                success=True, skipped=False, message="DQ配置已初始化"
            ),
            "database_schema": mocker.Mock(
                success=True, skipped=False, message="数据库Schema已初始化"
            ),
        }
        mocker.patch(
            "ditto_apps.cli.commands.init._make_coordinator",
            return_value=mock_coordinator,
        )

        # Act
        init.config(mock_ctx, data_root=None, force=False)

        # Assert
        assert mock_coordinator.initialize.call_count == 1
        call_args = mock_coordinator.initialize.call_args
        assert call_args.kwargs["scope"] == InitScope.STARTUP
        assert call_args.kwargs["data_root"] == Path("/mock/data")

    def test_init_config_with_custom_data_root(self, mocker: MockerFixture, mock_ctx):
        """测试指定自定义数据根目录。"""
        # Arrange
        custom_root = "/custom/path"
        mock_coordinator = mocker.Mock()
        mock_coordinator.initialize.return_value = {
            "dq_config": mocker.Mock(
                success=True, skipped=False, message="DQ配置已初始化"
            ),
        }
        mocker.patch(
            "ditto_apps.cli.commands.init._make_coordinator",
            return_value=mock_coordinator,
        )

        # Act
        init.config(mock_ctx, data_root=custom_root, force=False)

        # Assert
        call_args = mock_coordinator.initialize.call_args
        assert call_args.kwargs["data_root"] == Path(custom_root)

    def test_init_config_with_force_flag(self, mocker: MockerFixture, mock_ctx):
        """测试强制重新初始化。"""
        # Arrange
        from ditto_platform.foundation import InitScope

        mock_coordinator = mocker.Mock()
        mock_coordinator.initialize.return_value = {}
        mocker.patch(
            "ditto_apps.cli.commands.init._make_coordinator",
            return_value=mock_coordinator,
        )

        # Act
        init.config(mock_ctx, data_root=None, force=True)

        # Assert
        call_args = mock_coordinator.initialize.call_args
        assert call_args.kwargs["scope"] == InitScope.ALWAYS
        assert call_args.kwargs["force"] is True

    def test_init_config_handles_failure(self, mocker: MockerFixture, mock_ctx):
        """测试初始化失败时正确处理。"""
        # Arrange
        mock_coordinator = mocker.Mock()
        mock_coordinator.initialize.return_value = {
            "dq_config": mocker.Mock(
                success=False, skipped=False, message="初始化失败"
            ),
        }
        mocker.patch(
            "ditto_apps.cli.commands.init._make_coordinator",
            return_value=mock_coordinator,
        )

        # Act & Assert
        with pytest.raises(Exit):
            init.config(mock_ctx, data_root=None, force=False)

    def test_make_coordinator_registers_data_store_dirs_without_retired_v1_factor_dirs(
        self,
        tmp_path: Path,
        mocker: MockerFixture,
    ) -> None:
        """CLI 初始化协调器仅创建活跃数据目录，不再创建退役 v1 因子物化目录。"""
        from ditto_data.config.data_store import DataStoreSettings
        from ditto_platform.foundation import InitScope

        data_root = tmp_path / "data"
        mocker.patch(
            "ditto_apps.cli.commands.init.load_data_store_settings",
            return_value=DataStoreSettings(data_root=data_root),
        )

        coordinator = init._make_coordinator()
        results = coordinator.initialize(scope=InitScope.STARTUP, data_root=data_root)

        assert results["data_root"].success
        assert (data_root / "market" / "stock" / "bars" / "daily").is_dir()
        assert not (data_root / "factors" / "factors_narrow").exists()


@pytest.mark.unit
class TestInitDBCommand:
    """测试 init db 命令。"""

    def test_init_db_filters_results(
        self,
        mocker: MockerFixture,
        mock_ctx,
        capsys: pytest.CaptureFixture[str],
    ):
        """测试只显示数据库相关结果（含 metadata_db，不含 data_root）。"""
        # Arrange
        from ditto_platform.foundation import InitScope

        mock_coordinator = mocker.Mock()
        mock_coordinator.initialize.return_value = {
            "data_root": mocker.Mock(success=True, skipped=False, message="目录已创建"),
            "metadata_db": mocker.Mock(
                success=True, skipped=False, message="数据库Schema已初始化"
            ),
        }
        mocker.patch(
            "ditto_apps.cli.commands.init._make_coordinator",
            return_value=mock_coordinator,
        )

        # Act
        init.db(mock_ctx, data_root=None, force=False)
        captured = capsys.readouterr().out

        # Assert - 观察实际 CLI 输出：包含 metadata_db 且过滤掉 data_root
        assert "metadata_db" in captured
        assert "数据库Schema已初始化" in captured
        assert "data_root" not in captured
        assert "目录已创建" not in captured
        assert (
            mock_coordinator.initialize.call_args.kwargs["scope"] == InitScope.STARTUP
        )

    def test_init_db_fails_closed_when_no_db_provider_matches(
        self, mocker: MockerFixture, mock_ctx
    ) -> None:
        """若未匹配任何数据库提供者，禁止静默成功。"""
        mock_coordinator = mocker.Mock()
        mock_coordinator.initialize.return_value = {
            "data_root": mocker.Mock(success=True, skipped=False, message="目录已创建"),
        }
        mocker.patch(
            "ditto_apps.cli.commands.init._make_coordinator",
            return_value=mock_coordinator,
        )

        with pytest.raises(Exit) as exc_info:
            init.db(mock_ctx, data_root=None, force=False)
        assert exc_info.value.exit_code == 1
