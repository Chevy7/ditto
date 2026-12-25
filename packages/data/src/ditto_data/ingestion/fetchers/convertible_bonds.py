"""Tushare fetchers for convertible bonds (cb_bar_daily) & exchange repo rates."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Final

import polars as pl
from ditto_kernel.reference import CBProfileRow, ReferenceReaderPort

from ditto_data.lake.schemas import empty_lake_frame, get_lake_schema
from ditto_data.reference.cross_market_seed import seed_exchange_repo_instruments
from ditto_data.reference.store import InstrumentRegistrationSpec, ReferenceStore
from ditto_data.sources.tushare import tushare_code_params
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.proxy_probe import is_permission_denied_error

__all__ = [
    "CB_CALL_STATUS_VALUES",
    "CB_DAILY_TUSHARE_FIELDS",
    "EXCHANGE_REPO_CODES",
    "fetch_cb_bar_daily_dates",
    "fetch_rate_exchange_repo_daily_dates",
    "project_causal_cb_call_events",
    "sync_cb_basic_and_profiles",
]

CB_DAILY_TUSHARE_FIELDS: Final[str] = (
    "ts_code,trade_date,pre_close,open,high,low,close,vol,amount,"
    "bond_value,bond_over_rate,cb_value,cb_over_rate"
)
EXCHANGE_REPO_CODES: Final[tuple[str, ...]] = ("204001.SH", "131810.SZ")
CB_CALL_STATUS_VALUES: Final[frozenset[str]] = frozenset(
    {"none", "waived", "announced", "executed"}
)
_COMPACT_DATE_LEN: Final[int] = 8
_ISO_DATE_LEN: Final[int] = 10


_CALL_STATUS_PRIORITY: Final[dict[str, int]] = {
    "none": 0,
    "waived": 1,
    "announced": 2,
    "executed": 3,
}


def _parse_date(val: object) -> date | None:
    if isinstance(val, date):
        return val.date() if isinstance(val, datetime) else val
    if val is None:
        return None
    text = str(val).strip()
    try:
        if len(text) == _COMPACT_DATE_LEN and text.isdigit():
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        if len(text) >= _ISO_DATE_LEN:
            return date.fromisoformat(text[:_ISO_DATE_LEN])
    except ValueError:
        return None
    return None


def _opt_float(val: object) -> float | None:
    if val is None:
        return None
    try:
        f = float(val) if isinstance(val, (int, float)) else float(str(val).strip())
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _pct_to_rate(row: Mapping[str, object], key: str) -> float | None:
    val = _opt_float(row.get(key))
    return val * 0.01 if val is not None else None


def _exchange_from_ts_code(ticker: str) -> str:
    upper = ticker.strip().upper()
    if upper.endswith(".SZ"):
        return "SZSE"
    if upper.endswith(".BJ"):
        return "BSE"
    return "SSE"


def _first_trading_day_after(
    reference_store: ReferenceReaderPort,
    ann_date: date,
) -> date:
    """Return ``first_trading_day_strictly_after(ann_date)`` fail-closed."""
    return reference_store.first_trading_day_strictly_after(ann_date)


def _classify_cb_call_row(row: Mapping[str, object]) -> tuple[str, date | None]:
    """Classify one Tushare ``cb_call`` row into ``(call_status, waiver_until)``."""
    raw_call = str(row.get("is_call") or row.get("call_status") or "").strip().lower()
    waiver_until = (
        _parse_date(row.get("active_call_waiver_until"))
        or _parse_date(row.get("waiver_until"))
        or _parse_date(row.get("non_call_end_date"))
        or _parse_date(row.get("rem_end_date"))
    )
    if not raw_call:
        return "none", waiver_until
    if any(
        tok in raw_call
        for tok in ("不强赎", "不行使", "waive", "non_call", "不提前赎回", "放弃")
    ):
        # Some Tushare cb_call schemas store non-call end date in call_date.
        effective_waiver = waiver_until or _parse_date(row.get("call_date"))
        return "waived", effective_waiver
    if any(tok in raw_call for tok in ("提示", "满足", "可能", "预计")):
        return "none", waiver_until
    if any(tok in raw_call for tok in ("已强赎", "已赎回", "executed", "摘牌")):
        return "executed", None
    if any(
        tok in raw_call
        for tok in (
            "公告实施强赎",
            "实施强赎",
            "已公告强赎",
            "公告强赎",
            "强赎实施",
            "公告提前赎回",
            "实施提前赎回",
            "announced",
        )
    ):
        return "announced", None
    return "none", waiver_until


def sync_cb_basic_and_profiles(
    *,
    client: TushareClient,
    reference_store: ReferenceStore,
) -> tuple[int, int]:
    """
    Sync Tushare ``cb_basic`` into ``reference.instrument`` (``cb``) & ``cb_profile``.

    Also idempotently seeds exchange repo instruments (``204001.SH``, ``131810.SZ``).
    Returns ``(cb_instruments_count, cb_profiles_count)``.
    """
    seed_exchange_repo_instruments(reference_store)
    try:
        raw = client.query(
            api_name="cb_basic",
            fields=(
                "ts_code,bond_short_name,stk_code,par,issue_size,maturity_date,"
                "list_date,delist_date,conv_start_date,conv_end_date,"
                "first_conv_price,force_redeem_price,put_convert_price"
            ),
        )
    except Exception as exc:
        if is_permission_denied_error(exc):
            return 0, 0
        raise
    if raw.is_empty() or "ts_code" not in raw.columns:
        return 0, 0

    stock_by_code = {
        row.vendor_code.upper(): row.instrument_id
        for row in reference_store.list_instruments(asset_class="stock")
    }
    reg_specs: list[InstrumentRegistrationSpec] = []
    parsed_rows: list[dict[str, object]] = []
    for row in raw.iter_rows(named=True):
        ts_code = str(row.get("ts_code") or "").strip().upper()
        if not ts_code:
            continue
        parsed_rows.append(row)
        delist_d = _parse_date(row.get("delist_date"))
        reg_specs.append(
            InstrumentRegistrationSpec(
                asset_class="cb",
                vendor_code=ts_code,
                exchange=_exchange_from_ts_code(ts_code),
                ticker=ts_code.split(".", maxsplit=1)[0],
                name=str(row.get("bond_short_name") or ts_code),
                market_region="CN",
                currency="CNY",
                list_date=_parse_date(row.get("list_date")),
                delist_date=delist_d,
                is_active=delist_d is None,
            )
        )
    if not reg_specs:
        return 0, 0
    assigned = reference_store.register_instruments(reg_specs)

    profiles: list[CBProfileRow] = []
    for row in parsed_rows:
        ts_code = str(row.get("ts_code") or "").strip().upper()
        cb_iid = assigned.get(ts_code)
        underlying_iid = stock_by_code.get(
            str(row.get("stk_code") or "").strip().upper()
        )
        if cb_iid is None or underlying_iid is None:
            continue
        init_conv = _opt_float(row.get("first_conv_price"))
        redeem_px = _opt_float(row.get("force_redeem_price"))
        put_px = _opt_float(row.get("put_convert_price"))
        profiles.append(
            CBProfileRow(
                instrument_id=cb_iid,
                underlying_instrument_id=underlying_iid,
                par_value=_opt_float(row.get("par")) or 100.0,
                issue_size_cny=_opt_float(row.get("issue_size")),
                maturity_date=_parse_date(row.get("maturity_date")),
                convert_start_date=_parse_date(row.get("conv_start_date")),
                convert_end_date=_parse_date(row.get("conv_end_date")),
                initial_convert_price=init_conv,
                redeem_trigger_ratio=(
                    redeem_px / init_conv
                    if redeem_px and init_conv and init_conv > 0.0
                    else 1.30
                ),
                put_trigger_ratio=(
                    put_px / init_conv
                    if put_px and init_conv and init_conv > 0.0
                    else 0.70
                ),
            )
        )
    profiles_written = reference_store.upsert_cb_profiles(profiles) if profiles else 0
    return len(assigned), profiles_written


def _index_cb_call_events(
    call_df: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort,
    code_to_iid: Mapping[str, int],
) -> dict[int, list[tuple[date, date, str, date | None]]]:
    events_by_iid: dict[int, list[tuple[date, date, str, date | None]]] = {}
    for row in call_df.iter_rows(named=True):
        iid_raw = row.get("instrument_id")
        iid = (
            iid_raw
            if isinstance(iid_raw, int)
            else code_to_iid.get(str(row.get("ts_code") or "").strip().upper())
        )
        ann_d = _parse_date(row.get("ann_date"))
        if iid is None or ann_d is None:
            continue
        avail_d = _parse_date(row.get("available_date")) or _first_trading_day_after(
            reference_store, ann_d
        )
        if avail_d <= ann_d:
            avail_d = _first_trading_day_after(reference_store, ann_d)
        status, waiver_until = _classify_cb_call_row(row)
        events_by_iid.setdefault(iid, []).append((avail_d, ann_d, status, waiver_until))
    for ev_list in events_by_iid.values():
        ev_list.sort(
            key=lambda item: (
                item[0],
                item[1],
                _CALL_STATUS_PRIORITY.get(item[2], 0),
                item[3] or date.min,
            )
        )
    return events_by_iid


def _project_one_date(
    ev_list: Sequence[tuple[date, date, str, date | None]] | None,
    td: date,
) -> tuple[date | None, str]:
    if not ev_list:
        return None, "none"
    best_status = "none"
    best_waiver: date | None = None
    for avail_d, _ann_d, status, waiver_until in ev_list:
        if avail_d > td:
            break
        best_status = status
        if status == "waived" and waiver_until is not None:
            if best_waiver is None or waiver_until > best_waiver:
                best_waiver = waiver_until
        elif status in {"announced", "executed"}:
            best_waiver = None
    if best_waiver is not None and td > best_waiver and best_status == "waived":
        best_status = "none"
    return best_waiver, best_status


def project_causal_cb_call_events(
    call_df: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort,
    code_to_iid: Mapping[str, int],
    target_pairs: Sequence[tuple[int, date]],
) -> dict[tuple[int, date], tuple[date | None, str]]:
    """
    Causally project ``cb_call`` announcements onto ``(instrument_id, trade_date)``.

    Every announcement is gated strictly by
    ``available_date = first_trading_day_strictly_after(ann_date) <= trade_date``.
    Future non-call waivers NEVER retroactively backfill historical dates.
    """
    if call_df.is_empty() or not target_pairs:
        return {}
    events_by_iid = _index_cb_call_events(
        call_df, reference_store=reference_store, code_to_iid=code_to_iid
    )
    return {
        (iid, td): _project_one_date(events_by_iid.get(iid), td)
        for iid, td in target_pairs
    }


def _build_convert_price_cache(
    price_chg_df: pl.DataFrame,
    *,
    code_to_iid: Mapping[str, int],
) -> dict[int, list[tuple[date, float]]]:
    cache: dict[int, list[tuple[date, float]]] = {}
    if price_chg_df.is_empty():
        return cache
    for row in price_chg_df.iter_rows(named=True):
        r_iid = code_to_iid.get(str(row.get("ts_code") or "").strip().upper())
        chg_d = _parse_date(row.get("change_date"))
        new_px = _opt_float(row.get("convertprice_aft")) or _opt_float(
            row.get("convert_price")
        )
        if r_iid is None or chg_d is None or new_px is None or new_px <= 0.0:
            continue
        cache.setdefault(r_iid, []).append((chg_d, new_px))
    for entries in cache.values():
        entries.sort(key=lambda pair: pair[0])
    return cache


def _resolve_causal_convert_price(
    cache: Mapping[int, Sequence[tuple[date, float]]],
    *,
    profiles: Mapping[int, CBProfileRow],
    iid: int,
    trade_date: date,
) -> float | None:
    chosen: float | None = None
    for chg_d, px in cache.get(iid, ()):
        if chg_d <= trade_date:
            chosen = px
        else:
            break
    if chosen is not None:
        return chosen
    prof = profiles.get(iid)
    return prof.initial_convert_price if prof is not None else None


def _query_optional_tushare_table(
    client: TushareClient,
    *,
    api_name: str,
    fields: str,
) -> pl.DataFrame:
    try:
        return client.query(api_name=api_name, fields=fields)
    except Exception as exc:
        if is_permission_denied_error(exc):
            return pl.DataFrame()
        raise


def _shape_cb_daily_row(
    *,
    iid: int,
    td: date,
    row: Mapping[str, object],
    conv_px: float | None,
    call_meta: tuple[date | None, str],
) -> dict[str, object]:
    waiver_until, call_status = call_meta
    vol_hands = _opt_float(row.get("vol"))
    amt_wan = _opt_float(row.get("amount"))
    return {
        "instrument_id": iid,
        "trade_date": td,
        "open": _opt_float(row.get("open")),
        "high": _opt_float(row.get("high")),
        "low": _opt_float(row.get("low")),
        "close": _opt_float(row.get("close")),
        "pre_close": _opt_float(row.get("pre_close")),
        "volume": vol_hands * 10.0 if vol_hands is not None else None,
        "amount": amt_wan * 10_000.0 if amt_wan is not None else None,
        "current_convert_price": conv_px,
        "conversion_value": _opt_float(row.get("cb_value")),
        "conversion_premium_rate": _pct_to_rate(row, "cb_over_rate"),
        "pure_bond_value": _opt_float(row.get("bond_value")),
        "pure_bond_premium_rate": _pct_to_rate(row, "bond_over_rate"),
        "active_call_waiver_until": waiver_until,
        "call_status": call_status,
    }


def fetch_cb_bar_daily_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    trade_dates: Iterable[date],
    call_df: pl.DataFrame | None = None,
    price_chg_df: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """
    Fetch canonical ``cb_bar_daily`` rows with hidden valuation & causal ``cb_call``.

    Requests non-default ``bond_value,bond_over_rate,cb_value,cb_over_rate`` columns,
    scales percentage rates by ``0.01`` into ``0..1`` decimals, and projects
    ``cb_call`` strictly causally (``available_date <= trade_date``). Does not
    query ``cb_price_chg`` over HTTP: ``current_convert_price`` is populated only
    when ``price_chg_df`` is explicitly supplied; otherwise it remains ``None``
    so downstream call-trigger logic uses the exact server-side ``conversion_value``
    rather than a stale ``initial_convert_price``.
    """
    dates = sorted(set(trade_dates))
    code_to_iid = {
        row.vendor_code.upper(): row.instrument_id
        for row in reference_store.list_instruments(asset_class="cb")
    }
    if not dates or not code_to_iid:
        return empty_lake_frame("cb_bar_daily")

    raw_frames = [
        df
        for td in dates
        if not (
            df := client.query(
                api_name="cb_daily",
                trade_date=td.strftime("%Y%m%d"),
                fields=CB_DAILY_TUSHARE_FIELDS,
            )
        ).is_empty()
    ]
    if not raw_frames:
        return empty_lake_frame("cb_bar_daily")

    resolved_call = (
        call_df
        if call_df is not None
        else _query_optional_tushare_table(
            client,
            api_name="cb_call",
            fields="ts_code,call_type,is_call,ann_date,call_date,rem_end_date",
        )
    )

    parsed_entries: list[tuple[int, date, dict[str, object]]] = []
    seen_pk: set[tuple[int, date]] = set()
    for row in pl.concat(raw_frames, how="diagonal_relaxed").iter_rows(named=True):
        iid = code_to_iid.get(str(row.get("ts_code") or "").strip().upper())
        td = _parse_date(row.get("trade_date"))
        if iid is None or td is None or (iid, td) in seen_pk:
            continue
        seen_pk.add((iid, td))
        parsed_entries.append((iid, td, row))
    if not parsed_entries:
        return empty_lake_frame("cb_bar_daily")

    profiles = reference_store.list_cb_profiles() if price_chg_df is not None else {}
    chg_cache = (
        _build_convert_price_cache(price_chg_df, code_to_iid=code_to_iid)
        if price_chg_df is not None
        else {}
    )
    call_proj = project_causal_cb_call_events(
        resolved_call,
        reference_store=reference_store,
        code_to_iid=code_to_iid,
        target_pairs=[(iid, td) for iid, td, _ in parsed_entries],
    )
    out_rows = [
        _shape_cb_daily_row(
            iid=iid,
            td=td,
            row=row,
            conv_px=(
                _resolve_causal_convert_price(
                    chg_cache, profiles=profiles, iid=iid, trade_date=td
                )
                if price_chg_df is not None
                else None
            ),
            call_meta=call_proj.get((iid, td), (None, "none")),
        )
        for iid, td, row in parsed_entries
    ]
    return pl.DataFrame(out_rows, schema=get_lake_schema("cb_bar_daily"))


def _shape_repo_daily_row(
    *,
    iid: int,
    td: date,
    row: Mapping[str, object],
) -> dict[str, object]:
    close_r = _pct_to_rate(row, "close")
    weighted = _pct_to_rate(row, "weight")
    if weighted is None:
        weighted = _pct_to_rate(row, "weight_r")
    if weighted is None:
        weighted = close_r
    amt_wan = _opt_float(row.get("amount"))
    return {
        "instrument_id": iid,
        "trade_date": td,
        "open_rate": _pct_to_rate(row, "open"),
        "high_rate": _pct_to_rate(row, "high"),
        "low_rate": _pct_to_rate(row, "low"),
        "close_rate": close_r,
        "pre_close_rate": _pct_to_rate(row, "pre_close"),
        "weighted_avg_rate": weighted,
        "volume": _opt_float(row.get("num")),
        "amount": amt_wan * 10_000.0 if amt_wan is not None else None,
    }


def fetch_rate_exchange_repo_daily_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    trade_dates: Iterable[date],
    repo_codes: Sequence[str] = EXCHANGE_REPO_CODES,
) -> pl.DataFrame:
    """
    Fetch canonical ``rate_exchange_repo_daily`` (``204001.SH`` & ``131810.SZ``).

    Converts Tushare ``repo_daily`` annualized percentage rates into canonical
    ``0..1`` decimal rates (``vendor_scale=0.01``).
    """
    dates = sorted(set(trade_dates))
    if not dates:
        return empty_lake_frame("rate_exchange_repo_daily")
    if isinstance(reference_store, ReferenceStore):
        seed_exchange_repo_instruments(reference_store)

    code_to_iid = {
        row.vendor_code.upper(): row.instrument_id
        for row in reference_store.list_instruments(asset_class="repo")
    }
    start_s = dates[0].strftime("%Y%m%d")
    end_s = dates[-1].strftime("%Y%m%d")
    date_set = set(dates)
    raw_frames = [
        df
        for code in (c.strip().upper() for c in repo_codes if c.strip())
        if code in code_to_iid
        and not (
            df := client.query(
                api_name="repo_daily",
                start_date=start_s,
                end_date=end_s,
                fields=(
                    "ts_code,trade_date,repo_maturity,pre_close,open,high,low,"
                    "close,weight,weight_r,amount,num"
                ),
                **tushare_code_params(code),
            )
        ).is_empty()
    ]
    if not raw_frames:
        return empty_lake_frame("rate_exchange_repo_daily")

    out_rows: list[dict[str, object]] = []
    seen_pk: set[tuple[int, date]] = set()
    for row in pl.concat(raw_frames, how="diagonal_relaxed").iter_rows(named=True):
        iid = code_to_iid.get(str(row.get("ts_code") or "").strip().upper())
        td = _parse_date(row.get("trade_date"))
        if iid is None or td is None or td not in date_set or (iid, td) in seen_pk:
            continue
        seen_pk.add((iid, td))
        out_rows.append(_shape_repo_daily_row(iid=iid, td=td, row=row))
    if not out_rows:
        return empty_lake_frame("rate_exchange_repo_daily")
    return pl.DataFrame(out_rows, schema=get_lake_schema("rate_exchange_repo_daily"))
