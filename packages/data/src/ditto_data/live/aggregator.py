"""Tier 2 pure in-memory on-demand 6-group live global market aggregator."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Final, Protocol
from weakref import WeakKeyDictionary

from cachebox import TTLCache
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import failure_detail, logger

from ditto_data.live.catalog import (
    BINANCE_DASHBOARD_SYMBOLS,
    CNBC_DASHBOARD_SYMBOLS,
    ELTDX_ENHANCE_SYMBOLS,
    LIVE_INSTRUMENT_SPECS,
    LIVE_MARKET_GROUPS,
    PAIRED_SPREAD_RULES,
    LiveInstrumentSpec,
    LiveMarketGroupKey,
    LiveQuoteFreshnessState,
    PairedSpreadUnit,
)
from ditto_data.live.eltdx_ex import EldtxExQuote, EldtxExQuoteClient
from ditto_data.live.freshness import classify_quote_freshness
from ditto_data.sources.binance import BinanceTicker24hr, BinanceVisionClient
from ditto_data.sources.cnbc import CnbcBatchQuoteClient, CnbcQuoteItem
from ditto_data.sources.yahoo import YahooChartClient, YahooQuoteSnapshot

__all__ = [
    "BinanceLivePort",
    "CnbcLivePort",
    "EldtxExLivePort",
    "LiveMarketGroupRecord",
    "LiveMarketOverviewConfig",
    "LiveMarketOverviewService",
    "LiveMarketOverviewSnapshot",
    "LiveMarketQuoteRecord",
    "YahooLivePort",
]

_CACHE_KEY: Final[str] = "live_market_overview"
_DEFAULT_CACHE_TTL_SECONDS: Final[float] = 8.0
_DEFAULT_ELTDX_BUDGET_SECONDS: Final[float] = 1.5
_DEFAULT_YAHOO_FALLBACK_BUDGET_SECONDS: Final[float] = 3.0
_MAX_YAHOO_CONCURRENCY: Final[int] = 4
# Guard against frozen/mismatched eltdx futures overriding moving CNBC quotes.
_MAX_ELTDX_UPGRADE_DIVERGENCE_RATIO: Final[float] = 0.05


class BinanceLivePort(Protocol):
    """Narrow async port for Binance Vision 24hr batch ticker quotes."""

    async def afetch_24hr_tickers(
        self, symbols: Sequence[str] | None = None
    ) -> list[BinanceTicker24hr]:
        """Fetch 24hr tickers for whitelisted crypto symbols in one HTTP batch."""
        ...


class CnbcLivePort(Protocol):
    """Narrow async port for CNBC pipe-batched live quotes."""

    async def afetch_batch_quotes(self, symbols: Sequence[str]) -> list[CnbcQuoteItem]:
        """Fetch pipe-joined CNBC quotes in one single HTTP batch."""
        ...


class YahooLivePort(Protocol):
    """Narrow async port for Yahoo Finance v8 single-symbol fallback quotes."""

    async def afetch_quote(self, symbol: str) -> YahooQuoteSnapshot | None:
        """Fetch one symbol's latest quote snapshot from Yahoo Finance v8."""
        ...


class EldtxExLivePort(Protocol):
    """Narrow async port for eltdx extended-market 0-delay quotes."""

    async def afetch_quotes(
        self,
        alias_codes: Sequence[str],
        *,
        timeout_seconds: float = _DEFAULT_ELTDX_BUDGET_SECONDS,
    ) -> dict[str, EldtxExQuote]:
        """Fetch extended-market quotes within ``timeout_seconds``."""
        ...


@dataclass(frozen=True, slots=True)
class LiveMarketOverviewConfig:
    """Timing & lifecycle parameters for ``LiveMarketOverviewService``."""

    cache_ttl_seconds: float = _DEFAULT_CACHE_TTL_SECONDS
    eltdx_budget_seconds: float = _DEFAULT_ELTDX_BUDGET_SECONDS
    yahoo_fallback_budget_seconds: float = _DEFAULT_YAHOO_FALLBACK_BUDGET_SECONDS
    owns_clients: bool = False


