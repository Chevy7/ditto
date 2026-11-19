"""Frozen membership identities keep their exit facts immutable across retries."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

from ditto_application.processes.ingestion.frozen_history import FrozenHistoryProvider
from ditto_application.processes.ingestion.historical_members import (
    freeze_membership_intervals,
    freeze_roster,
)
from ditto_application.processes.ingestion.prepare_history import (
    PrepareCanonicalHistory,
)
from ditto_kernel.identity import InstrumentId


def _metadata(delist_date: str | None) -> MagicMock:
    metadata = MagicMock()
    metadata.universe.get_constituent_history.return_value = [
        {"instrument_id": 1005603, "effective_from": "2017-07-03", "effective_to": None}
    ]
    metadata.instrument.get_instrument.return_value = {
        "ticker": "000033",
        "asset_class": "stock",
        "exchange": "SZSE",
        "list_date": "1994-01-03",
        "delist_date": delist_date,
    }
    metadata.instrument.get_source_ticker.return_value = "000033.SZ"
    return metadata


def test_original_roster_freezes_the_exit_fact_present_at_request_time():
    roster = list(
        freeze_roster(
            _metadata("2017-07-07"),
            freeze_membership_intervals(
                _metadata("2017-07-07"), "u", start="2017-07-03", end="2017-07-10"
            ),
            start="2017-07-03",
            source="tushare",
        )
    )
    assert roster[0]["delist_date"] == "2017-07-07"


def test_saved_roster_keeps_missing_exit_fact_even_after_master_updates():
    """An along-original retry must not adopt a later-recorded delisting."""
    frozen_without_fact = list(
        freeze_roster(
            _metadata(None),
            freeze_membership_intervals(
                _metadata(None), "u", start="2017-07-03", end="2017-07-10"
            ),
            start="2017-07-03",
            source="tushare",
        )
    )
    assert frozen_without_fact[0]["delist_date"] is None

    metadata_now_with_fact = _metadata("2017-07-07")
    metadata_now_with_fact.universe.get_constituent_history.return_value = [
        {"instrument_id": 1005603, "effective_from": "2017-07-03", "effective_to": None}
    ]
    retried = list(
        freeze_roster(
            metadata_now_with_fact,
            freeze_membership_intervals(
                metadata_now_with_fact,
                "u",
                start="2017-07-03",
                end="2017-07-10",
                original={
                    "membership_intervals": [
                        {
                            "instrument_id": 1005603,
                            "effective_from": "2017-07-03",
                            "effective_to": None,
                        }
                    ],
                    "roster": frozen_without_fact,
                },
            ),
            start="2017-07-03",
            source="tushare",
            original={"roster": frozen_without_fact},
        )
    )
    assert retried[0]["delist_date"] is None
    metadata_now_with_fact.instrument.get_instrument.assert_not_called()


def test_pure_a_share_execution_discloses_cdr_and_preserves_its_source_identity():
    provider = FrozenHistoryProvider(None, frozen_at=datetime.now(UTC))
    common = {"asset_class": "stock", "effective_to": None}
    cdr = {
        **common,
        "instrument_id": 31,
        "exchange": "SSE",
        "ticker": "689009",
        "source_ticker": "689009.SH",
        "list_date": "2020-10-29",
        "effective_from": "2020-10-29",
    }
    bse = {
        **common,
        "instrument_id": 41,
        "exchange": "BSE",
        "ticker": "920001",
        "source_ticker": "920001.BJ",
        "list_date": "2021-11-15",
        "effective_from": "2021-11-15",
    }
    metadata_cache = provider.sample_pool
    provider.roster = [cdr, bse]
    provider.membership_intervals = [
        {k: r[k] for k in ("instrument_id", "effective_from", "effective_to")}
        for r in provider.roster
    ]
    facts = {"689009.SH": InstrumentId(31), "920001.BJ": InstrumentId(41)}
    provider.members = tuple(facts)
    provider.instrument_ids = tuple(facts.values())
    assert PrepareCanonicalHistory._execution_scope(provider, "custom", facts) == facts
    assert PrepareCanonicalHistory._execution_scope(provider, "csi_a_share", facts) == {
        "920001.BJ": 41
    }
    assert "scope_exclusions" not in metadata_cache
    assert provider.roster == [bse]
    assert provider.members == ("920001.BJ",)
    assert provider.instrument_ids == (41,)
    assert provider.membership_intervals == [
        {"instrument_id": 41, "effective_from": "2021-11-15", "effective_to": None}
    ]
    assert provider.sample_pool["scope_exclusions"] == [
        {
            **cdr,
            "reason": "存托凭证",
            "knowledge_date": "2020-10-28",
            "source_url": "https://www.sse.com.cn/disclosure/announcement/listing/c/c_20201027_5242851.shtml",
        }
    ]
    assert set(facts) == {"689009.SH", "920001.BJ"}


def test_a_share_roll_forward_preserves_reviewed_history_and_excludes_future_listings():
    import polars as pl
    from ditto_application.processes.ingestion.historical_members import (
        advance_registry_membership,
    )

    metadata = MagicMock()
    metadata.universe.get_constituent_history.return_value = [
        {
            "instrument_id": 1,
            "effective_from": "2014-01-01",
            "effective_to": None,
            "source": "instrument_registry",
        },
        {
            "instrument_id": 2,
            "effective_from": "2014-01-01",
            "effective_to": None,
            "source": "issuer_notice",
        },
    ]
    metadata.find_securities.return_value = pl.DataFrame(
        {
            "instrument_id": [1, 2, 3, 4],
            "list_date": ["2014-01-01", "2014-01-01", "2026-11-19", "2026-11-20"],
            "delist_date": ["2026-11-13", "2026-11-19", None, None],
            "source": ["tushare"] * 4,
            "exchange": ["SZSE", "SZSE", "BSE", "SSE"],
            "source_ticker": ["000001.SZ", "000002.SZ", "920309.BJ", "688827.SH"],
        }
    )
    advance_registry_membership(metadata, after="2026-11-18", through="2026-11-19")
    metadata.universe.remove_constituent.assert_called_once_with(
        "csi_a_share", 1, "2026-11-13"
    )
    metadata.universe.add_constituents.assert_called_once_with(
        "csi_a_share",
        [
            {
                "instrument_id": 3,
                "effective_from": "2026-11-19",
                "effective_to": None,
                "source": "instrument_registry",
                "source_ticker": "920309.BJ",
            }
        ],
    )
