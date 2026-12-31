"""Unit tests for CnBondYieldProvider (Eastmoney, ChinaBond, yc_cb, L3 degrade)."""

from __future__ import annotations

from datetime import date

import httpx
import polars as pl
import pytest
from ditto_data.sources.bond.cn_bond_yield import (
    CN_BOND_YIELD_CODES,
    CnBondYieldProvider,
    EmptyLakeBondCurveUnavailableError,
    cross_check_with_fred_monthly,
)


@pytest.mark.unit
def test_cn_bond_yield_eastmoney_parses_exact_tenors_in_decimal(respx_mock) -> None:
    respx_mock.get("https://datacenter-web.eastmoney.com/api/data/v1/get").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "pages": 1,
                    "count": 2,
                    "data": [
                        {
                            "SOLAR_DATE": "2026-06-05 00:00:00",
                            "EMM00588704": 1.1093,  # 2Y
                            "EMM00166462": 1.2646,  # 5Y
                            "EMM00166466": 1.5173,  # 10Y
                            "EMM00166469": 1.9763,  # 30Y
                        },
                        {
                            "SOLAR_DATE": "2026-06-04 00:00:00",
                            "EMM00588704": 1.1200,
                            "EMM00166462": 1.2700,
                            "EMM00166466": 1.5300,
                            "EMM00166469": 1.9900,
                        },
                    ],
                },
            },
        )
    )

    provider = CnBondYieldProvider(provider_mode="eastmoney", min_request_interval=0.0)
    result = provider.fetch(
        start_date=date(2026, 6, 4),
        end_date=date(2026, 6, 5),
    )

    assert not result.degraded
    assert result.frame.height == 8
    rows = {
        (r["indicator_code"], r["obs_date"]): r["value"]
        for r in result.frame.to_dicts()
    }
    assert rows[("CN_BOND_YIELD_2Y", date(2026, 6, 5))] == pytest.approx(0.011093)
    assert rows[("CN_BOND_YIELD_5Y", date(2026, 6, 5))] == pytest.approx(0.012646)
    assert rows[("CN_BOND_YIELD_10Y", date(2026, 6, 5))] == pytest.approx(0.015173)
    assert rows[("CN_BOND_YIELD_30Y", date(2026, 6, 5))] == pytest.approx(0.019763)
    assert set(CN_BOND_YIELD_CODES) == {
        "CN_BOND_YIELD_1Y",
        "CN_BOND_YIELD_2Y",
        "CN_BOND_YIELD_5Y",
        "CN_BOND_YIELD_10Y",
        "CN_BOND_YIELD_30Y",
    }


def _chinabond_curve(day: str, rows: str) -> str:
    link = (
        "/cbweb-mn/yc/downBzqxDetail?ycDefIds=2c9081e50a2f9606010a3068cae70001"
        f"&&zblx=txy&&workTime={day}&&dxbj=0"
    )
    return f"""
    <table class="t1">
      <tr><td><span>中债国债收益率曲线(到期)</span></td>
      <td><a href="{link}">标准期限信息下载(excel)</a></td></tr>
    </table>
    <table class="tablelist">
      <tr><td>标准期限</td><td>收益率(%)</td></tr>
      {rows}
    </table>
    """


