from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path

import polars as pl
from ditto_apps.models.metadata import (
    _NON_HTTP_REFERENCE_ASSET_CLASSES,
    _REF_TO_HTTP_ASSET_CLASS,
    to_instrument_list,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS

REMOVED_GOVERNANCE_MODULES = (
    "ditto_data.catalog.certification",
    "ditto_data.catalog.certification_store",
    "ditto_data.catalog.promotion",
    "ditto_data.catalog.promotion_store",
    "ditto_data.catalog.license",
    "ditto_data.catalog.license_store",
    "ditto_data.catalog.specimen",
    "ditto_data.catalog.specimen_store",
    "ditto_data.catalog.remediation",
    "ditto_data.catalog.remediation_store",
    "ditto_data.catalog.fallback_policy",
    "ditto_data.catalog.fallback_policy_store",
    "ditto_data.catalog.field_admission",
    "ditto_data.catalog.field_evidence",
    "ditto_data.ingestion.freeze_store",
    "ditto_data.runtime.freeze_manager",
    "ditto_application.commands.data_product_certification",
    "ditto_application.commands.data_product_certification_builder",
    "ditto_application.commands.data_product_license",
    "ditto_application.commands.data_product_specimen",
    "ditto_application.commands.catalog",
    "ditto_application.commands.catalog_remediation",
    "ditto_application.commands.source_fallback_policy",
    "ditto_application.queries.data_products",
    "ditto_application.queries.data_readiness",
    "ditto_application.queries.data_specimen",
    "ditto_application.queries.promotion_evidence",
    "ditto_application.queries.remediation",
    "ditto_application.queries.remediation_approval",
    "ditto_application.queries.remediation_models",
    "ditto_application.queries._remediation_evidence",
    "ditto_application.queries.source_fallback_policy",
    "ditto_application.queries.source_fallback_policy_state",
    "ditto_application.queries._maturity_types",
    "ditto_application.queries._maturity_governance",
    "ditto_application.remediation_approval",
    "ditto_application.source_fallback_policy_state",
    "ditto_application.source_fallback_policy_effect",
    "ditto_application.processes.materialization.r2_seed_smoke",
    "ditto_data.catalog.contracts",
    "ditto_data.catalog.sqlite_store",
    "ditto_data.catalog.storage_policy",
    "ditto_data.catalog.store",
    "ditto_data.runtime",
    "ditto_data.runtime.instrument_id_allocator",
    "ditto_application.queries.catalog",
    "ditto_application.queries.catalog_source_health",
    "ditto_application.queries.lineage",
)

CONTRACT_MODULES = ("packages/data/src/ditto_data/lineage/contracts.py",)

PRODUCTION_CODE_DIRS = (
    Path("packages/application/src"),
    Path("apps/backend/src"),
)

FORBIDDEN_DATASET_ENUM_ROUTE_METADATA_FRAGMENTS = (
    ".get_asset_class(",
    "dataset_enum.asset_class",
    "ds.asset_class",
)

FORBIDDEN_IMPORT_PREFIXES = (
    "ditto_analysis",
    "ditto_application",
    "ditto_apps",
    "ditto_backtest",
    "ditto_data.config",
    "ditto_data.di",
    "ditto_data.ingestion",
    "ditto_data.models",
    "ditto_data.quality",
    "ditto_data.runtime",
    "ditto_data.services",
    "ditto_data.sources",
    "ditto_data.storage",
    "ditto_execution",
    "ditto_features",
    "ditto_platform",
    "ditto_portfolio",
    "ditto_risk",
    "ditto_strategy",
    "polars",
)

GOVERNANCE_CONTRACT_NAMES = {
    "DataAssetRef",
    "DataCatalogEntry",
    "DataCatalogReader",
    "DataCatalogWriter",
    "DataLineageReader",
    "DataLineageRecorder",
    "DataSchemaFingerprint",
    "LineageEvent",
    "LineageInputRef",
    "LineageOutputRef",
}

LOCAL_CONTRACT_EXPORTS = {
    "packages/data/src/ditto_data/catalog/__init__.py": {
        "DatasetMetadata",
        "default_dataset_metadata",
    },
    "packages/data/src/ditto_data/lineage/__init__.py": {
        "DataAssetRef",
        "DataLineageReader",
        "DataLineageRecorder",
        "InMemoryDataLineage",
        "LineageEvent",
        "LineageInputRef",
        "LineageOutputRef",
    },
}

LOCAL_CONTRACT_IMPORTS = {
    "packages/data/src/ditto_data/catalog/__init__.py": {
        "ditto_data.catalog.metadata",
    },
    "packages/data/src/ditto_data/lineage/__init__.py": {
        "ditto_data.lineage.contracts",
        "ditto_data.lineage.store",
    },
}


def _module_name_for_path(path: Path) -> str:
    parts = path.with_suffix("").parts
    package_index = parts.index("ditto_data")
    module_parts = parts[package_index:]
    if module_parts[-1] == "__init__":
        module_parts = module_parts[:-1]
    return ".".join(module_parts)


def _root_package_for_path(path: Path) -> str:
    return _module_name_for_path(path).split(".", maxsplit=1)[0]


def _resolve_import_from_module(path: Path, node: ast.ImportFrom) -> str | None:
    if node.level == 0:
        return node.module

    current_module = _module_name_for_path(path)
    package_parts = current_module.split(".")
    if path.name != "__init__.py":
        package_parts = package_parts[:-1]

    base_parts = package_parts[: len(package_parts) - node.level + 1]
    if node.module is not None:
        base_parts.extend(node.module.split("."))
    return ".".join(base_parts)


def _should_record_import_from_alias_modules(
    path: Path,
    node: ast.ImportFrom,
    module: str,
) -> bool:
    return node.module is None or module == _root_package_for_path(path)


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = _resolve_import_from_module(path, node)
            if module is not None:
                modules.add(module)
                if _should_record_import_from_alias_modules(path, node, module):
                    modules.update(
                        f"{module}.{alias.name}"
                        for alias in node.names
                        if alias.name != "*"
                    )
    return modules


def _exported_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    exported_names: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == "__all__"
                    and isinstance(node.value, ast.List)
                ):
                    exported_names.update(
                        item.value
                        for item in node.value.elts
                        if isinstance(item, ast.Constant)
                        and isinstance(item.value, str)
                    )
        elif isinstance(node, ast.ImportFrom):
            exported_names.update(alias.asname or alias.name for alias in node.names)

    return exported_names


