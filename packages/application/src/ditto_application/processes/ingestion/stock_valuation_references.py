"""Apply reviewed suspension valuations through the ordinary execution publisher."""

from datetime import date, datetime
from functools import cache
from importlib.resources import files

import polars as pl
from ditto_data.config.data_source import IssuerNotice
from pydantic import BaseModel, TypeAdapter

_PRIOR_SESSION = date(2026, 11, 19)
_KEYS = ["instrument_id", "trade_date"]


class _HaltValuation(BaseModel):
    ticker: str
    day: date
    notice: IssuerNotice
    last_trade: date
    close: float
    prior_factor: float
    received_factor: float | None


@cache
def _reviewed() -> tuple[_HaltValuation, ...]:
    path = files("ditto_data.services").joinpath("suspension_valuation_20261120.json")
    return TypeAdapter(tuple[_HaltValuation, ...]).validate_json(path.read_bytes())


def verified_suspension_execution_marks(
    bars: pl.DataFrame, factors: pl.DataFrame, *, cutoff: datetime
) -> tuple[pl.DataFrame, pl.DataFrame, list[dict[str, object]]]:
    """Keep a proven last traded price on the specified non-tradable marks."""
    if bars.is_empty():
        return bars, factors, []
    reviews = _reviewed()
    suspended = bars.filter(
        pl.col("trade_date").is_in(tuple(r.day for r in reviews)),
        pl.col("is_suspended"),
        pl.col("is_valuation_only"),
        pl.col("volume") == 0,
        pl.col("amount") == 0,
        pl.col("status_source_snapshot_id").is_not_null(),
    )
    if suspended.is_empty():
        return bars, factors, []
    carried: list[pl.DataFrame] = []
    annotations: list[dict[str, object]] = []
    sources: dict[str, dict[str, object]] = {}
    for rule in reviews:
        selected = suspended.filter(
            pl.col("source_ticker") == rule.ticker,
            pl.col("trade_date") == rule.day,
            pl.col("valuation_date") == rule.last_trade,
            pl.col("close") == rule.close,
        )
        notice = rule.notice
        if (
            selected.height != 1
            or notice.notice_date > rule.day
            or notice.observed_at > cutoff
        ):
            continue
        iid = selected["instrument_id"].item()
        history = factors.filter(pl.col("instrument_id") == iid)
        prior = history.filter(pl.col("trade_date") == _PRIOR_SESSION)
        native = history.filter(pl.col("trade_date") == rule.day)
        expected = [] if rule.received_factor is None else [rule.received_factor]
        if (
            prior["adj_factor"].to_list() != [rule.prior_factor]
            or native["adj_factor"].to_list() != expected
            or prior["source_snapshot_id"].null_count()
        ):
            continue
        sid = notice.source_snapshot_id
        if sid not in sources:
            notice.verify_notice()
            sources[sid] = {
                "dataset": "stock_valuation_rule",
                "source": "cninfo:issuer-disclosure",
                "source_ticker": rule.ticker,
                "snapshot_id": sid,
                "checksum": notice.notice_sha256,
                "notice_url": str(notice.notice_url),
                "knowledge_date": notice.notice_date.isoformat(),
                "observed_at": notice.observed_at.isoformat(),
                "received_at": notice.observed_at.isoformat(),
                "verified": True,
            }
        if not expected:
            carried.append(prior.with_columns(pl.lit(rule.day).alias("trade_date")))
        annotations.append(
            {
                "instrument_id": iid,
                "trade_date": rule.day,
                "valuation_factor_source_snapshot_id": sid,
                "valuation_factor_carried": not expected,
                "valuation_prior_factor_for_revision": None
                if not expected
                else rule.prior_factor,
            }
        )
    if annotations:
        marks = pl.DataFrame(
            annotations,
            schema_overrides={"valuation_prior_factor_for_revision": pl.Float64},
        )
        bars = bars.join(marks, on=_KEYS, how="left", validate="1:1")
    if carried:
        factors = pl.concat([factors, *carried])
    return bars, factors, list(sources.values())