@pytest.mark.unit
def test_cn_bond_yield_chinabond_parses_all_five_tenors(respx_mock) -> None:
    # Observed ycDetail terms and percent quotes on 2026-12-30.
    html = _chinabond_curve(
        "2026-12-30",
        """
        <tr><td>0.75y</td><td>1.0</td></tr>
        <tr><td>1.0y</td><td>1.0035</td></tr>
        <tr><td>2.0y</td><td>1.0729</td></tr>
        <tr><td>5.0y</td><td>1.2449</td></tr>
        <tr><td>10.0y</td><td>1.5589</td></tr>
        <tr><td>30.0y</td><td>1.92</td></tr>
        """,
    )
    respx_mock.post("https://yield.chinabond.com.cn/cbweb-mn/yc/ycDetail").mock(
        return_value=httpx.Response(200, text=html)
    )

    provider = CnBondYieldProvider(provider_mode="chinabond", min_request_interval=0.0)
    day = date(2026, 12, 30)
    result = provider.fetch(start_date=day, end_date=day, carry_forward_days_used=5)

    assert not result.degraded
    assert result.carry_forward_days == 0
    assert result.frame["obs_date"].unique().to_list() == [day]
    assert result.frame["available_date"].unique().to_list() == [day]
    assert result.frame.height == 5
    by_code = {r["indicator_code"]: r["value"] for r in result.frame.to_dicts()}
    assert by_code == pytest.approx(
        {
            "CN_BOND_YIELD_1Y": 0.010035,
            "CN_BOND_YIELD_2Y": 0.010729,
            "CN_BOND_YIELD_5Y": 0.012449,
            "CN_BOND_YIELD_10Y": 0.015589,
            "CN_BOND_YIELD_30Y": 0.0192,
        }
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("original", "replacement"),
    [
        ("2026-12-30", "2026-12-31"),
        ("2c9081e50a2f9606010a3068cae70001", "other"),
        ("zblx=txy", "zblx=other"),
        ("中债国债收益率曲线(到期)", "中债国开债收益率曲线(到期)"),
        ("收益率(%)", "变动(BP)"),
        ("1.5589", "0.015589"),
        ("10.0y", "10.0m"),
        ("10.0y", "1年0"),
        ("<td>1.5589</td>", "<td>1.5589</td><td>1.77</td>"),
        (
            "<td>1.5589</td>",
            "<td>1.5589</td></tr><tr><td>10年</td><td>1.61</td>",
        ),
    ],
)
def test_cn_bond_yield_rejects_mismatched_curve_or_quote(
    respx_mock, original: str, replacement: str
) -> None:
    day = date(2026, 12, 30)
    html = _chinabond_curve(
        day.isoformat(), "<tr><td>10.0y</td><td>1.5589</td></tr>"
    ).replace(original, replacement)
    respx_mock.post("https://yield.chinabond.com.cn/cbweb-mn/yc/ycDetail").mock(
        return_value=httpx.Response(200, text=html)
    )
    provider = CnBondYieldProvider(provider_mode="chinabond", min_request_interval=0.0)
    with pytest.raises(RuntimeError, match="attempted day 6"):
        provider.fetch(start_date=day, end_date=day, carry_forward_days_used=5)


@pytest.mark.unit
def test_auto_excludes_other_dates_when_chinabond_has_not_published(respx_mock) -> None:
    respx_mock.get("https://datacenter-web.eastmoney.com/api/data/v1/get").mock(
        return_value=httpx.Response(
            200,
            json={
                "result": {
                    "data": [
                        {"SOLAR_DATE": "2026-12-29", "EMM00166466": 1.5313},
                        {"SOLAR_DATE": "2026-12-31", "EMM00166466": 1.60},
                    ]
                }
            },
        )
    )
    respx_mock.post("https://yield.chinabond.com.cn/cbweb-mn/yc/ycDetail").mock(
        return_value=httpx.Response(200, text="<html><body></body></html>")
    )
    provider = CnBondYieldProvider(min_request_interval=0.0)
    day = date(2026, 12, 30)
    prior = pl.DataFrame(
        {
            "indicator_code": ["CN_BOND_YIELD_10Y", "CN_BOND_YIELD_10Y"],
            "obs_date": [date(2026, 12, 29), date(2026, 12, 31)],
            "value": [0.015313, 0.016],
        }
    )
    result = provider.fetch(
        start_date=day, end_date=day, prior_frame=prior, carry_forward_days_used=4
    )
    assert result.degraded
    assert result.carry_forward_days == 5
    assert result.frame["value"].to_list() == [0.015313]
    assert result.frame["source"].to_list() == ["chinabond_carry_forward"]
    with pytest.raises(RuntimeError, match="attempted day 6"):
        provider.fetch(
            start_date=day, end_date=day, prior_frame=prior, carry_forward_days_used=5
        )