def _python_files(paths: tuple[Path, ...]) -> tuple[Path, ...]:
    return tuple(
        sorted(
            file_path
            for root in paths
            for file_path in root.rglob("*.py")
            if "__pycache__" not in file_path.parts
        )
    )


def test_relative_imports_are_normalized_before_forbidden_scan(
    tmp_path: Path,
) -> None:
    contract_path = tmp_path / "packages/data/src/ditto_data/catalog/contracts.py"
    contract_path.parent.mkdir(parents=True)
    contract_path.write_text(
        "from __future__ import annotations\n"
        "from ..storage import SQLiteCatalogStore\n",
        encoding="utf-8",
    )

    assert "ditto_data.storage" in _imported_modules(contract_path)


def test_import_from_package_records_imported_alias_module(tmp_path: Path) -> None:
    contract_path = tmp_path / "packages/data/src/ditto_data/catalog/contracts.py"
    contract_path.parent.mkdir(parents=True)
    contract_path.write_text(
        "from __future__ import annotations\nfrom ditto_data import storage\n",
        encoding="utf-8",
    )

    assert "ditto_data.storage" in _imported_modules(contract_path)


def test_relative_import_from_package_records_imported_alias_module(
    tmp_path: Path,
) -> None:
    contract_path = tmp_path / "packages/data/src/ditto_data/catalog/contracts.py"
    contract_path.parent.mkdir(parents=True)
    contract_path.write_text(
        "from __future__ import annotations\nfrom .. import storage\n",
        encoding="utf-8",
    )

    assert "ditto_data.storage" in _imported_modules(contract_path)


