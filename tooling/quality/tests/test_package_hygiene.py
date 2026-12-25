"""Unit tests for single-package dependency isolation and re-export hygiene."""

from __future__ import annotations

from pathlib import Path

from tooling.quality import package_hygiene
from tooling.quality.package_hygiene import (
    ROOT,
    check_cross_package_exports,
    check_dependency_isolation,
    check_exception_hierarchy,
    check_route_error_reraisers,
    check_sprint_codename_modules,
    check_vague_helper_modules,
    check_vendor_ts_code_isolation,
    check_versioned_module_names,
)


def test_zero_legacy_ratchet_whitelists_remain() -> None:
    legacy_attrs = [
        name
        for name in vars(package_hygiene)
        if name.startswith("_LEGACY_") or name == "_DIRECT_LOGURU_ALLOWED"
    ]
    assert legacy_attrs == []


def test_real_repository_passes_package_hygiene() -> None:
    assert check_dependency_isolation(ROOT) == []
    assert check_cross_package_exports(ROOT) == []
    assert check_exception_hierarchy(ROOT) == []
    assert check_route_error_reraisers(ROOT) == []
    assert check_versioned_module_names(ROOT) == []
    assert check_sprint_codename_modules(ROOT) == []
    assert check_vendor_ts_code_isolation(ROOT) == []
    assert check_vague_helper_modules(ROOT) == []


def test_catches_stdlib_exception_subclass(tmp_path: Path) -> None:
    bad_exc = tmp_path / "packages" / "data" / "src" / "ditto_data" / "bad_exc.py"
    bad_exc.parent.mkdir(parents=True)
    bad_exc.write_text("class RawError(RuntimeError):\n    pass\n", encoding="utf-8")
    errs = check_exception_hierarchy(tmp_path)
    assert any("bad_exc.py:RawError" in e for e in errs)


def test_vendor_ts_code_isolation_allows_tushare_and_blocks_domain(
    tmp_path: Path,
) -> None:
    tushare_ok = (
        tmp_path
        / "packages"
        / "data"
        / "src"
        / "ditto_data"
        / "sources"
        / "tushare"
        / "adapter.py"
    )
    tushare_ok.parent.mkdir(parents=True)
    tushare_ok.write_text(
        "class RawRow:\n"
        "    ts_code: str\n"
        "def fetch(ts_code: str) -> dict[str, str]:\n"
        "    return {'ts_code': ts_code}\n",
        encoding="utf-8",
    )

    bad_portfolio = (
        tmp_path / "packages" / "portfolio" / "src" / "ditto_portfolio" / "bad_event.py"
    )
    bad_portfolio.parent.mkdir(parents=True)
    bad_portfolio.write_text(
        "class BadEvent:\n"
        "    ts_code: str\n"
        "def build(ts_code: str) -> dict[str, str]:\n"
        "    return {'ts_code': ts_code}\n",
        encoding="utf-8",
    )

    bad_apps = (
        tmp_path / "apps" / "backend" / "src" / "ditto_apps" / "models" / "bad_dto.py"
    )
    bad_apps.parent.mkdir(parents=True)
    bad_apps.write_text(
        "class BadDto:\n"
        "    @property\n"
        "    def ts_code(self) -> str:\n"
        "        return '600519.SH'\n"
        "    def leak(self, meta: object) -> str:\n"
        "        self.ts_code = '600519.SH'\n"
        "        dict(ts_code='600519.SH')\n"
        "        return str(getattr(meta, 'ts_code', ''))\n",
        encoding="utf-8",
    )

    errs = check_vendor_ts_code_isolation(tmp_path)
    assert not any(
        e.startswith("packages/data/src/ditto_data/sources/tushare/") for e in errs
    )
    assert any(
        "bad_event.py:2:" in e and "class attribute 'ts_code'" in e for e in errs
    )
    assert any("bad_event.py:3:" in e and "parameter 'ts_code'" in e for e in errs)
    assert any(
        "bad_event.py:4:" in e and "dict literal key 'ts_code'" in e for e in errs
    )
    assert any("bad_dto.py:3:" in e and "method/property 'ts_code'" in e for e in errs)
    assert any(
        "bad_dto.py:6:" in e and "attribute assignment 'ts_code'" in e for e in errs
    )
    assert any("bad_dto.py:7:" in e and "call keyword 'ts_code'" in e for e in errs)
    assert any(
        "bad_dto.py:8:" in e and "getattr attribute 'ts_code'" in e for e in errs
    )


