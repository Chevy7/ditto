"""Reference security master, calendar refresh, and weekly dual-source audits."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import date
from typing import Final

import polars as pl
from ditto_kernel.etf_taxonomy import evaluate_etf_master_eligibility
from ditto_kernel.reference import (
    InstrumentMasterRow,
    ReferenceReaderPort,
    default_cn_equity_par_value,
)
from ditto_platform.foundation import logger

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.fetchers.convertible_bonds import sync_cb_basic_and_profiles
from ditto_data.ingestion.fetchers.indices_futures import CORE_CN_INDICES
from ditto_data.lake.etf_rules import classify_etf_rules
from ditto_data.lake.price_limits import normalize_cn_equity_board
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.quality.dividend_reconciliation import (
    CapitalChangeFetcherProtocol,
    DividendReconciliationReport,
    reconcile_dividends_with_eltdx,
)
from ditto_data.quality.dual_source_audit import (
    AdjResidualAuditReport,
    EldtxXdxrFetcherProtocol,
    audit_adj_factor_residuals_with_eltdx,
)
from ditto_data.quality.eltdx_market_sample_audit import (
    EldtxMarketAuditProtocol,
    MarketSampleAuditReport,
    audit_market_sample_with_eltdx,
)
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.transport.gateway_response import invalid_response

__all__ = [
    "build_weekly_dividend_reconciler",
    "build_weekly_dual_source_auditor",
    "fetch_bootstrap_instruments",
    "parse_trading_calendar",
    "parse_yyyymmdd",
    "refresh_instrument_master_and_aliases",
    "refresh_trading_calendar",
    "sync_bse_code_aliases",
]

_COMPACT_DATE_LEN: Final[int] = 8
_ISO_DATE_LEN: Final[int] = 10
_STOCK_ID_MIN: Final[int] = 1_000_000
_STOCK_ID_START: Final[int] = 1_000_001
_ETF_ID_MIN: Final[int] = 2_000_000
_ETF_ID_START: Final[int] = 2_000_001
_INDEX_ID_MIN: Final[int] = 3_000_000
_INDEX_ID_START: Final[int] = 3_000_001
_INDEX_ID_MAX: Final[int] = 4_000_000
_BSE_ALIAS_FALLBACK_START: Final[date] = date(1990, 1, 1)


def parse_yyyymmdd(value: object) -> date | None:
    """Parse compact ``YYYYMMDD`` or ISO ``YYYY-MM-DD`` date strings."""
    if value is None:
        return None
    raw = str(value).strip()
    if len(raw) == _COMPACT_DATE_LEN and raw.isdigit():
        return date(int(raw[:4]), int(raw[4:6]), int(raw[6:8]))
    if len(raw) == _ISO_DATE_LEN:
        return date.fromisoformat(raw)
    return None


def _exchange_from_ts_code(ticker: str) -> str:
    suffix = ticker.rsplit(".", maxsplit=1)[-1].upper()
    return {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE", "CSI": "CSI"}.get(suffix, suffix)


def _next_range_id(
    existing: Sequence[InstrumentMasterRow],
    asset_class: str,
    low: int,
    high: int,
    default_start: int,
) -> int:
    return max(
        (
            r.instrument_id + 1
            for r in existing
            if r.asset_class == asset_class and low <= r.instrument_id < high
        ),
        default=default_start,
    )


class _BootstrapIdAllocator:
    """Collision-free monotonic ID allocator seeded from existing master rows."""

    def __init__(self, existing: Sequence[InstrumentMasterRow]) -> None:
        self._by_code: dict[str, int] = {
            r.vendor_code: r.instrument_id for r in existing
        }
        self._used: set[int] = {r.instrument_id for r in existing}
        self._cursors: dict[str, int] = {
            "stock": _next_range_id(
                existing, "stock", _STOCK_ID_MIN, _ETF_ID_MIN, _STOCK_ID_START
            ),
            "etf": _next_range_id(
                existing, "etf", _ETF_ID_MIN, _INDEX_ID_MIN, _ETF_ID_START
            ),
            "index": _next_range_id(
                existing, "index", _INDEX_ID_MIN, _INDEX_ID_MAX, _INDEX_ID_START
            ),
        }

    def allocate(self, asset_class: str, ticker: str) -> int:
        existing = self._by_code.get(ticker)
        if existing is not None:
            return existing
        candidate = self._cursors[asset_class]
        while candidate in self._used:
            candidate += 1
        self._used.add(candidate)
        self._by_code[ticker] = candidate
        self._cursors[asset_class] = candidate + 1
        return candidate


def _normalize_etf_basic_frame(raw: pl.DataFrame) -> pl.DataFrame:
    if raw.is_empty():
        return raw
    cols = set(raw.columns)
    name_candidates = [
        pl.col(c).cast(pl.String)
        for c in ("csname", "extname", "name", "cname")
        if c in cols
    ]
    name_expr = (
        pl.coalesce(name_candidates)
        if name_candidates
        else pl.col("ts_code").cast(pl.String)
    )
    status_candidates = [
        pl.col(c).cast(pl.String) for c in ("list_status", "status") if c in cols
    ]
    status_expr = (
        pl.coalesce(status_candidates).fill_null("L")
        if status_candidates
        else pl.lit("L", dtype=pl.String)
    )
    extra_exprs: list[pl.Expr] = [
        pl.col("ts_code").cast(pl.String).alias("ts_code"),
        name_expr.alias("name"),
        status_expr.alias("status"),
    ]
    for opt_col in (
        "index_name",
        "index_code",
        "etf_type",
        "exchange",
        "list_date",
        "delist_date",
    ):
        if opt_col in cols:
            extra_exprs.append(pl.col(opt_col).cast(pl.String).alias(opt_col))
        else:
            extra_exprs.append(pl.lit(None, dtype=pl.String).alias(opt_col))
    return raw.select(extra_exprs)


def _enrich_etf_master_catalog(
    etfs: pl.DataFrame,
    *,
    delisted_funds: pl.DataFrame,
    etf_index_meta: pl.DataFrame,
) -> pl.DataFrame:
    enriched = etfs
    if not delisted_funds.is_empty() and {"ts_code", "delist_date"}.issubset(
        delisted_funds.columns
    ):
        fb_delist = (
            delisted_funds.select(
                pl.col("ts_code").cast(pl.String).alias("ts_code"),
                pl.col("delist_date").cast(pl.String).alias("_fb_delist_date"),
            )
            .drop_nulls(subset=["ts_code"])
            .unique(subset=["ts_code"], keep="last")
        )
        enriched = (
            enriched.join(fb_delist, on="ts_code", how="left")
            .with_columns(
                pl.coalesce([pl.col("delist_date"), pl.col("_fb_delist_date")]).alias(
                    "delist_date"
                )
            )
            .drop("_fb_delist_date")
        )
    if not etf_index_meta.is_empty() and "ts_code" in etf_index_meta.columns:
        idx_cols = set(etf_index_meta.columns)
        pub_expr = (
            pl.col("pub_party_name").cast(pl.String).alias("index_publisher")
            if "pub_party_name" in idx_cols
            else pl.lit(None, dtype=pl.String).alias("index_publisher")
        )
        name_cands = [
            pl.col(c).cast(pl.String)
            for c in ("indx_csname", "indx_name")
            if c in idx_cols
        ]
        idx_name_expr = (
            pl.coalesce(name_cands).alias("_idx_meta_name")
            if name_cands
            else pl.lit(None, dtype=pl.String).alias("_idx_meta_name")
        )
        idx_lookup = (
            etf_index_meta.select(
                pl.col("ts_code").cast(pl.String).alias("index_code"),
                pub_expr,
                idx_name_expr,
            )
            .drop_nulls(subset=["index_code"])
            .unique(subset=["index_code"], keep="last")
        )
        enriched = (
            enriched.join(idx_lookup, on="index_code", how="left")
            .with_columns(
                pl.coalesce([pl.col("index_name"), pl.col("_idx_meta_name")]).alias(
                    "index_name"
                )
            )
            .drop("_idx_meta_name")
        )
    elif "index_publisher" not in enriched.columns:
        enriched = enriched.with_columns(
            pl.lit(None, dtype=pl.String).alias("index_publisher")
        )
    return enriched


def _query_bootstrap_catalog_frames(
    source_settings: DataSourceSettings,
    *,
    client: TushareClient | None,
    make_tushare_client: Callable[
        [DataSourceSettings], AbstractContextManager[TushareClient]
    ],
) -> tuple[pl.DataFrame, pl.DataFrame]:
    stock_frames: list[pl.DataFrame] = []
    etf_frames: list[pl.DataFrame] = []
    delisted_funds_holder: list[pl.DataFrame] = []
    etf_index_holder: list[pl.DataFrame] = []

    def _run_queries(active_client: TushareClient) -> None:
        for list_status in ("L", "D", "P"):
            part = active_client.query(
                "stock_basic",
                "ts_code,symbol,name,exchange,market,list_date,delist_date,list_status",
                list_status=list_status,
            )
            if not part.is_empty():
                stock_frames.append(part)
        for etf_status in ("L", "D", "P"):
            e_part = active_client.query(
                "etf_basic",
                "ts_code,csname,index_code,index_name,exchange,list_date,list_status,etf_type",
                list_status=etf_status,
            )
            if not e_part.is_empty():
                etf_frames.append(_normalize_etf_basic_frame(e_part))
        fb_delisted = active_client.query(
            "fund_basic", "ts_code,delist_date", market="E", status="D"
        )
        if not fb_delisted.is_empty():
            delisted_funds_holder.append(fb_delisted)
        idx_meta = active_client.query(
            "etf_index", "ts_code,indx_name,indx_csname,pub_party_name"
        )
        if not idx_meta.is_empty():
            etf_index_holder.append(idx_meta)

    if client is not None:
        _run_queries(client)
    else:
        with make_tushare_client(source_settings) as owned_client:
            _run_queries(owned_client)

    stocks = (
        pl.concat(stock_frames, how="diagonal_relaxed").unique(
            subset=["ts_code"], keep="first"
        )
        if stock_frames
        else pl.DataFrame()
    )
    etfs = (
        pl.concat(etf_frames, how="diagonal_relaxed").unique(
            subset=["ts_code"], keep="first"
        )
        if etf_frames
        else pl.DataFrame()
    )
    if not etfs.is_empty():
        etfs = _enrich_etf_master_catalog(
            etfs,
            delisted_funds=(
                delisted_funds_holder[0] if delisted_funds_holder else pl.DataFrame()
            ),
            etf_index_meta=(
                etf_index_holder[0] if etf_index_holder else pl.DataFrame()
            ),
        )
    return stocks, etfs


def fetch_bootstrap_instruments(
    reference_store: ReferenceReaderPort,
    source_settings: DataSourceSettings,
    *,
    make_tushare_client: Callable[
        [DataSourceSettings], AbstractContextManager[TushareClient]
    ],
    client: TushareClient | None = None,
) -> list[InstrumentMasterRow]:
    """Query stock, ETF, and core CN index master rows with monotonic ID stability."""
    rows: list[InstrumentMasterRow] = []
    stocks, funds = _query_bootstrap_catalog_frames(
        source_settings, client=client, make_tushare_client=make_tushare_client
    )
    existing_rows = reference_store.list_instruments()
    existing_stock_par = {
        r.vendor_code: r.par_value for r in existing_rows if r.asset_class == "stock"
    }
    allocator = _BootstrapIdAllocator(existing_rows)

    for row in stocks.iter_rows(named=True):
        ts_code = str(row["ts_code"])
        ticker_val = str(row.get("symbol") or ts_code.split(".", maxsplit=1)[0])
        exch_val = str(row.get("exchange") or _exchange_from_ts_code(ts_code))
        par_val = existing_stock_par.get(ts_code)
        if par_val is None:
            par_val = default_cn_equity_par_value(
                ticker=ticker_val,
                exchange=exch_val,
                asset_class="stock",
            )
        rows.append(
            InstrumentMasterRow(
                instrument_id=allocator.allocate("stock", ts_code),
                vendor_code=ts_code,
                ticker=ticker_val,
                name=str(row.get("name") or ts_code),
                asset_class="stock",
                exchange=exch_val,
                board=normalize_cn_equity_board(
                    str(row["market"]) if row.get("market") else None,
                    ts_code,
                ),
                par_value=par_val,
                list_date=parse_yyyymmdd(row.get("list_date")),
                delist_date=parse_yyyymmdd(row.get("delist_date")),
                is_active=str(row.get("list_status") or "L") == "L",
            )
        )

    exch_alias = {
        "SH": "SSE",
        "SZ": "SZSE",
        "BJ": "BSE",
        "SSE": "SSE",
        "SZSE": "SZSE",
        "BSE": "BSE",
        "CSI": "CSI",
    }
    etfs = classify_etf_rules(funds) if not funds.is_empty() else pl.DataFrame()
    for row in etfs.iter_rows(named=True):
        ts_code = str(row["ts_code"])
        raw_exch = str(row.get("exchange") or "").strip().upper()
        norm_exch = exch_alias.get(raw_exch) or _exchange_from_ts_code(ts_code)
        name = str(row.get("name") or ts_code)
        list_d = parse_yyyymmdd(row.get("list_date"))
        delist_d = parse_yyyymmdd(row.get("delist_date"))
        category = str(row["etf_category"])
        eligibility = evaluate_etf_master_eligibility(
            ticker=ts_code,
            name=name,
            asset_class="etf",
            exchange=norm_exch,
            etf_category=category,
            list_date=list_d,
            delist_date=delist_d,
        )
        if not eligibility.eligible:
            logger.warning(
                "Skipping ineligible ETF row during master refresh",
                event="etf_master_row_rejected",
                ticker=ts_code,
                reasons=list(eligibility.exclusion_reasons),
            )
            continue
        rows.append(
            InstrumentMasterRow(
                instrument_id=allocator.allocate("etf", ts_code),
                vendor_code=ts_code,
                ticker=ts_code.split(".", maxsplit=1)[0],
                name=name,
                asset_class="etf",
                exchange=norm_exch,
                list_date=list_d,
                delist_date=delist_d,
                is_active=str(row.get("status") or "L") == "L",
                etf_category=category,
                settlement_cycle=int(row["settlement_cycle"]),
                price_limit_rate=float(row["price_limit_rate"]),
                nav_lag_days=int(row["nav_lag_days"]),
            )
        )

    for idx_code in CORE_CN_INDICES:
        rows.append(
            InstrumentMasterRow(
                instrument_id=allocator.allocate("index", idx_code),
                vendor_code=idx_code,
                ticker=idx_code.split(".", maxsplit=1)[0],
                name=idx_code,
                asset_class="index",
                exchange=_exchange_from_ts_code(idx_code),
                is_active=True,
            )
        )
    return rows


def sync_bse_code_aliases(
    *,
    reference_store: ReferenceStore,
    client: TushareClient,
) -> int:
    """
    Sync Tushare ``bse_mapping`` (old 43/83/87 -> 920) into ``instrument_alias``.

    Only old codes whose canonical ``n_code`` exists in ``instrument`` (and where
    ``o_code`` is not already registered as a separate instrument) are persisted.
    """
    raw = client.query(api_name="bse_mapping", fields="name,o_code,n_code,list_date")
    if raw.is_empty() or not {"o_code", "n_code"}.issubset(raw.columns):
        return 0
    master_by_code = {
        row.vendor_code: row.instrument_id
        for row in reference_store.list_instruments(asset_class="stock")
    }
    synced = 0
    for row in raw.iter_rows(named=True):
        old_code = str(row.get("o_code") or "").strip().upper()
        new_code = str(row.get("n_code") or "").strip().upper()
        if not old_code or not new_code or old_code == new_code:
            continue
        if old_code in master_by_code:
            continue
        target_iid = master_by_code.get(new_code)
        if target_iid is None:
            continue
        eff_from = parse_yyyymmdd(row.get("list_date")) or _BSE_ALIAS_FALLBACK_START
        reference_store.upsert_alias(
            instrument_id=target_iid,
            source="tushare",
            alias_code=old_code,
            effective_from=eff_from,
            effective_to=None,
        )
        synced += 1
    return synced


def parse_trading_calendar(frame: pl.DataFrame) -> list[tuple[date, bool]]:
    """Validate the entire source batch before any calendar row is replaced."""
    days: dict[date, bool] = {}
    for row in frame.iter_rows(named=True):
        day = parse_yyyymmdd(row.get("cal_date"))
        if day is None:
            continue
        value = row.get("is_open")
        if not isinstance(value, (int, str)) or str(value) not in {"0", "1"}:
            raise invalid_response(f"trade_cal: invalid is_open for {day}")
        is_open = value in (1, "1")
        if day in days and days[day] != is_open:
            raise invalid_response(f"trade_cal: conflicting is_open for {day}")
        days[day] = is_open
    if not days and not frame.is_empty():
        raise invalid_response("trade_cal: missing or invalid cal_date")
    return list(days.items())


def refresh_trading_calendar(
    *,
    reference_store: ReferenceStore,
    source_settings: DataSourceSettings,
    target_date: date,
    borrow_tushare_client: Callable[
        [DataSourceSettings], AbstractContextManager[TushareClient]
    ],
) -> int:
    """Rolling monthly ``trade_cal`` refresh covering ``[year, year + 1]``."""
    if not source_settings.tushare_token:
        return 0
    with borrow_tushare_client(source_settings) as client:
        df = client.query(
            "trade_cal",
            "cal_date,is_open",
            exchange="SSE",
            start_date=f"{target_date.year}0101",
            end_date=f"{target_date.year + 1}1231",
        )
    rows = parse_trading_calendar(df)
    if not rows:
        return 0
    reference_store.upsert_trading_calendar("SSE", rows)
    return len(rows)


def refresh_instrument_master_and_aliases(
    *,
    reference_store: ReferenceStore,
    source_settings: DataSourceSettings,
    make_tushare_client: Callable[
        [DataSourceSettings], AbstractContextManager[TushareClient]
    ],
    catalog_store: LakeCatalogStore | None = None,
    field_omission_context: Callable[..., AbstractContextManager[None]] | None = None,
) -> tuple[int, int]:
    """Refresh security master, CB profiles, and BSE aliases without deleting rows."""
    if not source_settings.tushare_token:
        return 0, 0
    omission_ctx = (
        field_omission_context(catalog_store, dataset_key="fut_index_basis_daily")
        if field_omission_context is not None
        else nullcontext()
    )
    with omission_ctx, make_tushare_client(source_settings) as client:
        rows = fetch_bootstrap_instruments(
            reference_store,
            source_settings,
            make_tushare_client=make_tushare_client,
            client=client,
        )
        inst_count = reference_store.upsert_instruments(rows) if rows else 0
        cb_count, _ = sync_cb_basic_and_profiles(
            client=client, reference_store=reference_store
        )
        inst_count += cb_count
        alias_count = sync_bse_code_aliases(
            reference_store=reference_store, client=client
        )
    return inst_count, alias_count


def build_weekly_dividend_reconciler(
    *,
    lake_reader: LakePartitionReader,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    capital_change_fetcher: CapitalChangeFetcherProtocol | None,
) -> Callable[[date], DividendReconciliationReport | None] | None:
    """Build isolated weekly ``eltdx`` dividend reconciler callback."""
    if capital_change_fetcher is None:
        return None

    def _reconcile(target_date: date) -> DividendReconciliationReport | None:
        primary = lake_reader.read_dataset("corp_dividend_events")
        if primary.is_empty():
            return None
        stocks = reference_store.list_instruments(asset_class="stock")
        stock_codes = [row.vendor_code for row in stocks if row.vendor_code]
        if not stock_codes:
            return None
        lifecycles = {
            row.vendor_code.strip().upper(): (row.list_date, row.delist_date)
            for row in stocks
            if row.vendor_code
        }
        records = capital_change_fetcher.fetch_capital_changes(stock_codes)
        return reconcile_dividends_with_eltdx(
            primary_frame=primary,
            eltdx_records=records,
            catalog_store=catalog_store,
            max_ex_date=target_date,
            instrument_lifecycles=lifecycles,
        )

    return _reconcile


def build_weekly_dual_source_auditor(
    *,
    lake_reader: LakePartitionReader,
    catalog_store: LakeCatalogStore,
    eltdx_adapter: object | None,
    reference_store: ReferenceReaderPort | None = None,
    eq_refetch: Callable[[str], pl.DataFrame] | None = None,
    etf_refetch: Callable[[str], pl.DataFrame] | None = None,
    priority_ts_codes_provider: Callable[[], Sequence[str]] | None = None,
) -> (
    Callable[
        [date],
        tuple[AdjResidualAuditReport | None, MarketSampleAuditReport | None],
    ]
    | None
):
    """Build isolated weekly ``eltdx`` dual-source residual + sample auditor."""
    if eltdx_adapter is None:
        return None
    xdxr_adapter = (
        eltdx_adapter if isinstance(eltdx_adapter, EldtxXdxrFetcherProtocol) else None
    )
    bars_adapter = (
        eltdx_adapter if isinstance(eltdx_adapter, EldtxMarketAuditProtocol) else None
    )
    if xdxr_adapter is None and bars_adapter is None:
        return None

    def _audit(
        target_date: date,
    ) -> tuple[AdjResidualAuditReport | None, MarketSampleAuditReport | None]:
        residual_report: AdjResidualAuditReport | None = None
        sample_report: MarketSampleAuditReport | None = None
        if xdxr_adapter is not None:
            residual_report = audit_adj_factor_residuals_with_eltdx(
                lake_reader=lake_reader,
                catalog_store=catalog_store,
                xdxr_fetcher=xdxr_adapter,
                reference_store=reference_store,
                target_date=target_date,
                refetchers={
                    "eq_bar_daily": eq_refetch,
                    "etf_bar_daily": etf_refetch,
                },
            )
        if bars_adapter is not None:
            priority_codes: Sequence[str] = ()
            if priority_ts_codes_provider is not None:
                try:
                    priority_codes = tuple(priority_ts_codes_provider())
                except (OSError, RuntimeError, ValueError, TypeError) as exc:
                    logger.warning(
                        "Failed to resolve holdings/watchlist priority symbols",
                        event="eltdx_audit_priority_symbols_failed",
                        error=str(exc),
                    )
            sample_report = audit_market_sample_with_eltdx(
                lake_reader=lake_reader,
                catalog_store=catalog_store,
                eltdx_adapter=bars_adapter,
                reference_store=reference_store,
                target_date=target_date,
                priority_ts_codes=priority_codes,
            )
        return residual_report, sample_report

    return _audit