@pytest.mark.unit
def test_cn_bond_yield_carry_forward_and_bounds_degradation(respx_mock) -> None:
    # Out-of-bounds value (12.0% > 8.0%) triggers carry-forward from T-1 with L3 alert
    respx_mock.get("https://datacenter-web.eastmoney.com/api/data/v1/get").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "pages": 1,
                    "count": 1,
                    "data": [
                        {
                            "SOLAR_DATE": "2026-06-05 00:00:00",
                            "EMM00588704": 12.0,
                            "EMM00166462": 12.0,
                            "EMM00166466": 12.0,
                            "EMM00166469": 12.0,
                        }
                    ],
                },
            },
        )
    )
    prior_frame = pl.DataFrame(
        {
            "indicator_code": ["CN_BOND_YIELD_10Y"],
            "obs_date": [date(2026, 6, 4)],
            "period_end": [date(2026, 6, 4)],
            "available_date": [date(2026, 6, 4)],
            "value": [0.0185],
            "frequency": ["daily"],
            "source": ["eastmoney"],
        }
    )

    provider = CnBondYieldProvider(provider_mode="eastmoney", min_request_interval=0.0)
    degraded = provider.fetch(
        start_date=date(2026, 6, 5),
        end_date=date(2026, 6, 5),
        prior_frame=prior_frame,
        carry_forward_days_used=2,
    )
    assert degraded.degraded is True
    assert degraded.severity == "L3_DEGRADE_WITH_BADGE"
    assert degraded.carry_forward_days == 3
    assert degraded.frame["value"][0] == pytest.approx(0.0185)
    assert degraded.frame["obs_date"][0] == date(2026, 6, 5)

    # Exceeding 5 trading days of carry-forward must fail closed
    with pytest.raises(RuntimeError, match="5 trading days"):
        provider.fetch(
            start_date=date(2026, 6, 5),
            end_date=date(2026, 6, 5),
            prior_frame=prior_frame,
            carry_forward_days_used=5,
        )


@pytest.mark.unit
def test_cn_bond_yield_tushare_yc_cb_mode_and_fred_monthly_crosscheck() -> None:
    class _StubBondAdapter:
        def fetch_bond_yield(
            self, codes: list[str], start_date: str, end_date: str
        ) -> pl.DataFrame:
            return pl.DataFrame(
                {
                    "indicator_code": ["CN_BOND_YIELD_10Y"],
                    "date": [date(2026, 6, 5)],
                    "value": [1.85],  # percent from yc_cb
                }
            )

    provider = CnBondYieldProvider(
        provider_mode="tushare_yc_cb",
        tushare_adapter=_StubBondAdapter(),
        min_request_interval=0.0,
    )
    result = provider.fetch(start_date=date(2026, 6, 5), end_date=date(2026, 6, 5))
    assert result.frame["value"][0] == pytest.approx(0.0185)
    assert result.frame["source"][0] == "tushare_yc_cb"

    # Cross-check against FRED monthly IRLTLT01CNM156N
    fred_monthly = pl.DataFrame({"obs_date": [date(2026, 6, 1)], "value": [0.0188]})
    ok_check = cross_check_with_fred_monthly(result.frame, fred_monthly)
    assert ok_check.within_tolerance is True

    divergent = pl.DataFrame({"obs_date": [date(2026, 6, 1)], "value": [0.0450]})
    bad_check = cross_check_with_fred_monthly(result.frame, divergent)
    assert bad_check.within_tolerance is False


