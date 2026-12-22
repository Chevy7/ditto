"""ConfigProvider Data 配置测试."""

import multiprocessing
import os
import sys
from pathlib import Path
from typing import Any, cast

import pytest
from dishka import make_container
from ditto_apps.registry.infra import config as config_module
from ditto_apps.registry.infra.config import ConfigProvider
from ditto_data.config import (
    DataSourceSettings,
    FileStorageSettings,
)
from ditto_data.config.data_store import DataStoreSettings
from ditto_platform.foundation import ConfigLoader


class TestConfigProviderData:
    """ConfigProvider Data 配置测试类."""

    def test_data_store_settings_provider(self, monkeypatch):
        """测试 data_store_settings provider."""
        # 设置环境
        monkeypatch.setenv("ENVIRONMENT", "testing")

        # 创建容器
        container = make_container(ConfigProvider())

        # 获取 data_store_settings
        settings = container.get(DataStoreSettings)

        # 验证
        assert isinstance(settings, DataStoreSettings)
        assert settings.data_root is not None
        assert settings.resolved_sqlite_path is not None

        # 清理
        container.close()

    def test_ditto_data_root_overrides_environment_config(
        self,
        monkeypatch,
        tmp_path: Path,
    ) -> None:
        """Docker 使用的 DITTO_DATA_ROOT 必须覆盖环境配置文件。"""
        container_data_root = tmp_path / "container-data"
        monkeypatch.setenv("ENVIRONMENT", "testing")
        monkeypatch.setenv("DITTO_DATA_ROOT", str(container_data_root))

        container = make_container(ConfigProvider())
        try:
            settings = container.get(DataStoreSettings)
            assert settings.data_root == container_data_root
        finally:
            container.close()

    def test_data_source_settings_provider(self, monkeypatch):
        """测试 data_source_settings provider."""
        # 设置环境
        monkeypatch.setenv("ENVIRONMENT", "testing")

        # 创建容器
        container = make_container(ConfigProvider())

        # 获取 data_source_settings
        data_source_settings = container.get(DataSourceSettings)

        # 验证
        assert isinstance(data_source_settings, DataSourceSettings)
        assert data_source_settings.http_base_url is not None
        assert data_source_settings.http_timeout > 0
        assert data_source_settings.retry_max_attempts > 0

        # 清理
        container.close()

    def test_blank_optional_secret_values_use_model_defaults(self, monkeypatch) -> None:
        """Empty env-file fields must not become invalid None-valued secrets."""
        monkeypatch.setattr(
            config_module,
            "load_env_file",
            lambda _loader, _name: {
                "tushare_token": None,
                "fred_api_key": None,
            },
        )
        monkeypatch.setattr(
            config_module,
            "_load_keyring_secret",
            lambda _service, _key: None,
        )

        settings = ConfigProvider().data_source_settings(cast(ConfigLoader, object()))

        assert settings.tushare_token == ""
        assert settings.fred_api_key == ""

    def test_workstation_tushare_endpoint_overrides_repository_default(
        self, monkeypatch
    ):
        monkeypatch.setenv("TUSHARE_HTTP_BASE_URL", "https://tushare-gateway.example")
        monkeypatch.setattr(config_module, "_load_keyring_secret", lambda *_: None)
        monkeypatch.setattr(
            config_module,
            "load_env_file",
            lambda *_: {"http_base_url": "http://api.tushare.pro"},
        )
        settings = ConfigProvider().data_source_settings(cast(ConfigLoader, object()))
        assert settings.http_base_url == "https://tushare-gateway.example"

    def test_runtime_secret_preload_populates_parent_memory(self, monkeypatch) -> None:
        """Parent resolves provider and SMTP secrets before worker spawn/fork."""
        secret_vars = (
            "TUSHARE_TOKEN",
            "FRED_API_KEY",
            "FUYAO_API_KEY",
            "EMAIL_PASSWORD",
        )
        for env_var in (*secret_vars, "DITTO_KEYRING_PRELOADED"):
            monkeypatch.setenv(env_var, "")
            monkeypatch.delenv(env_var, raising=False)
        monkeypatch.setattr(config_module, "_PRELOADED_KEYRING_SECRETS", {})
        monkeypatch.setattr(
            config_module,
            "_read_keyring_secret",
            lambda service, key: f"{service}-{key}-secret",
        )

        config_module.preload_runtime_secrets()

        assert config_module._PRELOADED_KEYRING_SECRETS == {
            ("tushare", "token"): "tushare-token-secret",
            ("fred", "api_key"): "fred-api_key-secret",
            ("fuyao", "api_key"): "fuyao-api_key-secret",
            ("notification", "email_password"): "notification-email_password-secret",
        }
        assert os.environ["TUSHARE_TOKEN"] == "tushare-token-secret"
        assert os.environ["FRED_API_KEY"] == "fred-api_key-secret"
        assert os.environ["FUYAO_API_KEY"] == "fuyao-api_key-secret"
        assert os.environ["EMAIL_PASSWORD"] == "notification-email_password-secret"

    def test_preloaded_runtime_secrets_propagate_across_spawn_subprocess(
        self, monkeypatch
    ) -> None:
        """Real spawn subprocess inherits preloaded secrets with 0 keyring calls."""
        secret_vars = (
            "TUSHARE_TOKEN",
            "FRED_API_KEY",
            "FUYAO_API_KEY",
            "EMAIL_PASSWORD",
        )
        for env_var in (*secret_vars, "DITTO_KEYRING_PRELOADED"):
            monkeypatch.setenv(env_var, "")
            monkeypatch.delenv(env_var, raising=False)
        monkeypatch.setattr(config_module, "_PRELOADED_KEYRING_SECRETS", {})
        monkeypatch.setattr(
            config_module,
            "_read_keyring_secret",
            lambda service, key: f"spawn-{service}-{key}",
        )

        config_module.preload_runtime_secrets()

        ctx = multiprocessing.get_context("spawn")
        queue: Any = ctx.Queue()
        proc = ctx.Process(target=_spawn_child_resolve_secrets, args=(queue,))
        proc.start()
        proc.join(timeout=30.0)
        assert proc.exitcode == 0

        resolved, keyring_calls = queue.get(timeout=5.0)
        assert keyring_calls == 0
        assert resolved == {
            "TUSHARE_TOKEN": "spawn-tushare-token",
            "FRED_API_KEY": "spawn-fred-api_key",
            "FUYAO_API_KEY": "spawn-fuyao-api_key",
            "EMAIL_PASSWORD": "spawn-notification-email_password",
        }

    def test_preloaded_absent_secrets_skip_keyring_in_spawn_and_keep_fallback(
        self, monkeypatch
    ) -> None:
        """Spawn children skip keyring for absent keys and preserve file fallback."""
        secret_vars = (
            "TUSHARE_TOKEN",
            "FRED_API_KEY",
            "FUYAO_API_KEY",
            "EMAIL_PASSWORD",
        )
        for env_var in (*secret_vars, "DITTO_KEYRING_PRELOADED"):
            monkeypatch.setenv(env_var, "")
            monkeypatch.delenv(env_var, raising=False)
        monkeypatch.setattr(config_module, "_PRELOADED_KEYRING_SECRETS", {})
        monkeypatch.setattr(
            config_module,
            "_read_keyring_secret",
            lambda service, key: (
                "spawn-tushare-only" if (service, key) == ("tushare", "token") else None
            ),
        )

        config_module.preload_runtime_secrets()

        # Absent secrets must NEVER be populated as empty strings in os.environ.
        assert os.environ.get("TUSHARE_TOKEN") == "spawn-tushare-only"
        assert "FRED_API_KEY" not in os.environ
        assert "FUYAO_API_KEY" not in os.environ
        assert "EMAIL_PASSWORD" not in os.environ

        ctx = multiprocessing.get_context("spawn")
        queue: Any = ctx.Queue()
        proc = ctx.Process(target=_spawn_child_resolve_secrets, args=(queue,))
        proc.start()
        proc.join(timeout=30.0)
        assert proc.exitcode == 0

        resolved, keyring_calls = queue.get(timeout=5.0)
        assert keyring_calls == 0
        assert resolved == {
            "TUSHARE_TOKEN": "spawn-tushare-only",
            "FRED_API_KEY": None,
            "FUYAO_API_KEY": None,
            "EMAIL_PASSWORD": None,
        }

        # Config-file fallback must still apply when Keychain returned None.
        monkeypatch.setattr(
            config_module,
            "load_env_file",
            lambda _loader, name: (
                {"tushare_token": "file-tushare", "fred_api_key": "file-fred"}
                if name == "data_source"
                else {"email_password": "file-email-password"}
            ),
        )
        provider = ConfigProvider()
        ds_settings = provider.data_source_settings(cast(ConfigLoader, object()))
        notif_settings = provider.notification_settings(cast(ConfigLoader, object()))
        assert ds_settings.tushare_token == "spawn-tushare-only"
        assert ds_settings.fred_api_key == "file-fred"
        assert notif_settings.email_password == "file-email-password"

    def test_runtime_secret_preload_skips_keychain_when_env_vars_are_set(
        self, monkeypatch
    ) -> None:
        """Env-provided secrets must bypass Keychain completely during preload."""
        monkeypatch.setenv("TUSHARE_TOKEN", "env-tushare")
        monkeypatch.setenv("FRED_API_KEY", "env-fred")
        monkeypatch.setenv("FUYAO_API_KEY", "env-fuyao")
        monkeypatch.setenv("EMAIL_PASSWORD", "env-email")
        monkeypatch.setenv("DITTO_KEYRING_PRELOADED", "")
        monkeypatch.delenv("DITTO_KEYRING_PRELOADED", raising=False)
        monkeypatch.setattr(config_module, "_PRELOADED_KEYRING_SECRETS", {})

        def fail_read(service: str, key: str) -> str | None:
            raise AssertionError(f"Keychain must not be touched for {(service, key)}")

        monkeypatch.setattr(config_module, "_read_keyring_secret", fail_read)

        config_module.preload_runtime_secrets()

        assert config_module._PRELOADED_KEYRING_SECRETS == {}

    def test_ditto_log_dir_overrides_logs_path_and_precedes_legacy_log_dir(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        """DITTO_LOG_DIR must be honored by load_data_store_settings."""
        canonical = tmp_path / "canonical-logs"
        legacy = tmp_path / "legacy-logs"
        monkeypatch.setenv("ENVIRONMENT", "testing")
        monkeypatch.setenv("DITTO_LOG_DIR", str(canonical))
        monkeypatch.setenv("LOG_DIR", str(legacy))

        settings = config_module.load_data_store_settings()

        assert settings.paths.utility.logs == canonical

    def test_production_data_source_uses_https_and_env_files_have_no_utf8_bom(
        self,
    ) -> None:
        """Production Tushare uses HTTPS and config env files have no UTF-8 BOM."""
        repo_root = Path(__file__).resolve().parents[4]
        prod_env = repo_root / "config" / "production" / "data_source.env"
        prod_text = prod_env.read_text(encoding="utf-8")
        assert "HTTP_BASE_URL=https://api.tushare.pro" in prod_text
        assert "http://api.tushare.pro" not in prod_text

        bom_files = [
            p.relative_to(repo_root).as_posix()
            for p in sorted((repo_root / "config").rglob("*.env"))
            if p.read_bytes().startswith(b"\xef\xbb\xbf")
        ]
        assert bom_files == []

    @pytest.mark.parametrize(
        ("env", "keychain", "expected"),
        [
            ("env", "keychain", "env"),
            (None, "keychain", "keychain"),
            (None, None, "file"),
        ],
    )
    def test_notification_secret_precedence(
        self, monkeypatch, env: str | None, keychain: str | None, expected: str
    ) -> None:
        if env is None:
            monkeypatch.delenv("EMAIL_PASSWORD", raising=False)
        else:
            monkeypatch.setenv("EMAIL_PASSWORD", env)
        monkeypatch.setattr(
            config_module, "_load_keyring_secret", lambda _service, _key: keychain
        )
        monkeypatch.setattr(
            config_module,
            "load_env_file",
            lambda _loader, _name: {"email_password": "file"},
        )
        settings = ConfigProvider().notification_settings(cast(ConfigLoader, object()))
        assert settings.email_password == expected

    def test_preloaded_secret_avoids_worker_keychain_io(self, monkeypatch) -> None:
        """Forked workers inherit parent memory and do not reopen Keychain."""
        monkeypatch.setattr(
            config_module,
            "_PRELOADED_KEYRING_SECRETS",
            {("tushare", "token"): "parent-resolved-secret"},
        )

        def fail_read(_service: str, _key: str) -> str | None:
            raise AssertionError("worker attempted Keychain I/O")

        monkeypatch.setattr(config_module, "_read_keyring_secret", fail_read)

        assert (
            config_module._load_keyring_secret("tushare", "token")
            == "parent-resolved-secret"
        )

    def test_read_keyring_secret_times_out_when_prompt_blocked(
        self, monkeypatch
    ) -> None:
        """无 GUI 进程的钥匙串阻塞读取必须限时降级，不得悬挂守护进程（#613）。"""
        import time
        from unittest.mock import Mock

        fake_keyring = Mock()
        fake_keyring.get_password.side_effect = lambda *_: time.sleep(5)
        monkeypatch.setitem(sys.modules, "keyring", fake_keyring)
        monkeypatch.setattr(config_module, "_KEYRING_READ_TIMEOUT_SECONDS", 0.2)

        start = time.monotonic()
        result = config_module._read_keyring_secret("tushare", "token")

        assert result is None
        assert time.monotonic() - start < 3

    def test_read_keyring_secret_passes_value_through(self, monkeypatch) -> None:
        """正常路径毫秒级返回原值。"""
        from unittest.mock import Mock

        fake_keyring = Mock()
        fake_keyring.get_password.return_value = "secret-value"
        monkeypatch.setitem(sys.modules, "keyring", fake_keyring)

        assert config_module._read_keyring_secret("tushare", "token") == "secret-value"

    def test_file_storage_settings_provider(self, monkeypatch):
        """测试 file_storage_settings provider."""
        # 设置环境
        monkeypatch.setenv("ENVIRONMENT", "testing")

        # 创建容器
        container = make_container(ConfigProvider())

        # 获取 file_storage_settings
        file_storage_settings = container.get(FileStorageSettings)

        # 验证
        assert isinstance(file_storage_settings, FileStorageSettings)
        assert file_storage_settings.data_root is not None
        assert file_storage_settings.log_root is not None
        assert file_storage_settings.backup_root is not None
        assert file_storage_settings.temp_root is not None

        # 清理
        container.close()

    def test_all_data_settings_together(self, monkeypatch):
        """测试所有 Data 配置一起获取."""
        # 设置环境
        monkeypatch.setenv("ENVIRONMENT", "testing")

        # 创建容器
        container = make_container(ConfigProvider())

        # 获取所有配置
        data_store_settings = container.get(DataStoreSettings)
        data_source_settings = container.get(DataSourceSettings)
        file_storage_settings = container.get(FileStorageSettings)

        # 验证所有配置都正确
        assert isinstance(data_store_settings, DataStoreSettings)
        assert isinstance(data_source_settings, DataSourceSettings)
        assert isinstance(file_storage_settings, FileStorageSettings)

        # 验证单例特性：多次获取是同一实例
        data_store_settings_2 = container.get(DataStoreSettings)
        assert data_store_settings is data_store_settings_2

        # 清理
        container.close()


def _spawn_child_resolve_secrets(queue: Any) -> None:
    """Subprocess entrypoint verifying spawn workers never touch keyring."""
    import types

    calls = 0

    def _forbidden_get_password(_service: str, _key: str) -> str | None:
        nonlocal calls
        calls += 1
        return None

    class _FakeKeyringModule(types.ModuleType):
        get_password = staticmethod(_forbidden_get_password)

    sys.modules["keyring"] = _FakeKeyringModule("keyring")

    from ditto_apps.registry.infra.config import resolve_runtime_secret

    resolved = {
        "TUSHARE_TOKEN": resolve_runtime_secret("TUSHARE_TOKEN", "tushare", "token"),
        "FRED_API_KEY": resolve_runtime_secret("FRED_API_KEY", "fred", "api_key"),
        "FUYAO_API_KEY": resolve_runtime_secret("FUYAO_API_KEY", "fuyao", "api_key"),
        "EMAIL_PASSWORD": resolve_runtime_secret(
            "EMAIL_PASSWORD", "notification", "email_password"
        ),
    }
    queue.put((resolved, calls))


def test_settings_log_to_console_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LOG_TO_CONSOLE / DITTO_LOG_TO_CONSOLE env vars override observability.env."""
    from ditto_platform.foundation.config.environment import Environment

    prod_dir = tmp_path / "config" / "production"
    prod_dir.mkdir(parents=True)
    (prod_dir / "system.env").write_text(
        "ENVIRONMENT=production\nTIMEZONE=Asia/Shanghai\nDEBUG=false\n",
        encoding="utf-8",
    )
    (prod_dir / "observability.env").write_text(
        "LOG_LEVEL=INFO\nLOG_FORMAT=json\nLOG_TO_CONSOLE=true\nLOG_TO_FILE=true\n",
        encoding="utf-8",
    )
    loader = ConfigLoader(Environment.PRODUCTION, config_root=tmp_path)
    provider = ConfigProvider()

    monkeypatch.delenv("DITTO_LOG_TO_CONSOLE", raising=False)
    monkeypatch.delenv("LOG_TO_CONSOLE", raising=False)
    assert (
        provider.settings(loader, Environment.PRODUCTION).observability.log_to_console
        is True
    )

    monkeypatch.setenv("LOG_TO_CONSOLE", "false")
    assert (
        provider.settings(loader, Environment.PRODUCTION).observability.log_to_console
        is False
    )

    monkeypatch.setenv("DITTO_LOG_TO_CONSOLE", "true")
    assert (
        provider.settings(loader, Environment.PRODUCTION).observability.log_to_console
        is True
    )


def test_data_source_settings_resolves_optional_twelvedata_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DITTO_DATA_TWELVEDATA_API_KEY overrides TWELVEDATA_API_KEY and config file."""
    for env_var in (
        "TUSHARE_TOKEN",
        "FRED_API_KEY",
        "FUYAO_API_KEY",
        "DITTO_DATA_TWELVEDATA_API_KEY",
        "TWELVEDATA_API_KEY",
    ):
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.setattr(config_module, "_load_keyring_secret", lambda _s, _k: None)
    monkeypatch.setattr(
        config_module,
        "load_env_file",
        lambda _loader, _name: {"twelvedata_api_key": "file-td-key"},
    )
    provider = ConfigProvider()

    assert (
        provider.data_source_settings(cast(ConfigLoader, object())).twelvedata_api_key
        == "file-td-key"
    )

    monkeypatch.setenv("TWELVEDATA_API_KEY", "env-td-key")
    assert (
        provider.data_source_settings(cast(ConfigLoader, object())).twelvedata_api_key
        == "env-td-key"
    )

    monkeypatch.setenv("DITTO_DATA_TWELVEDATA_API_KEY", "prefixed-td-key")
    assert (
        provider.data_source_settings(cast(ConfigLoader, object())).twelvedata_api_key
        == "prefixed-td-key"
    )
