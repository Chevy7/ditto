"""数据存储配置 - 统一管理所有存储路径配置。"""

from __future__ import annotations

from pathlib import Path
from typing import final

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# 路径组：纯计算对象，按子域分组路径推导
# ---------------------------------------------------------------------------


class _MarketPaths:
    """市场数据路径组."""

    __slots__ = ("_root",)

    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def stock_bars(self) -> Path:
        """股票日线行情路径."""
        return self._root / "market" / "stock" / "bars" / "daily"

    @property
    def etf_bars(self) -> Path:
        """ETF 日线行情路径."""
        return self._root / "market" / "etf" / "bars" / "daily"

    @property
    def index_bars(self) -> Path:
        """指数日线行情路径."""
        return self._root / "market" / "index" / "bars" / "daily"

    @property
    def global_index_bars(self) -> Path:
        """全球指数日线行情路径."""
        return self._root / "market" / "index" / "global_bars"

    @property
    def stock_status(self) -> Path:
        """股票状态路径."""
        return self._root / "market" / "stock" / "status"

    @property
    def etf_status(self) -> Path:
        """ETF 状态路径."""
        return self._root / "market" / "etf" / "status"

    @property
    def stock_adj(self) -> Path:
        """股票复权因子路径."""
        return self._root / "market" / "stock" / "adj"

    @property
    def etf_adj(self) -> Path:
        """ETF 复权因子路径."""
        return self._root / "market" / "etf" / "adj"

    @property
    def etf_nav(self) -> Path:
        """ETF 净值路径."""
        return self._root / "market" / "etf" / "nav"

    @property
    def stock_limit(self) -> Path:
        """涨跌停价格路径（#517）."""
        return self._root / "market" / "stock" / "limit"

    @property
    def limit_list(self) -> Path:
        """涨跌停/炸板名单路径（#519）."""
        return self._root / "market" / "stock" / "limit_list"

    @property
    def fund_share(self) -> Path:
        """基金份额路径（#522）."""
        return self._root / "market" / "etf" / "fund_share"

    def directories(self) -> list[str]:
        """该子域下的所有相对目录."""
        return [
            "market/stock/bars/daily",
            "market/etf/bars/daily",
            "market/index/bars/daily",
            "market/index/global_bars",
            "market/stock/status",
            "market/etf/status",
            "market/stock/adj",
            "market/etf/adj",
            "market/etf/nav",
            "market/stock/limit",
            "market/stock/limit_list",
            "market/etf/fund_share",
        ]


class _CapitalPaths:
    """资金流路径组（#518-#523 数据集路径对齐真实接线）."""

    __slots__ = ("_root",)

    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def margin(self) -> Path:
        """融资融券路径."""
        return self._root / "capital" / "margin"

    @property
    def moneyflow(self) -> Path:
        """个股资金流向路径（#518）."""
        return self._root / "capital" / "moneyflow"

    @property
    def cyq_perf(self) -> Path:
        """每日筹码及胜率路径（#523）."""
        return self._root / "capital" / "cyq_perf"

    @property
    def top_list(self) -> Path:
        """龙虎榜个股明细路径（#519）."""
        return self._root / "capital" / "top_list"

    @property
    def top_inst(self) -> Path:
        """龙虎榜席位明细路径（#519）."""
        return self._root / "capital" / "top_inst"

    def directories(self) -> list[str]:
        """该子域下的所有相对目录."""
        return [
            "capital/margin",
            "capital/moneyflow",
            "capital/cyq_perf",
            "capital/top_list",
            "capital/top_inst",
        ]


class _FundamentalPaths:
    """基本面路径组."""

    __slots__ = ("_root",)

    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def financial(self) -> Path:
        """财务数据路径."""
        return self._root / "fundamental" / "financial"

    @property
    def fina_indicator(self) -> Path:
        """官方口径财务指标路径（#521）."""
        return self._root / "fundamental" / "fina_indicator"

    def directories(self) -> list[str]:
        """该子域下的所有相对目录."""
        return [
            "fundamental/financial",
            "fundamental/fina_indicator",
        ]


class _MacroPaths:
    """宏观路径组."""

    __slots__ = ("_root",)

    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def indicators(self) -> Path:
        """宏观指标路径."""
        return self._root / "macro" / "indicators"

    def directories(self) -> list[str]:
        """该子域下的所有相对目录."""
        return ["macro/indicators"]