@pytest.mark.unit
def test_cn_bond_yield_partial_10y_corruption_prior_filter_and_dedup(
    respx_mock,
) -> None:
    """Corrupt 10Y benchmark must degrade; prior_frame must exclude future/non-bond."""
    # Page returns valid 2Y (1.1%) but out-of-bounds 10Y (15.0%) -> benchmark invalid!
    respx_mock.get("https://datacenter-web.eastmoney.com/api/data/v1/get").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "pages": 1,
                    "count": 2,
                    "data": [
                        {
                            "SOLAR_DATE": "2026-06-05 00:00:00",
                            "EMM00588704": 1.10,
                            "EMM00166466": 15.0,  # out of [0, 8]% bounds
                        },
                        {
                            "SOLAR_DATE": "2026-06-05 00:00:00",
                            "EMM00588704": 1.10,
                            "EMM00166466": 15.0,  # duplicate pagination row
                        },
                    ],
                },
            },
        )
    )
    # prior_frame mixes non-bond CN_CPI_YOY and a FUTURE 2026-06-10 bond row!
    prior_frame = pl.DataFrame(
        {
            "indicator_code": [
                "CN_CPI_YOY",
                "CN_BOND_YIELD_10Y",
                "CN_BOND_YIELD_10Y",
            ],
            "obs_date": [date(2026, 6, 4), date(2026, 6, 4), date(2026, 6, 10)],
            "period_end": [date(2026, 6, 4), date(2026, 6, 4), date(2026, 6, 10)],
            "available_date": [date(2026, 6, 4), date(2026, 6, 4), date(2026, 6, 10)],
            "value": [0.02, 0.0175, 0.0999],
            "frequency": ["monthly", "daily", "daily"],
            "source": ["tushare", "eastmoney", "eastmoney"],
        }
    )

    provider = CnBondYieldProvider(provider_mode="eastmoney", min_request_interval=0.0)
    degraded = provider.fetch(
        start_date=date(2026, 6, 5),
        end_date=date(2026, 6, 5),
        prior_frame=prior_frame,
    )
    assert degraded.degraded is True
    assert degraded.severity == "L3_DEGRADE_WITH_BADGE"
    degraded_map = {r["indicator_code"]: r["value"] for r in degraded.frame.to_dicts()}
    assert "CN_CPI_YOY" not in degraded_map
    assert degraded_map["CN_BOND_YIELD_10Y"] == pytest.approx(0.0175)
    assert degraded_map["CN_BOND_YIELD_2Y"] == pytest.approx(0.0110)

    # Deduplication across Eastmoney duplicate page entries on valid response
    respx_mock.get("https://datacenter-web.eastmoney.com/api/data/v1/get").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "pages": 1,
                    "count": 2,
                    "data": [
                        {
                            "SOLAR_DATE": "2026-06-05 00:00:00",
                            "EMM00588704": 1.11,
                            "EMM00166466": 1.52,
                        },
                        {
                            "SOLAR_DATE": "2026-06-05 00:00:00",
                            "EMM00588704": 1.11,
                            "EMM00166466": 1.52,
                        },
                    ],
                },
            },
        )
    )
    deduped = provider.fetch(start_date=date(2026, 6, 5), end_date=date(2026, 6, 5))
    assert deduped.degraded is False
    assert deduped.frame.height == 2
    assert deduped.frame.unique(subset=["indicator_code", "obs_date"]).height == 2


