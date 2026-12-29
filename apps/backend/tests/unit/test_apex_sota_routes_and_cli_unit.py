"""Unit tests covering A3B/A4A/A4B routes, ditto setup CLI, Tencent fallback & cache."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

import httpx
import polars as pl
import pytest
from ditto_application.exceptions import (
    AppCommandError,
    AppError,
    AppProcessError,
    AppValidationError,
)
from ditto_apps.api.routes.account_ledger import (
    RenameManualAccountRequest,
    rename_manual_account,
)
from ditto_apps.api.routes.backtest_run_routes import delete_terminal_run
from ditto_apps.api.routes.factor_lab_routes import (
    delete_custom_factor,
    delete_external_signal,
    list_custom_factors,
    list_external_signals,
    register_external_signal,
    upsert_custom_factor,
)
from ditto_apps.api.routes.screener_routes import delete_watched_screener
from ditto_apps.api.routes.signal_plans import delete_signal_plan
from ditto_apps.api.routes.strategies import delete_draft_strategy
from ditto_apps.api.routes.strategy_portfolios import (
    simulate_strategy_portfolio_joint_cash,
)
from ditto_apps.api.routes.system_ops import (
    action_start_bootstrap,
    get_bootstrap_status,
)
from ditto_apps.cli.commands.setup import (
    TUSHARE_TIER_MATRIX,
    probe_tushare_points,
    run_setup_diagnosis,
    save_local_tushare_token,
)
from ditto_apps.cli.commands.setup import (
    setup as setup_cmd,
)
from ditto_apps.errors import APIError
from ditto_apps.jobs.subprocess_executor import (
    DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD,
    BoundedSubprocessExecutor,
    _configured_max_tasks_per_child,
)
from ditto_apps.models.factor_lab import (
    CustomFactorUpsertRequest,
    ExternalAlphaSignalRegisterRequest,
)
from ditto_apps.models.strategy_portfolios import SimulateJointCashRequest
from ditto_apps.models.system_ops import BootstrapActionRequest
from ditto_apps.registry.infra.config import (
    ConfigProvider,
    read_local_tushare_env_token,
    resolve_runtime_secret,
)
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.errors import SourceFetchError
from ditto_data.lake.cache import (
    DEFAULT_LAKE_CACHE_MAX_BYTES,
    LakeHotCache,
    _configured_max_cache_bytes,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.sources.tencent.intraday_fallback import TencentIfzqFallbackSource
from fastapi import HTTPException


def _unwrap(fn: object) -> Callable[..., Awaitable[Any]]:
    return cast(Callable[..., Awaitable[Any]], getattr(fn, "__dishka_orig_func__", fn))


@pytest.mark.unit
def test_setup_cli_probe_diagnosis_and_json_text_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Exercise ditto setup probe tiers, credential origins, and CLI output modes."""
    assert probe_tushare_points("   ") == (None, "missing Tushare token")

    def _transport_2000(req: httpx.Request) -> httpx.Response:
        assert req.url.scheme == "https"
        assert req.url.host == "api.tushare.pro"
        body = json.loads(req.content)
        if body["api_name"] == "daily_basic":
            return httpx.Response(
                200,
                content=json.dumps(
                    {"code": 0}, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8"),
            )
        return httpx.Response(
            200,
            content=json.dumps(
                {"code": 40203, "msg": "low pts"},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8"),
        )

    pts, err = probe_tushare_points(
        "tok-2000", transport=httpx.MockTransport(_transport_2000)
    )
    assert pts == 2000
    assert err is None

    def _transport_fail(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns fail")

    pts_f, err_f = probe_tushare_points(
        "tok-bad", transport=httpx.MockTransport(_transport_fail)
    )
    assert pts_f is None
    assert err_f is not None
    assert "Tushare probe failed" in err_f

    def _transport_zero(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=json.dumps(
                {"code": -1, "msg": "denied"}, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8"),
        )

    pts_z, err_z = probe_tushare_points(
        "tok-zero", transport=httpx.MockTransport(_transport_zero)
    )
    assert pts_z == 0
    assert err_z is not None

    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    d_missing = run_setup_diagnosis(data_root=tmp_path)
    assert d_missing.token_configured is False
    assert "未配置" in d_missing.tier_summary

    d_pro = run_setup_diagnosis(
        data_root=tmp_path,
        token="tok-pro",
        save_token=True,
        probe_fn=lambda _t: (5000, None),
    )
    assert d_pro.ready_datasets == 39
    assert "专业档" in d_pro.tier_summary
    assert (tmp_path / "config" / "tushare.env").is_file()

    # Subsequent diagnosis picks up saved file token; also exercise failed probe branch
    d_err = run_setup_diagnosis(
        data_root=tmp_path,
        probe_fn=lambda _t: (None, "timeout"),
    )
    assert d_err.token_source.startswith("file:")
    assert "连通性检测失败" in d_err.tier_summary

    monkeypatch.setenv("TUSHARE_TOKEN", "env-tok")
    d_std = run_setup_diagnosis(
        data_root=tmp_path,
        probe_fn=lambda _t: (2000, None),
    )
    assert d_std.token_source == "env:TUSHARE_TOKEN"
    assert "标准档" in d_std.tier_summary

    d_basic = run_setup_diagnosis(
        data_root=tmp_path,
        probe_fn=lambda _t: (120, "low pts"),
    )
    assert "基础档" in d_basic.tier_summary

    ctx = cast(Any, SimpleNamespace(obj={"data_root": str(tmp_path)}))
    with patch(
        "ditto_apps.cli.commands.setup.run_setup_diagnosis",
        return_value=d_std,
    ):
        setup_cmd(
            ctx=ctx,
            token=None,
            data_root=None,
            check_only=True,
            start_date="2023-01-01",
            json_output=True,
        )
        out_json = capsys.readouterr().out
        parsed = json.loads(out_json)
        assert parsed["total_datasets"] == 39
        assert parsed["detected_points"] == 2000

    with patch(
        "ditto_apps.cli.commands.setup.run_setup_diagnosis",
        return_value=d_basic,
    ):
        setup_cmd(
            ctx=ctx,
            token=None,
            data_root=str(tmp_path),
            check_only=True,
            start_date="2023-01-01",
            json_output=False,
        )
        captured = capsys.readouterr()
        assert "39 表数据湖积分降级矩阵" in captured.out
        assert "2023-01-01" in captured.out
        assert "low pts" in captured.err


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a4a_factor_library_and_external_signal_routes() -> None:
    """Exercise custom-factors and external-signals HTTP routes and error codes."""
    now_iso = "2026-10-15T00:00:00Z"
    fl_svc = MagicMock()
    cf_row = SimpleNamespace(
        factor_id="cf_1",
        name="mom20",
        expression="cs_rank(eq.close)",
        asset_class="stock",
        category="momentum",
        description="",
        tags=(),
        last_ic=0.04,
        last_icir=0.7,
        created_at=now_iso,
        updated_at=now_iso,
    )
    fl_svc.list_custom_factors.return_value = (cf_row,)
    fl_svc.upsert_custom_factor.return_value = cf_row
    fl_svc.delete_custom_factor.return_value = True

    res_list = await _unwrap(list_custom_factors)(service=fl_svc, asset_class="stock")
    assert len(res_list.data) == 1

    res_up = await _unwrap(upsert_custom_factor)(
        body=CustomFactorUpsertRequest(name="mom20", expression="cs_rank(eq.close)"),
        service=fl_svc,
    )
    assert res_up.data.factor_id == "cf_1"

    fl_svc.upsert_custom_factor.side_effect = AppValidationError("bad expr")
    with pytest.raises((HTTPException, APIError, AppError)):
        await _unwrap(upsert_custom_factor)(
            body=CustomFactorUpsertRequest(name="m", expression="bad("),
            service=fl_svc,
        )

    fl_svc.upsert_custom_factor.side_effect = AppCommandError("dup")
    with pytest.raises((HTTPException, APIError, AppError)):
        await _unwrap(upsert_custom_factor)(
            body=CustomFactorUpsertRequest(name="m", expression="eq.close"),
            service=fl_svc,
        )

    assert (
        await _unwrap(delete_custom_factor)(factor_id="cf_1", service=fl_svc)
    ).data.deleted is True
    fl_svc.delete_custom_factor.return_value = False
    with pytest.raises(HTTPException) as exc_404:
        await _unwrap(delete_custom_factor)(factor_id="missing", service=fl_svc)
    assert exc_404.value.status_code == 404

    ext_row = SimpleNamespace(
        signal_name="lgbm_v1",
        storage_path="/tmp/lgbm.parquet",
        file_format="parquet",
        asset_class="stock",
        description="alpha",
        row_count=100,
        instrument_count=10,
        min_trade_date="2025-01-02",
        max_trade_date="2026-10-15",
        has_available_at=True,
        checksum_sha256="abc",
        registered_at=now_iso,
        updated_at=now_iso,
    )
    fl_svc.list_external_signals.return_value = (ext_row,)
    fl_svc.register_external_signal_file.return_value = ext_row
    fl_svc.delete_external_signal.return_value = True

    assert len((await _unwrap(list_external_signals)(service=fl_svc)).data) == 1
    assert (
        await _unwrap(register_external_signal)(
            body=ExternalAlphaSignalRegisterRequest(
                signal_name="lgbm_v1", file_path="/tmp/lgbm.parquet"
            ),
            service=fl_svc,
        )
    ).data.signal_name == "lgbm_v1"

    fl_svc.register_external_signal_file.side_effect = AppValidationError("no col")
    with pytest.raises((HTTPException, APIError, AppError)):
        await _unwrap(register_external_signal)(
            body=ExternalAlphaSignalRegisterRequest(
                signal_name="lgbm_v1", file_path="/tmp/lgbm.parquet"
            ),
            service=fl_svc,
        )

    fl_svc.register_external_signal_file.side_effect = AppCommandError("io err")
    with pytest.raises((HTTPException, APIError, AppError)):
        await _unwrap(register_external_signal)(
            body=ExternalAlphaSignalRegisterRequest(
                signal_name="lgbm_v1", file_path="/tmp/lgbm.parquet"
            ),
            service=fl_svc,
        )

    assert (
        await _unwrap(delete_external_signal)(signal_name="lgbm_v1", service=fl_svc)
    ).data.deleted is True
    fl_svc.delete_external_signal.return_value = False
    with pytest.raises(HTTPException) as exc_e404:
        await _unwrap(delete_external_signal)(signal_name="missing", service=fl_svc)
    assert exc_e404.value.status_code == 404


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a3b_a4b_crud_joint_sim_and_bootstrap_routes() -> None:
    """Exercise CRUD, joint-cash simulation, and system bootstrap HTTP routes."""
    now = datetime(2026, 10, 15, tzinfo=UTC)
    manual_handler = MagicMock()
    manual_handler.rename_account.return_value = SimpleNamespace(
        account_id="manual-a",
        name="重命名账户",
        kind="manual",
        currency="CNY",
        opened_at=now,
    )
    renamed = await _unwrap(rename_manual_account)(
        body=RenameManualAccountRequest(name="重命名账户"),
        handler=manual_handler,
        account_id="manual-a",
    )
    assert renamed.data.name == "重命名账户"
    manual_handler.rename_account.side_effect = AppCommandError("missing")
    with pytest.raises((HTTPException, APIError, AppError)):
        await _unwrap(rename_manual_account)(
            body=RenameManualAccountRequest(name="x"),
            handler=manual_handler,
            account_id="manual-a",
        )

    bt_handler = MagicMock()
    bt_handler.delete_terminal.return_value = True
    assert (
        await _unwrap(delete_terminal_run)(run_id="r1", handler=bt_handler)
    ).data.deleted is True
    bt_handler.delete_terminal.side_effect = AppError("running")
    with pytest.raises((HTTPException, APIError, AppError)):
        await _unwrap(delete_terminal_run)(run_id="r1", handler=bt_handler)

    sc_svc = MagicMock()
    sc_svc.delete_watched_filter.return_value = True
    assert (
        await _unwrap(delete_watched_screener)(screener_id="sc1", service=sc_svc)
    ).data.deleted is True
    sc_svc.delete_watched_filter.side_effect = AppError("missing")
    with pytest.raises((HTTPException, APIError, AppError)):
        await _unwrap(delete_watched_screener)(screener_id="sc1", service=sc_svc)

    sp_svc = MagicMock()
    sp_svc.delete_plan.return_value = True
    assert (
        await _unwrap(delete_signal_plan)(service=sp_svc, plan_id="p1")
    ).data.deleted is True
    sp_svc.delete_plan.side_effect = AppError("booked")
    with pytest.raises((HTTPException, APIError, AppError)):
        await _unwrap(delete_signal_plan)(service=sp_svc, plan_id="p1")

    s3_svc = MagicMock()
    s3_svc.delete_draft.return_value = True
    assert (
        await _unwrap(delete_draft_strategy)(strategy_id="s1", service=s3_svc)
    ).data.deleted is True
    s3_svc.delete_draft.side_effect = AppCommandError("not draft")
    with pytest.raises((HTTPException, APIError, AppError)):
        await _unwrap(delete_draft_strategy)(strategy_id="s1", service=s3_svc)

    # 3) Strategy portfolio joint simulation route
    pf_svc = MagicMock()
    pf_svc.simulate_joint_cash_backtest.return_value = SimpleNamespace(
        strategy_ids=("s1", "s2"),
        member_weights={"s1": 0.5, "s2": 0.5},
        dates=("2026-01-05",),
        netted_nav_series=(("2026-01-05", 1.01),),
        unnetted_nav_series=(("2026-01-05", 1.00),),
        hedged_nav_series=(("2026-01-05", 1.01),),
        gross_turnover=1.0,
        net_turnover=0.6,
        saved_turnover=0.4,
        netting_efficiency_ratio=40.0,
        unnetted_total_cost_cny=200.0,
        netted_total_cost_cny=120.0,
        realized_netting_savings_cny=80.0,
        gc001_repo_income_cny=15.0,
        futures_hedge_pnl_cny=0.0,
        futures_roll_cost_cny=0.0,
        realized_unhedged_beta=0.95,
        realized_hedged_beta=0.05,
        netted_total_return=0.01,
        unnetted_total_return=0.0,
        netting_alpha_bps=100.0,
        netted_sharpe=1.2,
        netted_max_drawdown=-0.005,
        netted_order_count=2,
        unnetted_order_count=4,
    )
    sim_res = await _unwrap(simulate_strategy_portfolio_joint_cash)(
        portfolio_id="pf-1",
        body=SimulateJointCashRequest(
            start_date=date(2026, 1, 5), end_date=date(2026, 1, 10)
        ),
        service=pf_svc,
    )
    assert sim_res.data.realized_netting_savings_cny == 80.0
    pf_svc.simulate_joint_cash_backtest.side_effect = AppValidationError("bad range")
    with pytest.raises((HTTPException, APIError, AppError)):
        await _unwrap(simulate_strategy_portfolio_joint_cash)(
            portfolio_id="pf-1",
            body=SimulateJointCashRequest(
                start_date=date(2026, 1, 5), end_date=date(2026, 1, 10)
            ),
            service=pf_svc,
        )

    # 4) System bootstrap routes
    sys_actions = MagicMock()
    boot_snap = SimpleNamespace(
        status="running",
        started_at="2026-10-15T00:00:00Z",
        finished_at=None,
        start_date="2023-01-01",
        end_date="2026-10-15",
        total_datasets=34,
        completed_datasets=5,
        failed_datasets=0,
        progress_pct=19.2,
        current_dataset="eq_bar_daily",
        datasets=(),
        error=None,
    )
    sys_actions.start_bootstrap.return_value = boot_snap
    sys_actions.get_bootstrap_status.return_value = boot_snap
    assert (
        await _unwrap(action_start_bootstrap)(
            body=BootstrapActionRequest(start_date=date(2023, 1, 1)),
            actions=sys_actions,
        )
    ).data.status == "running"
    assert (
        await _unwrap(get_bootstrap_status)(actions=sys_actions)
    ).data.completed_datasets == 5

    sys_actions.start_bootstrap.side_effect = AppProcessError("already running")
    with pytest.raises(APIError) as exc_boot:
        await _unwrap(action_start_bootstrap)(
            body=BootstrapActionRequest(start_date=date(2023, 1, 1)),
            actions=sys_actions,
        )
    assert exc_boot.value.status_code == 422


@pytest.mark.unit
def test_tencent_fallback_error_paths_subprocess_env_and_lake_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover Tencent QT error paths, subprocess pool env & cache LRU."""
    # 1) Tencent fallback error paths
    disabled_src = TencentIfzqFallbackSource(
        settings=DataSourceSettings(tencent_intraday_fallback_enabled=False)
    )
    with pytest.raises(SourceFetchError, match="disabled"):
        disabled_src.fetch_live_quotes(["600519.SH"])

    enabled_src = TencentIfzqFallbackSource(
        settings=DataSourceSettings(tencent_intraday_fallback_enabled=True),
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(503, text="unavailable")
        ),
    )
    assert enabled_src.fetch_live_quotes(["  ", "INVALID"]) == {}
    with pytest.raises(SourceFetchError, match="http error 503"):
        enabled_src.fetch_live_quotes(["600519.SH"])

    net_err_src = TencentIfzqFallbackSource(
        settings=DataSourceSettings(tencent_intraday_fallback_enabled=True),
        transport=httpx.MockTransport(
            lambda _r: (_ for _ in ()).throw(httpx.ConnectError("down"))
        ),
    )
    with pytest.raises(SourceFetchError, match="network error"):
        net_err_src.fetch_live_quotes(["600519.SH"])

    # 2) Subprocess executor env parsing & validation
    monkeypatch.setenv("DITTO_SUBPROCESS_MAX_TASKS_PER_CHILD", "not-an-int")
    assert _configured_max_tasks_per_child() == DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD
    monkeypatch.setenv("DITTO_SUBPROCESS_MAX_TASKS_PER_CHILD", "25")
    assert _configured_max_tasks_per_child() == 25
    with pytest.raises(ValueError, match="max_tasks_per_child"):
        BoundedSubprocessExecutor(max_workers=1, max_tasks_per_child=0)

    # 3) LakeHotCache byte-budget env parsing & eviction
    monkeypatch.setenv("DITTO_LAKE_CACHE_MAX_BYTES", "bad-mb")
    assert _configured_max_cache_bytes() == DEFAULT_LAKE_CACHE_MAX_BYTES
    monkeypatch.setenv("DITTO_LAKE_CACHE_MAX_BYTES", str(64 * 1024 * 1024))
    assert _configured_max_cache_bytes() == 64 * 1024 * 1024

    reader = MagicMock()
    reader.for_catalog.return_value = reader
    reader.list_partitions.side_effect = lambda ds: (
        ("2025", "2026") if ds == "eq_bar_daily" else ("2026",)
    )
    reader.read_partition.return_value = pl.DataFrame({"x": list(range(64))})
    ctrl = MagicMock()
    ctrl.partition_generations.return_value = {"2025": 1, "2026": 1}
    cache = LakeHotCache(reader=reader, catalog_store=ctrl, max_memory_bytes=256)
    out = cache.get_dataset("eq_bar_daily", years=(2025, 2026))
    assert len(out) == 128
    # Trigger eviction of older partition when a second dataset exceeds byte budget
    cache.get_dataset("etf_bar_daily", years=(2026,))
    assert cache.resident_bytes() <= 1024


@pytest.mark.unit
@pytest.mark.asyncio
async def test_setup_tier_matrix_tushare_env_load_and_shanghai_bootstrap_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify 34-table tier matrix, tushare.env loading & Shanghai default end_date."""
    # 1) TUSHARE_TIER_MATRIX keys match LAKE_DATASET_SPECS 1:1.
    assert set(TUSHARE_TIER_MATRIX.keys()) == set(LAKE_DATASET_SPECS.keys())
    assert "idx_constituent_weight_monthly" in TUSHARE_TIER_MATRIX
    assert "ref_index_weight" not in TUSHARE_TIER_MATRIX

    # 2) save_local_tushare_token -> resolve_runtime_secret -> ConfigProvider.
    data_root = tmp_path / "workstation_data"
    save_local_tushare_token(data_root, "ts_local_saved_token_999")
    assert read_local_tushare_env_token(data_root) == "ts_local_saved_token_999"

    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.delenv("DITTO_TUSHARE_TOKEN", raising=False)
    monkeypatch.delenv("DITTO_STATE_ROOT", raising=False)
    monkeypatch.setenv("DITTO_DATA_ROOT", str(data_root))
    with (
        patch(
            "ditto_apps.registry.infra.config._load_keyring_secret", return_value=None
        ),
        patch("ditto_apps.registry.infra.config.load_env_file", return_value={}),
    ):
        assert (
            resolve_runtime_secret(
                "TUSHARE_TOKEN", "ditto.tushare", "token", data_root=data_root
            )
            == "ts_local_saved_token_999"
        )
        cfg = ConfigProvider().data_source_settings(cast(Any, object()))
        assert cfg.tushare_token == "ts_local_saved_token_999"

    # 3) action_start_bootstrap defaults end_date to Asia/Shanghai date (not UTC date!)
    # 2026-12-16T20:00:00Z == 2026-12-17 04:00:00 Asia/Shanghai
    fake_now_utc = datetime(2026, 12, 16, 20, 0, 0, tzinfo=UTC)

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now_utc.astimezone(tz) if tz is not None else fake_now_utc

    sys_actions = MagicMock()
    sys_actions.start_bootstrap.return_value = SimpleNamespace(
        status="running",
        started_at="2026-12-17T04:00:00+08:00",
        finished_at=None,
        start_date="2023-01-01",
        end_date="2026-12-17",
        total_datasets=34,
        completed_datasets=0,
        degraded_datasets=0,
        failed_datasets=0,
        current_dataset=None,
        progress_pct=0.0,
        error_message=None,
        datasets=(),
    )
    with patch("ditto_apps.api.routes.system_ops.datetime", _FrozenDatetime):
        await _unwrap(action_start_bootstrap)(
            body=BootstrapActionRequest(start_date=date(2023, 1, 1), end_date=None),
            actions=sys_actions,
        )
    assert sys_actions.start_bootstrap.call_args.kwargs["end_date"] == date(
        2026, 12, 17
    )