class _UtilityPaths:
    """通用路径组（日志、备份、临时、数据库等）."""

    __slots__ = ("_logs_override", "_root")

    def __init__(self, root: Path, logs_override: Path | None = None) -> None:
        self._root = root
        self._logs_override = logs_override

    @property
    def logs(self) -> Path:
        """日志存储路径（支持覆盖）."""
        return self._logs_override or self._root / "logs"

    @property
    def backups(self) -> Path:
        """备份存储路径."""
        return self._root / "backups"

    @property
    def temp(self) -> Path:
        """临时文件存储路径."""
        return self._root / "temp"

    @property
    def provider_payloads(self) -> Path:
        """不可变 provider 响应归档路径."""
        return self._root / "provider_payloads"

    def directories(self) -> list[str]:
        """该子域下的所有相对目录."""
        return ["logs", "backups", "temp", "provider_payloads"]


@final
class PathGroups:
    """
    路径组聚合 — 按子域分组访问数据路径.

    用法::

        settings = DataStoreSettings(data_root=Path("/data"))
        settings.paths.market.stock_bars   # /data/market/stock/bars/daily
        settings.paths.capital.moneyflow   # /data/capital/moneyflow
    """

    __slots__ = ("_capital", "_fundamental", "_macro", "_market", "_utility")

    def __init__(self, root: Path, logs_override: Path | None = None) -> None:
        self._market = _MarketPaths(root)
        self._capital = _CapitalPaths(root)
        self._fundamental = _FundamentalPaths(root)
        self._macro = _MacroPaths(root)
        self._utility = _UtilityPaths(root, logs_override)

    @property
    def market(self) -> _MarketPaths:
        """市场数据路径组."""
        return self._market

    @property
    def capital(self) -> _CapitalPaths:
        """资金流路径组."""
        return self._capital

    @property
    def fundamental(self) -> _FundamentalPaths:
        """基本面路径组."""
        return self._fundamental

    @property
    def macro(self) -> _MacroPaths:
        """宏观路径组."""
        return self._macro

    @property
    def utility(self) -> _UtilityPaths:
        """通用路径组."""
        return self._utility

    def all_directories(self) -> list[str]:
        """聚合所有子域相对目录 (含 ADR 0024 五域，不含已退役的 metadata/ 与 state/)."""
        dirs: list[str] = []
        dirs.extend(self._market.directories())
        dirs.extend(self._capital.directories())
        dirs.extend(self._fundamental.directories())
        dirs.extend(self._macro.directories())
        dirs.extend(self._utility.directories())
        dirs.extend(
            (
                "workstation",
                "workstation/attachments",
                "reference",
                "catalog",
                "lake",
                "runtime",
                "runtime/locks",
            )
        )
        return dirs


# ---------------------------------------------------------------------------
# 数据存储配置主类
# ---------------------------------------------------------------------------