def test_catches_sprint_codename_modules(tmp_path: Path) -> None:
    bad_r3 = (
        tmp_path
        / "packages"
        / "features"
        / "src"
        / "ditto_features"
        / "r3_diagnostics.py"
    )
    bad_r3.parent.mkdir(parents=True)
    bad_r3.write_text("X = 1\n", encoding="utf-8")

    bad_script = tmp_path / "scripts" / "benchmarks" / "r4_portfolio_risk.py"
    bad_script.parent.mkdir(parents=True)
    bad_script.write_text("Y = 1\n", encoding="utf-8")

    ok_domain = (
        tmp_path
        / "packages"
        / "features"
        / "src"
        / "ditto_features"
        / "diagnostics_identity.py"
    )
    ok_domain.write_text("Z = 1\n", encoding="utf-8")

    errs = check_sprint_codename_modules(tmp_path)
    assert any("r3_diagnostics.py" in e for e in errs)
    assert any("r4_portfolio_risk.py" in e for e in errs)
    assert not any("diagnostics_identity.py" in e for e in errs)


def test_catches_versioned_and_vague_helper_modules(tmp_path: Path) -> None:
    bad_v3 = (
        tmp_path
        / "apps"
        / "backend"
        / "src"
        / "ditto_apps"
        / "models"
        / "strategy_v3.py"
    )
    bad_v3.parent.mkdir(parents=True)
    bad_v3.write_text("X = 1\n", encoding="utf-8")

    bad_helper = (
        tmp_path
        / "packages"
        / "data"
        / "src"
        / "ditto_data"
        / "helpers"
        / "pit"
        / "dataframe.py"
    )
    bad_helper.parent.mkdir(parents=True)
    bad_helper.write_text("Y = 1\n", encoding="utf-8")

    bad_infix_v3 = (
        tmp_path
        / "apps"
        / "backend"
        / "src"
        / "ditto_apps"
        / "api"
        / "routes"
        / "strategy_v3_routes.py"
    )
    bad_infix_v3.parent.mkdir(parents=True)
    bad_infix_v3.write_text("Z = 1\n", encoding="utf-8")

    v_errs = check_versioned_module_names(tmp_path)
    assert any("strategy_v3.py" in e for e in v_errs)
    assert any("strategy_v3_routes.py" in e for e in v_errs)

    for rel_bad in (
        "packages/data/src/ditto_data/sources/tushare/_utils.py",
        "packages/features/src/ditto_features/expression/codegen/_helpers.py",
        "packages/data/src/ditto_data/ingestion/fetchers/_common.py",
        "packages/application/src/ditto_application/queries/artifact_utils.py",
        "packages/application/src/ditto_application/queries/_lake_helpers.py",
        "apps/backend/src/ditto_apps/api/routes/_factor_common.py",
        "apps/backend/src/ditto_apps/api/routes/_factor_commons.py",
        "packages/platform/src/ditto_platform/foundation/util/dates.py",
    ):
        p = tmp_path / rel_bad
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("X = 1\n", encoding="utf-8")

    for rel_ok in (
        "packages/platform/src/ditto_platform/foundation/storage/row_codec.py",
        "packages/kernel/src/ditto_kernel/scalars.py",
        "packages/analysis/src/ditto_analysis/research/_validation.py",
    ):
        p = tmp_path / rel_ok
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("X = 1\n", encoding="utf-8")

    vague_errs = check_vague_helper_modules(tmp_path)
    for expected in (
        "helpers/pit/dataframe.py",
        "_utils.py",
        "_helpers.py",
        "_common.py",
        "artifact_utils.py",
        "_lake_helpers.py",
        "_factor_common.py",
        "_factor_commons.py",
        "foundation/util/dates.py",
    ):
        assert any(
            expected in e and "duty-named leaf module" in e for e in vague_errs
        ), f"expected {expected} to be flagged, got {vague_errs!r}"
    for clean in ("row_codec.py", "scalars.py", "_validation.py"):
        assert not any(clean in e for e in vague_errs)