@dataclass(frozen=True, slots=True)
class LiveMarketQuoteRecord:
    """Single instrument snapshot in the Tier 2 live global market overview."""

    instrument_id: int | None
    ticker: str
    name: str
    asset_class: str
    group_key: LiveMarketGroupKey
    last_price: float | None
    change_amount: float | None
    change_rate: float | None
    day_high: float | None
    day_low: float | None
    quote_time: datetime | None
    freshness_state: LiveQuoteFreshnessState
    source_badge: str
    currency: str
    is_yield_rate: bool = False
    paired_spread_bps_or_points: float | None = None
    paired_spread_unit: PairedSpreadUnit | None = None
    paired_spread_label: str | None = None


@dataclass(frozen=True, slots=True)
class LiveMarketGroupRecord:
    """Ordered group container for one of the 6 live market sections."""

    group_key: LiveMarketGroupKey
    title: str
    items: tuple[LiveMarketQuoteRecord, ...]


@dataclass(frozen=True, slots=True)
class LiveMarketOverviewSnapshot:
    """Complete Tier 2 in-memory snapshot returned by ``LiveMarketOverviewService``."""

    fetched_at: datetime
    is_cache_hit: bool
    degraded_sources: tuple[str, ...]
    groups: tuple[LiveMarketGroupRecord, ...]


@dataclass(frozen=True, slots=True)
class _CandidateQuote:
    last_price: float
    change_amount: float | None
    change_rate: float | None
    day_high: float | None
    day_low: float | None
    quote_time: datetime | None
    is_realtime: bool
    market_state: str | None
    source_badge: str
    volume: int = 0


def _is_valid_price(value: float | None, *, allow_non_positive: bool) -> bool:
    if value is None or not math.isfinite(value):
        return False
    return True if allow_non_positive else value > 0.0


def _from_binance(item: BinanceTicker24hr) -> _CandidateQuote | None:
    if not _is_valid_price(item.last_price, allow_non_positive=False):
        return None
    return _CandidateQuote(
        last_price=item.last_price,
        change_amount=item.change_amount,
        change_rate=item.change_rate,
        day_high=item.high_price,
        day_low=item.low_price,
        quote_time=item.close_time,
        is_realtime=True,
        market_state="REG_MKT",
        source_badge="Binance",
    )


def _from_cnbc(
    item: CnbcQuoteItem,
    *,
    allow_non_positive: bool,
) -> _CandidateQuote | None:
    if item.last is None or not _is_valid_price(
        item.last, allow_non_positive=allow_non_positive
    ):
        return None
    return _CandidateQuote(
        last_price=item.last,
        change_amount=item.change,
        change_rate=item.change_rate,
        day_high=item.high,
        day_low=item.low,
        quote_time=item.last_time,
        is_realtime=item.is_realtime,
        market_state=item.market_state,
        source_badge="CNBC",
    )


def _from_eltdx(
    item: EldtxExQuote,
    *,
    spec: LiveInstrumentSpec,
) -> _CandidateQuote | None:
    if not _is_valid_price(item.last_price, allow_non_positive=False):
        return None
    # Exchange-traded eltdx symbols with zero session volume & unchanged price indicate
    # a holiday/closed session rather than live active ticks.
    is_closed_holiday = (
        spec.asset_class in {"futures", "commodity", "index"}
        and item.volume == 0
        and item.pre_close is not None
        and math.isclose(item.last_price, item.pre_close, rel_tol=1e-9, abs_tol=1e-9)
    )
    return _CandidateQuote(
        last_price=item.last_price,
        change_amount=item.change_amount,
        change_rate=item.change_rate,
        day_high=item.day_high,
        day_low=item.day_low,
        quote_time=item.fetched_at,
        is_realtime=True,
        market_state="CLOSED" if is_closed_holiday else None,
        source_badge="eltdx",
        volume=item.volume,
    )


def _yahoo_is_realtime(item: YahooQuoteSnapshot, spec: LiveInstrumentSpec) -> bool:
    if item.exchange_data_delayed_by is not None:
        return item.exchange_data_delayed_by <= 0
    return spec.session_kind == "crypto_24x7" or spec.asset_class == "fx"


