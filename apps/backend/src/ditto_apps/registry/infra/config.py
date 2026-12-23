"""配置 Provider（Composition Root）。"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dishka import Provider, Scope, provide
from ditto_application.config.settings import ResearchExecutionSettings, TradingSettings
from ditto_data.config import (
    DataSourceSettings,
    FileStorageSettings,
    IntradayCacheSettings,
)
from ditto_data.config.data_source_validation import DataSourceValidationProvider
from ditto_data.config.data_store import DataStoreSettings as _DataStoreSettings
from ditto_data.quality.config import DQSettings
from ditto_features.config import FeatureArtifactStoreSettings
from ditto_platform.foundation import (
    ConfigInitCoordinator,
    ConfigLoader,
    DataCache,
    DataRootInitProvider,
    Environment,
    ObservabilitySettings,
    Settings,
    SystemSettings,
    get_environment,
    logger,
)
from ditto_platform.services import NotificationSettings
from ditto_strategy.runs.artifact_evidence import ArtifactFileLayout

from ditto_apps.config import RuntimePaths, load_env_file, load_runtime_paths
from ditto_apps.config.runtime import RuntimeConfigurationError
from ditto_apps.registry.infra.init_providers import (
    R4RiskSchemaInitProvider,
    WorkstationDbInitProvider,
)

__all__ = [
    "ConfigProvider",
    "RuntimeFlags",
    "data_root_init_directories",
    "data_root_init_directories_from_data_store",
    "data_store_settings_type",
    "load_data_store_settings",
    "preload_runtime_secrets",
    "resolve_runtime_secret",
    "resolve_workstation_sqlite_override_from_env",
]


def resolve_workstation_sqlite_override_from_env() -> Path | None:
    """Resolve workstation.sqlite env override with DataStoreSettings precedence."""
    raw = (
        os.getenv("DITTO_WORKSTATION_SQLITE_PATH", "").strip()
        or os.getenv("DITTO_TRADING_SQLITE_PATH", "").strip()
        or os.getenv("SQLITE_PATH", "").strip()
    )
    return Path(raw).expanduser() if raw else None


def data_store_settings_type() -> type[_DataStoreSettings]:
    """Return the DI key for data store settings without re-exporting it."""
    return _DataStoreSettings


def load_data_store_settings(
    config_loader: ConfigLoader | None = None,
    runtime_paths: RuntimePaths | None = None,
) -> _DataStoreSettings:
    """加载数据存储配置。"""
    environment = get_environment()
    paths = runtime_paths or load_runtime_paths(environment)
    loader = config_loader or ConfigLoader(
        environment,
        config_root=paths.config_root,
    )
    values: dict[str, Any] = load_env_file(loader, "data_store")

    values["state_root"] = paths.state_root
    values["data_root"] = paths.data_root
    if override := os.getenv("DITTO_WORKSTATION_SQLITE_PATH", "").strip():
        values["workstation_sqlite_path"] = override
    if override := os.getenv("DITTO_TRADING_SQLITE_PATH", "").strip():
        values["trading_sqlite_path"] = override
    if override := os.getenv("SQLITE_PATH", "").strip():
        values["sqlite_path"] = override
    if override := os.getenv("DITTO_LOG_DIR") or os.getenv("LOG_DIR"):
        values["logs_path_override"] = override
    if raw_ext_dirs := os.getenv("DITTO_EXTERNAL_SIGNAL_ALLOWED_DIRS", "").strip():
        values["external_signal_allowed_dirs"] = tuple(
            Path(token.strip())
            for token in raw_ext_dirs.split(os.pathsep)
            if token.strip()
        )

    return _DataStoreSettings.model_validate(values)


def data_root_init_directories(
    data_store_settings: _DataStoreSettings,
    feature_artifact_store_settings: FeatureArtifactStoreSettings,
) -> list[str]:
    """返回组合根需要初始化的所有 data-root 相对目录。"""
    directories: list[str] = []
    seen: set[str] = set()
    for directory in (
        *data_store_settings.all_directories(),
        *feature_artifact_store_settings.all_directories(),
    ):
        if directory in seen:
            continue
        seen.add(directory)
        directories.append(directory)
    return directories


def data_root_init_directories_from_data_store(
    data_store_settings: _DataStoreSettings,
) -> list[str]:
    """从 DataStoreSettings 派生完整 data-root 初始化目录清单。"""
    return data_root_init_directories(
        data_store_settings,
        FeatureArtifactStoreSettings(data_root=data_store_settings.data_root),
    )


_RUNTIME_SECRET_REFS = (
    ("TUSHARE_TOKEN", "tushare", "token"),
    ("FRED_API_KEY", "fred", "api_key"),
    ("FUYAO_API_KEY", "fuyao", "api_key"),
    ("EMAIL_PASSWORD", "notification", "email_password"),
)
_PRELOADED_KEYRING_SECRETS: dict[tuple[str, str], str] = {}
_KEYRING_PRELOADED_ENV_VAR = "DITTO_KEYRING_PRELOADED"

# 无 GUI 进程的钥匙串密文读取限时（秒）；正常读取毫秒级，超时即视为
# 授权弹框阻塞，降级 None（交互场景用户点「始终允许」通常在 30s 内）
_KEYRING_READ_TIMEOUT_SECONDS = 30


def _is_keyring_secret_preloaded(service: str, key: str) -> bool:
    """Return whether ``(service, key)`` was already probed by a parent preload."""
    raw = os.getenv(_KEYRING_PRELOADED_ENV_VAR, "").strip()
    if not raw:
        return False
    if raw == "1":
        return True
    return f"{service}:{key}" in {
        token.strip() for token in raw.split(",") if token.strip()
    }


def _load_keyring_secret(service: str, key: str) -> str | None:
    """
    从 keyring 加载密钥（运行时降级）。

    Args:
        service: keyring 服务名称
        key: keyring 密钥名称

    Returns:
        密钥值，如果 keyring 不可用或读取失败则返回 None

    """
    secret_ref = (service, key)
    if secret_ref in _PRELOADED_KEYRING_SECRETS:
        return _PRELOADED_KEYRING_SECRETS[secret_ref]
    if _is_keyring_secret_preloaded(service, key):
        return None
    return _read_keyring_secret(service, key)


def _read_keyring_secret(service: str, key: str) -> str | None:
    """
    Read one secret from the platform backend without caching it.

    macOS 钥匙串在无 GUI 进程（守护/后台）里对密文读取可能阻塞在授权
    弹框上永不返回（#613 实测：worker 子进程卡 SecItemCopyMatching）。
    daemon 线程内限时等待，超时降级 None：缺 token 的数据集在 fetch/校验层
    响亮失败，而不是整条摄取链悬挂；daemon 线程保证阻塞的钥匙串调用
    不会在进程退出时被 join 卡死。正常读取毫秒级返回不受影响。
    """
    try:
        import keyring  # noqa: PLC0415  # 可选依赖延迟加载
    except ImportError:
        logger.debug("keyring not available, skipping", service=service)
        return None

    holder: dict[str, str | None] = {}
    done = threading.Event()

    def _read_into_holder() -> None:
        try:
            holder["value"] = keyring.get_password(service, key)
        except Exception as e:
            logger.warning("keyring read failed", service=service, error=str(e))
            holder["value"] = None
        done.set()

    # ponytail: 超时后该 daemon 线程永久滞留（每进程至多 3 个密钥）；
    # 若服务端以 fork 方式派生 worker，滞留线程持有的 C 级锁会被子进程
    # 继承（macOS 默认 spawn，概率低；correctness #613 F3）；
    # 需要可重试/隔离语义时换子进程读取
    threading.Thread(
        target=_read_into_holder,
        name=f"keyring-read-{service}",
        daemon=True,
    ).start()

    if not done.wait(timeout=_KEYRING_READ_TIMEOUT_SECONDS):
        logger.warning(
            "keyring read timed out; falling back to None",
            service=service,
            key=key,
            timeout_seconds=_KEYRING_READ_TIMEOUT_SECONDS,
        )
        return None
    return holder["value"]


def read_local_tushare_env_token(data_root: Path) -> str | None:
    """Read TUSHARE_TOKEN persisted by ``ditto setup --token`` under data_root."""
    env_file = data_root / "config" / "tushare.env"
    if not env_file.is_file():
        return None
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("TUSHARE_TOKEN="):
                val = line.split("=", 1)[1].strip()
                if val:
                    return val
    except OSError:
        return None
    return None


def resolve_runtime_secret(
    env_var: str,
    service: str,
    key: str,
    *,
    data_root: Path | None = None,
    state_root: Path | None = None,
) -> str | None:
    """Resolve one runtime secret via env var, keyring, or setup tushare.env."""
    resolved = os.getenv(env_var) or _load_keyring_secret(service, key)
    if resolved:
        return resolved
    if env_var == "TUSHARE_TOKEN":
        for root in (state_root, data_root):
            if root is not None:
                token = read_local_tushare_env_token(root)
                if token:
                    return token
    return None


def preload_runtime_secrets() -> None:
    """Resolve server secrets before Granian forks/spawns worker processes."""
    raw_existing = os.getenv(_KEYRING_PRELOADED_ENV_VAR, "").strip()
    probed: set[str] = (
        {token.strip() for token in raw_existing.split(",") if token.strip()}
        if raw_existing and raw_existing != "1"
        else set()
    )
    for env_var, service, key in _RUNTIME_SECRET_REFS:
        if os.getenv(env_var):
            continue
        probed.add(f"{service}:{key}")
        if secret := _read_keyring_secret(service, key):
            _PRELOADED_KEYRING_SECRETS[(service, key)] = secret
            # Propagate to child process env so macOS `spawn` workers and
            # `BoundedSubprocessExecutor` inherit credentials without hitting
            # headless Keychain. Never log secret values or persist to disk.
            os.environ[env_var] = secret
        elif env_var == "TUSHARE_TOKEN":
            ds_settings = load_data_store_settings()
            local_tok = read_local_tushare_env_token(
                ds_settings.resolved_state_root
            ) or read_local_tushare_env_token(ds_settings.resolved_data_root)
            if local_tok:
                os.environ[env_var] = local_tok
    if probed and raw_existing != "1":
        os.environ[_KEYRING_PRELOADED_ENV_VAR] = ",".join(sorted(probed))


@dataclass(frozen=True)
class RuntimeFlags:
    """运行时标志。"""

    pytest_running: bool
    assertions_enabled: bool
    verbose_logging: bool


def _detect_runtime_flags(environment: Environment) -> RuntimeFlags:
    pytest_running = "PYTEST_CURRENT_TEST" in os.environ

    if environment == Environment.TESTING:
        return RuntimeFlags(
            pytest_running=pytest_running,
            assertions_enabled=True,
            verbose_logging=False,
        )
    if environment == Environment.PRODUCTION:
        return RuntimeFlags(
            pytest_running=pytest_running,
            assertions_enabled=False,
            verbose_logging=False,
        )
    return RuntimeFlags(
        pytest_running=pytest_running,
        assertions_enabled=True,
        verbose_logging=True,
    )


class ConfigProvider(Provider):
    """统一配置提供者（仅在 Port 层加载配置）。"""

    scope = Scope.APP

    @provide
    def environment(self) -> Environment:
        """提供运行环境枚举。"""
        return get_environment()

    @provide
    def config_loader(
        self,
        environment: Environment,
        runtime_paths: RuntimePaths,
    ) -> ConfigLoader:
        """提供配置文件加载器。"""
        return ConfigLoader(environment, config_root=runtime_paths.config_root)

    @provide
    def runtime_paths(self, environment: Environment) -> RuntimePaths:
        """提供部署层显式运行时路径。"""
        return load_runtime_paths(environment)

    @provide
    def artifact_file_layout(self, runtime_paths: RuntimePaths) -> ArtifactFileLayout:
        """大体量证据文件布局：state root 下 per-run 持久目录（票 local-034）。"""
        return ArtifactFileLayout(runtime_paths.state_root / "strategy-artifacts")

    @provide
    def init_coordinator(
        self,
        data_store_settings: _DataStoreSettings,
        feature_artifact_store_settings: FeatureArtifactStoreSettings,
        data_source_settings: DataSourceSettings,
        environment: Environment,
    ) -> ConfigInitCoordinator:
        """配置初始化协调器（注册所有 providers）."""
        coordinator = ConfigInitCoordinator()
        coordinator.register(
            DataRootInitProvider(
                data_root_init_directories(
                    data_store_settings,
                    feature_artifact_store_settings,
                )
            )
        )
        coordinator.register(
            DataSourceValidationProvider(
                data_source_settings,
                environment=environment,
            )
        )
        workstation_db_path = data_store_settings.resolved_workstation_sqlite_path
        coordinator.register(WorkstationDbInitProvider(db_path=workstation_db_path))
        coordinator.register(R4RiskSchemaInitProvider(db_path=workstation_db_path))
        return coordinator

    @provide
    def settings(
        self,
        config_loader: ConfigLoader,
        environment: Environment,
    ) -> Settings:
        """加载系统与观测配置。"""
        system_values = load_env_file(config_loader, "system")
        system = SystemSettings.model_validate(system_values)
        system = system.model_copy(update={"environment": environment})

        observability_values = load_env_file(config_loader, "observability")
        for env_key in ("DITTO_LOG_TO_CONSOLE", "LOG_TO_CONSOLE"):
            if (raw_console := os.getenv(env_key)) is not None and raw_console.strip():
                observability_values["log_to_console"] = raw_console.strip()
                break
        observability = ObservabilitySettings.model_validate(observability_values)

        return Settings(system=system, observability=observability)

    @provide
    def data_store_settings(
        self,
        config_loader: ConfigLoader,
        runtime_paths: RuntimePaths,
    ) -> _DataStoreSettings:
        """加载数据存储配置。"""
        return load_data_store_settings(config_loader, runtime_paths)

    @provide
    def intraday_cache_settings(
        self,
        config_loader: ConfigLoader,
        runtime_paths: RuntimePaths,
    ) -> IntradayCacheSettings:
        """加载日内缓存配置，物理宿主绑定 ``cache_root / 'intraday'``。"""
        values: dict[str, Any] = load_env_file(config_loader, "intraday_cache")
        values["cache_dir"] = runtime_paths.intraday_cache_root
        return IntradayCacheSettings.model_validate(values)

    @provide
    def feature_artifact_store_settings(
        self,
        data_store_settings: _DataStoreSettings,
    ) -> FeatureArtifactStoreSettings:
        """派生 features/factors artifact 存储配置。"""
        return FeatureArtifactStoreSettings(data_root=data_store_settings.data_root)

    @provide
    def data_root(self, settings: _DataStoreSettings) -> Path:
        """提供 Parquet 数据湖根目录路径（默认等于 state_root）."""
        return settings.resolved_data_root

    @provide
    def data_source_settings(
        self,
        config_loader: ConfigLoader,
    ) -> DataSourceSettings:
        """加载数据源配置。"""
        data_source_values = load_env_file(config_loader, "data_source")
        if endpoint := os.getenv("TUSHARE_HTTP_BASE_URL"):
            data_source_values["http_base_url"] = endpoint
        for secret_key in (
            "tushare_token",
            "fred_api_key",
            "fuyao_api_key",
            "twelvedata_api_key",
        ):
            if data_source_values.get(secret_key) is None:
                data_source_values.pop(secret_key, None)

        # Token 加载优先级：环境变量 > keyring > setup 本地 config/tushare.env
        # Tushare Token
        ds_settings = load_data_store_settings()
        token: str | None = (
            os.getenv("TUSHARE_TOKEN")
            or _load_keyring_secret("tushare", "token")
            or read_local_tushare_env_token(ds_settings.resolved_state_root)
            or read_local_tushare_env_token(ds_settings.resolved_data_root)
        )
        if token:
            data_source_values["tushare_token"] = token

        # FRED API Key
        fred_api_key: str | None = os.getenv("FRED_API_KEY") or _load_keyring_secret(
            "fred", "api_key"
        )
        if fred_api_key:
            data_source_values["fred_api_key"] = fred_api_key

        # fuyao API Key（冗余源；未配置则源不创建）
        fuyao_api_key: str | None = os.getenv("FUYAO_API_KEY") or _load_keyring_secret(
            "fuyao", "api_key"
        )
        if fuyao_api_key:
            data_source_values["fuyao_api_key"] = fuyao_api_key

        # Twelve Data Free REST API Key（可选；未配置时自动降级至 Tushare + Yahoo）
        twelvedata_api_key: str | None = (
            os.getenv("DITTO_DATA_TWELVEDATA_API_KEY")
            or os.getenv("TWELVEDATA_API_KEY")
            or _load_keyring_secret("twelvedata", "api_key")
        )
        if twelvedata_api_key:
            data_source_values["twelvedata_api_key"] = twelvedata_api_key

        return DataSourceSettings.model_validate(data_source_values)

    @provide
    def file_storage_settings(
        self,
        settings: _DataStoreSettings,
    ) -> FileStorageSettings:
        """派生文件存储路径配置。"""
        return FileStorageSettings(
            data_root=settings.data_root,
            log_root=settings.paths.utility.logs,
            backup_root=settings.paths.utility.backups,
            temp_root=settings.paths.utility.temp,
        )

    @provide
    def dq_settings(
        self,
        config_loader: ConfigLoader,
        environment: Environment,
    ) -> DQSettings:
        """加载 DQ 配置并在验证前注入部署层配置根目录。"""
        dq_values = load_env_file(config_loader, "dq")
        dq_values.update(
            environment=environment.value,
            config_root=config_loader.config_root,
        )
        return DQSettings.model_validate(dq_values)

    @provide
    def notification_settings(
        self,
        config_loader: ConfigLoader,
        environment: Environment = Environment.DEVELOPMENT,
    ) -> NotificationSettings:
        """加载通知配置。"""
        values = load_env_file(config_loader, "notification")
        password = os.getenv("EMAIL_PASSWORD") or _load_keyring_secret(
            "notification", "email_password"
        )
        if password:
            values["email_password"] = password
        if webhook_url := (os.getenv("DITTO_WEBHOOK_URL") or os.getenv("WEBHOOK_URL")):
            values["webhook_url"] = webhook_url
        if tg_token := (
            os.getenv("DITTO_TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
        ):
            values["telegram_bot_token"] = tg_token
        if tg_chat := (
            os.getenv("DITTO_TELEGRAM_CHAT_ID") or os.getenv("TELEGRAM_CHAT_ID")
        ):
            values["telegram_chat_id"] = tg_chat
        raw_macos = os.getenv("DITTO_MACOS_NOTIFICATION_ENABLED", "").strip().lower()
        if raw_macos in {"1", "true", "yes"}:
            values["macos_notification_enabled"] = True
        elif raw_macos in {"0", "false", "no"} or (
            environment == Environment.TESTING
            and "macos_notification_enabled" not in values
        ):
            values["macos_notification_enabled"] = False
        return NotificationSettings.model_validate(values)

    @provide
    def trading_settings(self) -> TradingSettings:
        """加载交易配置（通过环境变量覆盖，无需配置文件）。"""
        values: dict[str, Any] = {}
        if override := os.getenv("DITTO_TRADING_CALENDAR_START"):
            values["trading_calendar_start"] = override
        if override := os.getenv("DITTO_TRADING_CALENDAR_END"):
            values["trading_calendar_end"] = override
        return TradingSettings(**values) if values else TradingSettings()

    @provide
    def research_execution_settings(
        self,
        environment: Environment,
    ) -> ResearchExecutionSettings:
        """
        R3 研究执行 bundle 配置.

        解析优先级（每个字段独立）::

            production: 完整且同提交的 Git SHA + Python 环境身份 SHA-256
            development/testing: 环境变量 > 确定性 fallback

        构建系统负责注入版本；运行时不读取 checkout 或工具链文件。
        """
        code_version = _resolve_research_code_version(environment)
        lock_hash = _resolve_research_environment_lock_hash(environment)
        if environment is Environment.PRODUCTION:
            return _production_research_execution_settings(
                code_version=code_version,
                environment_lock_hash=lock_hash,
            )

        values: dict[str, Any] = {}
        if code_version:
            values["code_version"] = code_version
        if lock_hash:
            values["environment_lock_hash"] = lock_hash
        return (
            ResearchExecutionSettings(**values)
            if values
            else ResearchExecutionSettings()
        )

    @provide
    def runtime_flags(self, environment: Environment) -> RuntimeFlags:
        """提供运行时标志。"""
        return _detect_runtime_flags(environment)

    @provide
    def data_cache(self) -> DataCache[Any]:
        """提供数据缓存实例（应用级单例）。"""
        return DataCache[Any](ttl_seconds=300, max_size=10000)


_FULL_GIT_SHA = re.compile(r"[0-9a-f]{40}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _production_research_execution_settings(
    *,
    code_version: str | None,
    environment_lock_hash: str | None,
) -> ResearchExecutionSettings:
    """Require one exact release commit and dependency lock in production."""
    if code_version is None or _FULL_GIT_SHA.fullmatch(code_version) is None:
        raise RuntimeConfigurationError(
            "DITTO_RESEARCH_CODE_VERSION must be a full lowercase Git SHA in production"
        )
    if (
        environment_lock_hash is None
        or _SHA256.fullmatch(environment_lock_hash) is None
    ):
        raise RuntimeConfigurationError(
            "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH must be a production SHA-256"
        )
    product_git_sha = os.getenv("DITTO_GIT_SHA")
    if product_git_sha != code_version:
        raise RuntimeConfigurationError(
            "DITTO_GIT_SHA must equal DITTO_RESEARCH_CODE_VERSION in production"
        )
    return ResearchExecutionSettings(
        code_version=code_version,
        environment_lock_hash=environment_lock_hash,
    )


def _resolve_research_code_version(environment: Environment) -> str | None:
    """Resolve code version only from deployment metadata."""
    del environment
    return os.getenv("DITTO_RESEARCH_CODE_VERSION") or None


def _resolve_research_environment_lock_hash(environment: Environment) -> str | None:
    """Resolve lock hash only from deployment metadata."""
    del environment
    return os.getenv("DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH") or None