def test_catches_route_local_error_reraiser_helper(tmp_path: Path) -> None:
    bad_route = (
        tmp_path
        / "apps"
        / "backend"
        / "src"
        / "ditto_apps"
        / "api"
        / "routes"
        / "demo.py"
    )
    bad_route.parent.mkdir(parents=True)
    bad_route.write_text(
        "from ditto_apps.api.errors import raise_business_error\n"
        "def _raise_demo_error(exc: Exception) -> None:\n    raise exc\n",
        encoding="utf-8",
    )
    errs = check_route_error_reraisers(tmp_path)
    assert len(errs) == 2
    assert any("_raise_demo_error" in e for e in errs)
    assert any("raise_business_error" in e for e in errs)


def test_catches_kernel_third_party_import_and_cvxpy_escape(tmp_path: Path) -> None:
    k = tmp_path / "packages" / "kernel" / "src" / "ditto_kernel" / "leak.py"
    k.parent.mkdir(parents=True)
    k.write_text("from pydantic import BaseModel\n", encoding="utf-8")
    r = tmp_path / "packages" / "risk" / "src" / "ditto_risk" / "opt.py"
    r.parent.mkdir(parents=True)
    r.write_text("import cvxpy\n", encoding="utf-8")
    p = tmp_path / "packages" / "portfolio" / "src" / "ditto_portfolio" / "opt.py"
    p.parent.mkdir(parents=True)
    p.write_text("import cvxpy\n", encoding="utf-8")

    errors = check_dependency_isolation(tmp_path)
    assert any("ditto_kernel" in e and "'pydantic'" in e for e in errors)
    assert any("cvxpy" in e and "risk" in e for e in errors)
    assert not any(e.startswith("packages/portfolio/") for e in errors)


def test_catches_scipy_escape_outside_portfolio_and_analysis(tmp_path: Path) -> None:
    bad = tmp_path / "packages" / "data" / "src" / "ditto_data" / "bad_scipy.py"
    bad.parent.mkdir(parents=True)
    bad.write_text("from scipy.optimize import brentq\n", encoding="utf-8")
    ok_port = tmp_path / "packages" / "portfolio" / "src" / "ditto_portfolio" / "ok.py"
    ok_port.parent.mkdir(parents=True)
    ok_port.write_text("from scipy.optimize import brentq\n", encoding="utf-8")
    ok_ana = tmp_path / "packages" / "analysis" / "src" / "ditto_analysis" / "ok.py"
    ok_ana.parent.mkdir(parents=True)
    ok_ana.write_text("import scipy.stats\n", encoding="utf-8")

    errors = check_dependency_isolation(tmp_path)
    assert any("scipy" in e and "bad_scipy.py" in e for e in errors)
    assert not any("packages/portfolio/" in e for e in errors)
    assert not any("packages/analysis/" in e for e in errors)


