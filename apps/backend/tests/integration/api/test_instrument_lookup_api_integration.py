"""Latest display-name lookup must search the complete master before paging."""

from datetime import date

import polars as pl
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_apps.api.routes.metadata import router
from ditto_apps.middleware import configure_exception_handlers
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.reference import InstrumentMasterRow
from fastapi import FastAPI
from fastapi.testclient import TestClient
from packages.application.tests.lake_v2_test_support import build_lake_fixture


@pytest.fixture(scope="module")
def catalog(tmp_path_factory: pytest.TempPathFactory):
    fx = build_lake_fixture(tmp_path_factory.mktemp("lookup"))
    fx.reference_store.upsert_instruments(
        [
            InstrumentMasterRow(1000001, "USDCNY", "USDCNY", "同名科技", "fx", "FX"),
            *[
                InstrumentMasterRow(
                    i, f"{i}.SH", str(i), "贵州茅台联接", "stock", "SSE"
                )
                for i in range(1100001, 1106024)
            ],
            InstrumentMasterRow(
                1200001, "600519.SH", "600519", "贵州茅台", "stock", "SSE"
            ),
            InstrumentMasterRow(
                1200002, "000001.SZ", "000001", "平安银行", "stock", "SZSE"
            ),
            InstrumentMasterRow(
                1200003, "510300.SH", "510300", "沪深300ETF", "etf", "SSE"
            ),
            InstrumentMasterRow(
                1200004, "600999.SH", "600999", "同名科技", "stock", "SSE"
            ),
            InstrumentMasterRow(
                1200005,
                "000999.SZ",
                "000999",
                "同名科技",
                "stock",
                "SZSE",
                is_active=False,
            ),
        ]
    )
    fx.reference_store.upsert_aliases(
        [
            (1200002, "tushare", "000888.SZ", date(2010, 1, 1), date(2013, 1, 1)),
            (1200002, "tushare", "000777.SZ", date(2098, 1, 1), None),
        ]
    )
    fx.writer.write_partition(
        "ref_security_status_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1200002, 1200002],
                "historical_name": ["深发展Ａ", "未来银行"],
                "raw_effective_from": [date(2009, 12, 31), date(2097, 12, 31)],
                "effective_from": [date(2010, 1, 1), date(2098, 1, 1)],
                "effective_to": [date(2013, 1, 1), date.max],
                "available_date": [date(2010, 1, 1), date(2098, 1, 1)],
                "is_st": [False, False],
            }
        ),
        partition_key="all",
        source="tushare",
    )
    facade = MetadataQueryFacade(
        MetadataService(
            reference_store=fx.reference_store,
            catalog_store=fx.catalog_store,
            lake_query=fx.lake_query,
        )
    )

    class LookupProvider(Provider):
        scope = Scope.APP

        @provide
        def metadata(self) -> MetadataQueryFacade:
            return facade

    app = FastAPI()
    configure_exception_handlers(app)
    app.include_router(router, prefix="/api/v1")
    setup_dishka(make_async_container(LookupProvider()), app)
    with TestClient(app) as client:
        yield client


@pytest.mark.integration
@pytest.mark.parametrize(
    ("query", "expected", "count"),
    [
        ("gzmt", 1200001, 6024),
        ("贵州茅台", 1200001, 6024),
        ("600519", 1200001, 1),
        ("PAYH", 1200002, 1),
        ("平安银行", 1200002, 1),
        ("510300", 1200003, 1),
        ("000888", 1200002, 1),
        ("深发展", 1200002, 1),
        ("sfz", 1200002, 1),
    ],
)
def test_catalog_ranks_exact_identity_before_paging(
    catalog: TestClient, query: str, expected: int, count: int
) -> None:
    response = catalog.get("/api/v1/instruments", params={"search": query, "limit": 1})
    assert response.status_code == 200, response.text[:200]
    page = response.json()
    assert [r["instrument_id"] for r in page["data"]] == [expected]
    assert page["pagination"]["total"] == count
    summary = catalog.get(
        "/api/v1/instruments/summary", params={"search": query}
    ).json()["data"]
    assert summary["total"] == sum(summary["exchange_counts"].values()) == count


@pytest.mark.integration
def test_catalog_pages_and_counts_only_displayable_instruments(
    catalog: TestClient,
) -> None:
    path = "/api/v1/instruments"
    for offset, instrument_id in enumerate([1200004, 1200005]):
        page = catalog.get(
            path, params={"search": "同名科技", "limit": 1, "offset": offset}
        ).json()
        assert [row["instrument_id"] for row in page["data"]] == [instrument_id]
        assert page["pagination"]["total"] == 2
    for past_end in (2, 153383675315007470436352):
        response = catalog.get(
            path, params={"search": "同名科技", "limit": 1, "offset": past_end}
        )
        assert response.status_code == 200
        empty = response.json()
        assert empty["data"] == []
        assert empty["pagination"]["total"] == 2
        assert empty["pagination"]["offset"] == past_end
    summary = catalog.get(path + "/summary", params={"search": "同名科技"})
    assert summary.json()["data"] == {
        "total": 2,
        "exchange_counts": {"SSE": 1, "SZSE": 1},
    }
    first = catalog.get(path, params={"limit": 1}).json()
    assert len(first["data"]) == 1
    assert first["pagination"]["total"] == 6028
    full = catalog.get(path + "/summary").json()["data"]
    assert full["total"] == 6028
    assert "FX" not in full["exchange_counts"]


@pytest.mark.integration
@pytest.mark.pit
def test_catalog_never_broadens_eligibility_or_reveals_future_names(
    catalog: TestClient,
) -> None:
    def ids(query: str, **filters: str | int | bool) -> list[int]:
        response = catalog.get(
            "/api/v1/instruments", params={"search": query, **filters}
        )
        assert response.status_code == 200
        return [r["instrument_id"] for r in response.json()["data"]]

    assert ids("tmkj") == [1200004, 1200005]
    assert ids("tmkj", is_active=True) == [1200004]
    assert ids("同名科技", exchange="SZSE") == [1200005]
    assert ids("tmkj", asset_class="etf") == []
    assert ids("gzmt", instrument_ids=1200002) == []
    assert ids("gzmt", limit=2, offset=1) == [1100001, 1100002]
    assert ids("000777") == ids("未来银行") == ids("wlyh") == ids("无此证券") == []