class DataStoreSettings(BaseModel):
    """
    数据存储配置 - 统一配置入口。

    替代原有的 DataRootConfig 和 DatabaseSettings，
    提供所有数据存储相关的配置和路径派生。

    路径可通过两种方式访问：
    1. 顶层 property（向后兼容）：``settings.market_stock_bars_path``
    2. 嵌套路径组（推荐）：``settings.paths.market.stock_bars``

    Attributes:
        data_root: 数据根目录。
        sqlite_path: SQLite 路径覆盖（可选）。

    """

    model_config = ConfigDict(extra="ignore")

    # ========== 根配置 ==========
    data_root: Path = Field(default=Path("data"), description="Parquet 数据湖根目录")
    state_root: Path | None = Field(
        default=None,
        description=(
            "SQLite/运行态根目录 (默认等于 data_root; "
            "--data-root 与 --state-root 分离时独立指定)"
        ),
    )

    # ========== 数据库路径（可选覆盖）==========
    workstation_sqlite_path: Path | None = Field(
        default=None, description="Workstation RPO=0 SQLite 路径覆盖"
    )
    sqlite_path: Path | None = Field(
        default=None,
        description="遗留 SQLite 路径覆盖 (别名, 指向 workstation.sqlite)",
    )
    trading_sqlite_path: Path | None = Field(
        default=None,
        description="遗留 Trading SQLite 路径覆盖 (别名, 指向 workstation.sqlite)",
    )

    # ========== 其他路径覆盖 (Docker 部署用) ==========
    logs_path_override: Path | None = Field(
        default=None, description="日志路径覆盖 (Docker 部署用)"
    )
    external_signal_allowed_dirs: tuple[Path, ...] = Field(
        default=(),
        description="附加的外部 Alpha 信号文件白名单目录 (由组合根解析环境变量注入)",
    )

    # ========== 嵌套路径组（推荐入口）==========

    @property
    def paths(self) -> PathGroups:
        """按子域分组的路径集合."""
        return PathGroups(self.resolved_state_root, self.logs_path_override)

    @property
    def resolved_state_root(self) -> Path:
        """解析后的 SQLite/运行态根目录（本地高速 SSD）."""
        return (self.state_root or self.data_root).expanduser()

    @property
    def resolved_data_root(self) -> Path:
        """解析后的 Parquet 数据湖父目录（可挂载外置大容量盘）."""
        return self.data_root.expanduser()

    @property
    def resolved_lake_root(self) -> Path:
        """解析后的 Tier 1 Parquet 数据湖目录（``<data_root>/lake``）."""
        return (self.resolved_data_root / "lake").expanduser()

    # ========== 解析后的数据库路径（ADR 0024 三纯净 SQLite + 五域唯一真源）==========

    @property
    def resolved_workstation_sqlite_path(self) -> Path:
        """解析后的 Workstation RPO=0 SQLite 路径（唯一真源）。"""
        override = (
            self.workstation_sqlite_path or self.trading_sqlite_path or self.sqlite_path
        )
        if override is not None:
            return override.expanduser()
        return (
            self.resolved_state_root / "workstation" / "workstation.sqlite"
        ).expanduser()

    @property
    def resolved_reference_sqlite_path(self) -> Path:
        """解析后的 Reference RPO=0 主数据与交易日历 SQLite 路径。"""
        return (
            self.resolved_state_root / "reference" / "reference.sqlite"
        ).expanduser()

    @property
    def resolved_catalog_sqlite_path(self) -> Path:
        """解析后的可重建数据湖编目 SQLite 路径。"""
        return (
            self.resolved_state_root / "catalog" / "lake_catalog.sqlite"
        ).expanduser()

    @property
    def resolved_runtime_dir(self) -> Path:
        """解析后的纯临时运行态目录（锁文件与调度防抖态）。"""
        return (self.resolved_state_root / "runtime").expanduser()

    @property
    def resolved_locks_dir(self) -> Path:
        """解析后的跨进程文件锁目录（``<state_root>/runtime/locks``）。"""
        return (self.resolved_runtime_dir / "locks").expanduser()

    @property
    def resolved_workstation_attachments_dir(self) -> Path:
        """解析后的手工账户轻量附件目录。"""
        return (self.resolved_state_root / "workstation" / "attachments").expanduser()

    @property
    def resolved_external_signal_allowed_dirs(self) -> tuple[Path, ...]:
        """解析后的外部 Alpha 信号文件白名单目录集合（含 ``external_signals``）。"""
        roots: list[Path] = [
            (self.resolved_state_root / "external_signals").resolve(strict=False),
            *(
                entry.expanduser().resolve(strict=False)
                for entry in self.external_signal_allowed_dirs
            ),
        ]
        return tuple(dict.fromkeys(roots))

    @property
    def resolved_sqlite_path(self) -> Path:
        """解析后的主业务 SQLite 路径 (ADR 0024 统一指向 workstation.sqlite)."""
        return self.resolved_workstation_sqlite_path

    @property
    def resolved_trading_sqlite_path(self) -> Path:
        """兼容别名：指向 ``resolved_workstation_sqlite_path``。"""
        return self.resolved_workstation_sqlite_path.resolve(strict=False)

    # ========== 路径访问说明 ==========

    def all_directories(self) -> list[str]:
        """
        返回所有数据目录的相对路径列表（相对于 data_root）。

        作为 Data 层目录结构的唯一真源，供 Infra DataRootInitProvider 使用。
        """
        return self.paths.all_directories()


__all__ = ["DataStoreSettings", "PathGroups"]
