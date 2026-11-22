"""Historical ingestion resolves retained identities, including retired listings."""

from dataclasses import fields
from unittest.mock import MagicMock

import pytest
from ditto_data.errors import IdentifierNotFoundError
from ditto_data.services.metadata_service import MetadataService, MetadataServiceDeps
from ditto_data.sources.exchange_transformers import ExchangeTransformers
from ditto_data.sources.tushare.transformer import TushareExchangeTransformer
from ditto_data.storage.capital.index_composition.index_composition_reader import (
    IndexCompositionReader,
)
from ditto_data.storage.capital.specs import INDEX_COMPOSITION_SPEC
from ditto_data.storage.metadata.instrument import InstrumentReader
from ditto_data.storage.metadata.universe.universe_reader import UniverseReader
from ditto_data.storage.metadata.universe.universe_writer import UniverseWriter
from ditto_kernel import AmbiguousTickerError
from ditto_platform.foundation import DataCache, SQLiteClient


@pytest.fixture
def service(sqlite_client: SQLiteClient):
    return make_historical_metadata(sqlite_client)


def make_historical_metadata(sqlite_client: SQLiteClient) -> MetadataService:
    sqlite_client.executemany(
        """INSERT INTO instrument
        (instrument_id, ticker, exchange, asset_class,
         list_date, delist_date, is_active)
        VALUES (?, ?, ?, 'stock', ?, ?, ?)""",
        [
            (1, "600247", "XSHG", "2000-11-23", "2021-03-22", False),
            (2, "000760", "XSHE", "1997-06-27", "2021-07-23", False),
            (3, "920001", "XBSE", "2010-01-01", None, True),
            (4, "600247", "XSHG", "2025-01-01", None, True),
        ],
    )
    sqlite_client.executemany(
        """INSERT INTO instrument_mapping
        (instrument_id, source, source_ticker, effective_from, effective_to, is_primary)
        VALUES (?, 'tushare', ?, ?, ?, 1)""",
        [
            (1, "600247.SH", "2000-11-23", "2021-03-22"),
            (2, "000760.SZ", "1997-06-27", None),
            (3, "830001.BJ", "2010-01-01", "2025-01-01"),
            (3, "920001.BJ", "2025-01-01", None),
            (4, "600247.SH", "2025-01-01", None),
        ],
    )
    sqlite_client.commit()
    cache = DataCache(enable_metrics=False)
    return MetadataService(
        MetadataServiceDeps(
            **{
                field.name: MagicMock()
                for field in fields(MetadataServiceDeps)
                if field.name
                not in {
                    "instrument_reader",
                    "exchange_transformers",
                    "universe_reader",
                    "universe_writer",
                    "index_composition_reader",
                }
            },
            instrument_reader=InstrumentReader(sqlite_client),
            universe_reader=UniverseReader(sqlite_client, cache),
            universe_writer=UniverseWriter(sqlite_client, cache),
            index_composition_reader=IndexCompositionReader(
                INDEX_COMPOSITION_SPEC, sqlite_client
            ),
            exchange_transformers=ExchangeTransformers(
                tushare=TushareExchangeTransformer()
            ),
        )
    )


@pytest.mark.parametrize(
    ("identity", "expected"),
    [
        ({"ticker": "600247"}, "600247.SH"),
        ({"ticker": "000760"}, "000760.SZ"),
        ({"ticker": "600247.SH"}, "600247.SH"),
        ({"standard_ticker": "000760.XSHE"}, "000760.SZ"),
        ({"instrument_id": 1}, "600247.SH"),
        ({"instrument_id": 3}, "830001.BJ"),
    ],
)
def test_retired_and_historical_codes(service, identity, expected):
    assert (
        service.resolve_source_ticker(
            **identity, date_range=("2012-01-01", "2012-12-31")
        )
        == expected
    )


@pytest.mark.parametrize("ticker", ["600247", "600247.SH", "920001"])
def test_reuse_and_migration_cannot_select_one_code_for_whole_window(service, ticker):
    with pytest.raises(AmbiguousTickerError):
        service.resolve_source_ticker(
            ticker=ticker, date_range=("2012-01-01", "2026-01-01")
        )


def test_mapping_gap_and_invalid_dates_are_not_unknown_identity(service, sqlite_client):
    sqlite_client.execute(
        "UPDATE instrument_mapping SET effective_from = '2012-07-01' "
        "WHERE instrument_id=2"
    )
    with pytest.raises(ValueError, match="mapping coverage"):
        service.resolve_source_ticker(
            ticker="000760", date_range=("2012-01-01", "2012-12-31")
        )
    with pytest.raises(ValueError, match="date range"):
        service.resolve_source_ticker(
            ticker="000760", date_range=("2013-01-01", "2012-01-01")
        )
    with pytest.raises(IdentifierNotFoundError):
        service.resolve_source_ticker(ticker="000760")
    assert service.resolve_source_ticker(ticker="600247") == "600247.SH"


def test_current_primary_wins_over_same_owner_legacy_alias(service, sqlite_client):
    sqlite_client.execute(
        "UPDATE instrument_mapping SET effective_to=NULL, is_primary=0 "
        "WHERE source_ticker='830001.BJ'"
    )
    window = ("2026-01-01", "2026-01-31")
    assert (
        service.resolve_source_ticker(ticker="920001", date_range=window) == "920001.BJ"
    )
    assert (
        service.resolve_source_ticker(instrument_id=3, date_range=window) == "920001.BJ"
    )
    assert (
        service.resolve_source_ticker(ticker="830001.BJ", date_range=window)
        == "830001.BJ"
    )


def test_explicit_identity_refuses_reuse_in_another_asset_class(service, sqlite_client):
    sqlite_client.execute(
        "UPDATE instrument SET asset_class='etf' WHERE instrument_id=4"
    )
    with pytest.raises(AmbiguousTickerError):
        service.resolve_source_ticker(
            instrument_id=1,
            asset_class="stock",
            date_range=("2012-01-01", "2026-01-01"),
        )


def test_explicit_identity_cannot_fetch_another_owner_and_overlaps_fail_closed(
    service, sqlite_client
):
    with pytest.raises(AmbiguousTickerError):
        service.resolve_source_ticker(
            instrument_id=1, date_range=("2012-01-01", "2026-01-01")
        )
    sqlite_client.execute(
        "UPDATE instrument_mapping SET effective_from='2011-01-01' "
        "WHERE instrument_id=4"
    )
    with pytest.raises(ValueError, match="Ambiguous"):
        service.instrument.resolve_instrument_ids_batch(
            ["600247.SH"], source="tushare", asof="2012-11-15"
        )
