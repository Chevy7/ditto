"""Cold-start onboarding wizard (`ditto setup`): Tushare tier probe & bootstrap."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Final, Literal

import httpx
import orjson
import typer
from ditto_application.processes.ingestion.system_actions import (
    REGISTERED_LAKE_DATASETS,
)

from ditto_apps.cli.utils.validation import shanghai_today
from ditto_apps.registry.infra.config import load_data_store_settings

__all__ = [
    "TUSHARE_TIER_MATRIX",
    "DatasetTierSpec",
    "SetupDiagnosis",
    "build_tushare_tier_matrix",
    "probe_tushare_points",
    "save_local_tushare_token",
    "setup",
]

_TUSHARE_HTTP_URL: Final = "https://api.tushare.pro"
_POINTS_STANDARD: Final = 2000
_POINTS_PRO: Final = 5000
_POINTS_FREE: Final = 120
_DEFAULT_BOOTSTRAP_DAYS: Final = 365


@dataclass(frozen=True, slots=True)
class DatasetTierSpec:
    """Required Tushare points tier and availability for one lake dataset."""

    dataset_key: str
    required_points: int
    tier_label: Literal["free_or_120", "standard_2000", "pro_5000"]
    available: bool
    note: str


@dataclass(frozen=True, slots=True)
class SetupDiagnosis:
    """Structured output of `ditto setup` cold-start check."""

    data_root: str
    token_configured: bool
    token_source: str
    detected_points: int | None
    tier_summary: str
    total_datasets: int
    ready_datasets: int
    degraded_datasets: int
    matrix: tuple[DatasetTierSpec, ...]
    probe_error: str | None = None


# Explicit Tushare points requirement per lake dataset (authoritative 39 tables)
TUSHARE_TIER_MATRIX: Final[dict[str, tuple[int, str]]] = {
    "eq_bar_daily": (120, "日线行情与复权因子"),
    "eq_valuation_daily": (2000, "PE/PB/换手率/总市值"),
    "etf_bar_daily": (2000, "ETF 日线行情与复权"),
    "etf_nav_daily": (2000, "ETF 单位净值与场内份额"),
    "etf_dividend_events": (2000, "ETF 分红"),
    "cb_bar_daily": (2000, "可转债日线行情、双低估值与因果强赎公告"),
    "rate_exchange_repo_daily": (2000, "交易所逆回购日频加权利率 (GC001/R-001)"),
    "idx_bar_daily": (2000, "A 股宽基与申万指数行情"),
    "idx_global_bar_daily": (2000, "全球主要指数行情"),
    "idx_valuation_daily": (2000, "指数估值 PE/PB"),
    "fut_cn_bar_daily": (2000, "境内连续主力期货日线 (期指与大宗)"),
    "fut_global_bar_daily": (0, "全球核心期货日线 (无需 Tushare 积分)"),
    "fut_index_basis_daily": (2000, "股指期货主力贴水/升水"),
    "crypto_bar_daily": (0, "主流加密日线 BTC/ETH/SOL (无需 Tushare 积分)"),
    "eq_moneyflow_daily": (2000, "个股资金流"),
    "eq_chip_distribution_daily": (5000, "筹码胜率与分布"),
    "eq_limit_hit_daily": (2000, "涨跌停与连板统计"),
    "eq_dragon_tiger_seat_daily": (2000, "龙虎榜及机构席位"),
    "idx_sector_moneyflow_daily": (2000, "行业资金流"),
    "fin_statement_vintages": (2000, "PIT 原始三表与快报"),
    "fin_metric_vintages": (2000, "PIT TTM 派生财务"),
    "fin_earnings_events": (2000, "业绩预告/快报事件"),
    "corp_share_unlock_events": (2000, "限售股解禁排雷"),
    "corp_repurchase_events": (2000, "上市公司回购"),
    "corp_insider_trade_events": (2000, "重要股东增减持"),
    "corp_holder_count_events": (2000, "股东户数筹码集中度"),
    "eq_margin_daily": (2000, "个股两融余额"),
    "corp_equity_pledge_weekly": (2000, "上市公司股权质押比例"),
    "corp_dividend_events": (2000, "分红送转参考表"),
    "ref_industry_intervals": (2000, "申万行业 PIT 历史归属"),
    "ref_security_status_intervals": (2000, "ST 与证券简称变更区间"),
    "ref_margin_eligibility_intervals": (2000, "两融标的资格区间"),
    "idx_constituent_weight_monthly": (2000, "指数成分股权重"),
    "rate_cn_yield_daily": (0, "中国国债收益率曲线 (无需 Tushare 积分)"),
    "rate_us_yield_daily": (0, "美国国债收益率曲线 (无需 Tushare 积分)"),
    "fx_bar_daily": (0, "汇率日线 (无需 Tushare 积分)"),
    "commodity_spot_bar_daily": (0, "大宗商品现货日线 (无需 Tushare 积分)"),
    "macro_cn_indicator_vintages": (2000, "中国宏观指标与社融/PMI"),
    "macro_us_indicator_vintages": (0, "FRED 海外宏观 (无需 Tushare 积分)"),
}


def _tier_label(points: int) -> Literal["free_or_120", "standard_2000", "pro_5000"]:
    if points >= _POINTS_PRO:
        return "pro_5000"
    if points >= _POINTS_STANDARD:
        return "standard_2000"
    return "free_or_120"


def build_tushare_tier_matrix(
    detected_points: int | None,
) -> tuple[DatasetTierSpec, ...]:
    """Build exact 39-table capability & degradation matrix for detected points."""
    effective_pts = detected_points if detected_points is not None else 0
    rows: list[DatasetTierSpec] = []
    for ds_key in REGISTERED_LAKE_DATASETS:
        req_pts, note = TUSHARE_TIER_MATRIX.get(
            ds_key, (_POINTS_STANDARD, "标准数据表")
        )
        rows.append(
            DatasetTierSpec(
                dataset_key=ds_key,
                required_points=req_pts,
                tier_label=_tier_label(req_pts),
                available=req_pts == 0 or effective_pts >= req_pts,
                note=note,
            )
        )
    return tuple(rows)


def probe_tushare_points(
    token: str,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 8.0,
) -> tuple[int | None, str | None]:
    """Probe effective Tushare tier (120 / 2000 / 5000 pts) via minimal API calls."""
    cleaned = token.strip()
    if not cleaned:
        return None, "missing Tushare token"

    probes: tuple[tuple[int, str, dict[str, str]], ...] = (
        (_POINTS_PRO, "cyq_perf", {"ts_code": "000001.SZ", "limit": "1"}),
        (_POINTS_STANDARD, "daily_basic", {"ts_code": "000001.SZ", "limit": "1"}),
        (_POINTS_FREE, "trade_cal", {"exchange": "SSE", "limit": "1"}),
    )
    last_err: str | None = None
    try:
        with httpx.Client(
            base_url=_TUSHARE_HTTP_URL,
            timeout=timeout,
            transport=transport,
        ) as client:
            for tier_pts, api_name, params in probes:
                resp = client.post(
                    "/",
                    json={
                        "api_name": api_name,
                        "token": cleaned,
                        "params": params,
                        "fields": "",
                    },
                )
                resp.raise_for_status()
                body = orjson.loads(resp.content)
                if isinstance(body, dict) and body.get("code") == 0:
                    return tier_pts, None
                msg = body.get("msg") if isinstance(body, dict) else "unknown response"
                last_err = f"{api_name}: {msg}"
    except (httpx.HTTPError, ValueError) as exc:
        return None, f"Tushare probe failed: {exc}"
    return 0, last_err


def save_local_tushare_token(data_root: Path, token: str) -> Path:
    """Persist Tushare token into explicit local runtime config dir (mode 0600)."""
    config_dir = data_root / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    env_file = config_dir / "tushare.env"
    env_file.write_text(f"TUSHARE_TOKEN={token.strip()}\n", encoding="utf-8")
    env_file.chmod(0o600)
    return env_file


def _read_saved_token(data_root: Path) -> str | None:
    env_file = data_root / "config" / "tushare.env"
    if not env_file.is_file():
        return None
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("TUSHARE_TOKEN="):
            val = line.split("=", 1)[1].strip()
            if val:
                return val
    return None


def run_setup_diagnosis(
    *,
    data_root: Path,
    token: str | None = None,
    save_token: bool = True,
    probe_fn: Callable[[str], tuple[int | None, str | None]] = probe_tushare_points,
) -> SetupDiagnosis:
    """Resolve/save token, probe Tushare tier, and compute 39-table degradation."""
    resolved_token = (token or "").strip()
    credential_origin = "none"
    if resolved_token:
        credential_origin = "cli_option"
        if save_token:
            save_local_tushare_token(data_root, resolved_token)
            credential_origin = f"saved:{data_root / 'config' / 'tushare.env'}"
    elif env_tok := os.environ.get("TUSHARE_TOKEN", "").strip():
        resolved_token = env_tok
        credential_origin = "env:TUSHARE_TOKEN"
    elif file_tok := _read_saved_token(data_root):
        resolved_token = file_tok
        credential_origin = f"file:{data_root / 'config' / 'tushare.env'}"

    detected_points: int | None = None
    probe_error: str | None = None
    if resolved_token:
        detected_points, probe_error = probe_fn(resolved_token)

    matrix = build_tushare_tier_matrix(detected_points)
    ready = sum(1 for item in matrix if item.available)
    degraded = len(matrix) - ready
    if not resolved_token:
        tier_summary = "未配置 TUSHARE_TOKEN (仅海外 FRED/汇率与离线 Demo 可用)"
    elif detected_points is None:
        tier_summary = "Tushare 连通性检测失败 (请检查网络或 Token 有效性)"
    elif detected_points >= _POINTS_PRO:
        tier_summary = (
            f"专业档 ({detected_points}+ 积分): 全量 {ready}/{len(matrix)} 表就绪"
        )
    elif detected_points >= _POINTS_STANDARD:
        tier_summary = (
            f"标准档 ({detected_points} 积分): {ready}/{len(matrix)} 表就绪, "
            f"{degraded} 张 5000 积分表降级"
        )
    else:
        tier_summary = (
            f"基础档 ({detected_points} 积分): {ready}/{len(matrix)} 表就绪, "
            "建议升级至 2000+ 积分以解锁全量因子/财务/ETF"
        )
    return SetupDiagnosis(
        data_root=str(data_root),
        token_configured=bool(resolved_token),
        token_source=credential_origin,
        detected_points=detected_points,
        tier_summary=tier_summary,
        total_datasets=len(matrix),
        ready_datasets=ready,
        degraded_datasets=degraded,
        matrix=matrix,
        probe_error=probe_error,
    )


def setup(
    ctx: typer.Context,
    token: Annotated[
        str | None,
        typer.Option("--token", help="Tushare Pro Token (保存至本地运行时配置目录)"),
    ] = None,
    data_root: Annotated[
        str | None,
        typer.Option("--data-root", "-d", help="显式数据根目录"),
    ] = None,
    check_only: Annotated[
        bool,
        typer.Option("--check-only", help="仅检测积分档位与 39 表降级矩阵, 不写入配置"),
    ] = False,
    start_date: Annotated[
        str | None,
        typer.Option("--start-date", help="回补起始日期 YYYY-MM-DD (用于展示启动命令)"),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="输出机器可读 JSON 诊断结果"),
    ] = False,
) -> None:
    """冷启动引导: 校验 Tushare 积分档位、输出 39 表降级矩阵与首日回补指引。"""
    ctx_root = ctx.obj.get("data_root") if ctx.obj else None
    raw_root = data_root or (
        str(ctx_root) if isinstance(ctx_root, str) and ctx_root else None
    )
    resolved_root = (
        Path(raw_root) if raw_root else load_data_store_settings().resolved_state_root
    )
    diag = run_setup_diagnosis(
        data_root=resolved_root,
        token=token,
        save_token=not check_only,
    )
    suggested_start = (
        start_date
        or (shanghai_today() - timedelta(days=_DEFAULT_BOOTSTRAP_DAYS)).isoformat()
    )

    if json_output:
        payload = {
            "data_root": diag.data_root,
            "token_configured": diag.token_configured,
            "token_source": diag.token_source,
            "detected_points": diag.detected_points,
            "tier_summary": diag.tier_summary,
            "total_datasets": diag.total_datasets,
            "ready_datasets": diag.ready_datasets,
            "degraded_datasets": diag.degraded_datasets,
            "probe_error": diag.probe_error,
            "suggested_bootstrap_start": suggested_start,
            "matrix": [
                {
                    "dataset_key": row.dataset_key,
                    "required_points": row.required_points,
                    "tier_label": row.tier_label,
                    "available": row.available,
                    "note": row.note,
                }
                for row in diag.matrix
            ],
        }
        typer.echo(
            orjson.dumps(
                payload,
                option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS,
            ).decode()
        )
        return

    typer.echo(f"Ditto Cold-Start Setup | data_root={diag.data_root}")
    tok_state = "已配置" if diag.token_configured else "未配置"
    typer.echo(f"Token: {tok_state} ({diag.token_source})")
    typer.echo(f"Tier : {diag.tier_summary}")
    if diag.probe_error:
        typer.echo(f"Probe: {diag.probe_error}", err=True)
    typer.echo(
        f"\n39 表数据湖积分降级矩阵 ({diag.ready_datasets}/{diag.total_datasets} 就绪):"
    )
    for row in diag.matrix:
        mark = "OK  " if row.available else "DEGR"
        typer.echo(
            f"  [{mark}] {row.dataset_key:<32} "
            f">= {row.required_points:<4} pts | {row.note}"
        )
    typer.echo(
        "\n下一步: 启动 `ditto serve` 后在 /system 页面点击「启动 39 表历史回补」"
        f"(建议起始日 {suggested_start})。"
    )
