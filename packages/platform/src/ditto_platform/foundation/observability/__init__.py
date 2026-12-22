"""Ditto 观测模块。"""

from __future__ import annotations

from ._lifecycle import init, shutdown
from .config import EffectiveConfig, ObservabilityConfig
from .logging import (
    bind_request_id,
    configure_worker_logging,
    current_request_id,
    failure_detail,
    logger,
)
from .metrics import (
    Metrics,
    SafeCounter,
    SafeGauge,
    SafeHistogram,
    register_metric_definitions,
)
from .testing import get_recorded_metrics, get_recorded_spans, reset_for_testing
from .tracing import (
    SpanKind,
    get_span_id,
    get_trace_id,
    span,
    spans_are_recorded,
    traced,
)

__all__ = [
    "EffectiveConfig",
    "Metrics",
    "ObservabilityConfig",
    "SafeCounter",
    "SafeGauge",
    "SafeHistogram",
    "SpanKind",
    "bind_request_id",
    "configure_worker_logging",
    "current_request_id",
    "failure_detail",
    "get_recorded_metrics",
    "get_recorded_spans",
    "get_span_id",
    "get_trace_id",
    "init",
    "logger",
    "register_metric_definitions",
    "reset_for_testing",
    "shutdown",
    "span",
    "spans_are_recorded",
    "traced",
]
