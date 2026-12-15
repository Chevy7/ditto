"""R4 benchmark harness smoke tests."""

from __future__ import annotations

from scripts.benchmarks import r4_portfolio_risk as _r4_module


def test_fixed_optimizer_scales_and_smoke_measurement() -> None:
    module = _r4_module

    assert module.OPTIMIZER_SCALES == (50, 200, 500)
    result = module.run_optimizer_benchmarks(scales=(50,), iterations=1)

    assert result[0].workload == "mvo"
    assert result[0].scale == 50
    assert result[0].p95_seconds > 0.0
    assert result[0].limit_seconds == 5.0

    eod = module.run_eod_risk_reconciliation_benchmark(scale=50, iterations=1)
    v3 = module.run_v3_query_benchmark(iterations=1)

    assert eod.workload == "eod_risk_reconciliation"
    assert eod.limit_seconds == 60.0
    assert v3.workload == "daily_decision_v3_query"
    assert v3.limit_seconds == 2.0