def test_catches_opentelemetry_stdlib_logging_and_bare_loguru(tmp_path: Path) -> None:
    bad_otel = tmp_path / "packages" / "data" / "src" / "ditto_data" / "bad_otel.py"
    bad_otel.parent.mkdir(parents=True)
    bad_otel.write_text("import opentelemetry\n", encoding="utf-8")

    bad_orjson = tmp_path / "packages" / "data" / "src" / "ditto_data" / "bad_orjson.py"
    bad_orjson.write_text("import orjson\n", encoding="utf-8")

    bad_jinja2 = tmp_path / "packages" / "data" / "src" / "ditto_data" / "bad_jinja2.py"
    bad_jinja2.write_text(
        "from jinja2.sandbox import SandboxedEnvironment\n", encoding="utf-8"
    )

    bad_logging = (
        tmp_path / "packages" / "execution" / "src" / "ditto_execution" / "bad_log.py"
    )
    bad_logging.parent.mkdir(parents=True)
    bad_logging.write_text("import logging\n", encoding="utf-8")

    bad_loguru = (
        tmp_path / "packages" / "strategy" / "src" / "ditto_strategy" / "bare_loguru.py"
    )
    bad_loguru.parent.mkdir(parents=True)
    bad_loguru.write_text("from loguru import logger\n", encoding="utf-8")

    ok_bridge = (
        tmp_path
        / "packages"
        / "platform"
        / "src"
        / "ditto_platform"
        / "foundation"
        / "observability"
        / "logging.py"
    )
    ok_bridge.parent.mkdir(parents=True)
    ok_bridge.write_text("import logging\n", encoding="utf-8")

    ok_facade = (
        tmp_path
        / "packages"
        / "platform"
        / "src"
        / "ditto_platform"
        / "foundation"
        / "_loguru_facade.py"
    )
    ok_facade.write_text("from loguru import logger\n", encoding="utf-8")

    # Nested AST containers (except, except*, match/case) and alias/wildcard forms
    strat_dir = tmp_path / "packages" / "strategy" / "src" / "ditto_strategy"
    (strat_dir / "except_loguru.py").write_text(
        "try:\n    pass\nexcept ImportError:\n    from loguru import logger\n",
        encoding="utf-8",
    )
    (strat_dir / "except_star_loguru.py").write_text(
        "try:\n    pass\nexcept* ValueError:\n    import loguru as lg\n",
        encoding="utf-8",
    )
    (strat_dir / "match_loguru.py").write_text(
        "def f(x: int) -> None:\n    match x:\n        case _:\n"
        "            from loguru import logger\n",
        encoding="utf-8",
    )
    (strat_dir / "tc_bad_logger.py").write_text(
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n"
        "    from loguru import logger\n",
        encoding="utf-8",
    )
    (strat_dir / "tc_bad_star.py").write_text(
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n"
        "    from loguru import *\n",
        encoding="utf-8",
    )
    (strat_dir / "sub_logging.py").write_text(
        "from logging.handlers import RotatingFileHandler\n",
        encoding="utf-8",
    )
    (strat_dir / "sub_otel.py").write_text(
        "from opentelemetry.trace import get_tracer\n",
        encoding="utf-8",
    )
    # TYPE_CHECKING-only Record stub imports (bare and typing.TYPE_CHECKING) allowed
    (strat_dir / "tc_ok_bare.py").write_text(
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n"
        "    from loguru import Record\n",
        encoding="utf-8",
    )
    (strat_dir / "tc_ok_attr.py").write_text(
        "import typing\nif typing.TYPE_CHECKING:\n    from loguru import Record\n",
        encoding="utf-8",
    )

    errors = check_dependency_isolation(tmp_path)
    assert any("bad_jinja2.py" in e and "jinja2" in e for e in errors)
    assert any("bad_otel.py" in e and "opentelemetry" in e for e in errors)
    assert any("sub_otel.py" in e and "opentelemetry" in e for e in errors)
    assert any("bad_orjson.py" in e and "orjson" in e for e in errors)
    assert any("bad_log.py" in e and "stdlib logging" in e for e in errors)
    assert any("sub_logging.py" in e and "stdlib logging" in e for e in errors)
    for bad_name in (
        "bare_loguru.py",
        "except_loguru.py",
        "except_star_loguru.py",
        "match_loguru.py",
        "tc_bad_logger.py",
        "tc_bad_star.py",
    ):
        assert any(bad_name in e and "direct loguru" in e for e in errors), (
            f"expected {bad_name} to be rejected, got {errors!r}"
        )
    for ok_name in (
        "observability/logging.py",
        "_loguru_facade.py",
        "tc_ok_bare.py",
        "tc_ok_attr.py",
    ):
        assert not any(ok_name in e for e in errors), (
            f"expected {ok_name} to be allowed, got {errors!r}"
        )