@pytest.mark.unit
@pytest.mark.parametrize(("em_10y", "carried"), [(None, 0), (12.0, 5)])
def test_auto_uses_same_day_chinabond_before_carrying_missing_tenors(
    respx_mock, em_10y: float | None, carried: int
) -> None:
    day = date(2026, 12, 30)
    primary = {
        "SOLAR_DATE": day.isoformat(),
        "EMM00588704": 1.3,
        "EMM00166462": 1.7,
        "EMM00166466": em_10y,
    }
    respx_mock.get("https://datacenter-web.eastmoney.com/api/data/v1/get").mock(
        return_value=httpx.Response(200, json={"result": {"data": [primary]}})
    )
    html = _chinabond_curve(
        day.isoformat(),
        "<tr><td>1.0y</td><td>1.1</td></tr>"
        "<tr><td>2.0y</td><td>1.2</td></tr>"
        "<tr><td>5.0y</td><td>1.6</td></tr>"
        "<tr><td>10.0y</td><td>2.1</td></tr>"
        "<tr><td>30.0y</td><td>2.4</td></tr>",
    )
    respx_mock.post("https://yield.chinabond.com.cn/cbweb-mn/yc/ycDetail").mock(
        return_value=httpx.Response(200, text=html)
    )
    prior = pl.DataFrame(
        {
            "indicator_code": ["CN_BOND_YIELD_10Y"],
            "obs_date": [date(2026, 12, 29)],
            "value": [0.020],
        }
    )
    result = CnBondYieldProvider(min_request_interval=0.0).fetch(
        start_date=day, end_date=day, prior_frame=prior, carry_forward_days_used=carried
    )
    assert result.provider_used == "eastmoney+chinabond"
    assert not result.degraded
    assert result.carry_forward_days == 0
    assert result.frame.height == 5
    assert {
        (row["indicator_code"], row["obs_date"], row["source"]): row["value"]
        for row in result.frame.to_dicts()
    } == pytest.approx(
        {
            ("CN_BOND_YIELD_1Y", day, "chinabond"): 0.011,
            ("CN_BOND_YIELD_2Y", day, "eastmoney"): 0.013,
            ("CN_BOND_YIELD_5Y", day, "eastmoney"): 0.017,
            ("CN_BOND_YIELD_10Y", day, "chinabond"): 0.021,
            ("CN_BOND_YIELD_30Y", day, "chinabond"): 0.024,
        }
    )


@pytest.mark.unit
def test_auto_complements_by_date_only_in_short_windows(respx_mock) -> None:
    first, second = date(2026, 12, 29), date(2026, 12, 30)
    rows = [
        {"SOLAR_DATE": first.isoformat(), "EMM00166466": 2.0},
        {"SOLAR_DATE": second.isoformat(), "EMM00588704": 1.3},
    ]
    respx_mock.get("https://datacenter-web.eastmoney.com/api/data/v1/get").mock(
        return_value=httpx.Response(200, json={"result": {"data": rows}})
    )
    html = "<tr><td>10.0y</td><td>2.1</td></tr><tr><td>30.0y</td><td>12.0</td></tr>"
    china = respx_mock.post("https://yield.chinabond.com.cn/cbweb-mn/yc/ycDetail").mock(
        side_effect=[
            httpx.Response(200, text=_chinabond_curve(day.isoformat(), html))
            for day in (first, second)
        ]
    )
    provider = CnBondYieldProvider(min_request_interval=0.0)
    long = provider.fetch(start_date=date(2026, 12, 22), end_date=second)
    assert long.provider_used == "eastmoney"
    assert not china.called

    result = provider.fetch(start_date=first, end_date=second)
    assert result.frame.height == 3
    ten_y = result.frame.filter(pl.col("indicator_code") == "CN_BOND_YIELD_10Y")
    assert ten_y["obs_date"].to_list() == [first, second]
    assert ten_y["value"].to_list() == pytest.approx([0.020, 0.021])
    assert ten_y["source"].to_list() == ["eastmoney", "chinabond"]


