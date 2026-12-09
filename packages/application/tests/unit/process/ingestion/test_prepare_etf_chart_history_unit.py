"""The ETF chart end session is judged on its receipt, not on its knowledge date."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.prepare_etf_chart_history import (
    PrepareEtfChartHistory,
)
from ditto_application.published_history import visible_daily_facts
from ditto_application.settings import ResearchExecutionSettings
from ditto_data.catalog.dataset_spec import ETF_DAILY_MARKET_CLASSIFIED_DATES
from ditto_data.services.canonical_data import CanonicalDataset

_SESSION = date(2026, 12, 8)
_EARLIER = date(2026, 12, 7)
_EVENING = datetime(2026, 12, 8, 14, 55, tzinfo=UTC)
_KEYS = ("instrument_id", "trade_date")


def _bars(trade_date: date, snapshot: str) -> pl.DataFrame:
    """Two ETFs; the provider stamps a daily bar with the day after its session."""
    return pl.DataFrame(
        {
            "instrument_id": [1, 2],
            "source_ticker": ["510300.SH", "159915.SZ"],
            "trade_date": [trade_date, trade_date],
            "knowledge_date": [trade_date + timedelta(days=1)] * 2,
            "open": [1.0, 2.0],
            "high": [1.1, 2.1],
            "low": [0.9, 1.9],
            "close": [1.05, 2.05],
            "pre_close": [1.0, 2.0],
            "volume": [100.0, 200.0],
            "amount": [105.0, 410.0],
            "source_snapshot_id": [snapshot, snapshot],
            "source": ["tushare", "tushare"],
        }
    )


def _datasets(quotes: pl.DataFrame, *factor_days: date) -> dict[str, CanonicalDataset]:
    factors = CanonicalDataset(
        pl.DataFrame(
            {
                "instrument_id": [1, 2] * len(factor_days),
                "trade_date": [day for day in factor_days for _ in (1, 2)],
                "adj_factor": [1.0] * (2 * len(factor_days)),
            }
        ),
        "trade_date",
        _KEYS,
    )
    return {
        "etf_daily": CanonicalDataset(quotes, "trade_date", _KEYS),
        "fund_adj": factors,
    }


def _service(
    receipt: pl.DataFrame,
    *,
    market_wide: bool = True,
    covered: date | None = None,
    limits_through: date | None = _SESSION,
) -> PrepareEtfChartHistory:
    """Only the snapshot reader and the active chart are read; the rest stay mocked."""
    completed = Mock(
        snapshot=Mock(
            market_wide=market_wide,
            response_metadata={ETF_DAILY_MARKET_CLASSIFIED_DATES: _SESSION.isoformat()},
        ),
        frame=receipt,
    )
    publication = None
    if covered is not None:
        limits = (
            {}
            if limits_through is None
            else {
                "etf_limit": SimpleNamespace(
                    files=[SimpleNamespace(end=limits_through)]
                )
            }
        )
        publication = SimpleNamespace(
            manifest=SimpleNamespace(
                inputs=SimpleNamespace(context={"end": covered.isoformat()}),
                datasets=limits,
            )
        )
    canonical = Mock()
    canonical.current_for_preparation.return_value = publication
    return PrepareEtfChartHistory(
        Mock(read=Mock(return_value=completed)),
        Mock(),
        canonical,
        ResearchExecutionSettings(),
        Mock(),
        Mock(),
    )


@pytest.mark.parametrize(
    ("covered", "limits_through", "expected"),
    [
        (None, _SESSION, None),
        (_SESSION, _SESSION, _SESSION),
        (_SESSION, _EARLIER, None),
        (_SESSION, None, None),
    ],
    ids=["no-chart", "covered", "limits-behind", "no-limits"],
)
def test_published_through_requires_the_end_session_limits(
    covered: date | None, limits_through: date | None, expected: date | None
) -> None:
    service = _service(
        _bars(_SESSION, "s2"), covered=covered, limits_through=limits_through
    )

    assert service.published_through() == expected


def test_evening_publication_judges_the_end_session_on_its_receipt() -> None:
    session = _bars(_SESSION, "s2")
    datasets = _datasets(
        pl.concat([_bars(_EARLIER, "s1"), session]), _EARLIER, _SESSION
    )

    quotes = _service(session)._require_closed_market(datasets, _SESSION, _EVENING)

    assert sorted(quotes["trade_date"].unique().to_list()) == [_EARLIER, _SESSION]


@pytest.mark.pit
def test_early_publication_stays_invisible_at_the_evening_cutoff() -> None:
    session = _bars(_SESSION, "s2")
    datasets = _datasets(
        pl.concat([_bars(_EARLIER, "s1"), session]), _EARLIER, _SESSION
    )
    quotes = _service(session)._require_closed_market(datasets, _SESSION, _EVENING)

    assert visible_daily_facts(quotes, _EVENING)["trade_date"].unique().to_list() == [
        _EARLIER
    ]
    known = _SESSION + timedelta(days=1)
    midnight = datetime(
        known.year, known.month, known.day, tzinfo=ZoneInfo("Asia/Shanghai")
    )
    assert visible_daily_facts(quotes, midnight).height == quotes.height


@pytest.mark.parametrize(
    "end",
    [
        pl.concat([_bars(_SESSION, "s2"), _bars(_SESSION, "s3")]),
        _bars(_SESSION, "s2").head(1),
    ],
    ids=["two-receipts", "partial-receipt"],
)
def test_incomplete_end_session_is_rejected(end: pl.DataFrame) -> None:
    datasets = _datasets(pl.concat([_bars(_EARLIER, "s1"), end]), _EARLIER, _SESSION)

    with pytest.raises(AppProcessError, match="ETF chart end"):
        _service(_bars(_SESSION, "s2"))._require_closed_market(
            datasets, _SESSION, _EVENING
        )


def test_end_session_without_a_factor_is_rejected() -> None:
    session = _bars(_SESSION, "s2")
    datasets = _datasets(pl.concat([_bars(_EARLIER, "s1"), session]), _EARLIER)

    with pytest.raises(AppProcessError, match="2 unqualified factors"):
        _service(session)._require_closed_market(datasets, _SESSION, _EVENING)


@pytest.mark.parametrize("column", ["knowledge_date", "source_snapshot_id"])
def test_quotes_require_knowledge_and_receipt_identity(column: str) -> None:
    session = _bars(_SESSION, "s2").with_columns(pl.lit(None).alias(column))
    datasets = _datasets(
        pl.concat([_bars(_EARLIER, "s1"), session]), _EARLIER, _SESSION
    )

    with pytest.raises(ValueError, match=f"canonical factor input lacks {column}"):
        _service(_bars(_SESSION, "s2"))._require_closed_market(
            datasets, _SESSION, _EVENING
        )


def test_end_session_outside_the_classified_market_is_rejected() -> None:
    session = _bars(_SESSION, "s2")
    datasets = _datasets(
        pl.concat([_bars(_EARLIER, "s1"), session]), _EARLIER, _SESSION
    )

    with pytest.raises(AppProcessError, match="classified market scope"):
        _service(session, market_wide=False)._require_closed_market(
            datasets, _SESSION, _EVENING
        )