def _module_exists(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:
        return False


def test_removed_governance_modules_stay_deleted() -> None:
    """Issue #392: deleted governance workflows must not silently reappear."""
    present = [
        module for module in REMOVED_GOVERNANCE_MODULES if _module_exists(module)
    ]

    assert present == []


def test_data_governance_contracts_do_not_import_forbidden_layers() -> None:
    offenders: dict[str, list[str]] = {}
    for module_path in CONTRACT_MODULES:
        path = Path(module_path)
        forbidden = sorted(
            module
            for module in _imported_modules(path)
            if any(
                module == prefix or module.startswith(f"{prefix}.")
                for prefix in FORBIDDEN_IMPORT_PREFIXES
            )
        )
        if forbidden:
            offenders[module_path] = forbidden

    assert offenders == {}


def test_data_root_does_not_reexport_governance_contracts() -> None:
    root = Path("packages/data/src/ditto_data/__init__.py")

    assert _exported_names(root).isdisjoint(GOVERNANCE_CONTRACT_NAMES)


def test_application_and_apps_do_not_read_route_metadata_from_dataset_enum() -> None:
    offenders: dict[str, list[str]] = {}
    for file_path in _python_files(PRODUCTION_CODE_DIRS):
        text = file_path.read_text(encoding="utf-8")
        fragments = [
            fragment
            for fragment in FORBIDDEN_DATASET_ENUM_ROUTE_METADATA_FRAGMENTS
            if fragment in text
        ]
        if fragments:
            offenders[str(file_path)] = fragments

    assert offenders == {}


def test_data_governance_subpackages_reexport_only_local_contracts() -> None:
    offenders: dict[str, dict[str, set[str]]] = {}

    for module_path, allowed_exports in LOCAL_CONTRACT_EXPORTS.items():
        path = Path(module_path)
        actual_exports = _exported_names(path)
        missing_exports = allowed_exports - actual_exports
        unexpected_exports = actual_exports - allowed_exports
        unexpected_imports = (
            _imported_modules(path) - LOCAL_CONTRACT_IMPORTS[module_path]
        )
        if missing_exports or unexpected_exports or unexpected_imports:
            offenders[module_path] = {
                "missing_exports": missing_exports,
                "exports": unexpected_exports,
                "imports": unexpected_imports,
            }

    assert offenders == {}


def _iter_all_production_python_files() -> tuple[Path, ...]:
    roots = [
        path
        for base in (Path("packages"), Path("apps"))
        for path in sorted(base.glob("*/src"))
        if path.is_dir()
    ]
    return _python_files(tuple(roots))


def test_polars_dataframe_constructors_avoid_truncated_schema_inference() -> None:
    """
    Prevent Polars 100-row inference crashes (ComputeError/TypeError on row 101+).

    Every non-empty ``pl.DataFrame(...)`` / ``pl.from_dicts(...)`` /
    ``pl.from_records(...)`` call taking a row sequence or untyped variable
    (non-literal dict) must specify ``schema=...``, ``infer_schema_length=None``,
    or ``strict=False``.
    """
    offenders: list[str] = []
    for file_path in _iter_all_production_python_files():
        source = file_path.read_text(encoding="utf-8")
        if (
            "DataFrame(" not in source
            and "from_dicts(" not in source
            and "from_records(" not in source
        ):
            continue
        tree = ast.parse(source, filename=str(file_path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            attr_name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id
                if isinstance(func, ast.Name)
                else None
            )
            if attr_name not in {"DataFrame", "from_dicts", "from_records"}:
                continue
            kw_by_name = {kw.arg: kw.value for kw in node.keywords if kw.arg}
            has_data = bool(node.args) or "data" in kw_by_name
            if not has_data:
                continue
            first_arg = node.args[0] if node.args else kw_by_name["data"]
            if isinstance(first_arg, (ast.Dict, ast.DictComp)):
                continue
            has_schema = "schema" in kw_by_name
            infer_val = kw_by_name.get("infer_schema_length")
            infer_is_none = (
                isinstance(infer_val, ast.Constant) and infer_val.value is None
            )
            strict_val = kw_by_name.get("strict")
            strict_is_false = (
                isinstance(strict_val, ast.Constant) and strict_val.value is False
            )
            if not (has_schema or infer_is_none or strict_is_false):
                offenders.append(f"{file_path}:{node.lineno}")

    assert offenders == []


def test_reference_v3_asset_classes_exhaustively_mapped_in_http_metadata() -> None:
    """Every reference_v3 asset_class must be explicitly mapped or excluded."""
    sql = Path(
        "packages/data/src/ditto_data/reference/reference_v3_schema.sql"
    ).read_text(encoding="utf-8")
    match = re.search(
        r"asset_class\s+IN\s*\(([^)]+)\)",
        sql,
        flags=re.IGNORECASE | re.DOTALL,
    )
    assert match is not None
    sql_asset_classes = set(re.findall(r"'([a-z_]+)'", match.group(1)))
    assert sql_asset_classes

    mapped = set(_REF_TO_HTTP_ASSET_CLASS)
    excluded = set(_NON_HTTP_REFERENCE_ASSET_CLASSES)
    assert mapped.isdisjoint(excluded)
    assert sql_asset_classes <= (mapped | excluded)

    frame = pl.DataFrame(
        [
            {
                "instrument_id": idx + 1,
                "ticker": f"T{idx:05d}",
                "name": f"Asset {ac}",
                "asset_class": ac,
                "exchange": "SSE",
                "list_date": None,
                "is_active": 1,
            }
            for idx, ac in enumerate(sorted(sql_asset_classes))
        ],
        infer_schema_length=None,
    )
    converted = to_instrument_list(frame)
    expected_count = len(sql_asset_classes - excluded)
    assert len(converted) == expected_count


def test_auxiliary_degradable_grid_datasets_are_not_c0_or_c1() -> None:
    """Optional auxiliary grid datasets must not hard-fail C0/C1 hole audits."""
    offenders = [
        f"{key}({spec.criticality_tier})"
        for key, spec in LAKE_DATASET_SPECS.items()
        if spec.topology == "grid"
        and spec.auxiliary_permission_degradable
        and spec.criticality_tier in {"C0", "C1"}
    ]
    assert offenders == []


def test_data_package_has_no_monolithic_files_over_2500_lines() -> None:
    """local-226 A3: Data Lake modules must stay decomposed below 2,500 LOC."""
    offenders = [
        f"{path.as_posix()} ({len(path.read_text(encoding='utf-8').splitlines())} LOC)"
        for path in sorted(Path("packages/data/src").rglob("*.py"))
        if "__pycache__" not in path.parts
        and len(path.read_text(encoding="utf-8").splitlines()) > 2500
    ]
    assert offenders == []


def test_data_ingestion_and_services_decoupled_from_concrete_cross_market_vendors() -> (
    None
):
    """local-226 A3: ingestion & services depend on SourceRegistry, not vendor pkgs."""
    import tomllib

    tach = tomllib.loads(Path("tach.toml").read_text(encoding="utf-8"))
    by_path = {m["path"]: set(m.get("depends_on", ())) for m in tach["modules"]}
    forbidden_vendors = {
        "ditto_data.sources.binance",
        "ditto_data.sources.bond",
        "ditto_data.sources.cnbc",
        "ditto_data.sources.fred",
        "ditto_data.sources.fuyao",
        "ditto_data.sources.fuyao.client",
        "ditto_data.sources.fuyao.source",
        "ditto_data.sources.twelvedata",
        "ditto_data.sources.yahoo",
    }
    assert by_path["ditto_data.ingestion"].isdisjoint(forbidden_vendors)
    assert by_path["ditto_data.services"].isdisjoint(forbidden_vendors)


def test_declarative_descriptor_registry_covers_all_39_lake_datasets() -> None:
    """local-226 A3: all 39 tables declaratively registered with 0 engine branches."""
    from ditto_data.ingestion.descriptors import DEFAULT_DESCRIPTOR_REGISTRY

    assert len(LAKE_DATASET_SPECS) == 39
    assert set(DEFAULT_DESCRIPTOR_REGISTRY.dataset_keys()) == set(LAKE_DATASET_SPECS)

    scheduler_src = Path(
        "packages/data/src/ditto_data/ingestion/wave_scheduler.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(scheduler_src)
    hardcoded_keys = sorted(
        {
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value in LAKE_DATASET_SPECS
        }
    )
    assert hardcoded_keys == []


def test_application_package_has_no_monolithic_files_over_2500_lines() -> None:
    """local-226 A4: Application modules must stay decomposed below 2,500 LOC."""
    offenders = [
        f"{path.as_posix()} ({len(path.read_text(encoding='utf-8').splitlines())} LOC)"
        for path in sorted(Path("packages/application/src").rglob("*.py"))
        if "__pycache__" not in path.parts
        and len(path.read_text(encoding="utf-8").splitlines()) > 2500
    ]
    assert offenders == []


def test_price_limit_fallback_rules_have_single_authority_in_execution() -> None:
    """local-226 A4: price-limit fallback math lives solely in ditto_execution."""
    from ditto_execution.reality.price_limits import (
        compute_price_limit_bounds,
        resolve_bar_price_limits,
    )

    assert callable(compute_price_limit_bounds)
    assert callable(resolve_bar_price_limits)

    forbidden_defs = {"_bar_price_limits", "_compute_etf_price_bounds"}
    offenders: list[str] = []
    for file_path in _iter_all_production_python_files():
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in forbidden_defs:
                offenders.append(f"{file_path}:{node.lineno}:{node.name}")
    assert offenders == []


def test_lake_market_lookup_requires_explicit_query_clock() -> None:
    """local-226 A4: lake_market_lookup never hardcodes QueryClock.post_close."""
    lookup_path = Path("packages/data/src/ditto_data/services/lake_market_lookup.py")
    tree = ast.parse(lookup_path.read_text(encoding="utf-8"), filename=str(lookup_path))
    hardcoded_calls: list[int] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "post_close"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "QueryClock"
        ):
            hardcoded_calls.append(node.lineno)
    assert hardcoded_calls == []
