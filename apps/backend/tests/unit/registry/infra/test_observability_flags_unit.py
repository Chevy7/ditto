"""验证 ObservabilityProvider 使用注入的 runtime_flags。"""

from __future__ import annotations

import ast
from pathlib import Path


class TestObservabilityUsesInjectedFlags:
    """验证 ObservabilityProvider 使用注入的 runtime_flags。"""

    def _get_source_file(self) -> Path:
        """获取 observability.py 源文件路径。"""
        import ditto_apps.registry.infra.observability as mod

        assert mod.__file__ is not None
        return Path(mod.__file__)

    def _get_method_params(self, source: str, method_name: str) -> list[str]:
        """解析源代码获取方法参数列表。"""
        tree = ast.parse(source)

        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == "ObservabilityProvider":
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and item.name == method_name:
                        return [arg.arg for arg in item.args.args]

        return []

    def test_observability_config_uses_runtime_flags(self) -> None:
        """observability_config 应使用注入的 runtime_flags。"""
        source_file = self._get_source_file()
        source = source_file.read_text(encoding="utf-8")

        params = self._get_method_params(source, "observability_config")

        non_self_params = [p for p in params if p != "self"]
        assert "runtime_flags" in non_self_params, (
            f"observability_config should have 'runtime_flags' parameter, "
            f"got: {non_self_params}"
        )

    def test_no_direct_pytest_detection(self) -> None:
        """observability_config 不应直接检测 PYTEST_CURRENT_TEST。"""
        source_file = self._get_source_file()
        source = source_file.read_text(encoding="utf-8")

        tree = ast.parse(source)

        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == "ObservabilityProvider":
                for item in node.body:
                    is_target = (
                        isinstance(item, ast.FunctionDef)
                        and item.name == "observability_config"
                    )
                    if is_target:
                        source_segment = ast.get_source_segment(source, item)
                        if source_segment:
                            assert "PYTEST_CURRENT_TEST" not in source_segment, (
                                "observability_config should not directly "
                                "check PYTEST_CURRENT_TEST; "
                                "use injected runtime_flags instead"
                            )