def test_catches_cross_package_reexport_and_unparseable_file(tmp_path: Path) -> None:
    shim = tmp_path / "packages" / "data" / "src" / "ditto_data" / "shim.py"
    shim.parent.mkdir(parents=True)
    shim.write_text(
        "from ditto_kernel.money import Money\n__all__ = ['Money']\n", encoding="utf-8"
    )
    broken = tmp_path / "packages" / "kernel" / "src" / "ditto_kernel" / "broken.py"
    broken.parent.mkdir(parents=True)
    broken.write_text("def (\n", encoding="utf-8")

    assert any("re-exports 'Money'" in e for e in check_cross_package_exports(tmp_path))
    assert any("unparseable" in e for e in check_dependency_isolation(tmp_path))


def test_catches_kernel_forbidden_stdlib_io_imports_and_builtin_calls(
    tmp_path: Path,
) -> None:
    kernel_dir = tmp_path / "packages" / "kernel" / "src" / "ditto_kernel"
    kernel_dir.mkdir(parents=True)
    import_probes = (
        ("use_os.py", "import os\n", "os"),
        ("use_os_path.py", "from os.path import join\n", "os"),
        ("use_pathlib.py", "from pathlib import Path\n", "pathlib"),
        ("use_sqlite3.py", "import sqlite3\n", "sqlite3"),
        ("use_socket.py", "import socket\n", "socket"),
        ("use_subprocess.py", "import subprocess\n", "subprocess"),
        ("use_urllib.py", "import urllib.request\n", "urllib"),
        ("use_http.py", "from http.client import HTTPConnection\n", "http"),
        ("use_shutil.py", "import shutil\n", "shutil"),
        ("use_tempfile.py", "import tempfile\n", "tempfile"),
        ("use_io.py", "import io\n", "io"),
        ("use_glob.py", "import glob\n", "glob"),
        ("use_fcntl.py", "import fcntl\n", "fcntl"),
        ("use_ssl.py", "import ssl\n", "ssl"),
        ("use_asyncio.py", "import asyncio\n", "asyncio"),
        ("use_multiprocessing.py", "import multiprocessing\n", "multiprocessing"),
        ("use_dbm.py", "import dbm\n", "dbm"),
        ("use_shelve.py", "import shelve\n", "shelve"),
        ("use_importlib.py", "import importlib\n", "importlib"),
        ("use_posix.py", "import posix\n", "posix"),
        ("use_raw_sqlite3.py", "import _sqlite3\n", "_sqlite3"),
        ("use_raw_socket.py", "import _socket\n", "_socket"),
        ("use_ctypes.py", "import ctypes\n", "ctypes"),
        ("use_logging.py", "import logging\n", "logging"),
        ("use_sys.py", "import sys\n", "sys"),
        ("use_builtins.py", "import builtins\n", "builtins"),
    )
    call_probes = (
        ("call_open.py", 'open("x")\n', "open"),
        ("call_dunder_import.py", '__import__("os")\n', "__import__"),
        ("call_builtins_open.py", '__builtins__.open("x")\n', "open"),
    )
    for filename, source, _ in (*import_probes, *call_probes):
        (kernel_dir / filename).write_text(source, encoding="utf-8")

    # Pure allowlisted stdlib + domain field named `open` must pass cleanly
    (kernel_dir / "pure_ok.py").write_text(
        "from __future__ import annotations\n"
        "from dataclasses import dataclass\n"
        "from datetime import date\n"
        "from decimal import Decimal\n"
        "@dataclass(frozen=True)\n"
        "class Bar:\n"
        "    trade_date: date\n"
        "    open: Decimal\n",
        encoding="utf-8",
    )

    errors = check_dependency_isolation(tmp_path)
    for filename, _, module_name in import_probes:
        assert any(
            filename in err and "ditto_kernel" in err and repr(module_name) in err
            for err in errors
        ), f"expected {filename} ({module_name}) to be rejected, got {errors!r}"
    for filename, _, call_name in call_probes:
        assert any(
            filename in err and "ditto_kernel" in err and repr(call_name) in err
            for err in errors
        ), f"expected {filename} ({call_name}) to be rejected, got {errors!r}"
    assert not any("pure_ok.py" in err for err in errors)