def _from_yahoo(
    item: YahooQuoteSnapshot,
    *,
    spec: LiveInstrumentSpec,
) -> _CandidateQuote | None:
    divisor = 100.0 if spec.is_yahoo_yield_percent else 1.0
    scaled_last = item.last_price / divisor
    if not _is_valid_price(scaled_last, allow_non_positive=spec.is_yield_rate):
        return None
    return _CandidateQuote(
        last_price=scaled_last,
        change_amount=(
            item.change_amount / divisor if item.change_amount is not None else None
        ),
        change_rate=item.change_rate,
        day_high=item.day_high / divisor if item.day_high is not None else None,
        day_low=item.day_low / divisor if item.day_low is not None else None,
        quote_time=item.quote_time,
        is_realtime=_yahoo_is_realtime(item, spec),
        market_state=item.market_state,
        source_badge="Yahoo",
    )


def _build_record(
    spec: LiveInstrumentSpec,
    *,
    instrument_id: int | None,
    candidate: _CandidateQuote,
    freshness: LiveQuoteFreshnessState,
) -> LiveMarketQuoteRecord:
    return LiveMarketQuoteRecord(
        instrument_id=instrument_id,
        ticker=spec.ticker,
        name=spec.name,
        asset_class=spec.asset_class,
        group_key=spec.group_key,
        last_price=candidate.last_price,
        change_amount=candidate.change_amount,
        change_rate=candidate.change_rate,
        day_high=candidate.day_high,
        day_low=candidate.day_low,
        quote_time=candidate.quote_time,
        freshness_state=freshness,
        source_badge=candidate.source_badge,
        currency=spec.currency,
        is_yield_rate=spec.is_yield_rate,
    )


def _attach_paired_spreads(
    records_by_ticker: dict[str, LiveMarketQuoteRecord],
) -> None:
    for ticker, rule in PAIRED_SPREAD_RULES.items():
        target = records_by_ticker.get(ticker)
        ref = records_by_ticker.get(rule.reference_ticker)
        if target is None or ref is None:
            continue
        if target.freshness_state == "stale" or ref.freshness_state == "stale":
            continue
        if target.last_price is None or ref.last_price is None:
            continue
        spread = round(
            (target.last_price - ref.last_price) * rule.multiplier,
            rule.decimals,
        )
        records_by_ticker[ticker] = replace(
            target,
            paired_spread_bps_or_points=spread,
            paired_spread_unit=rule.unit,
            paired_spread_label=rule.label,
        )


def _select_primary_candidate(
    spec: LiveInstrumentSpec,
    *,
    binance_map: dict[str, BinanceTicker24hr],
    cnbc_map: dict[str, CnbcQuoteItem],
    eltdx_map: dict[str, EldtxExQuote],
) -> _CandidateQuote | None:
    if spec.binance_symbol is not None:
        item = binance_map.get(spec.binance_symbol)
        return _from_binance(item) if item is not None else None
    if spec.cnbc_symbol is not None:
        item = cnbc_map.get(spec.cnbc_symbol)
        return (
            _from_cnbc(item, allow_non_positive=spec.is_yield_rate)
            if item is not None
            else None
        )
    if spec.eltdx_symbol is not None:
        item = eltdx_map.get(spec.eltdx_symbol)
        return _from_eltdx(item, spec=spec) if item is not None else None
    return None


def _can_eltdx_upgrade_reference(
    spec: LiveInstrumentSpec,
    *,
    eltdx_cand: _CandidateQuote,
    primary_record: LiveMarketQuoteRecord,
) -> bool:
    """Reject frozen/mismatched eltdx futures before upgrading a valid CNBC quote."""
    if eltdx_cand.market_state == "CLOSED":
        return False
    if spec.asset_class == "futures" and eltdx_cand.volume <= 0:
        return False
    ref_price = primary_record.last_price
    if ref_price is not None and ref_price > 0.0:
        rel_diff = abs(eltdx_cand.last_price - ref_price) / ref_price
        if rel_diff > _MAX_ELTDX_UPGRADE_DIVERGENCE_RATIO:
            return False
    return True


