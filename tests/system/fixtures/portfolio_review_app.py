"""Production app over the post-period review journey fixture（票 778）.

复用 backtest_nav_app 的真实引擎双 run（sys-fx-nav-001/002，供复盘「进入
研究验证」后在既有比较入口保存带明确策略版本的判断），再叠加
portfolio_history 比较种子的 Paper/Manual 账户与价格快照（供账户历史查询
产出 result_id 证据）。复盘/判断/计划全部经生产 API 落生产 store。
"""

from __future__ import annotations

import hashlib
import importlib
import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

from ditto_data.state.control_store import StateControlStore
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("portfolio review fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("portfolio review fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "SQLITE_PATH": str(_state / "metadata/metadata.sqlite"),
        "DITTO_TRADING_SQLITE_PATH": str(_state / "trading/trading.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

# 先导入 backtest_nav_app：模块级完成真实引擎双 run 与市场种子。
_backtest_nav = importlib.import_module("tests.system.fixtures.backtest_nav_app")
_seed_module = importlib.import_module(
    "scripts.evidence.portfolio_history_comparison_live_fixture"
)
del _backtest_nav


def _seed_comparison_without_tscode_collision() -> dict[str, object]:
    """Avoid ``ts_code`` collision between nav fixture ``2001001`` and ``510300``."""
    store = StateControlStore(_state / "state")
    nav_row = store.get_instrument(2_001_001)
    if nav_row is not None and nav_row.ts_code == "510300.SH":
        store.upsert_instruments([replace(nav_row, ts_code="510300.SH#nav")])
    identity: dict[str, object] = _seed_module.seed(_state, include_manual=True)
    cmp_row = store.get_instrument(510_300)
    if cmp_row is not None and cmp_row.ts_code == "510300.SH":
        store.upsert_instruments([replace(cmp_row, ts_code="510300.SH#cmp")])
    if nav_row is not None and nav_row.ts_code == "510300.SH":
        store.upsert_instruments([nav_row])
    return identity


_identity = _seed_comparison_without_tscode_collision()

app = importlib.import_module("ditto_apps.main").app
_lifespan = app.router.lifespan_context


@asynccontextmanager
async def _wrapped_lifespan(application: FastAPI) -> AsyncIterator[None]:
    async with _lifespan(application):
        yield


app.router.lifespan_context = _wrapped_lifespan


@app.get("/system-fixture/portfolio-review")
async def fixture_evidence() -> dict[str, object]:
    """Expose the review journey identity and the trading-ledger row hash."""
    connection = sqlite3.connect(
        f"file:{_state / 'trading' / 'trading.sqlite'}?mode=ro", uri=True
    )
    try:
        rows = "\n".join(
            line for line in connection.iterdump() if line.startswith("INSERT INTO")
        )
        trading_hash = hashlib.sha256(rows.encode()).hexdigest()
    finally:
        connection.close()
    return {
        "identity": jsonable_encoder(_identity),
        # 复盘/判断/计划是新增的用户记录；种下的账本事实行必须保持不变。
        "trading_ledger_hash": trading_hash,
    }
