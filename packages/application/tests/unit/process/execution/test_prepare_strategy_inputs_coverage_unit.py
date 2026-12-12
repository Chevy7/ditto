"""Behavioral unit tests covering remaining branches of PrepareStrategyInputs."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppBuilderError, AppProcessError
from ditto_application.processes.execution import prepare_strategy_inputs as mod
from ditto_application.processes.execution.prepare_strategy_inputs import (
    EodPublishedInputs,
    PrepareStrategyInputs,
)
from ditto_application.processes.execution.strategy_runtime import (
    PublishedStrategyRuntime,
)
from ditto_strategy.alpha.node_registry import default_node_registry
from ditto_strategy.alpha.parameters import ParameterBinder
from ditto_strategy.alpha.pipeline import StrategyPipeline
from ditto_strategy.alpha.spec_codec import adapt_legacy_strategy_spec
from ditto_strategy.alpha.specs import StrategySpec
from ditto_strategy.models import (
    ArtifactKind,
    StrategyArtifactRecord,
    StrategySpecRecord,
)
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
    write_index_bars,
)
from packages.application.tests.unit.process.strategy.ordinary_catalog_support import (
    make_metadata,
)


def _runtime(
    *,
    asset_class: str = "etf",
    universe: str = "etf_all",
    version: int = 2,
) -> PublishedStrategyRuntime:
    spec = StrategySpec(
        strategy_id="strat-eod",
        name="EOD Coverage Strategy",
        template="etf_rotation" if asset_class == "etf" else "stock_selection",
        universe=universe,
        asset_class=asset_class,
        benchmark="000300.SH",
        params={"top_k": 2},
        tags=("coverage",),
    )
    binding = ParameterBinder(registry=default_node_registry()).bind(
        adapt_legacy_strategy_spec(spec),
        candidate_parameters=(),
    )
    return PublishedStrategyRuntime(
        record=StrategySpecRecord(
            strategy_id=spec.strategy_id,
            name=spec.name,
            spec_json=asdict(spec),
            version=version,
            tags=spec.tags,
        ),
        spec=spec,
        base_spec=binding.base_spec,
        resolved_spec=binding.resolved_spec,
        pipeline=StrategyPipeline(()),
        base_spec_hash=binding.base_spec_hash,
        spec_hash=binding.resolved_spec_hash,
        parameter_hash=binding.parameter_hash,
        effective_parameters=binding.effective_parameters,
    )


def _seed_short_etf_lake(tmp_path: Path, name: str):
    fx = build_lake_fixture(tmp_path, name=name)
    # Calendar starts right on 2026-05-04 so offset_trading_days(2026-05-04, -1) raises
    # LookupError!
    seed_weekday_calendar(fx.store, date(2026, 5, 4), date(2026, 5, 8))
    seed_instruments(
        fx.store,
        [200001],
        asset_class="etf",
        list_dates={200001: date(2015, 1, 5)},
        ts_codes={200001: "510300.SH"},
    )
    seed_instruments(
        fx.store,
        [300001],
        asset_class="index",
        ts_codes={300001: "000300.SH"},
    )
    write_etf_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [200001, 200001],
                "trade_date": [date(2026, 5, 4), date(2026, 5, 5)],
                "ts_code": ["510300.SH", "510300.SH"],
                "close": [4.0, 4.1],
            }
        ),
    )
    write_index_bars(
        fx.writer,
        pl.DataFrame(
            {
                "index_code": ["000300.SH", "000300.SH"],
                "trade_date": [date(2026, 5, 4), date(2026, 5, 5)],
                "close": [3500.0, 3510.0],
            }
        ),
    )
    return fx


def test_custom_universe_lookup_error_and_warmup_fallback_and_binding_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = _seed_short_etf_lake(tmp_path, "prep_bind")
    metadata = make_metadata("etf")

    # Custom universe resolver error wraps as AppBuilderError (lines 115-116).
    metadata.universe.get_constituent_instrument_ids.side_effect = LookupError(
        "universe unavailable"
    )
    custom_rt = _runtime(asset_class="etf", universe="custom_broken")
    broken_prep = PrepareStrategyInputs(
        resolve_runtime=lambda _sid, _ver: custom_rt,
        lake_market=fx.lake_market,
        metadata_service=metadata,
    )
    with pytest.raises(AppBuilderError, match="failed to resolve custom universe"):
        broken_prep.prepare_run("strat-eod", trade_date="2026-05-05", version=2)

    # Full-market universe + run_id without artifact_service fails closed (lines
    # 423-424).
    rt = _runtime(asset_class="etf", universe="etf_all")
    no_art_prep = PrepareStrategyInputs(
        resolve_runtime=lambda _sid, _ver: rt,
        lake_market=fx.lake_market,
        artifact_service=None,
    )
    with pytest.raises(AppBuilderError, match="durable input evidence"):
        no_art_prep.prepare_run(
            "strat-eod", trade_date="2026-05-04", version=2, run_id="run-no-art"
        )
    with pytest.raises(AppBuilderError, match="durable input evidence"):
        no_art_prep._save_binding(
            "strat-eod", {}, "run-no-art", "lake-v2:etf_daily:gen-1"
        )

    # With in-memory artifact store:
    # 1. First prepare_run on 2026-05-04 hits calendar offset LookupError fallback
    # (203-204)
    #    and saves durable binding (315-316, 389-399).
    saved: dict[str, StrategyArtifactRecord] = {}
    artifacts = MagicMock(spec=StrategyArtifactService)
    artifacts.get_artifact.side_effect = saved.get
    artifacts.save_artifact.side_effect = lambda rec: saved.__setitem__(
        rec.artifact_id, rec
    )

    prep = PrepareStrategyInputs(
        resolve_runtime=lambda _sid, _ver: rt,
        lake_market=fx.lake_market,
        artifact_service=artifacts,
    )
    # Calendar starts on 2026-05-04 so offset_trading_days(2026-05-04, -1) raises
    # LookupError (203-204),
    # while 2026-05-05 has warmup day 2026-05-04 in calendar and completes cleanly!
    with pytest.raises(AppBuilderError, match="incomplete trading calendar"):
        prep.prepare_run(
            "strat-eod", trade_date="2026-05-04", version=2, run_id="daily-fallback"
        )

    # 1. First prepare_run on 2026-05-05 saves durable binding (315-316, 389-399).
    first = prep.prepare_run(
        "strat-eod", trade_date="2026-05-05", version=2, run_id="daily-1"
    )
    assert "daily-1:published_inputs" in saved
    bound_ver = first.slice_.data_version_id
    assert bound_ver == fx.lake_market.version_id("etf_daily")

    # 2. Replay with same run_id & matching identity reuses bound version without re-
    # saving (426-440).
    save_calls_before = artifacts.save_artifact.call_count
    second = prep.prepare_run(
        "strat-eod", trade_date="2026-05-05", version=2, run_id="daily-1"
    )
    assert second.slice_.data_version_id == bound_ver
    assert artifacts.save_artifact.call_count == save_calls_before

    # 3. Replay with conflicting data_version_id fails closed (428->437).
    with pytest.raises(AppBuilderError, match="identity conflicts with original"):
        prep.prepare_run(
            "strat-eod",
            trade_date="2026-05-05",
            version=2,
            run_id="daily-1",
            data_version_id="lake-v2:etf_daily:gen-99",
        )

    # 4. Mid-flight version revocation after _bind is caught at line 313-314.
    real_assert = mod.assert_lake_version_usable
    calls = {"n": 0}

    def _revoke_on_second(lake_market, version_id: str) -> tuple[str, int]:
        calls["n"] += 1
        if calls["n"] >= 2:
            raise AppProcessError("revoked mid-flight")
        return real_assert(lake_market, version_id)

    monkeypatch.setattr(mod, "assert_lake_version_usable", _revoke_on_second)
    with pytest.raises(AppBuilderError, match="revoked mid-flight"):
        prep.prepare_run(
            "strat-eod", trade_date="2026-05-05", version=2, run_id="daily-revoked"
        )


def test_publication_for_eod_session_close_coverage_and_admission(
    tmp_path: Path,
) -> None:
    fx = _seed_short_etf_lake(tmp_path, "prep_eod")
    seed_instruments(
        fx.store,
        [100001],
        asset_class="stock",
        ts_codes={100001: "600001.SH"},
    )
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "trade_date": [date(2026, 5, 4)],
                "ts_code": ["600001.SH"],
                "close": [10.0],
            }
        ),
    )
    saved: dict[str, StrategyArtifactRecord] = {}
    artifacts = MagicMock(spec=StrategyArtifactService)
    artifacts.get_artifact.side_effect = saved.get
    artifacts.save_artifact.side_effect = lambda rec: saved.__setitem__(
        rec.artifact_id, rec
    )

    stock_rt = _runtime(asset_class="stock", universe="a_share_all")
    prep = PrepareStrategyInputs(
        resolve_runtime=lambda _sid, _ver: stock_rt,
        lake_market=fx.lake_market,
        artifact_service=artifacts,
    )

    # Session not closed yet (far-future date 2099-05-04) fails closed (line 345-346).
    with pytest.raises(AppBuilderError, match="session has not closed"):
        prep.publication_for_eod(
            "strat-eod",
            version=2,
            trade_date="2099-05-04",
            run_id="eod-future",
            source="tushare",
        )

    # Trade date after watermark latest_business_date (2026-05-08 > 2026-05-04) fails
    # closed (349-354).
    with pytest.raises(AppBuilderError, match="no Lake v2 execution coverage"):
        prep.publication_for_eod(
            "strat-eod",
            version=2,
            trade_date="2026-05-08",
            run_id="eod-uncovered",
            source="tushare",
        )

    # Covered past date with admit=False returns EodPublishedInputs without binding
    # (368->376).
    pub_unadmitted = prep.publication_for_eod(
        "strat-eod",
        version=2,
        trade_date="2026-05-04",
        run_id="eod-unadmitted",
        source="tushare",
        admit=lambda _pub: False,
    )
    assert isinstance(pub_unadmitted, EodPublishedInputs)
    assert "eod-unadmitted:published_inputs" not in saved

    # Covered past date with admit=True saves binding (368->369) and returns
    # EodPublishedInputs.
    pub_admitted = prep.publication_for_eod(
        "strat-eod",
        version=2,
        trade_date="2026-05-04",
        run_id="eod-admitted",
        source="tushare",
        admit=lambda _pub: True,
    )
    assert pub_admitted.version_id == fx.lake_market.version_id("equity_daily")
    assert "eod-admitted:published_inputs" in saved
    assert saved["eod-admitted:published_inputs"].artifact_type is (
        ArtifactKind.HISTORICAL_INPUTS
    )
