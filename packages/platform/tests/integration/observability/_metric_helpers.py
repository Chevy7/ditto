"""Shared metric reader wrapper for observability integration tests."""

from __future__ import annotations

from opentelemetry.sdk.metrics.export import InMemoryMetricReader


class MetricReaderWrapper:
    """InMemoryMetricReader 包装器，提供便捷的查询接口."""

    def __init__(self, reader: InMemoryMetricReader) -> None:
        self._reader = reader

    def get_metrics_by_name(self, name: str) -> list:
        metrics_data = self._reader.get_metrics_data()
        if not metrics_data:
            return []
        return [
            metric
            for resource_metric in metrics_data.resource_metrics
            for scope_metric in resource_metric.scope_metrics
            for metric in scope_metric.metrics
            if metric.name == name
        ]

    def get_all_metrics(self) -> list:
        metrics_data = self._reader.get_metrics_data()
        if not metrics_data:
            return []
        return [
            metric
            for resource_metric in metrics_data.resource_metrics
            for scope_metric in resource_metric.scope_metrics
            for metric in scope_metric.metrics
        ]