def test_catches_z5_backtest_and_route_layer_isolation_violations(
    tmp_path: Path,
) -> None:
    """E5 Adjacent Boundary: ditto_backtest and ditto_apps.api.routes isolation."""
    bt_dir = tmp_path / "packages" / "backtest" / "src" / "ditto_backtest"
    bt_dir.mkdir(parents=True)
    (bt_dir / "bad_data_dep.py").write_text(
        "from ditto_data.lake.query_service import LakeQueryService\n",
        encoding="utf-8",
    )
    (bt_dir / "bad_loguru_dep.py").write_text(
        "from loguru import logger\n",
        encoding="utf-8",
    )
    (bt_dir / "clean_port.py").write_text(
        "from ditto_kernel.logger_port import LoggerPort\n",
        encoding="utf-8",
    )

    routes_dir = tmp_path / "apps" / "backend" / "src" / "ditto_apps" / "api" / "routes"
    routes_dir.mkdir(parents=True)
    (routes_dir / "bad_route_data.py").write_text(
        "import ditto_data.services.lake_market\n",
        encoding="utf-8",
    )
    (routes_dir / "bad_route_storage.py").write_text(
        "from ditto_platform.foundation.storage.workstation_backup "
        "import WorkstationBackupService\n",
        encoding="utf-8",
    )
    (routes_dir / "bad_route_submod_reexport.py").write_text(
        "from ditto_platform.foundation import storage, db\n",
        encoding="utf-8",
    )
    (routes_dir / "bad_route_symbol_reexport.py").write_text(
        "from ditto_platform.foundation import SQLitePool, ParquetStore\n",
        encoding="utf-8",
    )
    (routes_dir / "clean_route.py").write_text(
        "from ditto_application.queries.markets import MarketsQueryFacade\n"
        "from ditto_platform.foundation import logger, current_request_id\n",
        encoding="utf-8",
    )

    errors = check_dependency_isolation(tmp_path)
    assert any(
        "bad_data_dep.py" in e and "ditto_backtest must not import ditto_data" in e
        for e in errors
    ), errors
    assert any(
        "bad_loguru_dep.py" in e and "direct loguru import is forbidden" in e
        for e in errors
    ), errors
    assert any(
        "bad_route_data.py" in e
        and "ditto_apps.api.routes must not import ditto_data" in e
        for e in errors
    ), errors
    assert any(
        "bad_route_storage.py" in e
        and "ditto_apps.api.routes must not import physical storage" in e
        for e in errors
    ), errors
    assert any(
        "bad_route_submod_reexport.py" in e and "ditto_platform.foundation.storage" in e
        for e in errors
    ), errors
    assert any(
        "bad_route_symbol_reexport.py" in e
        and "ditto_platform.foundation.SQLitePool" in e
        for e in errors
    ), errors
    assert not any("clean_port.py" in e for e in errors)
    assert not any("clean_route.py" in e for e in errors)
