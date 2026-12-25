"""Engine 层组件注册 - DQ 质量引擎。"""

from collections.abc import Iterator
from pathlib import Path

import yaml
from dishka import Provider, Scope, provide
from pydantic import ValidationError

from ditto_data.catalog.metadata import default_dataset_metadata
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.quality import QualityEngine
from ditto_data.quality.config import DQSettings
from ditto_data.quality.config_paths import (
    get_default_dq_rules_dir,
    get_default_golden_dataset_path,
)
from ditto_data.quality.golden import GoldenDatasetSpec
from ditto_data.quality.spec import DatasetRules, DQSpec

_EXTRA_DQ_DATASETS: frozenset[str] = frozenset(
    {"crypto_bar_daily", "futures_bar_daily"}
)
_KNOWN_DQ_DATASETS: frozenset[str] = (
    frozenset(default_dataset_metadata())
    | frozenset(LAKE_DATASET_SPECS)
    | _EXTRA_DQ_DATASETS
)

__all__ = ["QualityProvider"]


class _RuleYamlLoader(yaml.SafeLoader):
    """Reject duplicate keys before YAML merges can rewrite the mapping."""

    def flatten_mapping(self, node: yaml.MappingNode) -> None:
        keys: set[tuple[str, str]] = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            identity = (key.tag, key.value)
            if identity in keys:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key.value!r}", key.start_mark
                )
            keys.add(identity)
        super().flatten_mapping(node)


class QualityProvider(Provider):
    """DI provider registering core data-quality specification and engine bindings."""

    scope = Scope.APP

    def _load_dq_spec(self, config_dir: Path) -> DQSpec:
        """
        从目录加载 DQ 配置 (Port 层内部方法).

        Args:
            config_dir: 配置目录路径

        Returns:
            DQSpec 实例

        """
        if not config_dir.exists():
            return DQSpec()

        datasets: dict[str, DatasetRules] = {}

        for yaml_file in sorted(config_dir.iterdir()):
            if yaml_file.suffix not in {".yml", ".yaml"}:
                continue
            try:
                with yaml_file.open(encoding="utf-8") as f:
                    # The subclass retains SafeLoader's allowlisted constructors.
                    rule_data = yaml.load(f, Loader=_RuleYamlLoader)  # noqa: S506
                dataset_rules = DatasetRules.model_validate(rule_data)
            except (OSError, UnicodeError, yaml.YAMLError) as error:
                raise ValueError(
                    f"Cannot parse DQ rule file {yaml_file}: {error}"
                ) from error
            except ValidationError as error:
                raise ValueError(
                    f"Invalid DQ rule file {yaml_file}: {error}"
                ) from error
            if dataset_rules.dataset not in _KNOWN_DQ_DATASETS:
                raise ValueError(
                    f"Unknown DQ dataset {dataset_rules.dataset!r} in {yaml_file}"
                )
            if dataset_rules.dataset in datasets:
                raise ValueError(
                    f"Duplicate DQ dataset {dataset_rules.dataset!r} in {yaml_file}"
                )
            datasets[dataset_rules.dataset] = dataset_rules

        return DQSpec(datasets=datasets)

    @provide
    def dq_spec(self, dq_settings: DQSettings, data_root: Path) -> DQSpec:
        """
        加载 DQ 配置规范.

        支持用户配置覆盖默认配置：
        1. 默认配置: config/default/dq_rules/*.yml
        2. 用户配置: {data_root}/config/dq/*.yml (覆盖)

        Args:
            dq_settings: 显式配置根目录和 DQ 环境配置
            data_root: 数据根目录

        Returns:
            DQSpec: DQ 配置实例

        """
        # 1. 加载由 composition root 指定的默认配置
        default_config_dir = get_default_dq_rules_dir(dq_settings.config_root)
        default_config = self._load_dq_spec(default_config_dir)

        # 2. 加载用户自定义配置（覆盖默认配置）
        user_config_dir = Path(data_root) / "config" / "dq"
        user_config = self._load_dq_spec(user_config_dir)

        # 3. 合并配置（用户配置覆盖默认配置）
        merged_datasets = default_config.datasets.copy()
        merged_datasets.update(user_config.datasets)

        return DQSpec(datasets=merged_datasets)

    @provide
    def dq_engine(self, dq_spec: DQSpec) -> Iterator[QualityEngine]:
        """
        数据质量引擎（应用层 DQ 检查使用）.

        Args:
            dq_spec: DQ 配置规范（通过 DI 注入）

        Yields:
            QualityEngine: DQ 引擎实例

        """
        engine = QualityEngine(config=dq_spec)
        yield engine

    @provide
    def golden_dataset_spec(
        self,
        dq_settings: DQSettings,
        data_root: Path,
    ) -> GoldenDatasetSpec | None:
        """Load optional golden dataset spec (user override -> default -> empty)."""
        for candidate in (
            Path(data_root) / "config" / "golden_dataset.yml",
            get_default_golden_dataset_path(dq_settings.config_root),
        ):
            if not candidate.exists():
                continue
            try:
                data = yaml.safe_load(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data:
                    return GoldenDatasetSpec.model_validate(data)
            except (OSError, ValidationError, TypeError, yaml.YAMLError):
                continue
        return GoldenDatasetSpec()
