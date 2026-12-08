"""Frozen membership identities keep their exit facts immutable across retries."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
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
        registry_membership_intervals,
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
    history = registry_membership_intervals(metadata, through="2026-11-19")
    assert [(row["instrument_id"], row["effective_to"]) for row in history] == [
        (1, "2026-11-13"),
        (2, None),
        (3, None),
    ]
    assert history[-1]["effective_from"] == "2026-11-19"
    assert (
        metadata.universe.get_constituent_history.return_value[0]["effective_to"]
        is None
    )


@pytest.mark.pit
def test_frozen_window_drops_an_exit_observed_after_its_effective_day() -> None:
    former_member = {
        "instrument_id": 1,
        "effective_from": "2026-01-05",
        "effective_to": "2026-02-01",
        "known_at": "2026-01-02",
        "effective_to_known_at": "2026-03-01",
    }
    on_time = {
        **former_member,
        "instrument_id": 2,
        "effective_to_known_at": "2026-02-02T07:00:00Z",
    }
    pending = {**former_member, "instrument_id": 3, "effective_to_known_at": None}
    frozen = freeze_membership_intervals(
        _metadata(None),
        "u",
        start="2026-02-02",
        end="2026-02-10",
        original={"membership_intervals": [former_member, on_time, pending]},
    )
    # An exit ends membership on its effective day whenever it was observed
    # (ADR 0020); one that was never observed may still be active.
    assert frozen == [pending]
