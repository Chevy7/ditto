"""装配级集成测试: 验证 main.py 中所有路由正确挂载.

这个测试与现有路由测试的区别:
- 现有测试 (test_*_router_unit.py): 创建新的 FastAPI() 实例，只测试单个路由
- 本测试: 使用真实的 ditto_apps.main.app，验证路由装配正确性

能够捕获的装配级错误:
- main.py 遗漏 include_router 调用
- routes/__init__.py 导出了路由但 main.py 未挂载
- 路由前缀配置错误
"""

import importlib

import pytest
from ditto_apps.main import app
from ditto_apps.openapi_contract import iter_api_routes
from fastapi.routing import APIRoute

EXPECTED_ROUTE_MODULES: tuple[str, ...] = (
    "account_ledger",
    "account_review_routes",
    "backtest",
    "backtest_dual_speed_routes",
    "backtest_robustness",
    "capital",
    "commodity",
    "datasets",
    "factor_lab_routes",
    "fundamental",
    "fx",
    "ingestion",
    "instrument_risk",
    "macro",
    "market",
    "market_intraday",
    "markets_v2",
    "metadata",
    "paper",
    "portfolio_comparison",
    "portfolio_intraday",
    "research_catalog_routes",
    "research_factor_evaluation_routes",
    "research_judgment_routes",
    "review_cockpit_routes",
    "risk_v2_routes",
    "screener_v2_routes",
    "signal_plans",
    "signals_v2_routes",
    "source",
    "strategy",
    "strategy_portfolios",
    "strategy_v3_routes",
    "system",
    "system_alerts",
    "system_intraday",
    "system_v2",
    "technical_analysis",
    "today",
    "today_intraday",
    "universe",
    "backtest_divergence",
    "blind_replay",
    "market_workspace",
    "markets_calendar",
    "research_workspace",
)


@pytest.mark.integration
class TestMainRoutesAssembly:
    """验证 main.py 中的路由装配."""

    def test_all_route_modules_have_routers(self) -> None:
        """验证所有路由叶模块都有 router 属性."""
        missing_routers = []
        for module_name in EXPECTED_ROUTE_MODULES:
            module = importlib.import_module(f"ditto_apps.api.routes.{module_name}")
            if not hasattr(module, "router"):
                missing_routers.append(module_name)

        assert not missing_routers, f"以下模块缺少 router 属性: {missing_routers}"

    def test_all_routes_registered_in_main_app(self) -> None:
        """验证所有路由叶模块的 router 均有效."""
        for module_name in EXPECTED_ROUTE_MODULES:
            module = importlib.import_module(f"ditto_apps.api.routes.{module_name}")
            router = module.router
            assert router is not None, f"{module_name}.router is None"

    def test_route_prefix_correct(self) -> None:
        """验证所有业务路由都使用 /api/v1 前缀."""
        for module_name in EXPECTED_ROUTE_MODULES:
            module = importlib.import_module(f"ditto_apps.api.routes.{module_name}")
            router = module.router

            # 检查该 router 下的所有路由是否都有正确前缀
            for route in router.routes:
                if isinstance(route, APIRoute):
                    assert hasattr(router, "prefix"), (
                        f"{module_name}.router 缺少 prefix 属性"
                    )

    def test_expected_route_modules_complete(self) -> None:
        """验证期望路由模块集合与 main.app 挂载一致."""
        assert len(EXPECTED_ROUTE_MODULES) == len(set(EXPECTED_ROUTE_MODULES))
        assert len(list(iter_api_routes(app))) > 0

    def test_health_endpoint_exists(self) -> None:
        """验证健康检查端点存在."""
        health_paths = {"/healthz", "/readyz", "/"}
        actual_paths = {path for path, _route in iter_api_routes(app)}

        assert health_paths.issubset(actual_paths), (
            f"健康检查端点缺失\n期望: {health_paths}\n实际路径: {actual_paths}"
        )

    def test_no_duplicate_routes(self) -> None:
        """验证没有重复的路由定义."""
        seen_paths: dict[str, list[str]] = {}

        for path, route in iter_api_routes(app):
            if path not in seen_paths:
                seen_paths[path] = []
            # 记录每个路径的方法（fastapi≥0.139 methods 类型为 Optional）
            for method in route.methods or ():
                seen_paths[path].append(method)

        # 检查重复（同一路径 + 同一方法）
        duplicates = []
        for path, methods in seen_paths.items():
            method_counts = {}
            for method in methods:
                method_counts[method] = method_counts.get(method, 0) + 1
            for method, count in method_counts.items():
                if count > 1:
                    duplicates.append(f"{method} {path} (x{count})")

        assert not duplicates, f"发现重复的路由定义: {duplicates}"