@pytest.mark.unit
def test_cn_bond_yield_auto_complement_fallback_and_validation(respx_mock) -> None:
    """Cover auto mode 1Y complement, ChinaBond fallback, retries, and edge guards."""
    cb_html = _chinabond_curve(
        "2026-06-05",
        "<tr><td>1.0</td><td>1.1104</td></tr>"
        "<tr><td>10.0年</td><td>1.5200</td></tr>"
        "<tr><td>10.0y</td><td>1.52</td></tr>"
        "<tr><td>bad</td><td>notnum</td></tr>"
        "<tr><td>single_cell</td></tr>",
    )
    # 1) Auto mode: Eastmoney succeeds + ChinaBond complements 1Y
    respx_mock.get("https://datacenter-web.eastmoney.com/api/data/v1/get").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "pages": 1,
                    "data": [
                        {
                            "SOLAR_DATE": "2026-06-05 00:00:00",
                            "EMM00166466": 1.5173,
                        }
                    ],
                },
            },
        )
    )
    respx_mock.post("https://yield.chinabond.com.cn/cbweb-mn/yc/ycDetail").mock(
        return_value=httpx.Response(200, text=cb_html)
    )
    auto_provider = CnBondYieldProvider(
        provider_mode="auto", min_request_interval=0.0, max_retries=2
    )
    assert auto_provider.provider_mode == "auto"
    auto_res = auto_provider.fetch(
        start_date=date(2026, 6, 5), end_date=date(2026, 6, 5)
    )
    assert auto_res.provider_used == "eastmoney+chinabond"
    assert set(auto_res.frame["indicator_code"].to_list()) == {
        "CN_BOND_YIELD_1Y",
        "CN_BOND_YIELD_10Y",
    }

    # 2) Auto mode: Eastmoney HTTP 503 fails over to ChinaBond HTML
    respx_mock.get("https://datacenter-web.eastmoney.com/api/data/v1/get").mock(
        return_value=httpx.Response(503, headers={"Retry-After": "0"})
    )
    fb_res = auto_provider.fetch(start_date=date(2026, 6, 5), end_date=date(2026, 6, 5))
    assert fb_res.provider_used == "chinabond"
    assert not fb_res.degraded
    assert fb_res.frame.height == 2

    # 3) Validation edges: inverted date range, empty FRED crosscheck, missing yc_cb
    with pytest.raises(ValueError, match="end_date"):
        auto_provider.fetch(start_date=date(2026, 6, 6), end_date=date(2026, 6, 5))

    empty_check = cross_check_with_fred_monthly(pl.DataFrame(), pl.DataFrame())
    assert empty_check.months_compared == 0
    assert empty_check.within_tolerance is True

    no_month_overlap = cross_check_with_fred_monthly(
        auto_res.frame,
        pl.DataFrame({"obs_date": [date(2025, 1, 1)], "value": [2.0]}),
    )
    assert no_month_overlap.months_compared == 0

    yc_provider = CnBondYieldProvider(
        provider_mode="tushare_yc_cb", min_request_interval=0.0
    )
    with pytest.raises(EmptyLakeBondCurveUnavailableError):
        yc_provider.fetch(start_date=date(2026, 6, 5), end_date=date(2026, 6, 5))

    # 4) Auto mode: Eastmoney ok, ChinaBond 1Y complement errors -> keeps eastmoney
    respx_mock.get("https://datacenter-web.eastmoney.com/api/data/v1/get").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "pages": 1,
                    "data": [
                        {
                            "SOLAR_DATE": "2026-06-05 00:00:00",
                            "EMM00166466": 1.52,
                        }
                    ],
                },
            },
        )
    )
    respx_mock.post("https://yield.chinabond.com.cn/cbweb-mn/yc/ycDetail").mock(
        return_value=httpx.Response(500)
    )
    em_only = auto_provider.fetch(
        start_date=date(2026, 6, 5), end_date=date(2026, 6, 5)
    )
    assert em_only.provider_used == "eastmoney"
    assert em_only.degraded is False

    # 5) Empty Eastmoney payload & failing ChinaBond without prior_frame -> RuntimeError
    respx_mock.get("https://datacenter-web.eastmoney.com/api/data/v1/get").mock(
        return_value=httpx.Response(200, json={"success": True, "result": None})
    )
    with pytest.raises(EmptyLakeBondCurveUnavailableError):
        auto_provider.fetch(start_date=date(2026, 6, 5), end_date=date(2026, 6, 5))
