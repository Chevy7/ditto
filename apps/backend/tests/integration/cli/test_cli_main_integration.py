"""CLI 主命令集成测试.

测试主命令帮助、版本以及全局选项。
"""

import pytest
from ditto_apps.cli.main import app
from typer.testing import CliRunner

runner = CliRunner()

# 集成测试串行执行，避免并发副作用
# cli_test: 禁用 observability 自动重置，避免 I/O 冲突
pytestmark = [pytest.mark.integration, pytest.mark.serial, pytest.mark.cli_test]


def test_main_help() -> None:
    """测试主命令帮助信息."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "Ditto" in result.stdout
    assert "init" in result.stdout
    assert "data" in result.stdout
    assert "query" in result.stdout
    assert "ops" in result.stdout
    assert "serve" in result.stdout
    assert "version" in result.stdout


def test_version_command() -> None:
    """测试版本命令."""
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert "ditto-cli" in result.stdout


def test_verbose_flag() -> None:
    """测试详细输出模式."""
    result = runner.invoke(app, ["--verbose", "version"])
    assert result.exit_code == 0
    assert "ditto-cli" in result.stdout


def test_init_help() -> None:
    """测试 init 命令组帮助."""
    result = runner.invoke(app, ["init", "--help"])
    assert result.exit_code == 0
    assert "config" in result.stdout
    assert "db" in result.stdout
    assert "dq" not in result.stdout


def test_data_help() -> None:
    """测试 Data Layer v2 data 命令组帮助."""
    result = runner.invoke(app, ["data", "--help"])
    assert result.exit_code == 0
    assert "probe-proxy" in result.stdout
    assert "doctor" in result.stdout
    assert "wave" in result.stdout
    assert "backup" in result.stdout
    assert "bootstrap" in result.stdout


def test_query_help() -> None:
    """测试 query 命令组帮助."""
    result = runner.invoke(app, ["query", "--help"])
    assert result.exit_code == 0
    assert "metadata" in result.stdout
    assert "market" in result.stdout
