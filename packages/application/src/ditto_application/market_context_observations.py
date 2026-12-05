"""PIT clock normalization used to publish market-context observations."""

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.source_snapshot import ProviderSnapshot

from ditto_application.exceptions import AppQueryError

CONTEXT_OBSERVATION_SCOPE = "market_context_observations"
CONTEXT_OBSERVATION_KEYS = {
    "index_daily": "source_ticker",
    "global_index_daily": "source_ticker",
    "macro_indicators": "indicator_code",
}
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_COMPACT_DATE_LENGTH = 8


def _parse_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, time(16), tzinfo=_SHANGHAI)
    elif isinstance(value, str):
        normalized = value.strip()
        if len(normalized) == _COMPACT_DATE_LENGTH and normalized.isdigit():
            parsed = datetime.strptime(normalized, "%Y%m%d")
        else:
            parsed = datetime.fromisoformat(normalized)
    else:
        raise AppQueryError(f"unsupported PIT datetime value: {value!r}")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=_SHANGHAI)
    return parsed.astimezone(UTC)


def _datetime_column(
    frame: pl.DataFrame,
    name: str,
    *,
    candidates: tuple[str, ...],
    fallback: datetime | None,
) -> pl.Expr | pl.Series:
    column = next((item for item in candidates if item in frame.columns), None)
    if column is None:
        if fallback is None:
            raise AppQueryError(
                f"provider payload lacks PIT time column {candidates!r}"
            )
        return pl.lit(fallback.astimezone(UTC)).alias(name)
    has_nulls = frame[column].has_nulls()
    if fallback is None and has_nulls:
        raise AppQueryError("provider payload PIT time columns must be comparable")
    if frame.schema[column] == pl.Date:
        # Daily provider dates use 16:00 Shanghai. Keep the common typed
        # payload path in Polars after validating the event-time column.
        values = (
            (pl.col(column).cast(pl.Datetime("us")) + pl.duration(hours=16))
            .dt.replace_time_zone(_SHANGHAI.key)
            .dt.convert_time_zone("UTC")
        )
        if has_nulls and fallback is not None:
            values = values.fill_null(fallback.astimezone(UTC))
        return values.alias(name)
    return pl.Series(
        name,
        [
            _parse_datetime(value) if value is not None else fallback
            for value in frame[column]
        ],
        dtype=pl.Datetime("us", "UTC"),
    )


def _validate_bound_column(
    frame: pl.DataFrame,
    *,
    column: str,
    expected: str,
) -> None:
    if column not in frame.columns:
        return
    actual = set(frame.get_column(column).cast(pl.String).unique().to_list())
    if actual != {expected}:
        raise AppQueryError(f"provider payload {column} drifted from snapshot identity")


def normalize_context_observation(
    snapshot: ProviderSnapshot,
    payload: pl.DataFrame,
) -> pl.DataFrame:
    """Bind native values to the observation clock and exact source schema."""
    _validate_bound_column(
        payload,
        column="source_snapshot_id",
        expected=snapshot.snapshot_id,
    )
    _validate_bound_column(
        payload,
        column="dataset_version",
        expected=snapshot.schema_version,
    )
    event_times = _datetime_column(
        payload,
        "event_time",
        candidates=(
            "event_time",
            "trade_date",
            "observation_date",
            "report_date",
            "effective_from",
            "date",
        ),
        fallback=None,
    )
    published_at = _datetime_column(
        payload,
        "published_at",
        candidates=(
            "published_at",
            "publication_date",
            "knowledge_date",
            "ann_date",
        ),
        fallback=snapshot.created_at,
    )
    available_at = _datetime_column(
        payload,
        "available_at",
        candidates=("available_at", "knowledge_date"),
        fallback=snapshot.created_at,
    )
    # MarketContext uses the normalized clocks below. The unused provider
    # transport timestamp can have different physical types across snapshots.
    if "trade_date_utc" in payload.columns:
        payload = payload.drop("trade_date_utc")
    return payload.with_columns(
        event_times,
        published_at,
        available_at,
        pl.lit(snapshot.snapshot_id).alias("source_snapshot_id"),
        pl.lit(snapshot.schema_version).alias("dataset_version"),
    )
