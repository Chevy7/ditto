"""Capability semantic ownership and application-to-analysis boundary tests."""

from __future__ import annotations

import tomllib
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from tooling.quality.tach_check import run_tach_check

_REPO_ROOT = Path(__file__).resolve().parents[5]
_SCRIPT = _REPO_ROOT / "scripts" / "architecture" / "check_architecture_smells.py"
_TACH_TOML = _REPO_ROOT / "tach.toml"


def _load_checker() -> object:
    spec = spec_from_file_location("check_architecture_smells", _SCRIPT)
    if spec is None or spec.loader is None:
        msg = f"Cannot load {_SCRIPT}"
        raise ImportError(msg)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MOD = _load_checker()


def test_task8_process_provider_forbids_behavior_adapters() -> None:
    assert hasattr(_MOD, "check_process_provider_wiring_only")
    checker = _MOD.check_process_provider_wiring_only  # type: ignore[attr-defined]

    errors = checker(
        "class DataReadinessCertificationProbe:\n    def assess(self): ...\n",
        "packages/application/src/ditto_application/providers_process.py",
    )

    assert errors == [
        "packages/application/src/ditto_application/providers_process.py: "
        "application process provider declares behavior class "
        "'DataReadinessCertificationProbe'; move behavior to its owning "
        "query, builder, or process adapter module"
    ]


def test_tach_toml_restricts_application_analysis_imports_to_exact_five_modules() -> (
    None
):
    cfg = tomllib.loads(_TACH_TOML.read_text(encoding="utf-8"))
    app_analysis_mods = {
        str(mod["path"])
        for mod in cfg["modules"]
        if str(mod["path"]).startswith("ditto_application")
        and any(
            (str(d["path"]) if isinstance(d, dict) else str(d)).startswith(
                "ditto_analysis"
            )
            for d in (mod.get("depends_on") or [])
        )
    }
    assert app_analysis_mods == {
        "ditto_application.providers_market",
        "ditto_application.providers_process",
        "ditto_application.processes.research_dataset",
        "ditto_application.processes.research_dataset_helpers",
        "ditto_application.queries.research",
    }


def test_tach_probe_rejects_unapproved_application_query_importing_analysis(
    tmp_path: Path,
) -> None:
    for pkg in ("analysis", "application"):
        pkg_dir = tmp_path / "packages" / pkg
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / "pyproject.toml").write_text(
            f'[project]\nname = "ditto-{pkg}"\nversion = "0.1.0"\n',
            encoding="utf-8",
        )

    files = {
        "packages/analysis/src/ditto_analysis/__init__.py": "SERVICE = 1\n",
        "packages/application/src/ditto_application/__init__.py": "APP = 1\n",
        "packages/application/src/ditto_application/queries/__init__.py": "Q = 1\n",
        "packages/application/src/ditto_application/queries/research.py": (
            "from ditto_analysis import SERVICE\n"
        ),
        "packages/application/src/ditto_application/queries/market.py": (
            "from ditto_analysis import SERVICE\n"
        ),
    }
    for rel, content in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    (tmp_path / "tach.toml").write_text(
        "\n".join(
            [
                "exact = true",
                "ignore_type_checking_imports = false",
                "forbid_circular_dependencies = true",
                'root_module = "ignore"',
                'source_roots = ["packages/analysis/src", "packages/application/src"]',
                "",
                "[[modules]]",
                'path = "ditto_analysis"',
                "depends_on = []",
                "",
                "[[modules]]",
                'path = "ditto_application.queries.research"',
                'depends_on = ["ditto_analysis"]',
                "",
                "[[modules]]",
                'path = "ditto_application.queries"',
                "depends_on = []",
                "",
                "[[modules]]",
                'path = "ditto_application"',
                "depends_on = []",
                "",
            ]
        ),
        encoding="utf-8",
    )

    result = run_tach_check(tmp_path)
    assert result.exit_code == 1
    assert any(
        d.code == "UndeclaredDependency" and d.file_path.endswith("queries/market.py")
        for d in result.diagnostics
    )
    assert not any(
        d.file_path.endswith("queries/research.py") for d in result.diagnostics
    )
