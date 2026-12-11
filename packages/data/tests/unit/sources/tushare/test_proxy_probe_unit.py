"""Unit tests for the read-only Tushare proxy capability probe (M1)."""

from __future__ import annotations

from datetime import date
from typing import Any

import polars as pl
import pytest
from ditto_data.errors.network import SourceAuthenticationError, SourceFetchError
from ditto_data.sources.tushare.proxy_probe import (
    DEFAULT_PROXY_PROBE_SPECS,
    ProxyProbeReport,
    TushareProxyProbe,
)


class _StubTushareClient:
    def __init__(self, responses: dict[str, pl.DataFrame | Exception]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def query(self, api_name: str, fields: str, **params: Any) -> pl.DataFrame:
        self.calls.append((api_name, fields, params))
        outcome = self._responses[api_name]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.mark.unit
def test_proxy_probe_reports_all_five_endpoints_available() -> None:
    client = _StubTushareClient(
        {
            "stk_holdernumber": pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": ["20250420"],
                    "end_date": ["20250331"],
                    "holder_num": [300000],
                }
            ),
            "stk_holdertrade": pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": ["20250420"],
                    "holder_name": ["股东甲"],
                    "in_de": ["IN"],
                }
            ),
            "moneyflow_ind_ths": pl.DataFrame(
                {
                    "trade_date": ["20250509"],
                    "ts_code": ["881101.TI"],
                    "net_amount": [1234.5],
                }
            ),
            "moneyflow_dc": pl.DataFrame(
                {
                    "trade_date": ["20250509"],
                    "ts_code": ["000001.SZ"],
                    "net_amount": [567.8],
                }
            ),
            "fut_daily": pl.DataFrame(
                {
                    "ts_code": ["IF2506.CFX", "IC2506.CFX", "IM2506.CFX", "IH2506.CFX"],
                    "trade_date": ["20250509"] * 4,
                    "close": [3850.0, 5600.0, 5900.0, 2650.0],
                }
            ),
        }
    )

    probe = TushareProxyProbe(client, base_url="https://proxy.example.invalid/")
    report = probe.run(probe_trade_date=date(2025, 5, 9))

    assert isinstance(report, ProxyProbeReport)
    assert len(report.results) == 5
    assert [spec.api_name for spec in DEFAULT_PROXY_PROBE_SPECS] == [
        "stk_holdernumber",
        "stk_holdertrade",
        "moneyflow_ind_ths",
        "moneyflow_dc",
        "fut_daily",
    ]
    assert all(item.available for item in report.results)
    assert all(not item.optional_skip for item in report.results)
    assert report.optional_skip_map() == {
        "holder_number": False,
        "holder_trade": False,
        "industry_flow_ths": False,
        "moneyflow_dc": False,
        "cffex_futures_basis": False,
    }
    markdown = report.to_markdown_table()
    assert "stk_holdernumber" in markdown
    assert "fut_daily" in markdown


@pytest.mark.unit
def test_proxy_probe_marks_forbidden_and_empty_endpoints_optional_skip() -> None:
    client = _StubTushareClient(
        {
            "stk_holdernumber": SourceFetchError(
                message="HTTP 403 forbidden for token=secret_xyz",
                source="tushare",
                details={"status_code": 403},
            ),
            "stk_holdertrade": SourceAuthenticationError(
                message="没有接口访问权限",
                source="tushare",
            ),
            "moneyflow_ind_ths": pl.DataFrame(
                schema={"trade_date": pl.String, "ts_code": pl.String}
            ),
            "moneyflow_dc": pl.DataFrame(
                {
                    "trade_date": ["20250509"],
                    "ts_code": ["000001.SZ"],
                    "net_amount": [10.0],
                }
            ),
            # Commodity-only rows without IF/IC/IM/IH must not count as CFFEX.
            "fut_daily": pl.DataFrame(
                {
                    "ts_code": ["CU2506.SHF"],
                    "trade_date": ["20250509"],
                    "close": [75000.0],
                }
            ),
        }
    )

    probe = TushareProxyProbe(
        client,
        base_url="https://proxy.example.invalid/",
        redact_secrets=("secret_xyz",),
    )
    report = probe.run(probe_trade_date=date(2025, 5, 9))
    by_key = {item.dataset_key: item for item in report.results}

    assert by_key["holder_number"].available is False
    assert by_key["holder_number"].optional_skip is True
    assert by_key["holder_number"].status == "forbidden"
    assert "secret_xyz" not in (by_key["holder_number"].error or "")

    assert by_key["holder_trade"].available is False
    assert by_key["holder_trade"].optional_skip is True
    assert by_key["holder_trade"].status == "forbidden"

    assert by_key["industry_flow_ths"].available is False
    assert by_key["industry_flow_ths"].optional_skip is True
    assert by_key["industry_flow_ths"].status == "empty"

    assert by_key["moneyflow_dc"].available is True
    assert by_key["moneyflow_dc"].optional_skip is False

    assert by_key["cffex_futures_basis"].available is False
    assert by_key["cffex_futures_basis"].optional_skip is True
    assert by_key["cffex_futures_basis"].status == "empty"
