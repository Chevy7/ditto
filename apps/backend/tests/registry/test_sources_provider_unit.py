"""SourcesProvider 数据源 Provider 测试（TDX 已删除，仅 tushare 转换器）."""

from __future__ import annotations

from pathlib import Path

import pytest
from dishka import Provider, Scope, make_container, provide
from ditto_apps.registry.infra.config import ConfigProvider
from ditto_data.di.sources import SourcesProvider
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.exchange_transformers import (
    ExchangeTransformer,
    ExchangeTransformers,
)
from ditto_data.sources.tushare.transformer import TushareExchangeTransformer
from ditto_kernel.reference import ReferenceReaderPort


def _reference_provider(tmp_path: Path) -> Provider:
    class _RefProvider(Provider):
        scope = Scope.APP

        @provide
        def reference_reader(self) -> ReferenceReaderPort:
            return ReferenceStore(tmp_path)

    return _RefProvider()


class TestSourcesProviderTransformers:
    """SourcesProvider Transformer 相关测试类."""

    def test_tushare_transformer_provider(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """测试 tushare_transformer provider."""
        monkeypatch.setenv("ENVIRONMENT", "testing")
        container = make_container(
            ConfigProvider(), _reference_provider(tmp_path), SourcesProvider()
        )
        transformer = container.get(TushareExchangeTransformer)
        assert isinstance(transformer, TushareExchangeTransformer)
        container.close()

    def test_exchange_transformers_provider(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """测试 exchange_transformers provider（#395：仅 tushare 槽位）."""
        monkeypatch.setenv("ENVIRONMENT", "testing")
        container = make_container(
            ConfigProvider(), _reference_provider(tmp_path), SourcesProvider()
        )
        transformers = container.get(ExchangeTransformers)
        assert isinstance(transformers, ExchangeTransformers)
        assert isinstance(transformers.tushare, TushareExchangeTransformer)
        container.close()

    def test_transformers_are_singletons(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """测试 transformer 是单例."""
        monkeypatch.setenv("ENVIRONMENT", "testing")
        container = make_container(
            ConfigProvider(), _reference_provider(tmp_path), SourcesProvider()
        )
        tushare1 = container.get(TushareExchangeTransformer)
        tushare2 = container.get(TushareExchangeTransformer)
        assert tushare1 is tushare2

        transformers1 = container.get(ExchangeTransformers)
        transformers2 = container.get(ExchangeTransformers)
        assert transformers1 is transformers2
        container.close()

    def test_transformers_functional(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """测试 transformer 功能正常."""
        monkeypatch.setenv("ENVIRONMENT", "testing")
        container = make_container(
            ConfigProvider(), _reference_provider(tmp_path), SourcesProvider()
        )
        tushare = container.get(TushareExchangeTransformer)
        assert tushare.to_standard("000001.SZ") == "000001.XSHE"
        assert tushare.from_standard("000001.XSHE") == "000001.SZ"
        container.close()

    def test_exchange_transformers_get_method(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """测试 ExchangeTransformers.get() 方法（未知源显式拒绝）."""
        monkeypatch.setenv("ENVIRONMENT", "testing")
        container = make_container(
            ConfigProvider(), _reference_provider(tmp_path), SourcesProvider()
        )
        transformers = container.get(ExchangeTransformers)
        tushare = transformers.get("tushare")
        assert isinstance(tushare, ExchangeTransformer)
        assert isinstance(tushare, TushareExchangeTransformer)

        with pytest.raises(ValueError, match="Unknown source"):
            transformers.get("tdx")
        container.close()