class LiveMarketOverviewService:
    """
    Pure in-memory on-demand 6-group global market overview aggregator.

    Physical isolation guarantee:
    - Holds only an in-memory ``cachebox.TTLCache(ttl=8s)`` and
      ``_last_good_by_ticker`` dictionary.
    - Zero background polling threads/tasks (activates strictly on demand).
    - Zero imports from ``ditto_data.lake`` and zero writes to Parquet/SQLite.
    """

    def __init__(
        self,
        *,
        reference_store: ReferenceReaderPort | None = None,
        binance_client: BinanceLivePort | None = None,
        cnbc_client: CnbcLivePort | None = None,
        yahoo_client: YahooLivePort | None = None,
        eltdx_client: EldtxExLivePort | None = None,
        config: LiveMarketOverviewConfig | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        cfg = config or LiveMarketOverviewConfig()
        self._reference_store = reference_store
        self._owned_clients: list[object] = []

        self._binance = self._init_client(
            binance_client,
            lambda: BinanceVisionClient(timeout=3.0, max_attempts=1),
            owns_injected=cfg.owns_clients,
        )
        self._cnbc = self._init_client(
            cnbc_client,
            lambda: CnbcBatchQuoteClient(timeout=3.0, min_request_interval=0.0),
            owns_injected=cfg.owns_clients,
        )
        self._yahoo = self._init_client(
            yahoo_client,
            lambda: YahooChartClient(
                timeout=3.0, min_request_interval=0.25, max_attempts=1
            ),
            owns_injected=cfg.owns_clients,
        )
        self._eltdx = self._init_client(
            eltdx_client,
            EldtxExQuoteClient,
            owns_injected=cfg.owns_clients,
        )

        self._cache: TTLCache[str, LiveMarketOverviewSnapshot] = TTLCache(
            maxsize=4,
            ttl=max(0.1, float(cfg.cache_ttl_seconds)),
        )
        self._eltdx_budget = max(0.1, float(cfg.eltdx_budget_seconds))
        self._yahoo_budget = max(0.1, float(cfg.yahoo_fallback_budget_seconds))
        self._clock = clock or (lambda: datetime.now(UTC))
        self._last_good_by_ticker: dict[str, LiveMarketQuoteRecord] = {}
        self._instrument_id_cache: dict[str, int | None] = {}
        self._locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            WeakKeyDictionary()
        )

    def _init_client[T](
        self,
        provided: T | None,
        factory: Callable[[], T],
        *,
        owns_injected: bool,
    ) -> T:
        if provided is None:
            created = factory()
            self._owned_clients.append(created)
            return created
        if owns_injected:
            self._owned_clients.append(provided)
        return provided

    def close(self) -> None:
        """Close internally created (or explicitly owned) clients on shutdown."""
        for client in self._owned_clients:
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception as exc:
                    logger.debug(
                        "Ignoring error closing live client",
                        event="live_market_client_close_error",
                        error=failure_detail(exc),
                    )
        self._owned_clients.clear()

    def _get_loop_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[loop] = lock
        return lock

    def _resolve_instrument_id(self, spec: LiveInstrumentSpec) -> int | None:
        if spec.ticker in self._instrument_id_cache:
            return self._instrument_id_cache[spec.ticker]
        if self._reference_store is None:
            return None
        resolved: int | None = None
        try:
            iid = self._reference_store.resolve_instrument_id(spec.ticker)
            if iid is not None and iid > 0:
                resolved = int(iid)
        except Exception as exc:
            logger.debug(
                "Reference lookup skipped for live symbol",
                event="live_market_ref_lookup_failed",
                ticker=spec.ticker,
                error=failure_detail(exc),
            )
            return None
        if resolved is not None:
            self._instrument_id_cache[spec.ticker] = resolved
        return resolved

    async def get_overview(self) -> LiveMarketOverviewSnapshot:
        """
        Return the 6-group live global overview with 8s TTL single-flight coalescing.

        Concurrent requests arriving while a refresh is in flight share a single
        upstream fetch wave (at most 1 Binance + 1 CNBC HTTP request on healthy path).
        """
        cached = self._cache.get(_CACHE_KEY)
        if cached is not None:
            return replace(cached, is_cache_hit=True)

        async with self._get_loop_lock():
            cached_again = self._cache.get(_CACHE_KEY)
            if cached_again is not None:
                return replace(cached_again, is_cache_hit=True)

            snapshot = await self._refresh_once()
            self._cache[_CACHE_KEY] = snapshot
            return snapshot

    async def _fetch_primary_wave(
        self,
    ) -> tuple[
        dict[str, BinanceTicker24hr],
        dict[str, CnbcQuoteItem],
        dict[str, EldtxExQuote],
        list[str],
    ]:
        degraded: list[str] = []
        binance_res, cnbc_res, eltdx_res = await asyncio.gather(
            self._binance.afetch_24hr_tickers(BINANCE_DASHBOARD_SYMBOLS),
            self._cnbc.afetch_batch_quotes(CNBC_DASHBOARD_SYMBOLS),
            self._eltdx.afetch_quotes(
                ELTDX_ENHANCE_SYMBOLS,
                timeout_seconds=self._eltdx_budget,
            ),
            return_exceptions=True,
        )

        binance_map: dict[str, BinanceTicker24hr] = {}
        if isinstance(binance_res, BaseException):
            degraded.append("binance_vision")
            logger.warning(
                "Binance Vision live batch failed; degrading crypto quotes",
                event="live_overview_binance_failed",
                error=failure_detail(binance_res),
            )
        else:
            binance_map = {item.symbol.upper(): item for item in binance_res}

        cnbc_map: dict[str, CnbcQuoteItem] = {}
        if isinstance(cnbc_res, BaseException):
            degraded.append("cnbc_batch")
            logger.warning(
                "CNBC live batch failed; engaging per-symbol failover",
                event="live_overview_cnbc_failed",
                error=failure_detail(cnbc_res),
            )
        else:
            cnbc_map = {item.symbol.strip(): item for item in cnbc_res}

        eltdx_map: dict[str, EldtxExQuote] = {}
        if isinstance(eltdx_res, BaseException):
            degraded.append("eltdx")
            logger.debug(
                "eltdx extended-market enhancement unavailable",
                event="live_overview_eltdx_failed",
                error=failure_detail(eltdx_res),
            )
        else:
            eltdx_map = dict(eltdx_res)

        return binance_map, cnbc_map, eltdx_map, degraded

    async def _fetch_eltdx_extra(
        self, alias_codes: Sequence[str]
    ) -> dict[str, EldtxExQuote]:
        if not alias_codes:
            return {}
        try:
            return await self._eltdx.afetch_quotes(
                alias_codes,
                timeout_seconds=self._eltdx_budget,
            )
        except Exception as exc:
            logger.debug(
                "eltdx failover fetch failed",
                event="live_overview_eltdx_failover_failed",
                error=failure_detail(exc),
            )
            return {}

    async def _fetch_yahoo_fallbacks(
        self, specs: Sequence[LiveInstrumentSpec]
    ) -> tuple[dict[str, YahooQuoteSnapshot], bool]:
        if not specs:
            return {}, False
        sem = asyncio.Semaphore(_MAX_YAHOO_CONCURRENCY)

        async def _one(
            spec: LiveInstrumentSpec, yahoo_symbol: str
        ) -> tuple[str, YahooQuoteSnapshot | None]:
            async with sem:
                snap = await self._yahoo.afetch_quote(yahoo_symbol)
                return spec.ticker, snap

        tasks = [
            asyncio.create_task(_one(spec, spec.yahoo_symbol))
            for spec in specs
            if spec.yahoo_symbol is not None
        ]
        if not tasks:
            return {}, False

        done: set[asyncio.Task[tuple[str, YahooQuoteSnapshot | None]]] = set()
        pending: set[asyncio.Task[tuple[str, YahooQuoteSnapshot | None]]] = set(tasks)
        try:
            done, pending = await asyncio.wait(tasks, timeout=self._yahoo_budget)
        finally:
            unfinished = [t for t in tasks if not t.done()]
            for task in unfinished:
                task.cancel()
            if unfinished:
                await asyncio.gather(*unfinished, return_exceptions=True)

        results: dict[str, YahooQuoteSnapshot] = {}
        any_failed = bool(pending)
        for task in done:
            if task.cancelled():
                any_failed = True
                continue
            exc = task.exception()
            if exc is not None:
                any_failed = True
                logger.debug(
                    "Yahoo fallback quote failed",
                    event="live_overview_yahoo_fallback_failed",
                    error=failure_detail(exc),
                )
                continue
            ticker, snap = task.result()
            if snap is not None:
                results[ticker] = snap
        return results, any_failed

    def _try_eltdx_candidate(
        self,
        spec: LiveInstrumentSpec,
        *,
        eltdx_map: dict[str, EldtxExQuote],
        now_utc: datetime,
        reference_record: LiveMarketQuoteRecord | None = None,
    ) -> LiveMarketQuoteRecord | None:
        if spec.eltdx_symbol is None or spec.eltdx_symbol not in eltdx_map:
            return None
        cand = _from_eltdx(eltdx_map[spec.eltdx_symbol], spec=spec)
        if cand is None:
            return None
        if reference_record is not None and not _can_eltdx_upgrade_reference(
            spec, eltdx_cand=cand, primary_record=reference_record
        ):
            return None
        if cand.market_state == "CLOSED":
            return _build_record(
                spec,
                instrument_id=self._resolve_instrument_id(spec),
                candidate=cand,
                freshness="market_closed",
            )
        freshness, needs_fb = classify_quote_freshness(
            session_kind=spec.session_kind,
            quote_time=cand.quote_time,
            is_realtime=True,
            market_state=cand.market_state,
            now_utc=now_utc,
        )
        if needs_fb:
            return None
        return _build_record(
            spec,
            instrument_id=self._resolve_instrument_id(spec),
            candidate=cand,
            freshness=freshness,
        )

    def _evaluate_primary_spec(
        self,
        spec: LiveInstrumentSpec,
        *,
        binance_map: dict[str, BinanceTicker24hr],
        cnbc_map: dict[str, CnbcQuoteItem],
        eltdx_map: dict[str, EldtxExQuote],
        now_utc: datetime,
    ) -> tuple[LiveMarketQuoteRecord | None, bool]:
        """Evaluate primary + 0-delay eltdx enhancement for one symbol."""
        iid = self._resolve_instrument_id(spec)
        primary_candidate = _select_primary_candidate(
            spec,
            binance_map=binance_map,
            cnbc_map=cnbc_map,
            eltdx_map=eltdx_map,
        )

        primary_record: LiveMarketQuoteRecord | None = None
        needs_fallback = primary_candidate is None
        if primary_candidate is not None:
            if (
                primary_candidate.source_badge == "eltdx"
                and primary_candidate.market_state == "CLOSED"
            ):
                freshness: LiveQuoteFreshnessState = "market_closed"
                needs_fallback = False
            else:
                freshness, needs_fallback = classify_quote_freshness(
                    session_kind=spec.session_kind,
                    quote_time=primary_candidate.quote_time,
                    is_realtime=primary_candidate.is_realtime,
                    market_state=primary_candidate.market_state,
                    now_utc=now_utc,
                )
            primary_record = _build_record(
                spec,
                instrument_id=iid,
                candidate=primary_candidate,
                freshness=freshness,
            )

        is_delayed_upgrade = (
            not needs_fallback
            and spec.can_eltdx_upgrade_delayed
            and primary_record is not None
            and primary_record.freshness_state == "delayed_10m"
        )
        if needs_fallback or is_delayed_upgrade:
            upgraded = self._try_eltdx_candidate(
                spec,
                eltdx_map=eltdx_map,
                now_utc=now_utc,
                reference_record=primary_record if is_delayed_upgrade else None,
            )
            if upgraded is not None:
                return upgraded, False

        return primary_record, needs_fallback

    async def _apply_eltdx_failover(
        self,
        unresolved: list[LiveInstrumentSpec],
        *,
        resolved: dict[str, LiveMarketQuoteRecord],
        degraded: list[str],
        now_utc: datetime,
    ) -> list[LiveInstrumentSpec]:
        if not unresolved or "eltdx" in degraded:
            return unresolved
        extra_aliases = [
            spec.eltdx_symbol
            for spec in unresolved
            if spec.eltdx_symbol is not None
            and spec.eltdx_symbol not in ELTDX_ENHANCE_SYMBOLS
        ]
        if not extra_aliases:
            return unresolved
        extra_map = await self._fetch_eltdx_extra(extra_aliases)
        remaining: list[LiveInstrumentSpec] = []
        for spec in unresolved:
            rescued = self._try_eltdx_candidate(
                spec,
                eltdx_map=extra_map,
                now_utc=now_utc,
            )
            if rescued is not None:
                resolved[spec.ticker] = rescued
            else:
                remaining.append(spec)
        return remaining

    async def _apply_yahoo_failover(
        self,
        unresolved: list[LiveInstrumentSpec],
        *,
        resolved: dict[str, LiveMarketQuoteRecord],
        degraded: list[str],
        now_utc: datetime,
    ) -> list[LiveInstrumentSpec]:
        yahoo_candidates = [s for s in unresolved if s.yahoo_symbol is not None]
        if not yahoo_candidates:
            return unresolved
        yahoo_map, yahoo_had_error = await self._fetch_yahoo_fallbacks(yahoo_candidates)
        if yahoo_had_error and "yahoo_chart" not in degraded:
            degraded.append("yahoo_chart")
        remaining: list[LiveInstrumentSpec] = []
        for spec in unresolved:
            y_snap = yahoo_map.get(spec.ticker)
            cand = _from_yahoo(y_snap, spec=spec) if y_snap is not None else None
            if cand is not None:
                freshness, needs_fb = classify_quote_freshness(
                    session_kind=spec.session_kind,
                    quote_time=cand.quote_time,
                    is_realtime=cand.is_realtime,
                    market_state=cand.market_state,
                    now_utc=now_utc,
                )
                if not needs_fb:
                    resolved[spec.ticker] = _build_record(
                        spec,
                        instrument_id=self._resolve_instrument_id(spec),
                        candidate=cand,
                        freshness=freshness,
                    )
                    continue
            remaining.append(spec)
        return remaining

    def _finalize_unresolved_spec(
        self,
        spec: LiveInstrumentSpec,
        *,
        primary_record: LiveMarketQuoteRecord | None,
    ) -> LiveMarketQuoteRecord:
        iid = self._resolve_instrument_id(spec)
        last_good = self._last_good_by_ticker.get(spec.ticker)
        if last_good is not None:
            return replace(
                last_good,
                instrument_id=iid if iid is not None else last_good.instrument_id,
                freshness_state="stale",
                paired_spread_bps_or_points=None,
                paired_spread_unit=None,
                paired_spread_label=None,
            )
        if primary_record is not None:
            return replace(primary_record, freshness_state="stale")
        return LiveMarketQuoteRecord(
            instrument_id=iid,
            ticker=spec.ticker,
            name=spec.name,
            asset_class=spec.asset_class,
            group_key=spec.group_key,
            last_price=None,
            change_amount=None,
            change_rate=None,
            day_high=None,
            day_low=None,
            quote_time=None,
            freshness_state="stale",
            source_badge="unavailable",
            currency=spec.currency,
            is_yield_rate=spec.is_yield_rate,
        )

    async def _refresh_once(self) -> LiveMarketOverviewSnapshot:
        now_utc = self._clock().astimezone(UTC)
        binance_map, cnbc_map, eltdx_map, degraded = await self._fetch_primary_wave()

        resolved: dict[str, LiveMarketQuoteRecord] = {}
        primary_fallbacks: dict[str, LiveMarketQuoteRecord | None] = {}
        unresolved: list[LiveInstrumentSpec] = []

        for spec in LIVE_INSTRUMENT_SPECS:
            record, needs_fallback = self._evaluate_primary_spec(
                spec,
                binance_map=binance_map,
                cnbc_map=cnbc_map,
                eltdx_map=eltdx_map,
                now_utc=now_utc,
            )
            if not needs_fallback and record is not None:
                resolved[spec.ticker] = record
            else:
                primary_fallbacks[spec.ticker] = record
                unresolved.append(spec)

        unresolved = await self._apply_eltdx_failover(
            unresolved, resolved=resolved, degraded=degraded, now_utc=now_utc
        )
        unresolved = await self._apply_yahoo_failover(
            unresolved, resolved=resolved, degraded=degraded, now_utc=now_utc
        )
        for spec in unresolved:
            resolved[spec.ticker] = self._finalize_unresolved_spec(
                spec,
                primary_record=primary_fallbacks.get(spec.ticker),
            )

        for ticker, rec in resolved.items():
            if rec.freshness_state != "stale" and rec.last_price is not None:
                self._last_good_by_ticker[ticker] = rec

        _attach_paired_spreads(resolved)

        groups = tuple(
            LiveMarketGroupRecord(
                group_key=group_key,
                title=title,
                items=tuple(
                    resolved[spec.ticker]
                    for spec in LIVE_INSTRUMENT_SPECS
                    if spec.group_key == group_key
                ),
            )
            for group_key, title in LIVE_MARKET_GROUPS
        )

        return LiveMarketOverviewSnapshot(
            fetched_at=now_utc,
            is_cache_hit=False,
            degraded_sources=tuple(dict.fromkeys(degraded)),
            groups=groups,
        )
