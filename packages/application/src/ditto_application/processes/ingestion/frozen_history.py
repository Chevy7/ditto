"""Ordinary reconstruction from retained provider facts, never receipt backdating."""

from __future__ import annotations

import hashlib
import math
import resource
import shutil
import sys
import time
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from functools import partial
from itertools import batched, pairwise
from pathlib import Path
from typing import Literal, Self, cast
from zoneinfo import ZoneInfo

import orjson
import polars as pl
from ditto_backtest.data_feed import QUOTE_PRICE_COLUMNS, validate_quote_prices
from ditto_backtest.delisting_valuation import (
    DelistingValuation,
    RetainedDelistedPosition,
)
from ditto_backtest.participation import apply_market_participation, daily_participation
from ditto_backtest.provenance import aggregate_source_snapshot_id
from ditto_data.catalog.issuer_notice import (
    SUSPENSION_NOTICE_DATASETS,
    issuer_notice_ids,
)
from ditto_data.catalog.provider_payload import schema_fingerprint
from ditto_data.catalog.snapshot_completion import (
    attests_empty_provider_response,
    attests_empty_ticker_response,
    canonical_write_identity,
)
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot
from ditto_data.config.data_source import (
    DividendAmountRuling,
    DividendDistributionRuling,
    SuspendedStockReference,
)
from ditto_data.errors.integrity import AdjustmentFactorMissingError
from ditto_data.helpers.adjustment import validate_adjustment_factors
from ditto_data.provider import BarQuery, InstrumentQuery
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalDataset,
    CanonicalRead,
    PublicationInputs,
)
from ditto_data.services.cash_dividends import (
    DIFFERENTIAL_DISTRIBUTION_REFERENCES,
    ISSUER_CASH_DIVIDENDS,
    apply_dividend_amount_rulings,
    apply_dividend_distribution_rulings,
    cash_adjusted_suspension_marks,
    implemented_cash_dividends,
    reviewed_nonholder_distributions,
)
from ditto_data.services.financial_statement_evidence import (
    verify_statement_publications,
)
from ditto_data.services.income_statement_disclosures import reviewed_income_statements
from ditto_data.services.issuer_suspensions import (
    issuer_quote_conflicts,
    reviewed_issuer_halts,
    suspension_end_notices,
    visible_suspension_records,
)
from ditto_data.services.market_adjustment import adjust_retained_bars
from ditto_data.services.market_status import (
    StockExecutionCoverage,
    attach_native_price_limits,
    effective_list_bound,
    etf_quote_history,
    invalid_quote,
    reconcile_bse_status_events,
    stock_execution_bars,
    stock_halt_placeholder,
    stock_quote_history,
)
from ditto_data.services.market_types import AdjType
from ditto_data.services.paid_rights import (
    PaidRightsIssue,
    RetainedPaidRightsSnapshot,
    matches_paid_rights_quote,
    retained_paid_rights,
)
from ditto_data.services.suspension_valuation import research_suspension_factors
from ditto_data.services.warmup_suspensions import disclosed_warmup_suspensions
from ditto_data.sources.etf_share_conversions import (
    ETF_SHARE_CONVERSION_RETAINED_REQUIRED_COLUMNS,
)
from ditto_data.sources.reference_config import (
    ETF_NON_TRADING_VALUATION,
    ETF_SHARE_CONVERSION_SUSPENSION,
    ETF_SUSPENSION_DECLARATIONS,
)
from ditto_execution.reality.ordinary_equity import cash_stock_board
from ditto_execution.rules import InMemoryRuleProvider
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.accounting.account import AccountView
from ditto_portfolio.accounting.conversions import (
    ShareConversion,
    validate_share_conversions,
)
from ditto_portfolio.accounting.dividends import Distribution
from loguru import logger
from pydantic import JsonValue

from ditto_application.catalog_freshness import observed_at
from ditto_application.exceptions import AppBuilderError
from ditto_application.financial_factors import (
    qualified_net_margin,
    qualified_roe,
    statement_factor_values,
)
from ditto_application.financial_versions import (
    FINANCIAL_DISCLOSURE_COLUMN,
    resolve_financial_versions,
)
from ditto_application.processes.ingestion.data_provider import (
    frozen_interval_grid,
    resolve_frozen_snapshot_rows,
)
from ditto_application.processes.ingestion.ordinary_market import (
    historical_precision_bounds,
)
from ditto_application.processes.ingestion.stock_valuation_references import (
    verified_suspension_execution_marks,
)
from ditto_application.published_history import (
    FUND_FACTOR_VERSIONS,
    STOCK_FACTOR_VERSIONS,
    LateCashClaim,
    PreparedSourcePart,
    PublishedHistoryScope,
    open_trading_schedule,
    visible_stock_factor_versions,
)

# 财务披露数据集：披露锚（公告日）与快照拉取窗是两个时间轴，冻结按披露键
# 直接归并全部可见 payload（票 765 F1），不随其余数据集走拉取窗格子 lineage。
_FINANCIAL_DATASETS = frozenset({"income_statement", "balance_sheet"})
_LONG_FINANCIAL_WINDOWS = 8
_STOCK_FACTOR_KEYS = (
    "instrument_id",
    "trade_date",
    "source_ticker",
    "priority",
    "observed_at",
)
# factor_precision_differences 按证券批次追加、严格拼接。复核停牌估值的助手只给
# 命中标记的那一批加列，所以证据表只留这份清单里的列、按这个顺序；有的范围带不齐
# （不冻结发行人停牌就没有 vendor_status_snapshot_id），只取这一批有的（local-157）。
_PRECISION_EVIDENCE_COLUMNS = (
    "source_ticker",
    "trade_date",
    "knowledge_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "volume",
    "amount",
    "pct_change",
    "source_snapshot_id",
    "source",
    "instrument_id",
    "adj_factor",
    "adjustment_source_snapshot_id",
    "valuation_date",
    "is_valuation_only",
    "is_suspended",
    "is_st",
    "list_status",
    "status_source_snapshot_id",
    "vendor_status_snapshot_id",
    "suspension_alias_ticker",
    "risk_warning_alias_ticker",
    "suspend_timing",
    "limit_up",
    "limit_down",
    "limit_source_snapshot_id",
    "issuer_reference_source_snapshot_id",
    "reference_prior_factor_source_snapshot_id",
    "reference_ex_factor_source_snapshot_id",
    "execution_gap",
    "prior_session",
    "prior_factor",
    "previous_factor_source_snapshot_id",
    "previous_trade_date",
    "previous_trade_close",
    "previous_quote_source_snapshot_id",
    "dividend_source_ticker",
    "dividend_source_snapshot_id",
)

# 票 local-002：cross-grid lineage 按标的分块解析。块预算是「日历日 × 标的」
# 格点数；lineage 逐行独立（exact 走 join、ranged 批量取每行覆盖窗最新者，
# 均无跨行依赖），分块不改变解析结果（不变量测试排序后逐位守卫）。
_CHUNK_CELL_BUDGET = 2_000_000
# 估计格点数超过该阈值的数据集把冻结结果物化到 run scratch 目录，帧句柄
# 换成 parquet lazy scan；低于阈值维持内存帧（小池、日历、财务等）。
_SPILL_CELL_THRESHOLD = 4_000_000
# 进程高水位 RSS 默认预算：超过即在下一块前主动 fail-closed，把「将被 OS
# 终止」变成「先以结构化错误落地」；小池冻结永远够不到该水位。
_DEFAULT_RSS_BUDGET_BYTES = 12 * 1024**3


@dataclass(frozen=True)
class FreezeScratchLayout:
    """
    大池冻结中间产物物化布局（cache root 下 per-run 可回收子目录）。

    显式定位（票 local-002）：由部署层从 cache root 派生注入，不使用临时
    目录黑箱。run 结束由 provider ``release`` 清理；崩溃残留按 run 目录名
    可回收，并发运行互不污染。
    """

    root: Path

    def run_dir(self, run_id: str) -> Path:
        """Per-run scratch directory; run_id identity keeps runs isolated."""
        return self.root / f"freeze-{run_id}"


def peak_rss_bytes() -> int:
    """进程高水位 RSS（字节）；macOS ru_maxrss 单位是字节，Linux 是 KB."""
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return raw if sys.platform == "darwin" else raw * 1024


def _ticker_chunks(scope: dict[str, InstrumentId], cells: int) -> list[tuple[str, ...]]:
    """Split the member scope into chunks bounded by the grid-cell budget."""
    per_chunk = max(1, _CHUNK_CELL_BUDGET // max(cells, 1))
    tickers = sorted(scope)
    return [
        tuple(tickers[index : index + per_chunk])
        for index in range(0, len(tickers), per_chunk)
    ]


def _check_numeric_precision(frame: pl.LazyFrame, target: pl.Schema) -> None:
    """A relaxed numeric promotion must preserve every real source value."""
    changes = {
        name: dtype
        for name, dtype in frame.collect_schema().items()
        if name in target
        and dtype != target[name]
        and dtype.is_numeric()
        and target[name].is_numeric()
    }
    if not changes:
        return
    losses = (
        frame.select(
            pl.col(name)
            .cast(target[name], strict=False)
            .cast(dtype, strict=False)
            .ne_missing(pl.col(name))
            .any()
            .alias(name)
            for name, dtype in changes.items()
        )
        .collect()
        .row(0, named=True)
    )
    if any(losses.values()):
        columns = ", ".join(name for name, lost in losses.items() if lost)
        raise AppBuilderError(f"canonical numeric precision loss: {columns}")


def _concat_retained[T: (pl.DataFrame, pl.LazyFrame)](frames: list[T]) -> T:
    """Combine retained parts under one losslessly representable numeric schema."""
    merged = pl.concat(frames, how="diagonal_relaxed")
    if len(frames) > 1:
        target = merged.collect_schema()
        for frame in frames:
            _check_numeric_precision(frame.lazy(), target)
    return merged


def _financial_order(columns: Collection[str]) -> list[str]:
    order = ["report_date"]
    if FINANCIAL_DISCLOSURE_COLUMN in columns:
        order.append(FINANCIAL_DISCLOSURE_COLUMN)
    return [*order, "knowledge_date"]


def _visible_financial_rows(
    view: pl.LazyFrame, names: Collection[str], asof: date
) -> pl.LazyFrame:
    view = view.filter(
        (pl.col("knowledge_date") <= asof)
        & (pl.col("report_date").cast(pl.Date) <= asof)
    )
    if "effective_from" in names:
        view = view.filter(pl.col("effective_from").cast(pl.Date) <= asof)
    if "effective_to" in names:
        view = view.filter(
            pl.col("effective_to").is_null()
            | (pl.col("effective_to").cast(pl.Date) > asof)
        )
    return view.sort("instrument_id", *_financial_order(names)).unique(
        "instrument_id", keep="last"
    )


def _qualified_financial_members(
    datasets: Sequence[str],
    fields: frozenset[str],
    frames: Mapping[str, pl.DataFrame],
    bound: BoundPublication,
    members: set[int],
    cutoff: date,
) -> tuple[set[int], list[str]]:
    """Qualify precisely the latest known inputs the factor reader consumes."""
    requirements = {
        "income_statement": (
            ("net_profit", bool(fields & {"roe", "net_margin"}), False),
            ("revenue", "net_margin" in fields, True),
            (
                "eps",
                bool(fields & {"eps", "pe_ratio", "fundamentals.earnings_per_share"}),
                "pe_ratio" in fields,
            ),
        ),
        "balance_sheet": (("net_assets", "roe" in fields, True),),
    }
    common = members.copy()
    reasons: list[str] = []
    roe_inputs: dict[str, pl.DataFrame] = {}
    for name in datasets:
        frame = frames.get(name)
        required = [
            (field, nonzero) for field, needed, nonzero in requirements[name] if needed
        ]
        available: set[int] = set()
        if frame is not None and all(field in frame.columns for field, _ in required):
            visible = _visible_financial_rows(
                frame.lazy().filter(pl.col("instrument_id").is_in(members)),
                frame.columns,
                cutoff,
            )
            for field, nonzero in required:
                value = pl.col(field).cast(pl.Float64)
                visible = visible.filter(
                    value.is_finite() & ((value != 0) if nonzero else pl.lit(True))
                )
            if name == "income_statement" and "net_margin" in fields:
                visible = visible.filter(qualified_net_margin().is_not_null())
            if "roe" in fields:
                period_name, value_column = (
                    ("income_report_date", "net_profit")
                    if name == "income_statement"
                    else ("balance_report_date", "net_assets")
                )
                qualified = visible.select(
                    "instrument_id",
                    pl.col("report_date").cast(pl.Date).alias(period_name),
                    pl.col(value_column).cast(pl.Float64),
                ).collect()
                roe_inputs[name] = qualified
            else:
                qualified = visible.select("instrument_id").collect()
            available = set(qualified["instrument_id"])
        common.intersection_update(available)
        definition = bound.manifest.datasets[name]
        first = min(part.start for part in definition.files)
        last = max(part.end for part in definition.files)
        labels = ", ".join(field for field, _ in required)
        reasons.append(
            f"{name}({labels or '披露记录'}) {len(available)}/{len(members)}"
            + f", 版本知识日 {first} 至 {last}"
        )
    if roe_inputs.keys() == _FINANCIAL_DATASETS:
        aligned = (
            roe_inputs["income_statement"]
            .join(roe_inputs["balance_sheet"], on="instrument_id", validate="1:1")
            .filter(qualified_roe().is_not_null())
        )
        common.intersection_update(aligned["instrument_id"])
        reasons.append(f"ROE 同报告期 {len(common)}/{len(members)}")
    return common, reasons


def _conform_frame_schema(
    frame: pl.DataFrame, schema: pl.Schema | None
) -> tuple[pl.DataFrame, pl.Schema]:
    """
    Materialize one spill part onto the dataset's unified parquet schema.

    与内存车道 ``pl.concat(how="diagonal_relaxed")`` 的对齐策略：以首个
    part 的列为基线，缺失列补 null、列序对齐；出现基线之外的新列属于
    payload schema 漂移，fail-closed 而不是静默改变合并语义。
    """
    if schema is None:
        return frame, frame.schema
    extra = [name for name in frame.columns if name not in schema]
    if extra:
        raise AppBuilderError(
            "freeze spill schema drift: unexpected columns " + f"{extra}"
        )
    missing = [name for name in schema if name not in frame.columns]
    if missing:
        frame = frame.with_columns(
            [pl.lit(None, dtype=schema[name]).alias(name) for name in missing]
        )
    try:
        _check_numeric_precision(frame.lazy(), schema)
        return frame.cast(schema).select(list(schema)), schema
    except pl.exceptions.PolarsError as exc:
        # dtype 漂移在落盘车道必须以结构化错误落地（票 local-002 正确性
        # F1）：polars 异常若逃逸，构建层 except (AppError, ...) 不捕获，
        # 会跳过 scratch 回收与失败证据落盘。
        raise AppBuilderError(f"freeze spill schema conformance failed: {exc}") from exc


def _registration_no_limit_until(ticker: str, list_date: str) -> str:
    """
    注册制新股前 5 交易日无涨跌幅（票 local-043）：该段源端可无 limit 行.

    科创板（688）全期；创业板（300/301）2020-08-24 注册制起。
    其余返回 9999-12-31 哨兵=永不豁免（列非空便于 join 一次成型）。
    """
    listed = date.fromisoformat(list_date)
    band = listed + timedelta(days=7)
    if ticker.startswith("688") and ticker.endswith(".SH"):
        return band.isoformat()
    if ticker.endswith(".SZ") and (
        ticker.startswith("301")
        or (ticker.startswith("300") and listed >= date(2020, 8, 24))
    ):
        return band.isoformat()
    return "9999-12-31"


def _dataset_date_column(dataset: str) -> str:
    return (
        "knowledge_date"
        if dataset in {*_FINANCIAL_DATASETS, "dividend", "etf_dividend"}
        else "trade_date"
    )


def _etf_limit_limitations(execution: pl.DataFrame | pl.LazyFrame) -> tuple[str, ...]:
    frame = execution.lazy() if isinstance(execution, pl.DataFrame) else execution
    if "price_limit_source" not in frame.collect_schema():
        return ()
    derived = (
        frame.select((pl.col("price_limit_source") == "rule_derived").sum())
        .collect()
        .item()
    )
    if not derived:
        return ()
    return (
        f"ETF 历史执行有 {derived} 个证券日使用规则推导涨跌停价。"
        + "逐日来源见 etf_execution.price_limit_source。正式 Paper 须有原生限价。",
    )


def _no_rows(
    dataset: str,
    start: str | None,
    end: str,
    allow_empty: bool,
) -> pl.DataFrame:
    """零行结果：锚搜索可穿空段继续扩窗，主冻结维持 fail-closed（票 local-041）."""
    if allow_empty:
        return pl.DataFrame()
    raise AppBuilderError(f"no consumable retained {dataset}: {start}..{end}")


@dataclass
class _LineageSelection:
    """Pass 1 产物：每快照的命中行（内存帧列表或落盘 part 路径）。"""

    selected_parts: dict[str, list[Path]] = field(default_factory=dict)
    covered_frames: dict[str, list[pl.DataFrame]] = field(default_factory=dict)
    total_rows: int = 0
    chunk_count: int = 0


@dataclass(frozen=True)
class HistoryFreezeRequest:
    """Fixed identity, date window and actual input dependencies of a history read."""

    ticker_ids: dict[str, InstrumentId]
    asset_class: str
    start: str
    end: str
    benchmark: dict[str, InstrumentId] | None = None
    calendar_end: str | None = None
    financial_datasets: tuple[str, ...] = ()
    include_classification: bool = False
    alias_ticker_ids: dict[str, InstrumentId] | None = None
    primary_tickers: frozenset[str] | None = None
    ordinary_replay: bool = False
    financial_decisions: tuple[str, ...] = ()
    knowledge_lag_days: int = 0
    financial_fields: frozenset[str] = frozenset()
    financial_lookback: int = 0
    rank_available: bool = False
    reconstruct_declined_rights: bool = False
    charts_only: bool = False


class FrozenHistoryProvider:
    """
    One request's verified bytes and source anchors, held fixed for the engine.

    Raw ``knowledge_date`` is the provider-normalized fact/publication anchor.
    It is NOT a local receipt. Receipts remain in ``sources.received_at``; this
    path cannot certify that the local system held the data in the past.
    """

    cash_dividends: tuple[Distribution, ...]
    share_conversions: tuple[ShareConversion, ...]
    paid_rights: tuple[PaidRightsIssue, ...]
    planned_sessions: tuple[str, ...] | None = None
    warmup_sessions: int | None = None
    warmup_start_date: str | None = None

    def __init__(
        self,
        reader: SnapshotReadService | None,
        *,
        frozen_at: datetime,
        source: str = "tushare",
        scratch_root: Path | None = None,
        rss_budget_bytes: int = _DEFAULT_RSS_BUDGET_BYTES,
        dividend_rulings: tuple[DividendDistributionRuling, ...] = (),
        dividend_amount_rulings: tuple[DividendAmountRuling, ...] = (),
    ) -> None:
        if frozen_at.tzinfo is None:
            raise AppBuilderError("history freeze requires an aware receipt cutoff")
        self._snapshot_reader = reader
        self.paid_rights_snapshot: RetainedPaidRightsSnapshot | None = None
        self._inventory: dict[tuple[str, str], list[ProviderSnapshot]] | None = None
        self._completed_ids: frozenset[str] = frozenset()
        self._preparation_identity = ""
        self._reuse: (
            tuple[CanonicalDataService, BoundPublication, PublishedHistoryScope] | None
        ) = None
        self._preparation_parts: dict[str, PreparedSourcePart] = {}
        self._record_part: set[str] | None = None
        self._reused_datasets: dict[str, str] = {}
        self._publication: tuple[CanonicalDataService, BoundPublication] | None = None
        self._published_scope: PublishedHistoryScope | None = None
        self._dividend_rulings = dividend_rulings
        self._dividend_amount_rulings = tuple(
            ruling
            for ruling in (
                *dividend_amount_rulings,
                *(
                    r
                    for r in reviewed_nonholder_distributions()
                    if r not in dividend_amount_rulings
                ),
            )
            if ruling.issuer_notice is None
            or ruling.issuer_notice.observed_at <= frozen_at
        )
        self._income_disclosures = tuple(
            item
            for item in reviewed_income_statements()
            if item.observed_at <= frozen_at
        )
        self.members: tuple[str, ...] = ()
        self.sample_pool: dict[str, JsonValue] = {}
        self.instrument_ids: tuple[int, ...] = ()
        self.frozen_at, self._source = frozen_at, source
        self.sources: list[dict[str, object]] = []
        self.roster: list[dict[str, object]] = []
        self.membership_intervals: list[dict[str, object]] = []
        self.participation: pl.DataFrame | pl.LazyFrame = pl.DataFrame()
        # 票 local-043 C2：迁码别名单（旧码→同 instrument_id 的市场 scope 扩张）。
        self._alias_tickers: frozenset[str] = frozenset()
        self._primary_tickers: frozenset[str] = frozenset()
        # 票 local-043：交易窗起点（策略 start_date），lookback 段涨跌停容忍。
        self.execution_required_from: str | None = None
        # 票 local-043 第七层：清单内 status 覆盖前缺口（ticker→coverage_from）。
        self.restricted_suspension_valuation = False
        self.isolate_active_gaps = False
        self.status_coverage: dict[str, str] = {}
        # 票 local-002：大池数据集的帧句柄是 parquet lazy scan，小数据集与
        # 日历保持内存 DataFrame；消费者经 _frame_view 统一按查询收集。
        self._frames: dict[str, pl.DataFrame | pl.LazyFrame] = {}
        self._spill_parts: dict[str, list[Path]] = {}
        self._spill_schema: dict[str, pl.Schema] = {}
        self._scratch_root = Path(scratch_root) if scratch_root is not None else None
        # ru_maxrss 是进程单调峰值：以构造时点为基线、只对本 provider 生命周期
        # 内的增长计数，长寿命进程里前序运行的峰值不会误杀本次冻结（票
        # local-002 正确性 F3）。
        self._rss_baseline_bytes = peak_rss_bytes()
        self._rss_budget_bytes = rss_budget_bytes
        self._ticker_ids: dict[str, InstrumentId] = {}
        self._benchmark_ids: dict[str, InstrumentId] = {}
        self._asset_class = ""
        self._etf_reference: pl.DataFrame | None = None
        self.precision_window_counts: dict[str, int] = {}
        self.decision_dates: tuple[str, ...] = ()
        self.rebalance_calendar_start: str | None = None
        self.financial_coverage: list[dict[str, object]] = []
        self.disclosure_code_periods: list[tuple[int, str, str, str | None]] = []
        self.disclosure_code_gaps: list[tuple[int, str, str]] = []
        self.late_cash_claims: list[LateCashClaim] = []
        self._cash_conflict_days: pl.DataFrame | None = None
        self._announced_ex_dates: pl.DataFrame | None = None
        self.cash_dividends, self.share_conversions, self.paid_rights = (), (), ()

    @property
    def _reader(self) -> SnapshotReadService:
        if self._snapshot_reader is None:
            raise AppBuilderError(
                "published input cannot replay raw data; prepare data first"
            )
        return self._snapshot_reader

    def pin_preparation_sources(
        self,
        identity: str,
        canonical: CanonicalDataService,
        previous: BoundPublication | None,
    ) -> str:
        """Pin observed source windows and COMPLETE facts before replay."""
        inventory = tuple(
            sorted(
                (
                    replace(
                        s,
                        observations=tuple(
                            t for t in s.observations if t <= self.frozen_at
                        ),
                    )
                    for s in self._reader.list_snapshots()
                    if s.created_at <= self.frozen_at
                    and self._financial_snapshot_observed(s)
                ),
                key=lambda s: s.snapshot_id,
            )
        )
        self._inventory = {}
        for snapshot in inventory:
            self._inventory.setdefault(
                (snapshot.dataset_id, snapshot.source), []
            ).append(snapshot)
        self._completed_ids = self._reader.completed_ids(inventory, self.frozen_at)
        scope_tickers = {str(row["source_ticker"]) for row in self.roster} | {
            ticker for _, ticker, _, _ in self.disclosure_code_periods
        }
        visible_references = sorted(
            ruling.model_dump_json(
                exclude={"nonholder_distribution": {"opening_reference"}}
            )
            for ruling in self._dividend_amount_rulings
            if ruling.issuer_notice is not None
            and (not scope_tickers or ruling.source_ticker in scope_tickers)
        )
        visible_references.extend(
            ref.model_dump_json()
            for ref in (*DIFFERENTIAL_DISTRIBUTION_REFERENCES, *ISSUER_CASH_DIVIDENDS)
            if ref.observed_at <= self.frozen_at
            and (not scope_tickers or ref.source_ticker in scope_tickers)
        )
        visible_references.extend(
            proof.model_dump_json()
            for ruling in self._dividend_amount_rulings
            if (terms := ruling.nonholder_distribution)
            and (proof := terms.opening_reference)
            and proof.observed_at <= self.frozen_at
            and (not scope_tickers or ruling.source_ticker in scope_tickers)
        )
        visible_references.extend(
            item.model_dump_json()
            for item in self._income_disclosures
            if not scope_tickers or item.source_ticker in scope_tickers
        )
        for issue in retained_paid_rights():
            if not scope_tickers or issue.source_ticker in scope_tickers:
                visible_references.extend(issue.preparation_references(self.frozen_at))
        self._preparation_identity = hashlib.sha256(
            orjson.dumps(
                [
                    identity,
                    "financial-observation-versions-v6",
                    visible_references,
                    visible_suspension_records(
                        [int(str(row["instrument_id"])) for row in self.roster],
                        self.frozen_at,
                    ),
                ]
            )
        ).hexdigest()
        if (
            previous is not None
            and previous.manifest.inputs.preparation_hash is not None
        ):
            self._reuse = (
                canonical,
                previous,
                PublishedHistoryScope.model_validate(previous.manifest.inputs.context),
            )
        return self._recipe(inventory, None, None)

    def _list_sources(
        self, *, dataset_id: str, source: str
    ) -> tuple[ProviderSnapshot, ...]:
        if self._inventory is None:
            return self._reader.list_snapshots(dataset_id=dataset_id, source=source)
        return tuple(self._inventory.get((dataset_id, source), ()))

    def etf_delisting_dates(self) -> dict[tuple[str, str], str]:
        """Use exit dates from a retained reference available at this freeze cutoff."""
        rows, snapshots = self._reader.etf_delistings(
            self._source, cutoff=self.frozen_at
        )
        for snapshot in snapshots:
            visible = replace(
                snapshot,
                observations=tuple(
                    t for t in snapshot.observations if t <= self.frozen_at
                ),
            )
            self._source_evidence(visible)["verified"] = True
        return {
            (ticker, listed.isoformat()): delisted.isoformat()
            for ticker, listed, delisted in rows.iter_rows()
        }

    def _recipe(
        self,
        candidates: tuple[ProviderSnapshot, ...],
        start: str | None,
        end: str | None,
    ) -> str:
        return hashlib.sha256(
            orjson.dumps(
                [
                    self._preparation_identity,
                    start,
                    end,
                    [
                        (asdict(s), s.snapshot_id in self._completed_ids)
                        for s in candidates
                    ],
                ],
                option=orjson.OPT_SORT_KEYS,
            )
        ).hexdigest()

    @classmethod
    def from_publication(
        cls, service: CanonicalDataService, bound: BoundPublication
    ) -> Self:
        """Open fixed canonical inputs without acquiring a source replay reader."""
        scope = PublishedHistoryScope.model_validate(bound.manifest.inputs.context)
        provider = cls(
            None, frozen_at=bound.manifest.inputs.source_cutoff, source=scope.source
        )
        provider._publication = (service, bound)
        provider._published_scope = scope
        provider._asset_class = scope.asset_class
        provider._ticker_ids = {
            ticker: InstrumentId(iid) for ticker, iid in scope.ticker_ids.items()
        }
        provider._benchmark_ids = {
            ticker: InstrumentId(iid) for ticker, iid in scope.benchmark_ids.items()
        }
        provider.members = scope.members
        provider.sample_pool = dict(scope.sample_pool)
        provider.instrument_ids = tuple(
            sorted({scope.ticker_ids[t] for t in scope.members})
        )
        provider.roster = cast(list[dict[str, object]], scope.roster)
        provider.membership_intervals = cast(
            list[dict[str, object]], scope.membership_intervals
        )
        provider.sources = cast(list[dict[str, object]], scope.sources)
        provider.status_coverage = dict(scope.status_coverage)
        observations = set(bound.manifest.inputs.source_observations)
        for issue in scope.paid_rights:
            if (
                scope.asset_class != "stock"
                or scope.ticker_ids.get(issue.source_ticker) != issue.instrument_id
                or not issue.verify_at(provider.frozen_at)
                or any(
                    notice.source_snapshot_id not in observations
                    for notice in issue.notices
                )
            ):
                raise AppBuilderError(f"unbound paid rights original: {issue.identity}")
        if len({issue.identity for issue in scope.paid_rights}) != len(
            scope.paid_rights
        ):
            raise AppBuilderError("duplicate paid rights issues in publication")
        provider.paid_rights = scope.paid_rights
        return provider

    @property
    def published_scope(self) -> PublishedHistoryScope:
        """Return the validated scope of the bound canonical publication."""
        if self._published_scope is None:
            raise AppBuilderError("canonical scope is not bound")
        return self._published_scope

    @property
    def source(self) -> str:
        """Source identity carried by the fixed publication."""
        return self._source

    @property
    def data_version_id(self) -> str | None:
        """Canonical publication identity recorded with every consuming run."""
        return (
            self._publication[1].version_id if self._publication is not None else None
        )

    def assert_usable(self) -> None:
        """Recheck the fixed publication at execution and completion boundaries."""
        if self._publication is None:
            raise AppBuilderError("canonical publication is not bound")
        service, bound = self._publication
        try:
            service.assert_usable(bound.version_id)
        except ValueError as exc:
            raise AppBuilderError(str(exc)) from exc

    def assert_published_through(self, end: str) -> None:
        """Require the bound release to cover the requested execution end."""
        if self._published_scope is None:
            raise AppBuilderError("canonical scope is not bound")
        through = self._published_scope.end
        if date.fromisoformat(end) > through:
            raise AppBuilderError(
                f"本次规范数据覆盖至 {through}。请求结束日为 {end}。"
                + "请调整日期范围或使用覆盖请求日期的新发布。"
            )

    def published_trading_window(self, start: str, end: str) -> tuple[str, str]:
        """Resolve calendar dates using the same fixed publication as execution."""
        try:
            calendar = self._load_publication(
                "calendar",
                CanonicalRead(
                    start=date.fromisoformat(start),
                    end=date.fromisoformat(end),
                    columns=("trade_date", "is_open"),
                ),
            )
            days: list[str] = open_trading_schedule(calendar, start, end)[
                "trade_date"
            ].to_list()
        except AppBuilderError as exc:
            raise AppBuilderError(f"区间 {start} 至 {end} 缺少开休市证据。") from exc
        if not days:
            raise AppBuilderError("所选区间没有开市交易日。")
        through = self.published_scope.end.isoformat()
        first_uncovered = next((day for day in days if day > through), None)
        if first_uncovered is not None:
            raise AppBuilderError(
                f"首个尚未覆盖的开市日为 {first_uncovered}。"
                + f"本次规范数据覆盖至 {through}。"
            )
        return days[0], days[-1]

    def delisting_valuation(
        self, account: AccountView, as_of: str
    ) -> DelistingValuation:
        """Reconcile retained delisted balances to the last bound execution marks."""
        if self._publication is None:
            raise AppBuilderError("delisting disclosure requires a bound publication")
        service, bound = self._publication
        scope = self.published_scope
        positions: dict[InstrumentId, RetainedDelistedPosition] = {}
        for row in scope.roster:
            iid = InstrumentId(int(str(row["instrument_id"])))
            position = account.positions.get(iid)
            if (
                iid in positions
                or position is None
                or position.quantity <= 0
                or not row.get("delist_date")
            ):
                continue
            exit_day = date.fromisoformat(str(row["delist_date"]))
            if str(exit_day) > as_of:
                continue
            prior = (
                service.read(
                    bound,
                    f"{scope.asset_class}_execution",
                    CanonicalRead(
                        end=exit_day - timedelta(days=1),
                        instrument_ids=(int(iid),),
                    ),
                )
                .sort("trade_date")
                .tail(1)
            )
            if prior.is_empty():
                raise AppBuilderError(
                    f"missing retained delisting mark: {iid} {exit_day}"
                )
            mark = prior.row(0, named=True)
            mark_day, close, source = (
                mark["trade_date"],
                mark["close"],
                mark["source_snapshot_id"],
            )
            quote_day = mark.get("valuation_date")
            if (
                not source
                or close is None
                or (
                    quote_day is None
                    and (mark.get("is_valuation_only") or mark.get("is_suspended"))
                )
                or not math.isclose(
                    position.market_value,
                    close * position.quantity,
                    rel_tol=0,
                    abs_tol=1e-7,
                )
            ):
                raise AppBuilderError(
                    f"retained delisting mark differs from account: {iid} {exit_day}"
                )
            positions[iid] = RetainedDelistedPosition(
                iid,
                str(row["source_ticker"]),
                str(exit_day),
                str(quote_day or mark_day),
                str(mark_day),
                position.quantity,
                close,
                position.market_value,
                source,
            )
        holdings = tuple(positions[iid] for iid in sorted(positions))
        retained = math.fsum(position.market_value for position in holdings)
        return DelistingValuation(as_of, holdings, retained, account.nav - retained)

    def resolve_benchmark(
        self, ticker: str | None, explicit_id: InstrumentId | None
    ) -> tuple[InstrumentId | None, str | None]:
        """Resolve only benchmark identities present in this exact publication."""
        if explicit_id is not None:
            for symbol, iid in self._benchmark_ids.items():
                if iid == explicit_id:
                    return iid, symbol
        elif ticker is None:
            return None, None
        elif ticker in self._benchmark_ids:
            return self._benchmark_ids[ticker], ticker
        raise AppBuilderError("benchmark not published; prepare data first")

    def publication(
        self,
        inputs: PublicationInputs,
        *,
        start: str,
        end: str,
        execution: pl.DataFrame | pl.LazyFrame | None,
    ) -> tuple[dict[str, CanonicalDataset], PublicationInputs]:
        """Describe prepared facts while their private staging remains available."""
        frames = self._publication_datasets(start, end, execution)
        end_notices = suspension_end_notices(
            self._ticker_ids,
            self.frozen_at,
            {
                sid
                for name in SUSPENSION_NOTICE_DATASETS.intersection(self._frames)
                for sid in issuer_notice_ids(self._frame_view(name))
            },
        )
        scope = PublishedHistoryScope(
            asset_class=cast(Literal["stock", "etf"], self._asset_class),
            source=self._source,
            start=date.fromisoformat(start),
            end=date.fromisoformat(end),
            execution_start=date.fromisoformat(self.execution_required_from or start),
            ticker_ids={ticker: int(iid) for ticker, iid in self._ticker_ids.items()},
            benchmark_ids={
                ticker: int(iid) for ticker, iid in self._benchmark_ids.items()
            },
            members=self.members,
            sample_pool=self.sample_pool,
            roster=cast(list[dict[str, JsonValue]], self.roster),
            membership_intervals=cast(
                list[dict[str, JsonValue]], self.membership_intervals
            ),
            sources=cast(
                list[dict[str, JsonValue]],
                sorted(self.sources, key=lambda row: str(row["snapshot_id"])),
            ),
            late_cash_claims=tuple(self.late_cash_claims),
            issuer_suspension_end_notices=end_notices,
            preparation_parts=self._preparation_parts,
            status_coverage=self.status_coverage,
            cash_dividends=self.cash_dividends,
            share_conversions=self.share_conversions,
            paid_rights=self.paid_rights,
        )
        if inputs.source_cutoff != self.frozen_at:
            raise AppBuilderError(
                "publication source cutoff differs from prepared inputs"
            )
        limitations = inputs.limitations
        if execution is not None:
            limitations += self._publication_limitations(execution)
        sources = set(inputs.source_observations)
        sources.update(str(row["snapshot_id"]) for row in self.sources)
        sources.update(ending for endings in end_notices.values() for ending in endings)
        for dataset in frames.values():
            sources.update(issuer_notice_ids(dataset.frame.lazy()))
        return frames, inputs.model_copy(
            update={
                "source_observations": tuple(sorted(sources)),
                "context": scope.model_dump(mode="json"),
                "limitations": limitations,
            }
        )

    def _publication_datasets(
        self,
        start: str,
        end: str,
        execution: pl.DataFrame | pl.LazyFrame | None,
    ) -> dict[str, CanonicalDataset]:
        if self._asset_class == "stock" and STOCK_FACTOR_VERSIONS not in self._frames:
            scope = {
                t: iid
                for t, iid in self._ticker_ids.items()
                if t not in self._benchmark_ids
            }
            self._frames[STOCK_FACTOR_VERSIONS] = self._prepare_source_frame(
                STOCK_FACTOR_VERSIONS, scope, start=start, end=end
            )
        execution_frames = {
            "stock_status",
            "stock_limit",
            "etf_limit",
            "etf_reference",
            "execution_gaps",
            "factor_precision_differences",
            "reconstructed_paid_rights",
        }
        if self._asset_class == "etf":
            execution_frames.add("warmup_suspensions")
        frames = {
            name: CanonicalDataset(
                frame=frame,
                source_publication_id=self._reused_datasets.get(name),
                date_column="knowledge_date"
                if name in {*_FINANCIAL_DATASETS, "industry_mapping"}
                else "effective_from"
                if name == "etf_reference"
                else "trade_date",
                key_columns=(
                    "instrument_id",
                    "industry_id",
                    "industry_date",
                    "knowledge_date",
                )
                if name == "industry_mapping"
                else (
                    "instrument_id",
                    *_financial_order(frame.collect_schema().names()),
                )
                if name in _FINANCIAL_DATASETS
                else ("instrument_id", "field", "effective_from")
                if name == "etf_reference"
                else ("instrument_id", "trade_date", "source_snapshot_id")
                if name == "valuation_metrics"
                else _STOCK_FACTOR_KEYS
                if name in {STOCK_FACTOR_VERSIONS, FUND_FACTOR_VERSIONS}
                else (
                    ("trade_date",)
                    if name == "calendar"
                    else ("instrument_id", "trade_date")
                ),
                time_semantics="calendar"
                if name == "calendar"
                else "execution"
                if name in execution_frames
                else "publication",
            )
            for name, frame in self._frames.items()
        }
        if execution is not None:
            frames[f"{self._asset_class}_execution"] = CanonicalDataset(
                frame=execution,
                date_column="trade_date",
                key_columns=("instrument_id", "trade_date"),
                time_semantics="execution",
            )
        return frames

    def _publication_limitations(
        self, execution: pl.DataFrame | pl.LazyFrame
    ) -> tuple[str, ...]:
        limitations: tuple[str, ...] = ()
        if STOCK_FACTOR_VERSIONS in self._frames:
            limitations += (
                "股票复权信号按决策前已完成且留存的因子版本计算。"
                + "缺少当时证据的证券日无法用于复权回看。",
            )
        if self.sample_pool.get("scope_exclusions"):
            limitations += (
                "本发布的纯 A 股范围排除九号公司 689009.SH 这 1 只存托凭证。"
                + "2020-10-29 上市。原始行情及成员依据保留。"
                + "来源为上交所 2020 年第 189 号存托凭证公告。详见 scope_exclusions。",
            )
        limitations += self._dividend_reference_limitations()
        limitations += _etf_limit_limitations(execution)
        if "issuer_quote_conflicts" in self._frames:
            limitations += (
                "与连续暂停上市公告冲突的报价已隔离。来源见 issuer_quote_conflicts。",
            )
        if "factor_precision_differences" in self._frames:
            limitations += (
                "普通历史回放按原始成交价和原份额处理已核验的小幅原生复权差异。"
                + "逐证券日的原值、分派与价格依据见 factor_precision_differences。",
            )
        if "execution_gaps" in self._frames:
            limitations += (
                "部分证券日缺少可信报价或估值。见 execution_gaps。"
                + "持仓缺价时保存最后可信净值。",
            )
        if "issuer_suspensions" in self._frames:
            limitations += (
                "部分停牌日采用当时已披露的发行人公告。报价缺失及供应商状态与公告的冲突"
                + "按证券和日期保存在 issuer_suspensions。"
                + "持仓估值另核原始报价、原生复权和公司行为。",
            )
        if "warmup_suspensions" in self._frames:
            limitations += (
                "部分预热日期按已留存的发行人停牌证据免查成交报价。"
                + "逐日依据见 warmup_suspensions。",
            )
        return limitations

    def _dividend_reference_limitations(self) -> tuple[str, ...]:
        limitations: tuple[str, ...] = ()
        if any(
            row.get("source") == "cninfo:issuer-disclosure"
            and row.get("dataset") == "dividend"
            and row.get("treatment") != "differential_exchange_reference"
            for row in self.sources
        ):
            limitations += (
                "部分重整转增只分配给管理人。普通股东按公告持股不变。"
                + "停牌参考价、原始报价锚及因子来源见 stock_execution。"
                + "公告原件摘要见 sources。",
            )
        if any(
            row.get("treatment") == "differential_exchange_reference"
            for row in self.sources
        ):
            limitations += (
                "差异化分派按发行人公告核对交易所摊薄参考价。"
                + "账户按实际持有人比例登记现金与股份。两套比例及来源见 sources。",
            )
        if "reconstructed_paid_rights" in self._frames:
            limitations += (
                "留存 Fuyao 纯配股事件可用于按放弃认购处理的回测估值。"
                + "参考前收及实际成交取原生行情。源数据未提供认购及上市时点。",
            )
        return limitations

    def _load_publication(
        self, dataset: str, query: CanonicalRead = CanonicalRead()
    ) -> pl.DataFrame:
        if self._publication is None:
            raise AppBuilderError("canonical publication is not bound")
        service, bound = self._publication
        try:
            return service.read(bound, dataset, query)
        except ValueError as exc:
            raise AppBuilderError(str(exc)) from exc

    def release(self) -> None:
        """删除本 run 的冻结 scratch 物化；幂等，纯内存冻结是 no-op。"""
        if self._scratch_root is not None:
            shutil.rmtree(self._scratch_root, ignore_errors=True)

    def _guard_freeze_memory(
        self, dataset: str, progress: str, rows_frozen: int
    ) -> None:
        """Fail closed at the RSS watermark before the OS terminates the worker."""
        peak = peak_rss_bytes()
        growth = peak - self._rss_baseline_bytes
        if growth <= self._rss_budget_bytes:
            return
        raise AppBuilderError(
            "freeze memory watermark exceeded before OS termination: "
            + f"dataset={dataset} progress={progress} rows_frozen={rows_frozen} "
            + f"rss_growth_gib={growth / 1024**3:.2f} "
            + f"rss_peak_gib={peak / 1024**3:.2f} "
            + f"budget_gib={self._rss_budget_bytes / 1024**3:.2f}"
        )

    def _frame_view(self, dataset: str) -> pl.LazyFrame:
        """Uniform lazy view over in-memory and parquet-backed frozen frames."""
        frame = self._frames.get(dataset)
        if frame is None:
            raise AppBuilderError(f"dataset not frozen: {dataset}")
        return frame.lazy() if isinstance(frame, pl.DataFrame) else frame

    def _frame_columns(self, dataset: str) -> list[str]:
        """Column names without the eager-schema resolution warning on lazy frames."""
        frame = self._frames[dataset]
        if isinstance(frame, pl.DataFrame):
            return frame.columns
        return frame.collect_schema().names()

    def _disclosure_scope(
        self, tickers: dict[str, InstrumentId]
    ) -> dict[str, InstrumentId]:
        included = set(tickers.values())
        scope = tickers.copy()
        for iid, code, _, _ in self.disclosure_code_periods:
            if iid in included and scope.setdefault(code, InstrumentId(iid)) != iid:
                raise AppBuilderError(
                    f"disclosure code {code} has multiple requested owners"
                )
        return scope

    def _disclosure_gap(self, day: str) -> pl.Expr:
        return (
            pl.any_horizontal(
                (pl.col("instrument_id") == iid)
                & pl.col(day)
                .cast(pl.Date)
                .is_between(date.fromisoformat(first), date.fromisoformat(last))
                for iid, first, last in self.disclosure_code_gaps
            )
            if self.disclosure_code_gaps
            else pl.lit(False)
        )

    def _check_disclosure_identity(self, frame: pl.DataFrame, dataset: str) -> None:
        if not self.disclosure_code_gaps or frame.is_empty():
            return
        unresolved = frame.filter(self._disclosure_gap("knowledge_date"))
        if unresolved.height:
            evidence = (
                unresolved.select(
                    "instrument_id",
                    "source_ticker",
                    "knowledge_date",
                    "source_snapshot_id",
                )
                .unique()
                .head(5)
                .write_json()
            )
            raise AppBuilderError(
                f"unresolved issuer identity for retained {dataset}: {evidence}"
            )

    def _disclosure_ticker(self, day: str) -> pl.Expr:
        """Select the dated disclosure code for actual renames."""
        disclosure_ticker = pl.col("source_ticker")
        if self.disclosure_code_periods:
            changed = {iid for iid, _, _, _ in self.disclosure_code_periods}
            disclosure_ticker = (
                pl.when(pl.col("instrument_id").is_in(changed))
                .then(None)
                .otherwise(disclosure_ticker)
            )
            for iid, code, first, last in self.disclosure_code_periods:
                within = (pl.col("instrument_id") == iid) & (
                    pl.col(day).cast(pl.Date) >= date.fromisoformat(first)
                )
                if last:
                    within = within & (
                        pl.col(day).cast(pl.Date) <= date.fromisoformat(last)
                    )
                disclosure_ticker = (
                    pl.when(within).then(pl.lit(code)).otherwise(disclosure_ticker)
                )
        return disclosure_ticker

    def freeze_cash_dividends(
        self, *, start: str, end: str, valuation_bars: pl.DataFrame | None = None
    ) -> None:
        """Pin implementation facts selected by the raw announcement date."""
        if self._published_scope is not None:
            self.cash_dividends = tuple(
                event
                for event in self._published_scope.cash_dividends
                if int(event.instrument_id) in self.instrument_ids
                and date.fromisoformat(start) <= event.ex_date
                and (
                    event.record_date <= date.fromisoformat(end)
                    or event.ex_date <= date.fromisoformat(end)
                )
            )
            return
        dataset = "etf_dividend" if self._asset_class == "etf" else "dividend"
        if not self._list_sources(dataset_id=dataset, source=self._source):
            raise AppBuilderError(f"missing retained {dataset} coverage")
        listed = {
            str(row["source_ticker"]): str(row["list_date"]) for row in self.roster
        }
        if any(not listed.get(ticker) for ticker in self.members):
            raise AppBuilderError("dividend coverage requires retained listing dates")
        # Announcements may precede the run by arbitrarily many sessions. Require
        # their complete declared history rather than inventing a lookback window.
        scope = self._disclosure_scope(
            {ticker: self._ticker_ids[ticker] for ticker in self.members}
        )
        listed.update(
            {
                code: first
                for _, code, first, _ in reversed(self.disclosure_code_periods)
            }
        )
        frame = self._freeze_dataset(
            dataset,
            scope,
            start=None,
            end=end,
            coverage_starts={ticker: listed[ticker] for ticker in scope},
        )
        if isinstance(frame, pl.LazyFrame):
            # 大池 dividend 帧落盘物化；分红事实行数有界，按查询整体收集。
            frame = frame.collect()
        if dataset == "dividend":
            frame = self._append_issuer_cash_dividends(
                frame, scope, date.fromisoformat(end)
            )
            self._check_disclosure_identity(frame, dataset)
            self._record_reference_notices(scope, date.fromisoformat(end))
        if dataset == "dividend" and "ex_dividend_date" in frame.columns:
            self._announced_ex_dates = (
                frame.filter(pl.col("knowledge_date") <= pl.col("ex_dividend_date"))
                .select("instrument_id", pl.col("ex_dividend_date").alias("trade_date"))
                .unique()
            )
        # 票 local-027：裁决后的 ex 回填/非持有人分配剔除先于 fail-closed 门；
        # 未裁决的缺 ex 行仍由门拦截（裁定清单在 config，证据随票）。
        # 票 local-030：同事件经济变体裁决（修订撤回/精度对/多笔合计）先
        # 剔除非 keep 变体，再走 ex 裁决与 fail-closed 门。
        try:
            frame = apply_dividend_amount_rulings(
                frame,
                self._dividend_amount_rulings,
                end=end,
                on_unverified_cash=partial(
                    self._record_dividend_conflict, end=date.fromisoformat(end)
                )
                if self.isolate_active_gaps
                else None,
            )
            frame = apply_dividend_distribution_rulings(frame, self._dividend_rulings)
            selected = implemented_cash_dividends(
                frame, start=start, end=end, valuation_bars=valuation_bars
            )
        except ValueError as exc:
            raise AppBuilderError(str(exc)) from exc
        # A dividend or share distribution whose ex event lands on/after the
        # roster's frozen exit fact is a contradiction between retained
        # sources, not a payable right; one whose record date precedes the
        # exit with a later pay date stays a real right and pays on schedule.
        self._reject_post_exit_events(
            (
                int(row["instrument_id"]),
                str(row["source_ticker"]),
                row["ex_dividend_date"],
                "dividend ex",
            )
            for row in selected.to_dicts()
        )
        try:
            etf = self._asset_class == "etf"
            self.cash_dividends = tuple(
                Distribution(
                    instrument_id=InstrumentId(row["instrument_id"]),
                    record_date=row["record_date"],
                    ex_date=row["ex_dividend_date"],
                    pay_date=row["pay_date"],
                    gross_per_share=row["gross_dividend_per_share"],
                    # ETF facts know implementation from max(ann, imp) upstream;
                    # stock events keep their established #759/#760 announcement
                    # semantics untouched.
                    # 票 local-029 裁决 A：无税务证据（NULL）的送转按无税假设
                    # 消费——公告日退回 implementation_date，应税所得 0。
                    announcement_date=max(
                        row["knowledge_date"], row["implementation_date"]
                    )
                    if etf
                    else (
                        max(
                            row["implementation_date"],
                            row["share_tax_knowledge_date"],
                        )
                        if row["stock_dividend_ratio"]
                        and row["share_tax_knowledge_date"]
                        else row["implementation_date"]
                    ),
                    asset_class="etf" if etf else "stock",
                    source_snapshot_id=row["source_snapshot_id"],
                    source_ticker=row["source_ticker"],
                    share_ratio=row["stock_dividend_ratio"],
                    listing_date=row["share_listing_date"]
                    if row["stock_dividend_ratio"]
                    else None,
                    taxable_share_income=row["taxable_share_income"] or 0
                    if row["stock_dividend_ratio"]
                    else 0,
                    share_tax_basis=row["share_tax_basis"] or ""
                    if row["stock_dividend_ratio"]
                    else "",
                )
                for row in selected.sort(
                    "instrument_id", "record_date", "source_snapshot_id"
                ).iter_rows(named=True)
            )
        except ValueError as exc:
            raise AppBuilderError(str(exc)) from exc

    def _append_issuer_cash_dividends(
        self, frame: pl.DataFrame, scope: dict[str, InstrumentId], end: date
    ) -> pl.DataFrame:
        """Publish verified issuer terms when the preceding source omits them."""
        supplements: list[dict[str, object]] = []
        for ref in ISSUER_CASH_DIVIDENDS:
            iid = scope.get(ref.source_ticker)
            if iid is None or ref.notice_date > end or ref.observed_at > self.frozen_at:
                continue
            existing = frame.filter(
                (pl.col("instrument_id") == iid)
                & (pl.col("report_date") == ref.report_date)
                & (pl.col("div_proc") == "实施")
            )
            matching = existing.filter(
                (pl.col("record_date") == ref.record_date)
                & (pl.col("ex_dividend_date") == ref.ex_date)
                & (pl.col("pay_date") == ref.pay_date)
                & (pl.col("gross_dividend_per_share") == ref.cash_per_share)
                & (pl.col("stock_dividend_ratio") == 0)
            )
            if matching.height != existing.height:
                raise AppBuilderError(
                    f"{ref.source_ticker}: issuer and provider cash terms conflict"
                )
            ref.verify_notice()
            self.sources.append(
                {
                    "snapshot_id": ref.source_snapshot_id,
                    "source": "cninfo:issuer-disclosure",
                    "dataset": "dividend",
                    "source_ticker": ref.source_ticker,
                    "treatment": "issuer_cash_implementation",
                    "notice_url": str(ref.notice_url),
                    "checksum": ref.notice_sha256,
                    "knowledge_date": ref.notice_date.isoformat(),
                    "observed_at": ref.observed_at.isoformat(),
                    "received_at": ref.observed_at.isoformat(),
                    "verified": True,
                }
            )
            if existing.is_empty():
                supplements.append(
                    {
                        "instrument_id": int(iid),
                        "source_ticker": ref.source_ticker,
                        "source_snapshot_id": ref.source_snapshot_id,
                        "div_proc": "实施",
                        "report_date": ref.report_date,
                        "knowledge_date": ref.notice_date,
                        "implementation_date": ref.notice_date,
                        "record_date": ref.record_date,
                        "ex_dividend_date": ref.ex_date,
                        "pay_date": ref.pay_date,
                        "gross_dividend_per_share": ref.cash_per_share,
                        "stock_dividend_ratio": 0.0,
                    }
                )
        return (
            pl.concat([frame, pl.DataFrame(supplements)], how="diagonal_relaxed")
            if supplements
            else frame
        )

    def _latest_config_snapshots(
        self, dataset_id: str
    ) -> dict[str, tuple[ProviderSnapshot, list[str]]]:
        """Per member, the latest config snapshot receipt at or before frozen_at."""
        candidates = [
            replace(
                s, observations=tuple(t for t in s.observations if t <= self.frozen_at)
            )
            for s in self._list_sources(dataset_id=dataset_id, source="config")
            if s.created_at <= self.frozen_at
        ]
        selected: dict[str, list[str]] = {}
        snapshots = {s.snapshot_id: s for s in candidates}
        for ticker in self.members:
            latest = max(
                (
                    s
                    for s in candidates
                    if not s.source_ticker_scope or ticker in s.source_ticker_scope
                ),
                key=lambda s: (observed_at(s), s.snapshot_id),
                default=None,
            )
            if latest is not None:
                selected.setdefault(latest.snapshot_id, []).append(ticker)
        return {
            identity: (snapshots[identity], tickers)
            for identity, tickers in selected.items()
        }

    def _declared_int(self, row: dict[str, object], key: str) -> int:
        """Optional declared integer column: absent → 0, non-integer → fail."""
        value = row.get(key)
        if value is None:
            return 0
        if type(value) is not int:
            raise AppBuilderError(
                f"etf_share_conversions retained payload has non-integer {key}: "
                + f"{value!r}"
            )
        return value

    def freeze_share_conversions(self, *, start: str, end: str) -> None:
        """
        Pin maintainer-declared conversions effective inside the run window.

        The declaration file is not a completeness claim: runs without any
        retained declaration snapshot simply see no conversions, and any real
        factor jump stays fail-closed in execution validation.
        """
        if self._published_scope is not None:
            self.share_conversions = tuple(
                event
                for event in self._published_scope.share_conversions
                if int(event.instrument_id) in self.instrument_ids
                and date.fromisoformat(start)
                <= event.effective_date
                <= date.fromisoformat(end)
            )
            return
        selected = self._latest_config_snapshots("etf_share_conversions")
        if not selected:
            self.share_conversions = ()
            return
        conversions: list[ShareConversion] = []
        for identity, (snapshot, tickers) in selected.items():
            frame = self._read_verified_snapshot(snapshot)
            # 留存载荷最低列集（票 local-003 的可选列缺省向后兼容）。
            required = set(ETF_SHARE_CONVERSION_RETAINED_REQUIRED_COLUMNS)
            if not required.issubset(frame.columns):
                raise AppBuilderError(
                    "etf_share_conversions retained payload lacks "
                    + str(sorted(required - set(frame.columns)))
                )
            frame = (
                frame.filter(pl.col("source_ticker").is_in(tickers))
                .with_columns(
                    pl.col("effective_date").cast(pl.String),
                    pl.col("announcement_date").cast(pl.String),
                    pl.col("ratio").cast(pl.Float64),
                )
                .filter(
                    pl.col("effective_date").is_between(pl.lit(start), pl.lit(end))
                    & pl.col("source_ticker").is_in(self._ticker_ids)
                )
            )
            for row in frame.to_dicts():
                try:
                    conversions.append(
                        ShareConversion(
                            instrument_id=self._ticker_ids[row["source_ticker"]],
                            effective_date=date.fromisoformat(
                                str(row["effective_date"])
                            ),
                            ratio=float(row["ratio"]),
                            announcement_date=date.fromisoformat(
                                str(row["announcement_date"])
                            ),
                            source_snapshot_id=identity,
                            source_ticker=str(row["source_ticker"]),
                            rounding_note=str(row["rounding_note"]),
                            # 票 local-003 可选声明字段：存量留存快照无这些
                            # 列时按缺省（0/无规则）构造，行为与旧声明一致；
                            # 声明文件写入侧 schema 钉 Int64/Utf8，非整数
                            # 值在此 fail-closed（与持久化边界强度对齐）。
                            factor_drift_quanta=self._declared_int(
                                row, "factor_drift_quanta"
                            ),
                            odd_lot_rounding=str(row.get("odd_lot_rounding") or ""),
                            odd_lot_remainder=str(row.get("odd_lot_remainder") or ""),
                        )
                    )
                except ValueError as exc:
                    raise AppBuilderError(str(exc)) from exc
        self._reject_post_exit_events(
            (
                int(conversion.instrument_id),
                conversion.source_ticker,
                conversion.effective_date,
                "share conversion",
            )
            for conversion in conversions
        )
        try:
            self.share_conversions = tuple(
                sorted(conversions, key=lambda c: c.identity)
            )
            validate_share_conversions(self.share_conversions)
        except ValueError as exc:
            raise AppBuilderError(str(exc)) from exc

    def freeze_etf_reference(self) -> pl.DataFrame:
        """Freeze dated declarations by receipt, not by the historical bar window."""
        if self._etf_reference is not None:
            return self._etf_reference
        if self._publication is not None:
            self._etf_reference = self._load_publication("etf_reference").filter(
                pl.col("instrument_id").is_in(self.instrument_ids)
            )
            return self._etf_reference
        selected = self._latest_config_snapshots("etf_reference")
        covered = {ticker for _, tickers in selected.values() for ticker in tickers}
        missing = set(self.members) - covered
        if missing:
            raise AppBuilderError(f"missing retained etf_reference: {sorted(missing)}")
        frames: list[pl.DataFrame] = []
        for identity, (snapshot, tickers) in selected.items():
            frame = self._read_verified_snapshot(snapshot)
            required = {
                "source_ticker",
                "field",
                "value",
                "unit",
                "effective_from",
                "effective_to",
                "basis",
            }
            if not required.issubset(frame.columns):
                raise AppBuilderError(
                    "etf_reference retained payload lacks "
                    + str(sorted(required - set(frame.columns)))
                )
            frame = frame.filter(pl.col("source_ticker").is_in(tickers))
            missing = set(tickers) - set(frame["source_ticker"])
            if missing:
                raise AppBuilderError(
                    f"latest etf_reference lacks declarations: {sorted(missing)}"
                )
            frames.append(
                frame.with_columns(
                    pl.col("source_ticker")
                    .replace_strict(
                        {ticker: int(self._ticker_ids[ticker]) for ticker in tickers},
                        return_dtype=pl.Int64,
                    )
                    .alias("instrument_id"),
                    pl.lit(identity).alias("source_snapshot_id"),
                )
            )
        self._etf_reference = _concat_retained(frames).with_columns(
            pl.col("effective_from").cast(pl.Date)
        )
        self._frames["etf_reference"] = self._etf_reference
        return self._etf_reference

    def freeze(self, request: HistoryFreezeRequest) -> None:
        """Prepare source facts explicitly or load a fixed canonical publication."""
        if set(self._frames) - {"calendar"}:
            raise AppBuilderError("historical inputs are already frozen")
        if not set(request.financial_datasets).issubset(_FINANCIAL_DATASETS):
            raise AppBuilderError("unsupported financial input dependency")
        if self._published_scope is not None:
            self._load_published_frames(request)
        else:
            self._freeze_source_frames(request)

    def validate_published_request(
        self, request: HistoryFreezeRequest, *, verify_financial_coverage: bool = True
    ) -> dict[str, InstrumentId]:
        """Validate the fixed publication window and inputs before loading."""
        if self._published_scope is None or self._publication is None:
            raise AppBuilderError("canonical scope is not bound")
        scope = self._published_scope
        self.assert_published_through(request.end)
        missing = self.missing_published_datasets(request)
        if missing:
            raise AppBuilderError(
                "规范数据缺少必需数据表: " + ", ".join(missing),
                details={"missing_datasets": missing},
            )
        if (
            self.execution_required_from is not None
            and date.fromisoformat(self.execution_required_from) < scope.execution_start
        ):
            first = date.fromisoformat(self.execution_required_from)
            last = min(
                scope.execution_start - timedelta(days=1),
                date.fromisoformat(request.end),
            )
            calendar = self._load_publication(
                "calendar",
                CanonicalRead(
                    start=first,
                    end=last,
                    columns=("trade_date", "is_open"),
                ),
            )
            if not open_trading_schedule(
                calendar, first.isoformat(), last.isoformat()
            ).is_empty():
                raise AppBuilderError(
                    "published execution checks do not cover requested start; "
                    + "prepare data first"
                )
        if (
            request.asset_class != scope.asset_class
            or date.fromisoformat(request.start) < scope.start
        ):
            raise AppBuilderError(
                "published data misses requested asset/window; prepare data first"
            )
        requested = {**request.ticker_ids, **(request.benchmark or {})}
        if any(
            scope.ticker_ids.get(ticker) != int(iid)
            for ticker, iid in requested.items()
        ):
            raise AppBuilderError(
                "published data does not cover requested identities; prepare data first"
            )
        if verify_financial_coverage and request.financial_decisions:
            service, bound = self._publication
            self._validate_financial_coverage(request, service, bound)
        return requested

    def _validate_financial_coverage(
        self,
        request: HistoryFreezeRequest,
        service: CanonicalDataService,
        bound: BoundPublication,
    ) -> None:
        """Prove a common eligible member has the required inputs at each decision."""
        decisions = tuple(sorted(request.financial_decisions))
        prefix_size = 1
        while prefix_size < len(decisions) and len(decisions) > _LONG_FINANCIAL_WINDOWS:
            # Grow the dated input prefix only after the preceding decisions qualify.
            prefix = decisions[:prefix_size]
            self._assess_financial_coverage(
                replace(request, end=prefix[-1], financial_decisions=prefix),
                service,
                bound,
            )
            prefix_size *= 4
        self._assess_financial_coverage(request, service, bound)

    def _assess_financial_coverage(
        self,
        request: HistoryFreezeRequest,
        service: CanonicalDataService,
        bound: BoundPublication,
    ) -> None:
        """Read the exact participation and financial rows for this decision prefix."""
        fields = request.financial_fields
        end = date.fromisoformat(request.end)
        ids = set(request.ticker_ids.values())
        frames = {
            name: service.scan_verified(
                bound, name, CanonicalRead(end=end, instrument_ids=tuple(sorted(ids)))
            ).collect()
            for name in request.financial_datasets
            if bound.manifest.datasets[name].files_for_window(None, end)
        }
        lag = timedelta(days=request.knowledge_lag_days)
        visible_by_day: list[
            tuple[str, date, set[int], list[str], dict[str, object]]
        ] = []
        self.financial_coverage.clear()
        for day in sorted(request.financial_decisions):
            cutoff = date.fromisoformat(day) - lag
            members = {
                int(str(row["instrument_id"]))
                for row in self.membership_intervals
                if str(row["effective_from"]) <= day
                and (row.get("effective_to") is None or str(row["effective_to"]) > day)
            } & ids
            evidence: dict[str, object] = {
                "decision_date": day,
                "knowledge_cutoff": cutoff.isoformat(),
                "candidate_count": len(members),
                "eligible_candidate_count": 0,
                "common_count": 0,
            }
            self.financial_coverage.append(evidence)
            # The engine skips decisions without any participating identities.
            if not members:
                continue
            common, reasons = _qualified_financial_members(
                request.financial_datasets, fields, frames, bound, members, cutoff
            )
            evidence["statement_qualification"] = reasons
            visible_by_day.append((day, cutoff, common, reasons, evidence))
        if not visible_by_day:
            return

        actual = self._financial_candidate_keys(request, service, bound)
        first_blocker = None
        for day, cutoff, ready, reasons, evidence in visible_by_day:
            candidates = actual.get(day, set())
            common_count = len(candidates & ready)
            evidence["eligible_candidate_count"] = len(candidates)
            evidence["common_count"] = common_count
            if not common_count and first_blocker is None:
                first_blocker = (
                    f"财务输入缺证, 决策日 {day}, 信息截止 {cutoff}。"
                    + f"可参与证券 {len(candidates)}, 财务共同覆盖 {common_count}。"
                    + "。".join(reasons)
                )
        if first_blocker is not None:
            raise AppBuilderError(first_blocker)

    def _financial_candidate_keys(
        self,
        request: HistoryFreezeRequest,
        service: CanonicalDataService,
        bound: BoundPublication,
    ) -> dict[str, set[int]]:
        """Use the engine's dated listing, quote warmup and halt selection rules."""
        ids = frozenset(request.ticker_ids.values())
        days = self.get_schedule(request.start, request.end)["trade_date"].to_list()
        query = CanonicalRead(
            start=date.fromisoformat(request.start),
            end=date.fromisoformat(request.end),
            instrument_ids=tuple(sorted(ids)),
        )
        daily = service.read(
            bound,
            f"{request.asset_class}_daily",
            replace(query, columns=("instrument_id", "trade_date", "knowledge_date")),
        )
        execution_query = replace(
            query, columns=("instrument_id", "trade_date", "volume", "is_suspended")
        )
        execution = service.read(
            bound, f"{request.asset_class}_execution", execution_query
        )
        datasets = self._published_datasets(request)
        if "factor_precision_differences" in datasets:
            execution = pl.concat(
                [
                    execution,
                    service.read(
                        bound, "factor_precision_differences", execution_query
                    ),
                ]
            )
        halts = (
            service.read(bound, "issuer_suspensions", query).select(
                "instrument_id",
                pl.col("trade_date").cast(pl.String),
                pl.col("knowledge_date").alias("halt_known_on"),
            )
            if "issuer_suspensions" in datasets
            else None
        )
        roster: list[dict[str, object]] = [
            dict(row) for row in self.roster if int(str(row["instrument_id"])) in ids
        ]
        ipo_scope = (
            frozenset(self.freeze_etf_reference()["instrument_id"])
            if request.asset_class == "etf"
            else frozenset(
                int(str(row["instrument_id"]))
                for row in roster
                if cash_stock_board(
                    str(row["asset_class"]), str(row["exchange"]), str(row["ticker"])
                )
            )
        )
        grid = daily_participation(
            roster,
            days,
            warmup_days=request.financial_lookback,
            knowledge_lag_days=request.knowledge_lag_days,
            ipo_covered_ids=ipo_scope,
        ).filter(pl.col("trade_date").is_in(request.financial_decisions))
        actual = apply_market_participation(
            grid,
            execution,
            daily,
            announced_halts=halts,
            knowledge_lag_days=request.knowledge_lag_days,
        ).filter(
            pl.col("factor_candidate")
            if request.rank_available
            else pl.col("status") == "eligible"
        )
        keys = execution.select("instrument_id", pl.col("trade_date").cast(pl.String))
        if request.rank_available and "execution_gaps" in self._published_datasets(
            request
        ):
            gaps = service.read(bound, "execution_gaps", query).filter(
                pl.col("execution_gap") != "unverified_price_limit"
            )
            # Realized execution gaps remain eligible for the earlier factor decision.
            keys = pl.concat(
                [
                    keys,
                    gaps.select("instrument_id", pl.col("trade_date").cast(pl.String)),
                ]
            )
        actual = actual.join(keys, on=["trade_date", "instrument_id"], how="semi")
        return {
            day: set(securities)
            for day, securities in actual.group_by("trade_date")
            .agg("instrument_id")
            .iter_rows()
        }

    def missing_published_datasets(
        self, request: HistoryFreezeRequest
    ) -> tuple[str, ...]:
        """Names required by the actual canonical history reader."""
        if self._publication is None:
            raise AppBuilderError("canonical scope is not bound")
        required = (
            "calendar",
            *self._published_datasets(request),
            *request.financial_datasets,
            *(("etf_reference",) if request.asset_class == "etf" else ()),
        )
        return tuple(
            sorted(set(required) - self._publication[1].manifest.datasets.keys())
        )

    def verify_published_readability(
        self,
        request: HistoryFreezeRequest,
        requested: dict[str, InstrumentId],
        *,
        stock_lookback: int = 0,
        knowledge_lag_days: int = 0,
    ) -> None:
        """Read the exact persisted bytes a dated preflight would consume."""
        if self._publication is None:
            raise AppBuilderError("canonical scope is not bound")
        service, bound = self._publication
        check_adjusted = (
            request.asset_class == "stock"
            and stock_lookback > 0
            and bool(self.decision_dates)
        )
        for dataset, query in self._published_reads(request, requested):
            if request.financial_decisions and dataset in _FINANCIAL_DATASETS:
                continue  # Already checked by the shared dated qualification.
            if check_adjusted and dataset in {"stock_daily", STOCK_FACTOR_VERSIONS}:
                self._frames[dataset] = service.scan_verified(bound, dataset, query)
                continue
            schema = service.verify_readable(bound, dataset, query)
            if dataset == f"{request.asset_class}_execution":
                self._validate_execution_schema(schema, request)
        if request.asset_class == "etf":
            service.verify_readable(bound, "etf_reference")
        if check_adjusted:
            self._verify_stock_adjustment_decisions(
                request, stock_lookback, knowledge_lag_days
            )

    def _verify_stock_adjustment_decisions(
        self, request: HistoryFreezeRequest, lookback: int, lag_days: int
    ) -> None:
        """Apply the normal adjusted-price reader to the requested decisions."""
        for day in self.decision_dates:
            active = {
                int(str(row["instrument_id"]))
                for row in self.membership_intervals
                if str(row["effective_from"]) <= day
                and (row.get("effective_to") is None or day < str(row["effective_to"]))
            }
            tickers = tuple(t for t, iid in request.ticker_ids.items() if iid in active)
            cutoff = date.fromisoformat(day) - timedelta(days=lag_days)
            end = (cutoff - timedelta(days=1)).isoformat()
            if not tickers or end < request.start:
                continue
            try:
                self.recent_bars(
                    BarQuery(
                        instruments=tickers,
                        start=request.start,
                        end=end,
                        adj="qfq",
                        asof=cutoff.isoformat(),
                    ),
                    lookback,
                )
            except AppBuilderError as exc:
                if not isinstance(exc.__cause__, AdjustmentFactorMissingError):
                    raise
                raise AppBuilderError(
                    f"决策日 {day} 缺少已核验股票复权因子。信息截止 {cutoff}。",
                    details={
                        "decision_date": day,
                        "knowledge_cutoff": cutoff.isoformat(),
                    },
                ) from exc

    def _published_reads(
        self, request: HistoryFreezeRequest, requested: dict[str, InstrumentId]
    ) -> tuple[tuple[str, CanonicalRead], ...]:
        # Disclosures can precede warmup; execution already contains proved anchors.
        return tuple(
            (
                dataset,
                CanonicalRead(
                    start=(
                        None
                        if dataset in {*_FINANCIAL_DATASETS, "industry_mapping"}
                        else date.fromisoformat(request.start)
                    ),
                    end=date.fromisoformat(request.end),
                    instrument_ids=(
                        tuple(sorted(int(iid) for iid in request.ticker_ids.values()))
                        if dataset in _FINANCIAL_DATASETS
                        else tuple(int(iid) for iid in requested.values())
                    ),
                ),
            )
            for dataset in self._published_datasets(request)
        )

    def _load_published_frames(self, request: HistoryFreezeRequest) -> None:
        """Materialize only this request's required canonical datasets."""
        if self._published_scope is None or self._publication is None:
            raise AppBuilderError("canonical scope is not bound")
        scope = self._published_scope
        requested = self.validate_published_request(request)
        self.members = tuple(request.ticker_ids)
        self.instrument_ids = tuple(int(iid) for iid in request.ticker_ids.values())
        self.late_cash_claims = [
            claim
            for claim in scope.late_cash_claims
            if claim.instrument_id in self.instrument_ids
            and request.start <= claim.visible_on.isoformat() <= request.end
        ]
        if self.late_cash_claims and not request.ordinary_replay:
            raise AppBuilderError("unverified cash terms after the registration close")
        market_cells = len(requested) * (
            (date.fromisoformat(request.end) - date.fromisoformat(request.start)).days
            + 1
        )
        service, bound = self._publication
        read = (
            service.scan_verified
            if market_cells > _SPILL_CELL_THRESHOLD
            else service.read
        )
        for dataset, query in self._published_reads(request, requested):
            try:
                reader = (
                    service.scan_verified
                    if request.financial_decisions and dataset in _FINANCIAL_DATASETS
                    else read
                )
                self._frames[dataset] = reader(bound, dataset, query)
            except ValueError as exc:
                raise AppBuilderError(str(exc)) from exc

        execution = self._frames[f"{request.asset_class}_execution"]
        self._validate_execution_schema(execution.collect_schema(), request)
        self._apply_ordinary_precision(request)
        if "reconstructed_paid_rights" in self._frames:
            self._apply_reconstructed_paid_rights(bound)

    @staticmethod
    def _validate_execution_schema(
        schema: pl.Schema, request: HistoryFreezeRequest
    ) -> None:
        required = {"limit_up", "limit_down", "is_suspended"}
        if request.ordinary_replay:
            required.update(
                (
                    *QUOTE_PRICE_COLUMNS,
                    "instrument_id",
                    "trade_date",
                    "volume",
                    "source_snapshot_id",
                )
            )
            if request.asset_class == "stock":
                # Dated rules require ST status; participation exposes valuation marks.
                required.update(("is_st", "is_valuation_only", "valuation_date"))
        missing = required.difference(schema)
        if missing:
            raise AppBuilderError(
                f"published execution lacks {sorted(missing)}; prepare data first"
            )

    def restored_benchmark_closes(
        self,
        instrument_id: InstrumentId,
        days: Sequence[str],
        *,
        allow_missing: bool = False,
    ) -> dict[str, float]:
        """Verify only the restored report dates against its original bound index."""
        if self._publication is None or not days:
            raise AppBuilderError(
                "restored benchmark requires a bound version and dates"
            )
        requested = sorted({date.fromisoformat(day) for day in days})
        frame = self._load_publication(
            "index_daily",
            CanonicalRead(
                start=requested[0],
                end=requested[-1],
                instrument_ids=(int(instrument_id),),
                columns=("trade_date", "close", "source_snapshot_id"),
            ),
        ).filter(pl.col("trade_date").is_in(requested))
        if (
            (not allow_missing and frame.height != len(requested))
            or frame["trade_date"].is_duplicated().any()
            or frame.filter(
                (pl.col("source_snapshot_id").str.strip_chars().fill_null("") == "")
                | pl.col("close").is_null()
                | ~pl.col("close").is_finite()
                | (pl.col("close") <= 0)
            ).height
        ):
            raise AppBuilderError("invalid restored benchmark price or lineage")
        return dict(
            frame.select(pl.col("trade_date").cast(pl.String), "close").iter_rows()
        )

    def published_execution_view(
        self, benchmark_ticker: str | None, start: str
    ) -> pl.LazyFrame:
        """Execution rows already bounded by the verified freeze request."""
        if self._publication is None:
            raise AppBuilderError("execution view requires a published data version")
        market = self._frame_view(f"{self._asset_class}_execution")
        if benchmark_ticker is None:
            return market
        benchmark = self._frame_view("index_daily").filter(
            (pl.col("instrument_id") == self._benchmark_ids[benchmark_ticker])
            & (pl.col("trade_date") >= date.fromisoformat(start))
        )
        return pl.concat([market, benchmark], how="diagonal_relaxed", parallel=False)

    def _apply_ordinary_precision(self, request: HistoryFreezeRequest) -> None:
        if "factor_precision_differences" not in self._frames:
            return
        resolved = self._frame_view("factor_precision_differences")
        window = resolved.filter(
            pl.col("trade_date")
            >= date.fromisoformat(self.execution_required_from or request.start)
        ).collect()
        self.precision_window_counts = {
            "security_days": window.height,
            "securities": window["instrument_id"].n_unique(),
            "price_limit_conflicts": window.height
            - window["execution_gap"].null_count(),
        }
        self._replace_missing_execution(resolved)

    def _replace_missing_execution(self, resolved: pl.LazyFrame) -> None:
        """Read a verified supplement only for the requesting replay."""
        strict = self._frame_view("stock_execution")
        self._frames["stock_execution"] = pl.concat(
            [
                strict,
                resolved.match_to_schema(
                    strict.collect_schema(),
                    missing_columns="insert",
                    extra_columns="ignore",
                ),
            ]
        )
        keys = ["instrument_id", "trade_date"]
        gaps = self._frame_view("execution_gaps")
        self._frames["execution_gaps"] = pl.concat(
            [
                gaps.join(resolved.select(keys), on=keys, how="anti"),
                resolved.filter(pl.col("execution_gap").is_not_null()).select(
                    *keys,
                    "source_ticker",
                    pl.lit(self._source).alias("source"),
                    "execution_gap",
                    pl.col("limit_source_snapshot_id").alias("source_snapshot_id"),
                ),
            ]
        )

    def _apply_reconstructed_paid_rights(self, bound: BoundPublication) -> None:
        resolved = self._frame_view("reconstructed_paid_rights")
        sources = {
            str(row["snapshot_id"])
            for row in self.sources
            if row.get("dataset") == "reconstructed_paid_rights"
            and row.get("verified") is True
        }.intersection(bound.manifest.inputs.source_observations)
        reported = resolved.select("rights_source_snapshot_id").unique().collect()
        if not set(reported["rights_source_snapshot_id"]).issubset(sources):
            raise AppBuilderError("unbound reconstructed paid rights source")
        self._replace_missing_execution(resolved)

    def _published_datasets(self, request: HistoryFreezeRequest) -> tuple[str, ...]:
        if self._publication is None:
            return ()
        datasets = self._publication[1].manifest.datasets
        names = ["execution_gaps", "issuer_suspensions"]
        if request.ordinary_replay:
            names.append("factor_precision_differences")
        if request.ordinary_replay and request.reconstruct_declined_rights:
            names.append("reconstructed_paid_rights")
        start, end = date.fromisoformat(request.start), date.fromisoformat(request.end)
        gaps = tuple(
            name
            for name in names
            if name in datasets and datasets[name].files_for_window(start, end)
        )
        # A published statement with only later disclosures supplies no as-of facts.
        # An absent dataset still fails at the canonical read boundary.
        financials = tuple(
            name
            for name in request.financial_datasets
            if not request.ordinary_replay
            or name not in datasets
            or datasets[name].files_for_window(None, end)
        )
        return (
            f"{request.asset_class}_daily",
            f"{request.asset_class}_execution",
            "fund_adj" if request.asset_class == "etf" else "adj_factor",
            *((STOCK_FACTOR_VERSIONS,) if request.asset_class == "stock" else ()),
            *gaps,
            *financials,
            *(("index_daily",) if request.benchmark else ()),
            *(("industry_mapping",) if request.include_classification else ()),
        )

    def announced_halts(self) -> pl.DataFrame | None:
        """Return the frozen decision-time halt evidence independently of valuation."""
        if "issuer_suspensions" not in self._frames:
            return None
        return (
            self._frame_view("issuer_suspensions")
            .select(
                "instrument_id",
                pl.col("trade_date").cast(pl.String),
                pl.col("knowledge_date").alias("halt_known_on"),
            )
            .collect()
        )

    def _freeze_source_frames(self, request: HistoryFreezeRequest) -> None:
        """Select source facts for an explicit preparation job."""
        if self._source != "tushare" or request.asset_class not in {"stock", "etf"}:
            raise AppBuilderError("unverified historical source/asset time semantics")
        self._asset_class = request.asset_class
        # Market observations may use vendor aliases. Disclosures follow the
        # security code effective on the announcement date.
        self._alias_tickers = frozenset(request.alias_ticker_ids or {})
        self._primary_tickers = frozenset(request.primary_tickers or ())
        market_scope = {**request.ticker_ids, **(request.alias_ticker_ids or {})}
        self.members = tuple(request.ticker_ids)
        self.instrument_ids = tuple(int(iid) for iid in request.ticker_ids.values())
        self._benchmark_ids = dict(request.benchmark or {})
        self._ticker_ids = {**market_scope, **self._benchmark_ids}
        factor_dataset = {
            "stock": "adj_factor",
            "etf": FUND_FACTOR_VERSIONS if request.charts_only else "fund_adj",
        }[request.asset_class]
        datasets = {
            f"{request.asset_class}_daily": market_scope,
            factor_dataset: market_scope,
            "calendar": {"": InstrumentId(0)},
        }
        if request.asset_class == "stock":
            datasets.update(stock_status=market_scope, stock_limit=market_scope)
        if request.benchmark:
            datasets["index_daily"] = request.benchmark
        if request.financial_datasets:
            datasets.update(
                dict.fromkeys(
                    request.financial_datasets,
                    self._disclosure_scope(request.ticker_ids),
                )
            )
        for dataset, scope in datasets.items():
            if dataset == "calendar" and dataset in self._frames:
                continue
            financial = dataset in {"income_statement", "balance_sheet"}
            self._frames[dataset] = self._prepare_source_frame(
                dataset,
                scope,
                start=None if financial else request.start,
                end=(request.calendar_end or request.end)
                if dataset == "calendar"
                else request.end,
            )
            # #765：股票多因子普通运行实际消费财务输入；运行范围内一份披露
            # 都冻不到属于缺证，必须显式阻断并走补证恢复（#751 机制），
            # 不得静默空帧变成全现金运行（缩池关闭目标）。
            # 财务数据集经 _merge_financial_payloads 恒为 eager 帧（无 spill 路径）。
            if financial and cast("pl.DataFrame", self._frames[dataset]).is_empty():
                raise AppBuilderError(
                    f"missing retained {dataset}: no disclosures frozen for "
                    + f"{sorted(scope)} ..{request.end}"
                )
        if request.include_classification:
            self._frames["industry_mapping"] = self._freeze_classification(request)
        self._freeze_execution_sources(request, market_scope)

    def _freeze_execution_sources(
        self, request: HistoryFreezeRequest, scope: dict[str, InstrumentId]
    ) -> None:
        if request.asset_class == "etf":
            self._freeze_etf_limits(request, scope)
        elif not request.charts_only:
            self._normalize_stock_quotes(request)
            self._freeze_suspension_anchors(request.start)

    def _freeze_etf_limits(
        self, request: HistoryFreezeRequest, scope: dict[str, InstrumentId]
    ) -> None:
        start = request.start
        if self._source == "tushare":
            # Earlier retained Tushare limits only preserve prices to the cent.
            start = max(start, "2023-06-16")
        if start > request.end or not self._dataset_candidates(
            "etf_limit", scope, start=start, end=request.end
        ):
            return
        limits = self._freeze_dataset(
            "etf_limit", scope, start=start, end=request.end, allow_empty=True
        )
        if isinstance(limits, pl.LazyFrame) or not limits.is_empty():
            self._frames["etf_limit"] = limits

    def _prepare_source_frame(
        self,
        dataset: str,
        scope: dict[str, InstrumentId],
        *,
        start: str | None,
        end: str,
    ) -> pl.DataFrame | pl.LazyFrame:
        # Stock quotes carry cross-year suspension anchors and independent status facts.
        factor_sources = {
            STOCK_FACTOR_VERSIONS: "adj_factor",
            FUND_FACTOR_VERSIONS: "fund_adj",
        }
        source_dataset = factor_sources.get(dataset, dataset)
        if dataset == "stock_daily" or (
            self._inventory is None and source_dataset == dataset
        ):
            return self._freeze_dataset(dataset, scope, start=start, end=end)
        candidates = self._dataset_candidates(
            source_dataset, scope, start=start, end=end
        )
        if not candidates and dataset not in factor_sources:
            return self._freeze_dataset(dataset, scope, start=start, end=end)
        if start is None or any(
            s.request_start[:4] != s.request_end[:4] for s in candidates
        ):
            # Disclosures and multi-year payloads must be merged or decoded together.
            frame = self._prepare_part(dataset, scope, candidates, start, end)
            if (
                start is not None
                and isinstance(frame, pl.DataFrame)
                and frame.is_empty()
            ):
                return _no_rows(dataset, start, end, False)
            return frame
        span = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
        year_dir = self._spill_directory(dataset, span * len(scope), "prepared-years")
        parts: list[pl.LazyFrame] = []
        for year in sorted({s.request_start[:4] for s in candidates}):
            frame = self._prepare_part(
                dataset,
                scope,
                tuple(s for s in candidates if s.request_start[:4] == year),
                max(start, year + "-01-01"),
                min(end, year + "-12-31"),
            )
            if isinstance(frame, pl.DataFrame) and frame.is_empty():
                continue
            parts.append(self._annual_view(frame, year_dir, year))
            del frame
        if not parts:
            return _no_rows(dataset, start, end, False)
        return _concat_retained(parts)

    @staticmethod
    def _annual_view(
        frame: pl.DataFrame | pl.LazyFrame, directory: Path | None, year: str
    ) -> pl.LazyFrame:
        """Release decoded annual inputs before preparing the following year."""
        if directory is None or isinstance(frame, pl.LazyFrame):
            return frame.lazy()
        path = directory / f"{year}.parquet"
        frame.write_parquet(path)
        return pl.scan_parquet(path)

    def _prepare_part(
        self,
        dataset: str,
        scope: dict[str, InstrumentId],
        candidates: tuple[ProviderSnapshot, ...],
        start: str | None,
        end: str,
    ) -> pl.DataFrame | pl.LazyFrame:
        key = f"{dataset}/{start}/{end}"
        recipe = self._recipe(candidates, start, end)
        completions = None
        if dataset in {STOCK_FACTOR_VERSIONS, FUND_FACTOR_VERSIONS}:
            completions = self._reader.completion_times(candidates, self.frozen_at)
            recipe = hashlib.sha256(
                orjson.dumps([recipe, completions], option=orjson.OPT_SORT_KEYS)
            ).hexdigest()
        if self._reuse is not None:
            service, bound, history = self._reuse
            prior = history.preparation_parts.get(key)
            if (
                prior is not None
                and prior.recipe == recipe
                and not (dataset == "income_statement" and self._income_disclosures)
                and not (
                    dataset in _FINANCIAL_DATASETS
                    and any(
                        '"source_report_type"' in (item.schema_fingerprint or "")
                        for item in candidates
                    )
                )
                and prior.native_schema
                == bound.manifest.datasets[dataset].schema_fingerprint
            ):
                previous = {str(row["snapshot_id"]): row for row in history.sources}
                known = {row["snapshot_id"] for row in self.sources}
                for identity in prior.sources:
                    if identity not in self._completed_ids:
                        raise AppBuilderError("reused source lacks complete evidence")
                    if identity not in known:
                        self.sources.append(dict(previous[identity]))
                self._preparation_parts[key] = prior
                self._reused_datasets[dataset] = bound.version_id
                return service.read(
                    bound,
                    dataset,
                    CanonicalRead(
                        start=date.fromisoformat(start) if start is not None else None,
                        end=date.fromisoformat(end),
                    ),
                )
        self._record_part = set()
        try:
            frame = (
                self._freeze_stock_factor_versions(
                    scope, candidates, completions, start, end, evidence_dataset=dataset
                )
                if completions is not None
                else self._freeze_dataset(
                    dataset,
                    scope,
                    start=start,
                    end=end,
                    spill_tag=f"preparation-{start}-{end}",
                    allow_empty=True,
                )
            )
            self._preparation_parts[key] = PreparedSourcePart(
                recipe=recipe,
                native_schema=schema_fingerprint(
                    pl.DataFrame(schema=frame.collect_schema())
                ),
                sources=tuple(sorted(self._record_part)),
            )
            return frame
        finally:
            self._record_part = None

    def _freeze_stock_factor_versions(
        self,
        scope: dict[str, InstrumentId],
        candidates: tuple[ProviderSnapshot, ...],
        completions: dict[str, datetime],
        start: str | None,
        end: str,
        *,
        evidence_dataset: str = STOCK_FACTOR_VERSIONS,
    ) -> pl.DataFrame:
        """Keep completed native values and omissions within their request scope."""
        keys = ("source_ticker", "trade_date")
        retained: dict[ProviderSnapshot, pl.DataFrame] = {}
        for snapshot in candidates:
            if snapshot.snapshot_id not in completions:
                continue
            if snapshot.payload_retained:
                frame = (
                    self._read_verified_snapshot(
                        snapshot, evidence_dataset=evidence_dataset
                    )
                    .select(
                        "source_ticker",
                        pl.col("trade_date", "knowledge_date").cast(pl.Date),
                        pl.col("adj_factor").cast(pl.Float64),
                    )
                    .filter(
                        pl.col("source_ticker").is_in(list(scope)),
                        self._stock_factor_window(snapshot),
                        pl.col("trade_date").is_between(
                            date.fromisoformat(start or snapshot.request_start),
                            date.fromisoformat(end),
                        ),
                    )
                )
            else:
                empty = attests_empty_provider_response(snapshot)
                if not empty and not snapshot.row_count:
                    continue
                if snapshot.snapshot_id != snapshot.expected_snapshot_id():
                    raise AppBuilderError("invalid stock factor window identity")
                self._source_evidence(snapshot, evidence_dataset=evidence_dataset)[
                    "verified"
                ] = empty
                if self._record_part is not None:
                    self._record_part.add(snapshot.snapshot_id)
                frame = pl.DataFrame(
                    schema={
                        "source_ticker": pl.String,
                        "trade_date": pl.Date,
                        "knowledge_date": pl.Date,
                        "adj_factor": pl.Float64,
                    }
                )
            retained[snapshot] = frame
        if not any(frame.height for frame in retained.values()):
            return pl.DataFrame()

        covered = pl.concat(
            [frame.select(keys) for frame in retained.values()]
        ).unique()
        by_day = covered.partition_by("trade_date", as_dict=True)
        empty_keys = covered.clear()
        mapping = {ticker: int(iid) for ticker, iid in scope.items()}
        versions: list[pl.DataFrame] = []
        for snapshot, native in retained.items():
            scope_keys = (
                by_day.get((date.fromisoformat(snapshot.request_start),), empty_keys)
                if snapshot.request_start == snapshot.request_end
                else covered
            )
            missing = scope_keys.filter(self._stock_factor_window(snapshot)).join(
                native, on=keys, how="anti"
            )
            if native.is_empty() and missing.is_empty():
                continue
            versions.append(
                self._stock_factor_versions_for_snapshot(
                    snapshot,
                    native,
                    missing,
                    mapping,
                    completions[snapshot.snapshot_id],
                )
            )
        return (
            pl.concat(versions)
            .sort("available_at", "source_snapshot_id")
            .unique(
                subset=[
                    *_STOCK_FACTOR_KEYS,
                    "knowledge_date",
                    "adj_factor",
                    "factor_present",
                ],
                keep="first",
            )
        )

    @staticmethod
    def _stock_factor_window(snapshot: ProviderSnapshot) -> pl.Expr:
        covered = pl.col("trade_date").is_between(
            date.fromisoformat(snapshot.request_start),
            date.fromisoformat(snapshot.request_end),
        )
        if snapshot.source_ticker_scope:
            covered &= pl.col("source_ticker").is_in(
                sorted(snapshot.source_ticker_scope)
            )
        return covered

    def _stock_factor_versions_for_snapshot(
        self,
        snapshot: ProviderSnapshot,
        native: pl.DataFrame,
        missing: pl.DataFrame,
        mapping: dict[str, int],
        completed_at: datetime,
    ) -> pl.DataFrame:
        observations = [
            moment.astimezone(UTC)
            for moment in (snapshot.observations or (snapshot.created_at,))
        ]
        receipts = pl.DataFrame(
            {
                "observed_at": observations,
                "available_at": [
                    max(completed_at, snapshot.created_at, moment).astimezone(UTC)
                    for moment in observations
                ],
            }
        )
        # A later covered request can remove a row even when it returned other rows.
        # A missing native ticker still leaves a qualified alternate code eligible.
        return (
            pl.concat(
                [
                    native.with_columns(pl.lit(True).alias("factor_present")),
                    missing.with_columns(
                        pl.lit(
                            snapshot.created_at.astimezone(
                                ZoneInfo("Asia/Shanghai")
                            ).date()
                        ).alias("knowledge_date"),
                        pl.lit(None, dtype=pl.Float64).alias("adj_factor"),
                        pl.lit(False).alias("factor_present"),
                    ),
                ]
            )
            .with_columns(
                pl.col("source_ticker")
                .replace_strict(mapping, return_dtype=pl.Int64)
                .alias("instrument_id"),
                pl.lit(snapshot.source).alias("source"),
                pl.lit(snapshot.snapshot_id).alias("source_snapshot_id"),
                (
                    self._source_code_priority() * 2
                    + int(not snapshot.source_ticker_scope)
                ).alias("priority"),
            )
            .join(receipts, how="cross")
        )

    def _normalize_stock_quotes(self, request: HistoryFreezeRequest) -> None:
        """Keep proved no-trade prints out of both history and anchor selection."""
        raw = self._frame_view("stock_daily")
        status = self._frame_view("stock_status")
        factors = self._frame_view("adj_factor") if self.isolate_active_gaps else None
        first, last = date.fromisoformat(request.start), date.fromisoformat(request.end)
        chunks = self._spill_directory(
            "stock_daily",
            ((last - first).days + 1) * len(request.ticker_ids),
            "cleaned-years",
        )
        years = (
            range(first.year, last.year + 1) if chunks is not None else (first.year,)
        )
        parts: list[pl.LazyFrame] = []
        notices: list[pl.DataFrame] = []
        for year in years:
            period = (
                pl.col("trade_date").is_between(date(year, 1, 1), date(year, 12, 31))
                if chunks is not None
                else pl.lit(True)
            )
            year_status = status.filter(period)
            try:
                quotes = stock_quote_history(raw.filter(period), year_status)
            except ValueError as exc:
                raise AppBuilderError(str(exc)) from exc
            conflicts = issuer_quote_conflicts(
                quotes, self._ticker_ids, frozen_at=self.frozen_at
            )
            if conflicts.height:
                keys = ["instrument_id", "trade_date"]
                notices.append(conflicts)
                quotes = quotes.join(conflicts.lazy().select(keys), on=keys, how="anti")
            if factors is not None and self.execution_required_from:
                quotes = self._clean_active_quotes(
                    quotes,
                    self.execution_required_from,
                    factors.filter(period),
                    year_status,
                )
            if chunks is not None:
                path = chunks / f"{year}.parquet"
                quotes.sink_parquet(path)
                parts.append(pl.scan_parquet(path))
            else:
                parts.append(quotes)
        if notices:
            self._record_issuer_halts(
                "issuer_quote_conflicts",
                pl.concat(notices).with_columns(
                    pl.concat_str(
                        pl.lit("cninfo:issuer-disclosure:sha256:"), "notice_sha256"
                    ).alias("source_snapshot_id")
                ),
            )
        cleaned = pl.concat(parts, parallel=False)
        if isinstance(self._frames["stock_daily"], pl.DataFrame) and chunks is None:
            self._frames["stock_daily"] = cleaned.collect()
        elif chunks is None and self._scratch_root is not None:
            path = self._scratch_root / "stock-quotes.parquet"
            cleaned.sink_parquet(path)
            self._frames["stock_daily"] = pl.scan_parquet(path)
        else:
            self._frames["stock_daily"] = cleaned

        disclosures = reviewed_issuer_halts(
            self._frame_view("calendar").filter(
                pl.col("trade_date").is_between(
                    date.fromisoformat(request.start), date.fromisoformat(request.end)
                )
            ),
            self._frame_view("stock_status"),
            self._frame_view("stock_daily"),
            self._ticker_ids,
            frozen_at=self.frozen_at,
        )
        if disclosures.height:
            self._record_issuer_halts("issuer_suspensions", disclosures)

    def _clean_active_quotes(
        self,
        quotes: pl.LazyFrame,
        start: str,
        factors: pl.LazyFrame,
        status: pl.LazyFrame,
    ) -> pl.LazyFrame:
        """Isolate invalid prints before selecting valuation anchors."""
        keys = ["instrument_id", "trade_date"]
        active = quotes.filter(pl.col("trade_date") >= date.fromisoformat(start))
        invalid = invalid_quote()
        factors = factors.filter(
            pl.col("adj_factor").is_finite(), pl.col("adj_factor") > 0
        ).select(keys)
        rejected = pl.concat(
            [
                active.filter(invalid).with_columns(
                    pl.lit("invalid_quote").alias("execution_gap")
                ),
                active.filter(~invalid)
                .join(factors, on=keys, how="anti")
                .with_columns(pl.lit("missing_quote_factor").alias("execution_gap")),
            ]
        ).collect()
        if rejected.is_empty():
            return quotes
        self._append_evidence("quarantined_quotes", rejected)
        # A verified halt with zero reported activity can still have a sound
        # valuation. An intraday suspension flag alone cannot explain a print
        # with positive volume, even when its price is invalid.
        no_trade = (
            rejected.filter((pl.col("volume") == 0) & (pl.col("amount") == 0))
            .lazy()
            .join(
                status.filter(
                    pl.col("is_suspended"),
                    pl.col("source_snapshot_id").str.strip_chars() != "",
                ).select(keys),
                on=keys,
                how="semi",
            )
            .select(keys)
            .collect()
        )
        for (reason,), group in (
            rejected.join(no_trade, on=keys, how="anti")
            .partition_by("execution_gap", as_dict=True)
            .items()
        ):
            self._record_execution_gaps(group, str(reason))
        return quotes.join(rejected.lazy().select(keys), on=keys, how="anti")

    def _freeze_classification(self, request: HistoryFreezeRequest) -> pl.DataFrame:
        """Keep first-level SW observations, including each known interval revision."""
        scope = {**request.ticker_ids, **(request.alias_ticker_ids or {})}
        candidates = self._dataset_candidates(
            "industry_mapping",
            scope,
            start=None,
            end=self.frozen_at.date().isoformat(),
        )
        frames: list[pl.DataFrame] = []
        keys = ["instrument_id", "industry_id", "industry_date", "knowledge_date"]
        required = {
            *keys,
            "effective_to",
            "industry_level",
            "classification_version",
            "source",
        }
        for snapshot in sorted(
            candidates, key=lambda item: (observed_at(item), item.snapshot_id)
        ):
            frame = self._read_verified_snapshot(snapshot)
            missing = required - set(frame.columns)
            if missing:
                raise AppBuilderError(
                    f"industry_mapping retained payload lacks {sorted(missing)}"
                )
            frame = (
                frame.with_columns(
                    pl.col("industry_date", "effective_to", "knowledge_date").cast(
                        pl.Date
                    ),
                )
                .filter(
                    (pl.col("industry_level") == 1)
                    & (pl.col("classification_version") == "SW2021")
                    & (pl.col("source") == "sw")
                    & pl.col("instrument_id").is_in(sorted(scope))
                    & (pl.col("knowledge_date") <= date.fromisoformat(request.end))
                )
                .with_columns(
                    pl.col("instrument_id").alias("source_ticker"),
                    pl.col("instrument_id").replace_strict(
                        {ticker: int(iid) for ticker, iid in scope.items()},
                        return_dtype=pl.Int64,
                    ),
                    pl.lit(snapshot.snapshot_id).alias("source_snapshot_id"),
                )
            )
            frames.append(frame)
        if not frames or not any(frame.height for frame in frames):
            raise AppBuilderError(
                "missing retained industry_mapping disclosures; prepare data first"
            )
        return (
            _concat_retained(frames)
            .unique(
                keys,
                keep="last",
                maintain_order=True,
            )
            .sort(keys)
        )

    def _freeze_suspension_anchors(self, start: str) -> None:
        """Retain a past quote for halts already in progress at the warmup start."""
        first_quotes = (
            self._frame_view("stock_daily")
            .group_by("instrument_id")
            .agg(pl.col("trade_date").min().alias("_first_quote"))
        )
        before_quote = (
            self._stock_execution_status()
            .select("instrument_id", "trade_date", "is_suspended", "source_snapshot_id")
            .filter(self._before_exit("stock"))
            .join(first_quotes, on="instrument_id", how="left")
            .filter(
                pl.col("_first_quote").is_null()
                | (pl.col("trade_date") < pl.col("_first_quote"))
            )
        )
        missing = (
            before_quote.filter(pl.col("is_suspended"))
            .select("instrument_id")
            .unique()
            .collect()
        )
        scope = self._anchor_scope(missing)
        if not scope:
            return
        candidates = [
            s
            for s in self._list_sources(dataset_id="stock_daily", source=self._source)
            if s.created_at <= self.frozen_at and s.request_start < start
        ]
        if not candidates:
            return
        earliest = min(s.request_start for s in candidates)
        end = (date.fromisoformat(start) - timedelta(days=1)).isoformat()
        span = 31
        original_scope_size = len(scope)
        while scope:
            first = max(
                earliest, (date.fromisoformat(start) - timedelta(days=span)).isoformat()
            )
            if any(
                s.request_end >= first
                and (
                    not s.source_ticker_scope
                    or s.source_ticker_scope.intersection(scope)
                )
                for s in candidates
            ):
                tag = f"anchor-{first}"
                # 票 local-041：中间空段不是错误——快照请求窗覆盖该段但行
                # 不在此（如 2014 留存边界前全市场无行）；跳过并继续向更早
                # 扩窗搜锚，主冻结的零行 fail-closed 语义不受影响。
                quotes = self._freeze_dataset(
                    "stock_daily",
                    scope,
                    start=first,
                    end=end,
                    spill_tag=tag,
                    allow_empty=True,
                )
                if isinstance(quotes, pl.LazyFrame) or quotes.height:
                    anchors = self._last_anchor_quotes(quotes.lazy(), first, end, tag)
                    if not anchors.is_empty():
                        self._append_stock_daily_anchors(anchors)
                    found = set(anchors["instrument_id"])
                    scope = {
                        ticker: iid for ticker, iid in scope.items() if iid not in found
                    }
                if self._scratch_root is not None:
                    # 锚点搜索轮的物化已收敛为帧，目录即时回收。
                    shutil.rmtree(self._scratch_root / tag, ignore_errors=True)
            if first == earliest:
                break
            span *= 2
        if len(scope) < original_scope_size:
            # Search only appends disjoint, pre-window anchors. Check the union once.
            self._frames["stock_daily"] = self._dedup_alias(
                self._frames["stock_daily"], "stock_daily"
            )

    def _anchor_scope(self, rows: pl.DataFrame) -> dict[str, InstrumentId]:
        """Read every frozen ticker of an instrument across historical code changes."""
        ids = set(rows["instrument_id"])
        return {ticker: iid for ticker, iid in self._ticker_ids.items() if iid in ids}

    def _last_anchor_quotes(
        self, quotes: pl.LazyFrame, start: str, end: str, tag: str
    ) -> pl.DataFrame:
        """Verify trailing pre-window placeholders before using an older trade."""
        conflicts = issuer_quote_conflicts(
            quotes, self._ticker_ids, frozen_at=self.frozen_at
        )
        if conflicts.height:
            keys = ["instrument_id", "trade_date"]
            quotes = quotes.join(conflicts.lazy().select(keys), on=keys, how="anti")
        ordered = quotes.sort("trade_date")
        latest = ordered.group_by("instrument_id").tail(1).collect()
        placeholder = stock_halt_placeholder(quotes)
        if placeholder is None:
            return latest
        scope = self._anchor_scope(latest.filter(placeholder))
        if not scope:
            return latest
        status = self._freeze_dataset(
            "stock_status", scope, start=start, end=end, spill_tag=tag, allow_empty=True
        )
        if not status.collect_schema():
            raise AppBuilderError(f"unconfirmed suspension anchor: {sorted(scope)}")
        try:
            selected = stock_quote_history(ordered, status.lazy())
            latest = (
                selected.sort("trade_date").group_by("instrument_id").tail(1).collect()
            )
        except ValueError as exc:
            raise AppBuilderError(str(exc)) from exc
        unresolved = latest.filter(placeholder)
        if unresolved.height:
            raise AppBuilderError(
                "unconfirmed suspension anchor: "
                + str(
                    unresolved.select("source_ticker", "trade_date").head(10).to_dicts()
                )
            )
        return latest

    def _append_stock_daily_anchors(self, anchors: pl.DataFrame) -> None:
        """Append suspension anchor rows to the frozen stock_daily frame."""
        current = self._frames["stock_daily"]
        if isinstance(current, pl.LazyFrame):
            if self._scratch_root is None:
                # 帧已 spill 而 scratch 根缺失属不变量破坏，fail closed。
                raise AppBuilderError(
                    "freeze scratch root required: appending suspension anchors "
                    + "to a spilled stock_daily frame"
                )
            self._guard_freeze_memory("stock_daily", "suspension anchors", 0)
            schema = self._spill_schema.get("stock_daily")
            anchors, resolved = _conform_frame_schema(anchors, schema)
            self._spill_schema["stock_daily"] = resolved
            parts = self._spill_parts.setdefault("stock_daily", [])
            path = (
                self._scratch_root
                / "main"
                / "stock_daily"
                / (f"part-{len(parts):05d}.parquet")
            )
            anchors.write_parquet(path)
            parts.append(path)
            self._frames["stock_daily"] = _concat_retained(
                [current, pl.scan_parquet(path)]
            )
        else:
            self._frames["stock_daily"] = _concat_retained([current, anchors])

    def prepare_calendar(self, *, start: str, end: str, warmup: int, lag: int) -> str:
        """Expand verified calendar coverage until the required sessions exist."""

        def prior_sessions(days: list[str]) -> list[str]:
            opening = next((day for day in days if day >= start), None)
            if opening is None:
                raise AppBuilderError(
                    "no open trading session in requested calendar window"
                )
            cutoff = (date.fromisoformat(opening) - timedelta(days=lag)).isoformat()
            return [day for day in days if day < cutoff]

        if self._published_scope is not None:
            self._frames["calendar"] = self._load_publication("calendar")
            frame = self._frames["calendar"]
            earliest = cast(date, frame["trade_date"].min()).isoformat()
            days = self.get_schedule(earliest, end)["trade_date"].to_list()
            prior = prior_sessions(days)
            if len(prior) < warmup:
                raise AppBuilderError(
                    "published calendar has insufficient warmup; prepare data first"
                )
            return prior[-warmup] if warmup else start
        candidates = [
            s
            for s in self._list_sources(dataset_id="calendar", source=self._source)
            if s.created_at <= self.frozen_at and s.request_start <= start
        ]
        if not candidates:
            raise AppBuilderError("missing retained calendar")
        earliest = min(s.request_start for s in candidates)
        span = max(31, warmup * 2 + lag)
        while True:
            first = max(
                earliest, (date.fromisoformat(start) - timedelta(days=span)).isoformat()
            )
            self._frames["calendar"] = self._freeze_dataset(
                "calendar",
                {"": InstrumentId(0)},
                start=first,
                end=end,
            )
            days = self.get_schedule(first, end)["trade_date"].to_list()
            prior = prior_sessions(days)
            if len(prior) >= warmup:
                return prior[-warmup] if warmup else start
            if first == earliest:
                raise AppBuilderError(
                    f"insufficient retained trading calendar: {len(prior)} < {warmup}"
                )
            span *= 2

    def _freeze_dataset(
        self,
        dataset: str,
        scope: dict[str, InstrumentId],
        *,
        start: str | None,
        end: str,
        coverage_starts: dict[str, str] | None = None,
        spill_tag: str = "main",
        allow_empty: bool = False,
    ) -> pl.DataFrame | pl.LazyFrame:
        """
        Resolve the pull-window grid to verified payload rows, chunk by members.

        票 local-002：grid 与 lineage 按标的分块（lineage 逐行独立，分块不
        改变解析结果），消除对整 selected 的逐快照全扫；超过落盘阈值的
        数据集把结果按快照序物化到 run scratch 目录并返回 lazy 句柄。
        ``spill_tag`` 隔离主冻结与停牌锚点搜索的临时物化目录。
        """
        date_column = _dataset_date_column(dataset)
        candidates = self._dataset_candidates(dataset, scope, start=start, end=end)
        if dataset == "income_statement" and self._income_disclosures:
            return self._merge_financial_payloads(dataset, candidates, scope, end)
        if not candidates:
            if date_column == "knowledge_date":
                return pl.DataFrame()
            raise AppBuilderError(
                f"missing retained {dataset}: {sorted(scope)} {start}..{end}"
            )
        if dataset in _FINANCIAL_DATASETS:
            return self._merge_financial_payloads(dataset, candidates, scope, end)
        first = date.fromisoformat(start or min(s.request_start for s in candidates))
        if coverage_starts is not None:
            first = min(first, date.fromisoformat(min(coverage_starts.values())))
        dates = pl.date_range(first, date.fromisoformat(end), eager=True)
        cells = len(dates) * len(scope)
        if coverage_starts is not None:
            # Bound interval endpoints and native rows before choosing RAM or scratch.
            edges = len(scope) * (
                2
                + 2
                * (len(self.disclosure_code_periods) + len(self.disclosure_code_gaps))
            )
            for snapshot in candidates:
                symbols = snapshot.source_ticker_scope
                edges += 2 * (
                    len(symbols.intersection(scope)) if symbols else len(scope)
                )
            cells = edges + sum(s.row_count for s in candidates)
        spill_dir = self._spill_directory(dataset, cells, spill_tag)
        started = time.monotonic()
        selection = self._resolve_lineage_chunks(
            dataset,
            dates,
            scope,
            candidates,
            coverage_starts=coverage_starts,
            end=end,
            spill_dir=spill_dir,
        )
        frame = self._materialize_payload_frames(
            dataset,
            scope,
            candidates,
            selection,
            window=(start, end),
            spill_dir=spill_dir,
            allow_empty=allow_empty,
        )
        logger.info(
            "freeze_done dataset={} rows_frozen={} parts_or_frames={} chunks={} "
            + "elapsed_s={:.1f} spill={}",
            dataset,
            selection.total_rows,
            frame.height
            if isinstance(frame, pl.DataFrame)
            else len(selection.selected_parts),
            selection.chunk_count,
            time.monotonic() - started,
            str(spill_dir is not None).lower(),
        )
        return frame

    def _financial_snapshot_observed(self, snapshot: ProviderSnapshot) -> bool:
        return (
            snapshot.dataset_id not in _FINANCIAL_DATASETS
            or not snapshot.observations
            or any(time <= self.frozen_at for time in snapshot.observations)
        )

    def _dataset_candidates(
        self,
        dataset: str,
        scope: dict[str, InstrumentId],
        *,
        start: str | None,
        end: str,
    ) -> tuple[ProviderSnapshot, ...]:
        """Retained snapshots observable at the freeze cutoff, window-intersecting."""
        return tuple(
            replace(
                s, observations=tuple(t for t in s.observations if t <= self.frozen_at)
            )
            for s in self._list_sources(dataset_id=dataset, source=self._source)
            if not s.ambiguous_dividend_day
            and not s.known_report_period_gaps
            and s.created_at <= self.frozen_at
            and self._financial_snapshot_observed(s)
            and s.request_start <= end
            and (start is None or s.request_end >= start)
            and (not s.source_ticker_scope or s.source_ticker_scope.intersection(scope))
        )

    def _disclosure_boundaries(
        self, coverage_starts: dict[str, str]
    ) -> dict[str, set[date]]:
        boundaries = {
            code: {date.fromisoformat(day)} for code, day in coverage_starts.items()
        }
        for iid, code, first, last in self.disclosure_code_periods:
            if code not in boundaries:
                continue
            boundaries[code].add(date.fromisoformat(first))
            if last:
                boundaries[code].add(date.fromisoformat(last) + timedelta(days=1))
            for owner, first_gap, last_gap in self.disclosure_code_gaps:
                if owner == iid:
                    boundaries[code].update(
                        (
                            date.fromisoformat(first_gap),
                            date.fromisoformat(last_gap) + timedelta(days=1),
                        )
                    )
        return boundaries

    def _resolve_lineage_chunks(
        self,
        dataset: str,
        dates: pl.Series,
        scope: dict[str, InstrumentId],
        candidates: tuple[ProviderSnapshot, ...],
        *,
        coverage_starts: dict[str, str] | None,
        end: str,
        spill_dir: Path | None,
    ) -> _LineageSelection:
        """Pass 1：分块解析 lineage，把每快照命中行分组（内存帧或落盘 part）。"""
        # 与活车道 ``_catalog_windows`` 的 consumable 语义对齐（票
        # local-002）：全部窗参与遮蔽解析，归属 payload 未留存快照的格子
        # 保持不可消费（不回落到被遮蔽的旧版本——那是 PIT 违例），由引
        # 擎消费侧 fail-closed；被消费的快照仍全过验证门。
        started = time.monotonic()
        consumable_ids = [
            snapshot.snapshot_id for snapshot in candidates if snapshot.payload_retained
        ]
        if dataset == "etf_limit":
            # An unfinished native revision still shadows older bounds. Leave its
            # prices absent so research can derive them and close can require proof.
            completed = (
                self._completed_ids
                if self._inventory is not None
                else self._reader.completed_ids(candidates, self.frozen_at)
            )
            consumable_ids = [
                identity for identity in consumable_ids if identity in completed
            ]
        chunks = _ticker_chunks(scope, len(dates))
        selection = _LineageSelection(chunk_count=len(chunks))
        boundaries = self._disclosure_boundaries(coverage_starts or {})
        for index, tickers in enumerate(chunks):
            self._guard_freeze_memory(
                dataset,
                f"lineage chunk {index + 1}/{len(chunks)}",
                selection.total_rows,
            )
            grid = (
                frozen_interval_grid(
                    tickers,
                    candidates,
                    source=self._source,
                    first=dates[0],
                    end=date.fromisoformat(end),
                    boundaries=boundaries,
                )
                if coverage_starts is not None
                else pl.DataFrame({"trade_date": dates})
                .join(pl.DataFrame({"source_ticker": list(tickers)}), how="cross")
                .with_columns(pl.lit(self._source).alias("source"))
            )
            if dataset == "dividend" and any(
                code in tickers for _, code, _, _ in self.disclosure_code_periods
            ):
                grid = grid.with_columns(
                    pl.col("source_ticker")
                    .replace_strict(scope, return_dtype=pl.Int64)
                    .alias("instrument_id")
                ).with_columns(self._disclosure_gap("trade_date").alias("_unmapped"))
                grid = grid.filter(
                    (pl.col("source_ticker") == self._disclosure_ticker("trade_date"))
                    | pl.col("_unmapped")
                )
            selected = resolve_frozen_snapshot_rows(grid, candidates)
            if (
                coverage_starts is not None
                and selected.filter(
                    (
                        (
                            pl.col("_unmapped")
                            if "_unmapped" in selected.columns
                            else pl.lit(False)
                        )
                        | (
                            pl.col("trade_date")
                            >= pl.col("source_ticker")
                            .replace_strict(coverage_starts)
                            .str.to_date()
                        )
                    )
                    & (
                        pl.col("source_snapshot_id").is_null()
                        | ~pl.col("source_snapshot_id").is_in(consumable_ids)
                    )
                ).height
            ):
                raise AppBuilderError(
                    f"incomplete retained {dataset} coverage: listing dates..{end}"
                )
            resolved = selected.filter(
                pl.col("source_snapshot_id").is_not_null()
                & pl.col("source_snapshot_id").is_in(consumable_ids)
            )
            columns = ["source_ticker", "trade_date", "source_snapshot_id"]
            if "_coverage_end" in resolved.columns:
                columns.append("_coverage_end")
            resolved = resolved.select(columns)
            selection.total_rows += resolved.height
            for (snapshot_id,), covered in resolved.partition_by(
                "source_snapshot_id", as_dict=True
            ).items():
                if spill_dir is not None:
                    # Pass 1：lineage 只依赖快照元数据；selected 行按快照分目
                    # 录落盘，pass 2 每快照只读一次自己的相交行。
                    target = spill_dir / "selected" / str(snapshot_id)
                    target.mkdir(parents=True, exist_ok=True)
                    path = target / f"chunk-{index:04d}.parquet"
                    covered.write_parquet(path)
                    selection.selected_parts.setdefault(str(snapshot_id), []).append(
                        path
                    )
                else:
                    selection.covered_frames.setdefault(str(snapshot_id), []).append(
                        covered
                    )
            logger.info(
                "freeze_progress dataset={} phase=lineage chunk={}/{} cells={} "
                + "covered_rows={} elapsed_s={:.1f} rss_peak_gib={:.2f} spill={}",
                dataset,
                index + 1,
                len(chunks),
                grid.height,
                resolved.height,
                time.monotonic() - started,
                peak_rss_bytes() / 1024**3,
                str(spill_dir is not None).lower(),
            )
        return selection

    def _materialize_payload_frames(
        self,
        dataset: str,
        scope: dict[str, InstrumentId],
        candidates: tuple[ProviderSnapshot, ...],
        selection: _LineageSelection,
        *,
        window: tuple[str | None, str],
        spill_dir: Path | None,
        allow_empty: bool = False,
    ) -> pl.DataFrame | pl.LazyFrame:
        """Pass 2：每快照只读一次已验证 payload，与命中行 join 出结果行。"""
        start, end = window
        date_column = _dataset_date_column(dataset)
        part_paths: list[Path] = []
        results: list[pl.DataFrame] = []
        schema: pl.Schema | None = self._spill_schema.get(dataset)
        for snapshot in candidates:
            if spill_dir is not None:
                parts = selection.selected_parts.get(snapshot.snapshot_id)
                if not parts:
                    continue
                self._guard_freeze_memory(
                    dataset,
                    f"payload {snapshot.snapshot_id[:12]}",
                    selection.total_rows,
                )
                try:
                    covered = pl.read_parquet(parts)
                except pl.exceptions.PolarsError as exc:
                    raise AppBuilderError(
                        "freeze spill selected-rows unreadable for "
                        + f"{snapshot.snapshot_id}: {exc}"
                    ) from exc
                frame = self._read_selected_snapshot(
                    snapshot, covered, scope, date_column
                )
                frame, schema = _conform_frame_schema(frame, schema)
                # 查询侧按 instrument+日期过滤是主消费形态，写出前排序让
                # parquet row-group 统计支持谓词剪枝（calendar 无标的列）。
                # 排序轴用本数据集的日期列——dividend 等申报史形态的日期轴
                # 是 knowledge_date，没有 trade_date（票 local-026c 首跑暴露）。
                frame = frame.sort(
                    ["instrument_id", date_column]
                    if "instrument_id" in frame.columns
                    else date_column
                )
                path = spill_dir / f"part-{len(part_paths):05d}.parquet"
                frame.write_parquet(path)
                part_paths.append(path)
            else:
                frames = selection.covered_frames.get(snapshot.snapshot_id)
                if not frames:
                    continue
                covered = frames[0] if len(frames) == 1 else pl.concat(frames)
                results.append(
                    self._read_selected_snapshot(snapshot, covered, scope, date_column)
                )

        if spill_dir is not None:
            # part_paths 非空 ⇔ 循环至少写出一个 part ⇔ schema 已固化非 None。
            if not part_paths or schema is None:
                return _no_rows(dataset, start, end, allow_empty)
            shutil.rmtree(spill_dir / "selected", ignore_errors=True)
            if spill_dir.parent.name == "main":
                self._spill_schema[dataset] = schema
                self._spill_parts.setdefault(dataset, []).extend(part_paths)
            return self._dedup_alias(pl.scan_parquet(part_paths), dataset)
        if not results:
            return _no_rows(dataset, start, end, allow_empty)
        return self._dedup_alias(_concat_retained(results), dataset)

    def _dedup_alias(
        self, frame: pl.DataFrame | pl.LazyFrame, dataset: str
    ) -> pl.DataFrame | pl.LazyFrame:
        """票 local-043 C2：同日旧码+现码双行时保留现码行（limit 双回形态）。"""
        names = (
            frame.columns
            if isinstance(frame, pl.DataFrame)
            else frame.collect_schema().names()
        )
        if (
            not self._alias_tickers
            or _dataset_date_column(dataset) != "trade_date"
            or "instrument_id" not in names
        ):
            return frame
        preference: list[pl.Expr] = []
        if dataset == "stock_daily":
            # Keep a real alias trade ahead of either code's no-trade placeholder.
            quotes = frame.lazy()
            placeholder = stock_halt_placeholder(quotes)
            if placeholder is not None:
                preference.append(placeholder)
                quotes = quotes.filter(~placeholder)
            if self.roster:
                self._reject_post_exit_quotes(quotes, asset_class="stock")
        # 对抗轴 F2：偏好序=primary 现码 > 成员码 > 别名旧码——起点早于
        # 迁码日时成员解析为旧码，去重仍须保留现码行。
        selected = frame.sort(
            "instrument_id", "trade_date", *preference, self._source_code_priority()
        ).unique(
            subset=["instrument_id", "trade_date"],
            keep="first",
            maintain_order=True,
        )
        if (
            dataset == "stock_status"
            and any(code.endswith(".BJ") for code in self._alias_tickers)
            and {
                "is_st",
                "st_type",
                "is_suspended",
                "suspend_timing",
                "list_status",
                "source_snapshot_id",
            }.issubset(names)
        ):
            merged = reconcile_bse_status_events(frame.lazy(), selected.lazy())
            return merged.collect() if isinstance(frame, pl.DataFrame) else merged
        return selected

    def _source_code_priority(self) -> pl.Expr:
        return (
            pl.when(pl.col("source_ticker").is_in(sorted(self._primary_tickers)))
            .then(pl.lit(0))
            .when(~pl.col("source_ticker").is_in(sorted(self._alias_tickers)))
            .then(pl.lit(1))
            .otherwise(pl.lit(2))
        )

    def _spill_directory(self, dataset: str, cells: int, spill_tag: str) -> Path | None:
        """Locate (or decline) the run-scoped scratch directory for one dataset."""
        if cells <= _SPILL_CELL_THRESHOLD:
            return None
        if self._scratch_root is None:
            raise AppBuilderError(
                f"freeze scratch root required: {dataset} grid of {cells} cells "
                + "exceeds the in-memory freeze envelope (ticket local-002)"
            )
        directory = self._scratch_root / spill_tag / dataset
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _merge_financial_payloads(
        self,
        dataset: str,
        candidates: tuple[ProviderSnapshot, ...],
        scope: dict[str, InstrumentId],
        end: str,
    ) -> pl.DataFrame:
        """Read report versions without backdating changed values."""
        disclosed = date.fromisoformat(end)
        frames: list[pl.DataFrame] = []
        for snapshot in candidates:
            if attests_empty_provider_response(snapshot):
                completed = (
                    self._completed_ids
                    if self._inventory is not None
                    else self._reader.completed_ids((snapshot,), self.frozen_at)
                )
                if snapshot.snapshot_id not in completed:
                    raise AppBuilderError(
                        f"{dataset} has unproved empty receipt: {snapshot.snapshot_id}"
                    )
                self._source_evidence(snapshot)["verified"] = True
                if self._record_part is not None:
                    self._record_part.add(snapshot.snapshot_id)
                continue
            observations = tuple(
                time
                for time in (snapshot.observations or (snapshot.created_at,))
                if time <= self.frozen_at
            )
            if not observations:
                continue
            frame = self._read_verified_snapshot(snapshot)
            missing = {"source_ticker", "knowledge_date", "report_date"} - set(
                frame.columns
            )
            if missing:
                raise AppBuilderError(
                    f"{dataset} retained payload lacks {sorted(missing)}"
                )
            frame = (
                frame.with_columns(
                    pl.col("knowledge_date").cast(pl.Date),
                    pl.col("report_date").cast(pl.Date),
                    pl.lit(snapshot.source).alias("source"),
                    pl.lit(snapshot.snapshot_id).alias("source_snapshot_id"),
                )
                .filter(
                    pl.col("source_ticker").is_in(sorted(scope))
                    & (pl.col("knowledge_date") <= pl.lit(disclosed))
                )
                .with_columns(
                    pl.col("source_ticker")
                    .replace_strict(
                        {ticker: int(iid) for ticker, iid in scope.items()},
                        return_dtype=pl.Int64,
                    )
                    .alias("instrument_id"),
                )
            )
            self._check_disclosure_identity(frame, dataset)
            frame = frame.filter(
                pl.col("source_ticker") == self._disclosure_ticker("knowledge_date")
            )
            frames.append(
                self._verify_statement_evidence(snapshot, frame)
                .with_columns(pl.lit(list(observations)).alias("_observed_at"))
                .explode("_observed_at")
            )
        verified = (
            self._issuer_income_frame(scope, disclosed)
            if dataset == "income_statement"
            else pl.DataFrame()
        )
        if not frames:
            if not verified.is_empty():
                return verified
            raise AppBuilderError(
                f"missing retained {dataset}: {sorted(scope)} ..{end}"
            )
        provider = resolve_financial_versions(_concat_retained(frames), disclosed)
        if verified.is_empty():
            return provider
        disclosure_key = ["instrument_id", "report_date", FINANCIAL_DISCLOSURE_COLUMN]
        # The issuer's reviewed consolidated statement controls that disclosure.
        # Tushare observations remain in the source ledger for audit and repair.
        observed = provider.join(
            verified.select(disclosure_key), on=disclosure_key, how="anti"
        )
        return _concat_retained([observed, verified])

    def _verify_statement_evidence(
        self, snapshot: ProviderSnapshot, frame: pl.DataFrame
    ) -> pl.DataFrame:
        if "source_report_type" not in frame.columns:
            return frame
        return verify_statement_publications(
            self._reader, snapshot, frame, cutoff=self.frozen_at
        )

    def _issuer_income_frame(
        self, scope: dict[str, InstrumentId], cutoff: date
    ) -> pl.DataFrame:
        """Apply only reviewed amounts from authenticated public statements."""
        rows: list[pl.DataFrame] = []
        recorded = {row["snapshot_id"] for row in self.sources}
        for item in self._income_disclosures:
            instrument_id = scope.get(item.source_ticker)
            available = item.notice_date + timedelta(days=1)
            if instrument_id is None or available > cutoff:
                continue
            identity = item.source_snapshot_id
            candidate = pl.DataFrame(
                [
                    {
                        "instrument_id": int(instrument_id),
                        "source_ticker": item.source_ticker,
                        "report_date": item.report_date,
                        "effective_from": available,
                        "effective_to": None,
                        "knowledge_date": item.notice_date,
                        FINANCIAL_DISCLOSURE_COLUMN: item.notice_date,
                        "source_snapshot_id": identity,
                        "source": "cninfo:issuer-disclosure",
                        **item.values,
                    }
                ]
            )
            self._check_disclosure_identity(candidate, "income_statement")
            if not candidate.filter(
                pl.col("source_ticker") == self._disclosure_ticker("knowledge_date")
            ).height:
                continue
            item.verify_notice()
            rows.append(
                candidate.with_columns(pl.lit(available).alias("knowledge_date"))
            )
            if identity not in recorded:
                self.sources.append(
                    {
                        "snapshot_id": identity,
                        "dataset": "income_statement",
                        "source": "cninfo:issuer-disclosure",
                        "source_ticker": item.source_ticker,
                        "checksum": item.notice_sha256,
                        "notice_url": str(item.notice_url),
                        "knowledge_date": available.isoformat(),
                        "received_at": item.observed_at.isoformat(),
                        "observed_at": item.observed_at.isoformat(),
                        "verified": True,
                    }
                )
                recorded.add(identity)
            if self._record_part is not None:
                self._record_part.add(identity)
        return pl.concat(rows) if rows else pl.DataFrame()

    def _read_selected_snapshot(
        self,
        snapshot: ProviderSnapshot,
        covered: pl.DataFrame,
        scope: dict[str, InstrumentId],
        date_column: str,
    ) -> pl.DataFrame:
        frame = self._read_verified_snapshot(snapshot)
        dataset = snapshot.dataset_id
        if date_column not in frame.columns:
            raise AppBuilderError(f"{dataset} retained payload lacks {date_column}")
        if dataset == "calendar":
            frame = frame.with_columns(pl.lit("").alias("source_ticker"))
        if "source_ticker" not in frame.columns:
            raise AppBuilderError(f"{dataset} retained payload lacks provider identity")
        frame = frame.with_columns(
            pl.col(date_column).cast(pl.Date).alias("_selection_date")
        )
        if "_coverage_end" in covered.columns:
            intervals = covered.select(
                "source_ticker",
                pl.col("trade_date").alias("_selection_date"),
                "_coverage_end",
                "source_snapshot_id",
            )
            frame = (
                frame.with_row_index("_payload_row")
                .sort("_selection_date")
                .join_asof(
                    intervals.sort("_selection_date"),
                    on="_selection_date",
                    by="source_ticker",
                    check_sortedness=False,
                )
                .filter(pl.col("_selection_date") <= pl.col("_coverage_end"))
                .sort("_payload_row")
                .drop("_payload_row", "_coverage_end")
            )
        else:
            frame = frame.join(
                covered.select(
                    "source_ticker",
                    pl.col("trade_date").alias("_selection_date"),
                    "source_snapshot_id",
                ),
                on=["source_ticker", "_selection_date"],
                how="inner",
                validate="m:1",
            )
        frame = frame.drop("_selection_date").with_columns(
            pl.lit(snapshot.source).alias("source")
        )
        if dataset != "calendar":
            frame = frame.with_columns(
                pl.col("source_ticker")
                .replace_strict(
                    {ticker: int(iid) for ticker, iid in scope.items()},
                    return_dtype=pl.Int64,
                )
                .alias("instrument_id"),
            )
            if "knowledge_date" in frame.columns:
                frame = frame.with_columns(pl.col("knowledge_date").cast(pl.Date))
            elif dataset not in {"stock_status", "stock_limit"}:
                raise AppBuilderError(
                    f"{dataset} retained payload lacks knowledge_date"
                )
            # Daily status/limits are realized execution facts only. Do not invent
            # a publication/receipt timestamp for provider rows that lack one.
        return etf_quote_history(frame) if dataset == "etf_daily" else frame

    def _source_evidence(
        self, snapshot: ProviderSnapshot, *, evidence_dataset: str | None = None
    ) -> dict[str, object]:
        evidence: dict[str, object] = {
            "dataset": evidence_dataset or snapshot.dataset_id,
            "source": snapshot.source,
            "snapshot_id": snapshot.snapshot_id,
            "checksum": snapshot.checksum,
            "request_start": snapshot.request_start,
            "request_end": snapshot.request_end,
            "received_at": snapshot.created_at.isoformat(),
            "observed_at": observed_at(snapshot).isoformat(),
            "rows": snapshot.row_count,
            "verified": False,
        }
        if write := canonical_write_identity(snapshot):
            evidence["canonical_checksum"] = write[0]
        previous = next(
            (
                item
                for item in self.sources
                if item["snapshot_id"] == snapshot.snapshot_id
            ),
            None,
        )
        if previous is None:
            self.sources.append(evidence)
            return evidence
        return previous

    def freeze_free_float_shares(
        self, ticker_ids: dict[str, InstrumentId], start: str, end: str
    ) -> None:
        """Keep each verified daily valuation revision with its receipt time."""
        scope = self._disclosure_scope(ticker_ids)
        frames: list[pl.DataFrame] = []
        for snapshot in self._list_sources(
            dataset_id="valuation_metrics", source=self._source
        ):
            if (
                snapshot.schema_version != "capital.valuation_metrics.v2"
                or snapshot.snapshot_id not in self._completed_ids
                or not snapshot.payload_retained
                or snapshot.request_end < start
                or snapshot.request_start > end
            ):
                continue
            frame = self._read_verified_snapshot(snapshot).filter(
                pl.col("source_ticker").is_in(list(scope))
                & pl.col("trade_date").is_between(
                    date.fromisoformat(start), date.fromisoformat(end)
                )
                & pl.col("free_float_shares").is_finite()
                & (pl.col("free_float_shares") > 0)
            )
            if frame.is_empty():
                continue
            # A long publication can name the same holding by its earlier code.
            # Use the source code in force on the valuation's own session.
            identified = frame.with_columns(
                pl.col("source_ticker")
                .replace_strict(scope, return_dtype=pl.Int64)
                .alias("instrument_id")
            ).filter(pl.col("source_ticker") == self._disclosure_ticker("trade_date"))
            if not identified.is_empty():
                frames.append(
                    identified.select(
                        "instrument_id",
                        "trade_date",
                        "knowledge_date",
                        "effective_from",
                        "effective_to",
                        "free_float_shares",
                        pl.lit(snapshot.created_at).alias("available_at"),
                        pl.lit(snapshot.snapshot_id).alias("source_snapshot_id"),
                    )
                )
        if not frames:
            raise AppBuilderError("no completed free-float valuation inputs")
        self._frames["valuation_metrics"] = pl.concat(frames)

    def _read_verified_snapshot(
        self, snapshot: ProviderSnapshot, *, evidence_dataset: str | None = None
    ) -> pl.DataFrame:
        """Share the completion/checksum gate and source record for retained inputs."""
        # Revision-only sources must not qualify the realized close dataset.
        evidence = self._source_evidence(snapshot, evidence_dataset=evidence_dataset)
        try:
            contents = self._reader.read(
                snapshot.snapshot_id, completed_before=self.frozen_at
            )
        except ValueError as exc:
            raise AppBuilderError(
                f"{snapshot.dataset_id} {snapshot.snapshot_id}: {exc}"
            ) from exc
        evidence["verified"] = True
        if self._record_part is not None:
            self._record_part.add(snapshot.snapshot_id)
        return contents.frame

    def require_quote_coverage(
        self, expected: pl.DataFrame, bars: pl.DataFrame, *, execution_start: str
    ) -> None:
        """Only warmup halts or dropped carried marks may lack a mark."""
        keys = ["instrument_id", "trade_date"]
        try:
            validate_quote_prices(bars)
        except ValueError as exc:
            raise AppBuilderError(str(exc)) from exc
        missing = expected.join(bars.select(keys), on=keys, how="anti")
        missing = self._verify_etf_non_trading_coverage(
            missing, expected, bars, execution_start=execution_start
        )
        if self._asset_class == "stock" and missing.height:
            halts = (
                self._frame_view("stock_status")
                .filter(
                    (pl.col("trade_date") < date.fromisoformat(execution_start))
                    & pl.col("is_suspended")
                    & pl.col("source_snapshot_id").is_not_null()
                    & (pl.col("source_snapshot_id").str.strip_chars() != "")
                )
                .select(keys)
            )
            missing = missing.lazy().join(halts, on=keys, how="anti").collect()
            disclosures = disclosed_warmup_suspensions(
                missing,
                self._frame_view("stock_status"),
                self._ticker_ids,
                execution_start=date.fromisoformat(execution_start),
                frozen_at=self.frozen_at,
            )
            if disclosures.height:
                missing = missing.join(disclosures.select(keys), on=keys, how="anti")
                self._record_issuer_halts("warmup_suspensions", disclosures)
            if missing.height and "issuer_suspensions" in self._frames:
                prior_disclosures = self._frame_view("issuer_suspensions").filter(
                    pl.col("trade_date") < date.fromisoformat(execution_start)
                )
                missing = (
                    missing.lazy()
                    .join(prior_disclosures.select(keys), on=keys, how="anti")
                    .collect()
                )
        if self.isolate_active_gaps and self.execution_required_from and missing.height:
            if "execution_gaps" in self._frames:
                # A carried mark dropped for lack of a native factor is an explained
                # absence on the seed session too: it never was an observed quote.
                # Any other reason before the window stays unexplained (local-099).
                dropped = (
                    self._frame_view("execution_gaps")
                    .filter(pl.col("execution_gap") == "missing_valuation_factor")
                    .select(keys)
                    .collect()
                )
                missing = missing.join(dropped, on=keys, how="anti")
            active = pl.col("trade_date") >= date.fromisoformat(
                self.execution_required_from
            )
            unresolved = missing.filter(active)
            if unresolved.height:
                self._record_execution_gaps(unresolved, "missing_quote")
            missing = missing.filter(~active)
            if missing.height and "execution_gaps" in self._frames:
                # Name the recorded reason when a required quote was dropped upstream.
                missing = missing.join(
                    self._frame_view("execution_gaps")
                    .select(*keys, "execution_gap")
                    .collect(),
                    on=keys,
                    how="left",
                )
        if missing.height:
            raise AppBuilderError(
                "canonical publication lacks required quotes: "
                + missing.head(5).write_json(),
                details={
                    "missing_quote_days": missing["trade_date"]
                    .unique()
                    .sort()
                    .cast(pl.String)
                    .to_list()
                },
            )

    def attach_etf_non_trading_valuations(
        self, expected: pl.DataFrame, bars: pl.DataFrame
    ) -> pl.DataFrame:
        """Fill execution coverage from verified prior quotes and dated evidence."""
        keys = ["instrument_id", "trade_date"]
        declared = self._etf_valuation_declarations(expected)
        if declared.is_empty():
            return bars
        self._reject_etf_valuation_conflicts(declared, bars)
        suspensions = self._etf_halt_sessions(declared.select(keys))
        if not suspensions.is_empty():
            conversions = suspensions.filter(
                pl.col("value") == ETF_SHARE_CONVERSION_SUSPENSION
            )
            if conversions.height:
                raise AppBuilderError(
                    "ETF settlement valuation requires a verified share conversion: "
                    + conversions.select(keys).head(5).write_json()
                )
            declared = declared.join(
                suspensions.select(keys).with_columns(
                    pl.lit(True).alias("is_suspended")
                ),
                on=keys,
                how="left",
                validate="1:1",
            )
        else:
            declared = declared.with_columns(pl.lit(False).alias("is_suspended"))
        factors = self._frame_view("fund_adj").select(
            *keys, "adj_factor", "knowledge_date", "source_snapshot_id"
        )
        target_factors = (
            factors.join(declared.select(keys).lazy(), on=keys, how="semi")
            .rename(
                {
                    "adj_factor": "_target_adj",
                    "source_snapshot_id": "_target_adj_source",
                    "knowledge_date": "_target_adj_known_on",
                }
            )
            .collect()
        )
        marks = (
            declared.join(target_factors, on=keys, how="left", validate="1:1")
            .sort("trade_date")
            .join_asof(
                bars.filter((pl.col("volume") > 0) & (pl.col("amount") > 0))
                .with_columns(pl.col("trade_date").alias("valuation_date"))
                .sort("trade_date"),
                on="trade_date",
                by="instrument_id",
                allow_exact_matches=False,
                check_sortedness=False,
            )
        )
        anchor_keys = ["instrument_id", "valuation_date"]
        anchor_factors = (
            factors.select(
                "instrument_id",
                pl.col("trade_date").alias("valuation_date"),
                pl.col("knowledge_date").alias("_anchor_adj_known_on"),
            )
            .join(marks.select(anchor_keys).lazy(), on=anchor_keys, how="semi")
            .collect()
        )
        marks = marks.join(anchor_factors, on=anchor_keys, how="left", validate="m:1")
        invalid = marks.filter(
            pl.col("valuation_date").is_null()
            | pl.col("knowledge_date").is_null()
            | (pl.col("knowledge_date") > pl.col("trade_date"))
            | pl.col("source_snapshot_id").is_null()
            | pl.col("_target_adj_source").is_null()
            | ~(pl.col("_target_adj_known_on") <= pl.col("trade_date")).fill_null(False)
            | ~(pl.col("_anchor_adj_known_on") <= pl.col("trade_date")).fill_null(False)
            | pl.col("_archived_close").ne_missing(pl.col("close"))
            | pl.col("_target_adj").ne_missing(pl.col("adj_factor"))
        )
        if invalid.height:
            raise AppBuilderError(
                "unverified ETF non-trading valuation: "
                + invalid.select(keys).head(5).write_json()
            )
        return pl.concat(
            [
                bars.join(declared.select(keys), on=keys, how="anti").with_columns(
                    pl.col("trade_date").alias("valuation_date"),
                    pl.lit(False).alias("is_valuation_only"),
                ),
                marks.with_columns(
                    *(
                        pl.col("close").alias(column)
                        for column in ("open", "high", "low", "pre_close")
                    ),
                    pl.lit(0.0).alias("volume"),
                    pl.lit(0.0).alias("amount"),
                    pl.lit(True).alias("is_valuation_only"),
                    pl.col("trade_date").alias("knowledge_date"),
                    pl.col("_target_adj_source").alias("adjustment_source_snapshot_id"),
                    pl.col("is_suspended").fill_null(False),
                    pl.lit(None, dtype=bars.schema.get("pct_change", pl.Float64)).alias(
                        "pct_change"
                    ),
                ).select(
                    *(column for column in bars.columns if column != "is_suspended"),
                    "valuation_date",
                    "is_valuation_only",
                    "valuation_source_snapshot_id",
                    "is_suspended",
                ),
            ],
            how="diagonal_relaxed",
        )

    def _etf_valuation_declarations(self, sessions: pl.DataFrame) -> pl.DataFrame:
        references = self._dated_etf_declarations(ETF_NON_TRADING_VALUATION)
        if references.is_empty():
            return pl.DataFrame()
        return sessions.join(
            references.select(
                "instrument_id",
                pl.col("effective_from").alias("trade_date"),
                pl.col("value").cast(pl.Float64).alias("_archived_close"),
                pl.col("source_snapshot_id").alias("valuation_source_snapshot_id"),
            ),
            on=["instrument_id", "trade_date"],
            how="inner",
            validate="1:1",
        )

    @staticmethod
    def _reject_etf_valuation_conflicts(
        declared: pl.DataFrame, bars: pl.DataFrame
    ) -> None:
        keys = ["instrument_id", "trade_date"]
        conflict = bars.join(declared, on=keys, how="inner", validate="1:1").filter(
            pl.any_horizontal(
                pl.col("volume").ne_missing(0),
                pl.col("amount").ne_missing(0),
                *(
                    pl.col(price).ne_missing(pl.col("_archived_close"))
                    for price in QUOTE_PRICE_COLUMNS
                ),
            )
        )
        if conflict.height:
            raise AppBuilderError(
                "retained quote contradicts ETF non-trading evidence: "
                + conflict.select(keys).head(5).write_json()
            )

    def verify_etf_valuation_actions(self, execution: pl.DataFrame) -> None:
        """Refuse a simple carried price across a dated distribution or conversion."""
        if "valuation_source_snapshot_id" not in execution.columns:
            return
        actions = (
            *((int(item.instrument_id), item.ex_date) for item in self.cash_dividends),
            *(
                (int(item.instrument_id), item.effective_date)
                for item in self.share_conversions
            ),
        )
        marks = execution.filter(pl.col("valuation_source_snapshot_id").is_not_null())
        for iid, anchor, day in marks.select(
            "instrument_id", "valuation_date", "trade_date"
        ).iter_rows():
            if any(
                instrument == iid and anchor < event <= day
                for instrument, event in actions
            ):
                raise AppBuilderError(
                    f"corporate action inside ETF valuation window: {iid} {day}"
                )

    def _dated_etf_declarations(self, field: str) -> pl.DataFrame:
        if self._asset_class != "etf" or self._etf_reference is None:
            return pl.DataFrame()
        declarations = self.freeze_etf_reference().filter(pl.col("field") == field)
        if declarations.is_empty() or "list_date" not in declarations.columns:
            return declarations.clear()
        listing_dates = {
            int(str(row["instrument_id"])): str(row["list_date"])
            for row in self.roster
            if row.get("list_date") is not None
        }
        return declarations.filter(
            pl.col("list_date")
            == pl.col("instrument_id").replace_strict(
                listing_dates, default=None, return_dtype=pl.String
            )
        )

    def _etf_halt_sessions(self, sessions: pl.DataFrame) -> pl.DataFrame:
        declarations = self._dated_etf_declarations("trading_restriction")
        if declarations.is_empty():
            return pl.DataFrame()
        declarations = declarations.filter(
            pl.col("value").is_in(ETF_SUSPENSION_DECLARATIONS),
            pl.col("unit") == "text",
        )
        return (
            sessions.join(declarations, on="instrument_id")
            .filter(
                pl.col("trade_date") >= pl.col("effective_from").cast(pl.Date),
                pl.col("trade_date") < pl.col("effective_to").cast(pl.Date),
            )
            .select(
                "instrument_id",
                "trade_date",
                "source_ticker",
                "basis",
                "source_snapshot_id",
                "value",
            )
        )

    def _verify_etf_non_trading_coverage(
        self,
        missing: pl.DataFrame,
        expected: pl.DataFrame,
        bars: pl.DataFrame,
        *,
        execution_start: str,
    ) -> pl.DataFrame:
        """Require verified execution marks and exempt proven warmup non-trades."""
        if self._asset_class != "etf":
            return missing
        keys = ["instrument_id", "trade_date"]
        start = date.fromisoformat(execution_start)
        warmup = self._etf_valuation_declarations(
            expected.filter(pl.col("trade_date") < start)
        )
        if warmup.height:
            self._reject_etf_valuation_conflicts(warmup, bars)
            missing = missing.join(warmup.select(keys), on=keys, how="anti")
        halts = self._etf_halt_sessions(expected)
        if halts.is_empty():
            return missing
        traded = bars.filter((pl.col("volume") > 0) | (pl.col("amount") > 0))
        conflicts = traded.join(halts.select(keys), on=keys, how="semi")
        if conflicts.height:
            raise AppBuilderError(
                "ETF quotes contradict a full-session suspension: "
                + conflicts.select(keys).head(5).write_json()
            )
        executing = halts.filter(pl.col("trade_date") >= start)
        if "valuation_source_snapshot_id" in bars.columns:
            checked_marks = bars.filter(
                pl.col("is_valuation_only"),
                pl.col("is_suspended"),
                pl.col("valuation_source_snapshot_id").is_not_null(),
            ).select(keys)
            executing = executing.join(checked_marks, on=keys, how="anti")
        if executing.height:
            raise AppBuilderError(
                "ETF execution requires a verified suspension valuation: "
                + executing.select(keys).head(5).write_json()
            )
        warmup_halts = halts.filter(pl.col("trade_date") < start)
        if warmup_halts.height:
            self._append_evidence("warmup_suspensions", warmup_halts.drop("value"))
        return missing.join(halts.select(keys), on=keys, how="anti")

    def _record_precision_differences(
        self, disputed: pl.DataFrame, rules: InMemoryRuleProvider
    ) -> None:
        """Pin the native inputs for ordinary factor precision accounting."""
        if self._announced_ex_dates is None:
            return
        keys = ["instrument_id", "trade_date"]
        live = (pl.col("volume") > 0) & (pl.col("amount") > 0)
        candidates = disputed.filter(
            pl.col("execution_gap") == "unverified_corporate_action",
            ~pl.col("is_suspended"),
            ~pl.col("is_valuation_only"),
            live,
        ).join(self._announced_ex_dates, on=keys, how="anti")
        if candidates.is_empty():
            return
        # A ruled implementation may supply an ex date absent from the raw row.
        implemented = {(int(e.instrument_id), e.ex_date) for e in self.cash_dividends}
        if implemented:
            candidates = candidates.join(
                pl.DataFrame(sorted(implemented), schema=keys, orient="row"),
                on=keys,
                how="anti",
            )
        sessions = (
            self._frame_view("calendar")
            .filter(pl.col("is_open"))
            .select("trade_date")
            .sort("trade_date")
            .with_columns(pl.col("trade_date").shift(1).alias("prior_session"))
        )
        members = pl.col("instrument_id").is_in(
            candidates["instrument_id"].unique().to_list()
        )
        factors = (
            self._frame_view("adj_factor")
            .filter(members)
            .select(
                "instrument_id",
                pl.col("trade_date").alias("prior_session"),
                pl.col("adj_factor").alias("prior_factor"),
                pl.col("source_snapshot_id").alias(
                    "previous_factor_source_snapshot_id"
                ),
            )
        )
        quotes = (
            self._frame_view("stock_daily")
            .filter(members, live)
            .select(
                "instrument_id",
                pl.col("trade_date").alias("previous_trade_date"),
                pl.col("close").alias("previous_trade_close"),
                pl.col("source_snapshot_id").alias("previous_quote_source_snapshot_id"),
            )
        )
        matched = (
            candidates.lazy()
            .join(sessions, on="trade_date")
            .join(factors, on=["instrument_id", "prior_session"], validate="m:1")
            .sort("trade_date")
            .join_asof(
                quotes.sort("previous_trade_date"),
                by="instrument_id",
                left_on="trade_date",
                right_on="previous_trade_date",
                strategy="backward",
                allow_exact_matches=False,
                check_sortedness=False,
            )
            .filter(
                pl.col("previous_trade_close") == pl.col("pre_close"),
                pl.col("prior_factor").is_finite(),
                pl.col("prior_factor") > 0,
            )
            .collect()
        )
        if matched.is_empty():
            return
        matched = matched.with_columns(
            self._disclosure_ticker("trade_date").alias("dividend_source_ticker")
        ).drop_nulls("dividend_source_ticker")
        if matched.is_empty():
            return
        coverage = self._dataset_candidates(
            "dividend",
            self._ticker_ids,
            start=str(matched["trade_date"].min()),
            end=str(matched["trade_date"].max()),
        )
        matched = matched.with_columns(
            resolve_frozen_snapshot_rows(
                matched.with_columns(
                    pl.lit(self._source).alias("source"),
                    pl.col("dividend_source_ticker").alias("source_ticker"),
                ),
                coverage,
            )["source_snapshot_id"].alias("dividend_source_snapshot_id")
        )
        verified = {
            dataset: [
                s["snapshot_id"]
                for s in self.sources
                if s["verified"] and s["dataset"] == dataset
            ]
            for dataset in (
                "stock_daily",
                "adj_factor",
                "dividend",
                "stock_status",
                "stock_limit",
            )
        }
        matched = matched.filter(
            pl.all_horizontal(
                pl.col(column).is_in(verified[dataset])
                for column, dataset in (
                    ("source_snapshot_id", "stock_daily"),
                    ("previous_quote_source_snapshot_id", "stock_daily"),
                    ("adjustment_source_snapshot_id", "adj_factor"),
                    ("previous_factor_source_snapshot_id", "adj_factor"),
                    ("dividend_source_snapshot_id", "dividend"),
                    ("status_source_snapshot_id", "stock_status"),
                    ("limit_source_snapshot_id", "stock_limit"),
                )
            )
        )
        resolved = historical_precision_bounds(matched, rules)
        if resolved.height:
            self._append_evidence(
                "factor_precision_differences",
                resolved.select(
                    [
                        name
                        for name in _PRECISION_EVIDENCE_COLUMNS
                        if name in resolved.columns
                    ]
                ),
            )

    def stock_distribution_references(
        self, ticker_ids: dict[str, InstrumentId], *, start: str, end: str
    ) -> dict[tuple[InstrumentId, str], tuple[float, float]]:
        """Use the issuer's exchange formula only for the matching ledger event."""
        issuer_ids = {row["snapshot_id"] for row in self.sources}
        references = {
            (event.instrument_id, event.ex_date.isoformat()): (ref.reference_cash, 0.0)
            for ref in ISSUER_CASH_DIVIDENDS
            if ref.source_snapshot_id in issuer_ids
            and ref.reference_cash < ref.cash_per_share
            for event in self.cash_dividends
            if event.instrument_id == ticker_ids.get(ref.source_ticker)
            and event.ex_date == ref.ex_date
            and event.gross_per_share == ref.cash_per_share
            and start <= event.ex_date.isoformat() <= end
        }
        for ref in DIFFERENTIAL_DISTRIBUTION_REFERENCES:
            iid = ticker_ids.get(ref.source_ticker)
            ex_date = ref.ex_date.isoformat()
            if (
                iid is None
                or not start <= ex_date <= end
                or ref.observed_at > self.frozen_at
            ):
                continue
            events = [
                event
                for event in self.cash_dividends
                if event.instrument_id == iid and event.ex_date == ref.ex_date
            ]
            if len(events) != 1:
                continue
            (event,) = events
            if not (
                event.asset_class == "stock"
                and event.source_ticker == ref.source_ticker
                and event.announcement_date == ref.notice_date
                and event.record_date == ref.record_date
                and event.listing_date == ref.listing_date
                and event.pay_date == ref.pay_date
                and event.gross_per_share == ref.cash_per_share
                and event.share_ratio == ref.share_ratio
            ):
                continue
            ref.verify_notice()
            references[iid, ex_date] = (ref.reference_cash, ref.reference_share_ratio)
            self.sources.append(
                {
                    "snapshot_id": ref.source_snapshot_id,
                    "source": "cninfo:issuer-disclosure",
                    "dataset": "dividend",
                    "source_ticker": ref.source_ticker,
                    "treatment": "differential_exchange_reference",
                    "ex_date": ex_date,
                    "record_date": str(ref.record_date),
                    "reference_cash": ref.reference_cash,
                    "reference_share_ratio": ref.reference_share_ratio,
                    "ordinary_holder_cash": ref.cash_per_share,
                    "ordinary_holder_share_ratio": ref.share_ratio,
                    "checksum": ref.notice_sha256,
                    "notice_url": str(ref.notice_url),
                    "knowledge_date": str(ref.notice_date),
                    "observed_at": ref.observed_at.isoformat(),
                    "received_at": ref.observed_at.isoformat(),
                    "verified": True,
                }
            )
        return references

    def restructuring_opening_references(
        self,
        ticker_ids: dict[str, InstrumentId],
        execution: pl.DataFrame,
        trading_days: Sequence[str],
    ) -> dict[tuple[InstrumentId, str], float]:
        """Keep the exchange opening reference tied to a real predecessor quote."""
        if not {"source_snapshot_id", "adjustment_source_snapshot_id"}.issubset(
            execution.columns
        ):
            return {}
        references: dict[tuple[InstrumentId, str], float] = {}
        for ruling in self._dividend_amount_rulings:
            terms = ruling.nonholder_distribution
            proof = terms.opening_reference if terms else None
            iid = ticker_ids.get(ruling.source_ticker)
            if proof is None or iid is None or proof.observed_at > self.frozen_at:
                continue
            if any(
                event.instrument_id == iid and event.ex_date == ruling.ex_date
                for event in self.cash_dividends
            ):
                continue
            ex_date = str(ruling.ex_date)
            previous = next(
                (
                    date.fromisoformat(day)
                    for day in reversed(trading_days)
                    if day < ex_date
                ),
                None,
            )
            if previous is None:
                continue
            pair = execution.filter(
                pl.col("instrument_id") == iid,
                pl.col("trade_date").is_in([previous, ruling.ex_date]),
            ).sort("trade_date")
            if pair["trade_date"].to_list() != [previous, ruling.ex_date]:
                continue
            prior = pair.row(0, named=True)
            current = pair.row(1, named=True)
            if (
                prior.get("valuation_date") != proof.anchor_date
                or prior.get("close") != proof.anchor_close
                or (
                    # A same-session notice corroborates the native opening reference.
                    proof.notice_date == ruling.ex_date
                    and (current.get("pre_close"), current.get("valuation_date"))
                    != (proof.reference_close, ruling.ex_date)
                )
                or not self._has_native_opening_inputs(pair, iid, proof.anchor_date)
            ):
                continue
            proof.verify_notice()
            references[iid, ex_date] = proof.reference_close
            self.sources.append(
                {
                    "snapshot_id": proof.source_snapshot_id,
                    "source": "cninfo:issuer-disclosure",
                    "dataset": "dividend",
                    "source_ticker": ruling.source_ticker,
                    "treatment": "restructuring_opening_reference",
                    "ex_date": ex_date,
                    "anchor_date": str(proof.anchor_date),
                    "anchor_close": proof.anchor_close,
                    "reference_close": proof.reference_close,
                    "checksum": proof.notice_sha256,
                    "notice_url": str(proof.notice_url),
                    "knowledge_date": str(proof.notice_date),
                    "observed_at": proof.observed_at.isoformat(),
                    "received_at": proof.observed_at.isoformat(),
                    "verified": True,
                }
            )
        return references

    def paid_rights_opening_references(
        self,
        ticker_ids: dict[str, InstrumentId],
        execution: pl.DataFrame,
        trading_days: Sequence[str],
    ) -> dict[tuple[InstrumentId, str], float]:
        """Bind offer terms and verify the opening reference against native quotes."""
        references: dict[tuple[InstrumentId, str], float] = {}
        if not trading_days:
            return references
        for issue in retained_paid_rights():
            iid = ticker_ids.get(issue.source_ticker)
            day = str(issue.ex_date)
            if (
                iid is None
                or iid != issue.instrument_id
                or trading_days[-1] < str(issue.record_date)
                or trading_days[0] > str(issue.sellable_on)
            ):
                continue
            if not issue.verify_at(self.frozen_at):
                if issue.offer.observed_at <= self.frozen_at:
                    raise AppBuilderError(
                        f"incomplete paid rights originals: {issue.identity}"
                    )
                continue
            self._record_paid_rights(issue)
            if issue.suspension_reference is not None or day not in trading_days:
                continue
            index = trading_days.index(day)
            if (
                index > 0
                and (
                    reference := self._matching_paid_rights_reference(
                        issue,
                        iid,
                        execution,
                        date.fromisoformat(trading_days[index - 1]),
                    )
                )
                is not None
            ):
                references[iid, day] = reference
        return references

    def _matching_paid_rights_reference(
        self,
        issue: PaidRightsIssue,
        iid: InstrumentId,
        execution: pl.DataFrame,
        previous: date,
    ) -> float | None:
        if not {"source_snapshot_id", "adjustment_source_snapshot_id"}.issubset(
            execution.columns
        ) or any(
            event.instrument_id == iid and event.ex_date == issue.ex_date
            for event in self.cash_dividends
        ):
            return None
        pair = execution.filter(
            pl.col("instrument_id") == iid,
            pl.col("trade_date").is_in([previous, issue.ex_date]),
        ).sort("trade_date")
        if pair["trade_date"].to_list() != [previous, issue.ex_date]:
            return None
        prior = pair.row(0, named=True)
        anchor = prior.get("valuation_date") or previous
        close = prior.get("close")
        if (
            not isinstance(close, float | int)
            or not 0 < close < float("inf")
            or not self._has_native_opening_inputs(pair, iid, anchor)
        ):
            return None
        reference = float(issue.reference_price(close))
        return reference if pair["pre_close"][1] == reference else None

    def reconstructed_paid_rights_references(
        self,
        ticker_ids: dict[str, InstrumentId],
        execution: pl.DataFrame,
        trading_days: Sequence[str],
        existing: Collection[tuple[InstrumentId, str]],
    ) -> dict[tuple[InstrumentId, str], float]:
        """Qualify native quotes using retained paid-rights events."""
        snapshot = self.paid_rights_snapshot
        if (
            snapshot is None
            or snapshot.observed_at.utcoffset() is None
            or snapshot.observed_at > self.frozen_at
            or self.execution_required_from is None
            or not {"source_snapshot_id", "adjustment_source_snapshot_id"}.issubset(
                execution.columns
            )
        ):
            return {}
        previous_days = {
            date.fromisoformat(day): date.fromisoformat(previous)
            for previous, day in pairwise(trading_days)
        }
        known = set(existing).union(
            (InstrumentId(issue.instrument_id), issue.ex_date.isoformat())
            for issue in self.paid_rights
        )
        owners = self._rights_ticker_owners(ticker_ids)
        events = (
            snapshot.events.filter(
                pl.col("ticker").is_in(list(owners)),
                pl.col("trade_date")
                >= date.fromisoformat(self.execution_required_from),
                pl.col("trade_date")
                <= snapshot.observed_at.astimezone(ZoneInfo("Asia/Shanghai")).date(),
            )
            .filter(pl.len().over("ticker", "trade_date") == 1)
            .filter(
                pl.col("dividend_per_share").fill_null(0.0) == 0,
                pl.col("per_share_bonus").fill_null(0.0) == 0,
                pl.col("allotment_ratio").is_finite() & (pl.col("allotment_ratio") > 0),
                pl.col("allotment_price").is_finite() & (pl.col("allotment_price") > 0),
            )
            .select("ticker", "trade_date", "allotment_ratio", "allotment_price")
        )
        references: dict[tuple[InstrumentId, str], float] = {}
        for ticker, day, ratio, price in events.iter_rows():
            code_day = day.isoformat()
            active = [
                iid
                for iid in owners[ticker]
                if self._has_dated_rights_ticker(iid, ticker, code_day)
            ]
            if len(active) != 1:
                continue
            (iid,) = active
            key = iid, code_day
            previous = previous_days.get(day)
            if previous is None or key in known:
                continue
            pair = execution.filter(
                pl.col("instrument_id") == iid,
                pl.col("trade_date").is_in([previous, day]),
            ).sort("trade_date")
            if pair["trade_date"].to_list() != [previous, day]:
                continue
            prior, current = pair.iter_rows(named=True)
            anchor = prior.get("valuation_date") or previous
            close, reference = prior["close"], current["pre_close"]
            if (
                current.get("is_suspended") is False
                and current.get("is_valuation_only") is False
                and current.get("source_ticker") == ticker
                # Native daily prices retain their next-day signal visibility.
                and current.get("knowledge_date") in (day, day + timedelta(days=1))
                and (prior["adj_factor"] != current["adj_factor"])
                and isinstance(close, (float, int))
                and isinstance(reference, (float, int))
                and matches_paid_rights_quote(close, reference, price, ratio)
                and self._has_native_opening_inputs(pair, iid, anchor)
            ):
                references[key] = reference
        return references

    def _rights_ticker_owners(
        self, ticker_ids: dict[str, InstrumentId]
    ) -> dict[str, set[InstrumentId]]:
        owners = {ticker: {iid} for ticker, iid in ticker_ids.items()}
        scoped = set(ticker_ids.values())
        for instrument, ticker, _, _ in self.disclosure_code_periods:
            iid = InstrumentId(instrument)
            if iid in scoped:
                owners.setdefault(ticker, set()).add(iid)
        return owners

    def _has_dated_rights_ticker(
        self, iid: InstrumentId, ticker: str, day: str
    ) -> bool:
        """Retain the original disclosure code for securities with aliases."""
        if any(
            owner == iid and first <= day <= last
            for owner, first, last in self.disclosure_code_gaps
        ):
            return False
        periods = [row for row in self.disclosure_code_periods if row[0] == iid]
        return not periods or [
            code
            for _, code, first, last in periods
            if first <= day and (last is None or day <= last)
        ] == [ticker]

    def retain_reconstructed_paid_rights(
        self,
        verified: pl.DataFrame,
        references: Collection[tuple[InstrumentId, str]],
    ) -> None:
        """Preserve only qualified quotes for otherwise unchanged strict gaps."""
        snapshot = self.paid_rights_snapshot
        if snapshot is None or "execution_gaps" not in self._frames:
            return
        keys = ["instrument_id", "trade_date"]
        selected = pl.DataFrame(
            [(iid, date.fromisoformat(day)) for iid, day in references],
            schema={"instrument_id": pl.Int64, "trade_date": pl.Date},
            orient="row",
        )
        quotes = verified.join(selected, on=keys, how="semi")
        if "execution_gap" in quotes.columns:
            quotes = quotes.filter(pl.col("execution_gap").is_null())
        gaps = (
            self._frame_view("execution_gaps")
            .filter(pl.col("execution_gap") == "unverified_corporate_action")
            .select(
                *keys,
                pl.col("source_snapshot_id").alias("adjustment_source_snapshot_id"),
            )
            .collect()
        )
        quotes = quotes.join(
            gaps, on=[*keys, "adjustment_source_snapshot_id"], how="semi"
        )
        if self._cash_conflict_days is not None:
            quotes = quotes.join(self._cash_conflict_days, on=keys, how="anti")
        if quotes.is_empty():
            return
        identity = snapshot.source_snapshot_id
        if not any(row["snapshot_id"] == identity for row in self.sources):
            self.sources.append(
                {
                    "snapshot_id": identity,
                    "source": "fuyao",
                    "dataset": "reconstructed_paid_rights",
                    "checksum": snapshot.checksum,
                    # The market-wide dump has no date parameters.
                    "request_start": str(snapshot.events["trade_date"].min()),
                    "request_end": str(snapshot.events["trade_date"].max()),
                    "rows": snapshot.events.height,
                    "received_at": snapshot.observed_at.isoformat(),
                    "observed_at": snapshot.observed_at.isoformat(),
                    "verified": True,
                }
            )
        dataset = "reconstructed_paid_rights"
        quotes = quotes.with_columns(
            pl.lit(None, dtype=pl.String).alias("execution_gap"),
            pl.lit(identity).alias("rights_source_snapshot_id"),
        )
        existing = self._frames.get(dataset)
        self._frames[dataset] = (
            pl.concat([existing.lazy(), quotes.lazy()], how="diagonal_relaxed")
            if existing is not None
            else quotes
        )

    def _record_paid_rights(self, issue: PaidRightsIssue) -> None:
        self.paid_rights += (issue,)
        for stage, notice in issue.notices_by_stage:
            self.sources.append(
                {
                    "snapshot_id": notice.source_snapshot_id,
                    "source": "cninfo:issuer-disclosure",
                    "dataset": "paid_rights",
                    "source_ticker": issue.source_ticker,
                    "treatment": stage,
                    "checksum": notice.notice_sha256,
                    "notice_url": str(notice.notice_url),
                    "knowledge_date": str(notice.notice_date),
                    "observed_at": notice.observed_at.isoformat(),
                    "received_at": notice.observed_at.isoformat(),
                    "verified": True,
                }
            )

    def _has_native_opening_inputs(
        self, pair: pl.DataFrame, iid: InstrumentId, anchor_date: date
    ) -> bool:
        if not {"stock_daily", "adj_factor"}.issubset(self._frames):
            return False
        native_prefix = f"snapshot:{self._source}:"
        if not all(
            str(source).startswith(f"{native_prefix}stock_daily:sha256:")
            for source in pair["source_snapshot_id"]
        ):
            return False
        anchor = (
            self._frame_view("stock_daily")
            .filter(
                pl.col("instrument_id") == iid,
                pl.col("trade_date") == anchor_date,
                pl.col("knowledge_date") <= pair["trade_date"][-1],
                pl.col("volume").is_finite(),
                pl.col("volume") > 0,
                pl.col("amount").is_finite(),
                pl.col("amount") > 0,
            )
            .select("close", "source_snapshot_id")
            .collect()
        )
        if anchor.rows() != [pair.select("close", "source_snapshot_id").row(0)]:
            return False
        factors = (
            self._frame_view("adj_factor")
            .filter(
                pl.col("instrument_id") == iid,
                pl.col("trade_date").is_in(pair["trade_date"].to_list()),
                pl.col("knowledge_date") <= pl.col("trade_date"),
                pl.col("source_snapshot_id").str.starts_with(
                    f"{native_prefix}adj_factor:sha256:"
                ),
            )
            .sort("trade_date")
            .select("trade_date", "adj_factor", "source_snapshot_id")
            .collect()
        )
        return (
            factors.rows()
            == pair.select(
                "trade_date", "adj_factor", "adjustment_source_snapshot_id"
            ).rows()
        )

    def _record_reference_notices(
        self, scope: dict[str, InstrumentId], end: date
    ) -> None:
        known = {row["snapshot_id"] for row in self.sources}
        for ruling in self._dividend_amount_rulings:
            ref = ruling.issuer_notice
            if (
                ref
                and ruling.source_ticker in scope
                and ref.notice_date <= end
                and ref.source_snapshot_id not in known
            ):
                ref.verify_notice()
                self.sources.append(
                    {
                        "snapshot_id": ref.source_snapshot_id,
                        "source": "cninfo:issuer-disclosure",
                        "dataset": "dividend",
                        "source_ticker": ruling.source_ticker,
                        "ex_date": ruling.ex_date.isoformat(),
                        **(
                            {
                                "treatment": "nonholder_capital_increase",
                                "record_date": terms.record_date.isoformat(),
                                "provider_share_ratio": terms.provider_share_ratio,
                                "provider_listing_date": str(
                                    terms.provider_listing_date
                                ),
                                "ordinary_holder_share_ratio": 0.0,
                            }
                            if (terms := ruling.nonholder_distribution)
                            else {}
                        ),
                        "checksum": ref.notice_sha256,
                        "notice_url": str(ref.notice_url),
                        "knowledge_date": ref.notice_date.isoformat(),
                        "observed_at": ref.observed_at.isoformat(),
                        "received_at": ref.observed_at.isoformat(),
                        "verified": True,
                    }
                )

    def _reference_factor_history(
        self, ticker: str, iid: InstrumentId, prior: date
    ) -> pl.LazyFrame:
        columns = ["trade_date", "knowledge_date", "adj_factor", "source_snapshot_id"]
        native = (
            self._frame_view("adj_factor")
            .filter(pl.col("instrument_id") == int(iid))
            .select(columns)
        )
        first = native.select(pl.col("trade_date").min()).collect().item()
        if first is None or first <= prior:
            return native
        # For a short publication beginning mid-halt, a later factor change
        # between the event and the requested dates still invalidates its mark.
        start, end = prior.isoformat(), (first - timedelta(days=1)).isoformat()
        scope = {ticker: iid}
        if not self._dataset_candidates("adj_factor", scope, start=start, end=end):
            return native
        earlier = self._freeze_dataset(
            "adj_factor",
            scope,
            start=start,
            end=end,
            spill_tag="reference-factors",
            allow_empty=True,
        )
        return (
            pl.concat([earlier.lazy().select(columns), native])
            if earlier.collect_schema()
            else native
        )

    def _suspended_stock_references(
        self,
    ) -> list[tuple[str, date, SuspendedStockReference, date | None]]:
        references: list[tuple[str, date, SuspendedStockReference, date | None]] = [
            (ruling.source_ticker, ruling.ex_date, ref, None)
            for ruling in self._dividend_amount_rulings
            if (ref := ruling.suspension_reference) is not None
        ]
        references.extend(
            (
                issue.source_ticker,
                issue.ex_date,
                ref,
                issue.resumed_on or result.notice_date,
            )
            for issue in retained_paid_rights()
            if (ref := issue.suspension_reference) is not None
            and (result := issue.supplemental_outcome) is not None
            and self._ticker_ids.get(issue.source_ticker) == issue.instrument_id
            and issue.verify_at(self.frozen_at)
        )
        return references

    def _apply_suspended_stock_references(self, bars: pl.DataFrame) -> pl.DataFrame:
        """Value suspended stock at a documented issuer reference."""
        proof_columns = (
            "issuer_reference_source_snapshot_id",
            "reference_prior_factor_source_snapshot_id",
            "reference_ex_factor_source_snapshot_id",
        )
        references = self._suspended_stock_references()
        if references:
            bars = bars.with_columns(
                pl.lit(None, dtype=pl.String).alias(name) for name in proof_columns
            )
        for ticker, ex_date, ref, resumed_on in references:
            iid = self._ticker_ids.get(ticker)
            if iid is None or "valuation_date" not in bars.columns:
                continue
            applies = (
                (pl.col("instrument_id") == int(iid))
                & pl.col("is_valuation_only").fill_null(False)
                & (pl.col("valuation_date") < ex_date)
                & (pl.col("trade_date") >= ex_date)
            ).fill_null(False)
            affected = bars.filter(applies)
            if affected.is_empty():
                continue
            ref.verify_notice()
            native = self._reference_factor_history(ticker, iid, ref.prior_session)
            pair = (
                native.filter(
                    pl.col("trade_date").is_in([ref.prior_session, ex_date]),
                    pl.col("knowledge_date") <= pl.col("trade_date"),
                    pl.col("adj_factor").is_finite(),
                    pl.col("adj_factor") > 0,
                    pl.col("source_snapshot_id").str.starts_with(
                        f"snapshot:{self._source}:adj_factor:sha256:"
                    ),
                )
                .sort("trade_date")
                .select("trade_date", "adj_factor", "source_snapshot_id")
                .collect()
            )
            supported = pl.lit(False)
            if pair["trade_date"].to_list() == [ref.prior_session, ex_date]:
                previous, current = pair["adj_factor"]
                ratio = ref.anchor_close / ref.reference_close
                if abs(current - previous * ratio) <= 0.001 * (1 + ratio) / 2:
                    next_change = (
                        native.filter(
                            pl.col("trade_date") > ex_date,
                            pl.col("adj_factor") != current,
                        )
                        .select(pl.max_horizontal("knowledge_date", "trade_date").min())
                        .collect()
                        .item()
                    )
                    visible_days = (
                        native.filter(
                            pl.col("knowledge_date") <= pl.col("trade_date"),
                            pl.col("adj_factor") == current,
                        )
                        .select("trade_date")
                        .collect()["trade_date"]
                        .to_list()
                    )
                    supported = (
                        (
                            pl.lit(True)
                            if next_change is None
                            else pl.col("trade_date") < next_change
                        )
                        & pl.col("trade_date").is_in(visible_days)
                        & (pl.col("trade_date") < (resumed_on or date.max))
                        & (pl.col("knowledge_date") <= pl.col("trade_date"))
                        & (pl.col("valuation_date") == ref.anchor_date)
                        & (pl.col("close") == ref.anchor_close)
                        & (pl.col("adj_factor") == current)
                        & pl.col("is_suspended")
                        & (pl.col("volume") == 0)
                        & (pl.col("amount") == 0)
                        & pl.all_horizontal(
                            pl.col(name).str.starts_with(
                                f"snapshot:{self._source}:{dataset}:sha256:"
                            )
                            for name, dataset in (
                                ("source_snapshot_id", "stock_daily"),
                                ("status_source_snapshot_id", "stock_status"),
                                ("adjustment_source_snapshot_id", "adj_factor"),
                            )
                        )
                    ).fill_null(False)
            invalid = affected.filter(~supported)
            if invalid.height:
                if not self.isolate_active_gaps:
                    raise AppBuilderError(
                        "issuer reference lacks a verified quote, factor or suspension"
                    )
                self._record_execution_gaps(invalid, "unverified_corporate_action")
                bars = bars.filter(~(applies & ~supported))
            if affected.height == invalid.height:
                continue
            bars = bars.with_columns(
                pl.when(applies).then(pl.lit(value)).otherwise(pl.col(name)).alias(name)
                for name, value in zip(
                    proof_columns,
                    (ref.source_snapshot_id, *pair["source_snapshot_id"]),
                    strict=True,
                )
            )
            bars = bars.with_columns(
                *(
                    pl.when(applies)
                    .then(ref.reference_close)
                    .otherwise(pl.col(c))
                    .alias(c)
                    for c in ("open", "high", "low", "close", "pre_close")
                ),
                pl.when(applies)
                .then(pl.max_horizontal("knowledge_date", pl.lit(ex_date)))
                .otherwise(pl.col("knowledge_date"))
                .alias("knowledge_date"),
            )
        return bars

    def _record_dividend_conflict(self, rows: pl.DataFrame, *, end: date) -> None:
        """Quarantine the affected security when a conflicting cash claim is public."""
        keys = ["instrument_id", "trade_date"]
        calendar = (
            self._frame_view("calendar")
            .filter(pl.col("is_open"), pl.col("trade_date") <= end)
            .select("trade_date")
            .sort("trade_date")
        )
        identified = ["instrument_id", "source_ticker", "source_snapshot_id"]
        late = (pl.col("knowledge_date") > pl.col("record_date")).fill_null(False)
        # A revision after registration concerns the former holder, even if the
        # security has been sold. Its later receipt cannot disable that sale.
        visible = (
            rows.filter(late)
            .with_columns(
                pl.max_horizontal("knowledge_date", "ex_dividend_date").alias(
                    "visible_from"
                )
            )
            .sort("visible_from")
            .lazy()
            .join_asof(
                calendar,
                left_on="visible_from",
                right_on="trade_date",
                strategy="forward",
            )
            .filter(pl.col("trade_date").is_not_null())
            .select(
                "instrument_id",
                "record_date",
                pl.col("trade_date").alias("visible_on"),
                "source_snapshot_id",
            )
            .unique()
            .sort("visible_on", "instrument_id", "record_date", "source_snapshot_id")
            .collect()
        )
        proven = {row["snapshot_id"] for row in self.sources if row["verified"]}
        for row in visible.iter_rows(named=True):
            claim = LateCashClaim.model_validate(row)
            if claim.source_snapshot_id not in proven:
                raise AppBuilderError("late cash claim lacks a verified source pull")
            self.late_cash_claims.append(claim)
        dates = (
            rows.filter(~late)
            .unpivot(
                on=["record_date", "ex_dividend_date"],
                index=identified,
                value_name="trade_date",
            )
            .lazy()
            .join(calendar, on="trade_date", how="semi")
            .sort("source_snapshot_id")
            .unique(subset=keys, keep="first")
            .collect()
        )
        if dates.is_empty():
            return
        self._record_execution_gaps(
            dates, "unverified_corporate_action", source_column="source_snapshot_id"
        )
        previous = self._cash_conflict_days
        today = dates.select(keys)
        self._cash_conflict_days = (
            today if previous is None else pl.concat([previous, today]).unique()
        )

    def isolate_execution_conflicts(
        self, validated: pl.DataFrame, rules: InMemoryRuleProvider
    ) -> pl.DataFrame:
        """Retain a real closing mark when only the price bounds are disputed."""
        if self._cash_conflict_days is not None:
            validated = validated.join(
                self._cash_conflict_days, on=["instrument_id", "trade_date"], how="anti"
            )
        if "execution_gap" not in validated.columns:
            return validated
        disputed = validated.filter(pl.col("execution_gap").is_not_null())
        if disputed.is_empty():
            return validated.drop("execution_gap")
        self._record_precision_differences(disputed, rules)
        for (reason,), group in disputed.partition_by(
            "execution_gap", as_dict=True
        ).items():
            self._record_execution_gaps(group, str(reason))
        return validated.filter(
            pl.col("execution_gap").ne_missing("unverified_corporate_action")
        ).with_columns(
            pl.when(pl.col("execution_gap") == "unverified_price_limit")
            .then(None)
            .otherwise(column)
            .alias(column)
            for column in ("limit_up", "limit_down")
        )

    def _record_unanchored_marks(self, missing: pl.DataFrame) -> None:
        start = self.execution_required_from
        if (
            start is None
            or missing.filter(pl.col("trade_date") < date.fromisoformat(start)).height
        ):
            raise AppBuilderError(
                "missing prior suspension valuation: " + missing.head(5).write_json()
            )
        self._record_execution_gaps(missing, "missing_valuation_anchor")

    def _record_execution_gaps(
        self, frame: pl.DataFrame, reason: str, *, source_column: str | None = None
    ) -> None:
        """Record the observed absence separately from prices, fills and halt facts."""
        keys = ["instrument_id", "trade_date"]
        if "execution_gaps" in self._frames:
            previous = self._frame_view("execution_gaps").collect()
            frame = frame.join(previous.select(keys), on=keys, how="anti")
        else:
            previous = None
        if frame.is_empty():
            return
        dataset = {
            "missing_valuation_factor": "adj_factor",
            "missing_quote_factor": "adj_factor",
            "unverified_corporate_action": "adj_factor",
            "unverified_price_limit": f"{self._asset_class}_limit",
        }.get(reason, "stock_daily")
        roster = {
            int(str(row["instrument_id"])): str(row["source_ticker"])
            for row in self.roster
        }
        ticker = (
            pl.col("source_ticker")
            if "source_ticker" in frame.columns
            else pl.col("instrument_id").replace_strict(roster, return_dtype=pl.String)
        )
        rows = frame.select(
            *keys,
            ticker.alias("source_ticker"),
            pl.lit(self._source).alias("source"),
            pl.lit(reason).alias("execution_gap"),
        )
        observed = source_column or {
            "unverified_corporate_action": "adjustment_source_snapshot_id",
            "unverified_price_limit": "limit_source_snapshot_id",
        }.get(reason)
        if observed is not None:
            source = frame[observed]
            # A quote outside a historical fallback band remains its own evidence.
            if reason == "unverified_price_limit" and self._asset_class == "etf":
                source = source.fill_null(frame["source_snapshot_id"])
            rows = rows.with_columns(source.alias("source_snapshot_id"))
        else:
            snapshots = self._dataset_candidates(
                dataset,
                self._ticker_ids,
                start=str(rows["trade_date"].min()),
                end=str(rows["trade_date"].max()),
            )
            rows = resolve_frozen_snapshot_rows(rows, snapshots)
            if reason in {
                "missing_quote",
                "missing_quote_factor",
                "missing_valuation_factor",
                "missing_valuation_anchor",
            }:
                winners = set(rows["source_snapshot_id"].unique())
                for snapshot in snapshots:
                    if (
                        snapshot.snapshot_id in winners
                        and snapshot.snapshot_id in self._completed_ids
                        and attests_empty_ticker_response(snapshot)
                    ):
                        self._source_evidence(snapshot).update(
                            verified=True,
                            snapshot_layer="verified_empty_provider_observation",
                            source_ticker=dict(snapshot.response_metadata)[
                                "source_ticker"
                            ],
                        )
        verified = {
            row["snapshot_id"]
            for row in self.sources
            if row["verified"]
            and (reason.startswith("missing_") or "snapshot_layer" not in row)
        }
        invalid = rows.filter(
            ~pl.col("source_snapshot_id").is_in(verified).fill_null(False)
        )
        if invalid.height:
            raise AppBuilderError(
                f"{dataset} gap lacks a verified source pull: "
                + invalid.head(3).write_json()
            )
        if previous is not None:
            rows = pl.concat([previous, rows])
        self._frames["execution_gaps"] = rows.sort(keys)

    def execution_gaps(self) -> pl.DataFrame | None:
        """Return only the pinned gaps for the loaded consumer window."""
        frame = self._frames.get("execution_gaps")
        return frame.lazy().collect() if frame is not None else None

    def _append_evidence(self, dataset: str, rows: pl.DataFrame) -> None:
        previous = self._frames.get(dataset)
        self._frames[dataset] = (
            pl.concat([previous.lazy(), rows.lazy()]) if previous is not None else rows
        )

    def _record_issuer_halts(self, dataset: str, disclosures: pl.DataFrame) -> None:
        self._append_evidence(dataset, disclosures)
        published = {
            row["snapshot_id"] for row in self.sources if row.get("dataset") == dataset
        }
        self.sources.extend(
            row
            for row in disclosures.select(
                pl.col("source_snapshot_id").alias("snapshot_id"),
                pl.lit(dataset).alias("dataset"),
                pl.lit("cninfo:issuer-disclosure").alias("source"),
                pl.col("notice_sha256").alias("checksum"),
                "notice_url",
                pl.col("knowledge_date").cast(pl.String),
                "observed_at",
                pl.col("observed_at").alias("received_at"),
                pl.lit(True).alias("verified"),
            )
            .unique()
            .to_dicts()
            if row["snapshot_id"] not in published
        )

    def _stock_execution_status(self, query: BarQuery | None = None) -> pl.LazyFrame:
        def scoped(dataset: str) -> pl.LazyFrame:
            return (
                self._range(dataset, query).lazy()
                if query
                else self._frame_view(dataset)
            )

        native = scoped("stock_status")
        if "issuer_suspensions" not in self._frames:
            return native
        keys = ["instrument_id", "trade_date"]
        rulings = scoped("issuer_suspensions").select(
            *keys,
            "vendor_status_snapshot_id",
            pl.col("source_snapshot_id").alias("_issuer_source"),
        )
        return (
            native.join(rulings, on=keys, how="full", coalesce=True, validate="1:1")
            .with_columns(
                pl.when(pl.col("_issuer_source").is_not_null())
                .then(True)
                .otherwise(pl.col("is_suspended"))
                .alias("is_suspended"),
                pl.coalesce("_issuer_source", "source_snapshot_id").alias(
                    "source_snapshot_id"
                ),
            )
            .drop("_issuer_source")
        )

    def recent_bars(self, query: BarQuery, lookback: int) -> pl.DataFrame:
        """Keep the original decision-time adjustment and baseline for each tail."""
        if not query.asof or query.adj != "qfq" or lookback < 1:
            raise AppBuilderError(
                "recent history requires a positive QFQ window and cutoff"
            )
        floor, end, cutoff = map(
            date.fromisoformat, (query.start, query.end, query.asof)
        )
        remaining = list(query.instruments)
        quotes = self._frame_view(f"{self._asset_class}_daily")
        factors = (
            None
            if self._uses_stock_factor_versions
            else self._frame_view(
                "fund_adj" if self._asset_class == "etf" else "adj_factor"
            )
        )
        pieces: list[pl.DataFrame] = []
        span = max(10, lookback * 2)
        while remaining:
            first = max(floor, end - timedelta(days=span - 1))
            if first == floor:
                ready = remaining
                remaining = []
            else:
                visible = (
                    pl.col("trade_date").is_between(first, end)
                    & (pl.col("knowledge_date") <= cutoff)
                    & pl.col("instrument_id").is_in(
                        [self._ticker_ids[t] for t in remaining]
                    )
                )
                # A known factor at or before the first quote preserves every backward
                # match. The latest visible baseline is then in this same interval.
                if self._uses_stock_factor_versions:
                    visible &= pl.col("trade_date") < cutoff
                sessions = (
                    quotes.filter(visible)
                    .group_by("instrument_id")
                    .agg(
                        pl.col("trade_date").n_unique().alias("sessions"),
                        pl.col("trade_date").min().alias("first_quote"),
                    )
                    .filter(pl.col("sessions") >= lookback)
                )
                if factors is not None:
                    anchors = (
                        factors.filter(visible)
                        .group_by("instrument_id")
                        .agg(pl.col("trade_date").min().alias("first_factor"))
                    )
                    sessions = sessions.join(anchors, on="instrument_id").filter(
                        pl.col("first_factor") <= pl.col("first_quote")
                    )
                covered = set(
                    sessions.select("instrument_id").collect()["instrument_id"]
                )
                ready = [t for t in remaining if self._ticker_ids[t] in covered]
                remaining = [t for t in remaining if self._ticker_ids[t] not in covered]
            # Sparse histories may extend to the original start. Bound the decoded
            # price/factor join by securities, including at the widest interval.
            size = max(1, 200_000 // max((end - first).days + 1, 1))
            for group in batched(ready, size, strict=False):
                pieces.append(
                    self._read_bars(
                        replace(query, start=first.isoformat(), instruments=group),
                        lookback,
                    )
                )
            span *= 2
        return (
            pl.concat(pieces).sort("instrument_id", "trade_date")
            if pieces
            else self.get_bars(query).clear()
        )

    def get_bars(self, query: BarQuery) -> pl.DataFrame:
        """Use source availability anchors with the unchanged causal history gate."""
        return self._read_bars(query, None)

    @property
    def _uses_stock_factor_versions(self) -> bool:
        return self._publication is not None and self._asset_class == "stock"

    def _stock_factors_asof(self, query: BarQuery, cutoff: date) -> pl.DataFrame:
        if STOCK_FACTOR_VERSIONS not in self._frames:
            raise AppBuilderError(
                "stock adjustment requires published factor versions; "
                + "prepare data first"
            )
        # BarQuery.asof names a day-exclusive cutoff in the exchange timezone.
        midnight = datetime.combine(cutoff, clock_time.min, ZoneInfo("Asia/Shanghai"))
        factors = self._range(STOCK_FACTOR_VERSIONS, query).filter(
            pl.col("trade_date") < cutoff
        )
        return visible_stock_factor_versions(
            factors,
            knowledge_date=cutoff,
            publication_cutoff=midnight,
            inclusive=False,
        ).rename({"available_at": "availability_time"})

    def _read_bars(self, query: BarQuery, lookback: int | None) -> pl.DataFrame:
        if query.frequency != "daily" or query.adj not in {"none", "qfq", "hfq"}:
            raise AppBuilderError("unsupported frozen historical bar query")
        dataset = query.dataset_id or f"{self._asset_class}_daily"
        if (
            self._publication is not None
            and dataset == f"{self._asset_class}_daily"
            and query.with_execution_state
            and query.adj == "none"
        ):
            return self._range(f"{self._asset_class}_execution", query)
        bars = self._range(dataset, query)
        if dataset == "index_daily":
            return bars
        if dataset in {"stock_daily", "etf_daily"}:
            self._reject_post_exit_quotes(
                bars, asset_class=dataset.removesuffix("_daily")
            )
        factor_dataset = "fund_adj" if self._asset_class == "etf" else "adj_factor"
        if query.adj != "none":
            return self._adjust_bars(bars, query, lookback, factor_dataset)
        factors = self._range(factor_dataset, query)
        if query.with_execution_state:
            return self._execution_bars(bars, factors, query)
        return self._warmup_bars(bars, factors, dataset)

    def _adjust_bars(
        self,
        bars: pl.DataFrame,
        query: BarQuery,
        lookback: int | None,
        factor_dataset: str,
    ) -> pl.DataFrame:
        if query.asof is None:
            raise AppBuilderError(
                "historical adjusted prices require a decision cutoff"
            )
        cutoff = date.fromisoformat(query.asof)
        bars = bars.filter(pl.col("knowledge_date") <= cutoff).unique(
            ["instrument_id", "trade_date"], keep="last", maintain_order=True
        )
        stock_pit = self._uses_stock_factor_versions
        if stock_pit:
            bars = bars.filter(pl.col("trade_date") < cutoff)
        if lookback is not None:
            bars = bars.group_by("instrument_id", maintain_order=True).tail(lookback)
        factors = (
            self._stock_factors_asof(query, cutoff)
            if stock_pit
            else self._range(factor_dataset, query)
        )
        try:
            # An exact join rejects a missing daily factor in the qualified slice.
            adjusted = adjust_retained_bars(
                bars,
                factors,
                adj=AdjType(query.adj),
                asof=None if stock_pit else cutoff,
            )
        except AdjustmentFactorMissingError as exc:
            if not stock_pit:
                raise
            raise AppBuilderError(
                f"missing verified stock factor before {cutoff}: {exc}"
            ) from exc
        if query.adj == "hfq":
            return adjusted
        return adjusted.with_columns(
            pl.struct(
                "adjustment_source_snapshot_id",
                "adjustment_baseline_source_snapshot_id",
            )
            .map_elements(
                lambda row: aggregate_source_snapshot_id(row.values()),
                return_dtype=pl.String,
            )
            .alias("adjustment_source_snapshot_id")
        )

    def _warmup_bars(
        self, bars: pl.DataFrame, factors: pl.DataFrame, dataset: str
    ) -> pl.DataFrame:
        """The slice without execution marks: an unfactored quote there is a gap."""
        if not (self.isolate_active_gaps and self.execution_required_from):
            return self._with_adjustment_factors(bars, factors)
        keys = ["instrument_id", "trade_date"]
        kept = self._isolate_unfactored(
            bars,
            factors,
            pl.col("trade_date") < date.fromisoformat(self.execution_required_from),
            "missing_quote_factor",
        )
        if kept.height < bars.height:
            # The vendor no longer factors some quotes a security printed before it
            # entered the universe. A reader of the published version never isolates,
            # so leave it no quote without a factor, as the in-window cleaning does.
            # A quote the coverage check still required halts there (local-100).
            dropped = (
                bars.join(kept.select(keys), on=keys, how="anti")
                .select(keys)
                .unique()
                .lazy()
            )
            frame = self._frame_view(dataset)
            self._append_evidence(
                "quarantined_quotes",
                frame.join(dropped, on=keys, how="semi")
                .collect()
                .with_columns(pl.lit("missing_quote_factor").alias("execution_gap")),
            )
            self._frames[dataset] = frame.join(dropped, on=keys, how="anti")
        return self._with_adjustment_factors(kept, factors)

    def _isolate_unfactored(
        self, bars: pl.DataFrame, factors: pl.DataFrame, selected: pl.Expr, reason: str
    ) -> pl.DataFrame:
        """Drop selected rows without a native factor, recording each as a gap."""
        keys = ["instrument_id", "trade_date"]
        native = factors.filter(
            pl.col("adj_factor").is_finite() & (pl.col("adj_factor") > 0)
        )
        missing = (
            bars.filter(selected)
            .select(keys)
            .join(native.select(keys), on=keys, how="anti")
        )
        if not missing.height:
            return bars
        self._record_execution_gaps(missing, reason)
        return bars.join(missing, on=keys, how="anti")

    def _execution_bars(
        self, bars: pl.DataFrame, factors: pl.DataFrame, query: BarQuery
    ) -> pl.DataFrame:
        """Require exact daily execution factors, status and price limits."""
        if self._asset_class == "stock":
            try:
                # The pre-start slice feeds suspension anchoring; a conflicting
                # post-exit quote must fail closed here too, not only inside the
                # queried window (get_bars runs the same guard).
                valuation_history = (
                    self._frame_view("stock_daily")
                    .filter(
                        pl.col("instrument_id").is_in(
                            [
                                int(self._ticker_ids[t])
                                for t in query.instruments
                                if t in self._ticker_ids
                            ]
                        )
                        & (pl.col("trade_date") < date.fromisoformat(query.start))
                    )
                    .collect()
                )
                self._reject_post_exit_quotes(valuation_history, asset_class="stock")
                bars = stock_execution_bars(
                    bars,
                    self._stock_execution_status(query)
                    .filter(self._before_exit("stock"))
                    .collect(),
                    self._range("stock_limit", query),
                    valuation_history=valuation_history,
                    coverage=StockExecutionCoverage(
                        limits_required_from=self.execution_required_from,
                        list_dates=self._roster_list_dates(),
                        status_coverage=self._status_coverage_frame(),
                    ),
                    on_unanchored=self._record_unanchored_marks
                    if self.isolate_active_gaps
                    else None,
                )
                bars = cash_adjusted_suspension_marks(
                    bars,
                    tuple(
                        (
                            int(event.instrument_id),
                            event.ex_date,
                            event.gross_per_share,
                            event.share_ratio,
                        )
                        for event in self.cash_dividends
                    ),
                )
            except ValueError as error:
                raise AppBuilderError(str(error)) from error
        elif "etf_limit" in self._frames:
            bars = attach_native_price_limits(bars, self._range("etf_limit", query))
        else:
            bars = bars.with_columns(
                pl.lit(None, dtype=pl.String).alias("limit_source_snapshot_id")
            )
        if self.restricted_suspension_valuation:
            bars, factors = research_suspension_factors(
                bars, factors, self._frame_view("adj_factor")
            )
        if self._asset_class == "stock":
            bars, factors = self._reviewed_huangtai_suspension_factors(
                bars, factors, query
            )
            bars, factors, valuation_sources = verified_suspension_execution_marks(
                bars, factors, cutoff=self.frozen_at
            )
            if valuation_sources:
                known = {row["snapshot_id"] for row in self.sources}
                self.sources.extend(
                    row for row in valuation_sources if row["snapshot_id"] not in known
                )
        if "execution_gaps" in self._frames:
            keys = ["instrument_id", "trade_date"]
            unresolved = self._frame_view("execution_gaps").filter(
                pl.col("execution_gap").is_in(["invalid_quote", "missing_quote_factor"])
            )
            bars = bars.join(unresolved.select(keys).collect(), on=keys, how="anti")
        if (
            self.isolate_active_gaps
            and self.execution_required_from
            and "is_valuation_only" in bars.columns
        ):
            # A carried mark is derived, not observed: a vendor that dropped its factor
            # leaves a gap wherever the mark falls, warmup included (local-099).
            bars = self._isolate_unfactored(
                bars, factors, pl.col("is_valuation_only"), "missing_valuation_factor"
            )
        bars = self._with_adjustment_factors(bars, factors)
        return (
            self._apply_suspended_stock_references(bars)
            if self._asset_class == "stock"
            else bars
        )

    def _reviewed_huangtai_suspension_factors(
        self, bars: pl.DataFrame, factors: pl.DataFrame, query: BarQuery
    ) -> tuple[pl.DataFrame, pl.DataFrame]:
        """Recover two verified native factors omitted from later market pulls."""
        ticker = "000995.SZ"
        iid = InstrumentId(1000410)
        anchor_close = 7.47
        native_factor = 1.686
        selected_prior_factor = 1.6856
        prior_session = date(2019, 5, 10)
        sessions = (date(2019, 5, 13), date(2019, 5, 14))
        reviewed_at = datetime.fromisoformat("2026-12-01T03:05:00Z")
        if (
            ticker not in query.instruments
            or self._ticker_ids.get(ticker) != iid
            or self.frozen_at < reviewed_at
            or query.start > sessions[-1].isoformat()
            or query.end < sessions[0].isoformat()
        ):
            return bars, factors
        keys = ["instrument_id", "trade_date"]
        halted = bars.filter(
            pl.col("instrument_id") == iid,
            pl.col("is_valuation_only") & pl.col("is_suspended"),
            (pl.col("volume") == 0) & (pl.col("amount") == 0),
            pl.col("valuation_date") == date(2019, 4, 25),
            pl.col("close") == anchor_close,
            pl.col("source_snapshot_id").str.starts_with(
                "snapshot:tushare:stock_daily:"
            ),
            pl.col("status_source_snapshot_id").is_not_null(),
        )
        targets = halted.filter(pl.col("trade_date").is_in(sessions)).join(
            factors.select(keys), on=keys, how="anti"
        )
        if targets.is_empty():
            return bars, factors
        source_id = (
            "snapshot:tushare:adj_factor:sha256:"
            "6901ce534a895bcd8e57f01f6636c26ab2a19f1147df1fd252979f1cee5be88c"
        )
        snapshot = next(
            (
                item
                for item in self._list_sources(
                    dataset_id="adj_factor", source="tushare"
                )
                if item.snapshot_id == source_id
                and item.snapshot_id in self._completed_ids
            ),
            None,
        )
        if snapshot is None:
            return bars, factors
        prior_source_id = (
            "snapshot:tushare:adj_factor:sha256:"
            "c3f2cc3895e50c004a0b7223a9991583a4ff12d48b10619707186cb3d3fd3060"
        )
        overlap = halted.filter(pl.col("trade_date") == prior_session).join(
            factors.filter(
                pl.col("adj_factor") == selected_prior_factor,
                pl.col("source_snapshot_id") == prior_source_id,
            ).select(keys),
            on=keys,
            how="semi",
        )
        selected = pl.concat([targets, overlap]).select("source_ticker", "trade_date")
        retained = self._read_selected_snapshot(
            snapshot,
            selected.with_columns(pl.lit(source_id).alias("source_snapshot_id")),
            {ticker: iid},
            "trade_date",
        ).filter(
            pl.col("knowledge_date") == pl.col("trade_date"),
            pl.col("adj_factor") == native_factor,
        )
        recovered = retained.filter(pl.col("trade_date").is_in(sessions))
        if recovered.height != targets.height:
            return bars, factors
        evidence = self._source_evidence(snapshot)
        evidence["suspension_valuation_recovered_dates"] = [
            str(day) for day in sorted(recovered["trade_date"])
        ]
        if (
            sessions[0] in recovered["trade_date"]
            and prior_session in retained["trade_date"]
        ):
            # Compare May 13 against its actual predecessor in the same payload.
            # The newer May 10 observation remains the bar's native factor.
            prior_field = "valuation_prior_native_factor"
            bars = bars.with_columns(
                pl.when(
                    (pl.col("instrument_id") == iid)
                    & (pl.col("trade_date") == prior_session)
                )
                .then(pl.lit(native_factor))
                .otherwise(pl.col(prior_field) if prior_field in bars.columns else None)
                .alias(prior_field)
            )
            evidence["suspension_valuation_factor_overlap"] = {
                "trade_date": str(prior_session),
                "selected_source_snapshot_id": prior_source_id,
                "selected_factor": selected_prior_factor,
                "same_payload_factor": native_factor,
            }
        return bars, pl.concat(
            [factors, recovered.select(factors.columns)], how="vertical_relaxed"
        )

    @staticmethod
    def _with_adjustment_factors(
        bars: pl.DataFrame, factors: pl.DataFrame
    ) -> pl.DataFrame:
        keys = ["instrument_id", "trade_date"]
        bars = bars.join(
            factors.select(
                *keys,
                "adj_factor",
                pl.col("source_snapshot_id").alias("adjustment_source_snapshot_id"),
            ),
            on=keys,
            how="left",
            validate="1:1",
        )
        try:
            validate_adjustment_factors(bars)
        except AdjustmentFactorMissingError as exc:
            raise AppBuilderError(
                f"missing or invalid frozen execution adjustment factors: {exc}"
            ) from exc
        return bars

    def _status_coverage_frame(self) -> pl.DataFrame | None:
        """票 local-043 第七层：清单内标的的 instrument 级 coverage_from 帧."""
        rows = [
            {"instrument_id": int(iid), "coverage_from": coverage}
            for ticker, coverage in self.status_coverage.items()
            if (iid := self._ticker_ids.get(ticker)) is not None
        ]
        if not rows:
            return None
        return pl.DataFrame(
            rows,
            schema={"instrument_id": pl.Int64, "coverage_from": pl.String},
        )

    def _roster_list_dates(self) -> pl.DataFrame | None:
        """票 local-043 第六层：roster 挂牌日作 joined 检查的 per-instrument 下界."""
        rows = [
            {
                "instrument_id": int(iid),
                "list_date": effective_list_bound(
                    str(row["list_date"]), str(row.get("exchange", ""))
                ),
                "no_limit_until": _registration_no_limit_until(
                    str(row["source_ticker"]), str(row["list_date"])
                ),
            }
            for row in self.roster
            if row.get("list_date")
            and str(row.get("asset_class", self._asset_class)) == self._asset_class
            and (iid := self._ticker_ids.get(str(row["source_ticker"]))) is not None
        ]
        if not rows:
            return None
        return (
            pl.DataFrame(
                rows,
                schema={
                    "instrument_id": pl.Int64,
                    "list_date": pl.String,
                    "no_limit_until": pl.String,
                },
            )
            .with_columns(
                pl.col("list_date").str.to_date(),
                pl.col("no_limit_until").str.to_date(),
            )
            .unique(subset=["instrument_id"])
        )

    def _before_exit(self, asset_class: str) -> pl.Expr:
        """Market quotes and suspension marks share the frozen identity's exit bound."""
        exits = {
            int(str(row["instrument_id"])): date.fromisoformat(str(row["delist_date"]))
            for row in self.roster
            if row.get("delist_date")
            and str(row.get("asset_class", self._asset_class)) == asset_class
        }
        if not exits:
            return pl.lit(True)
        exit_date = pl.col("instrument_id").replace_strict(
            exits, default=None, return_dtype=pl.Date
        )
        return (pl.col("trade_date") < exit_date).fill_null(True)

    def _reject_post_exit_quotes(
        self, bars: pl.DataFrame | pl.LazyFrame, *, asset_class: str
    ) -> None:
        """
        Fail closed when retained quotes contradict a frozen exit fact.

        The roster's delist_date is the request's frozen exit fact. A quote on
        or after that day is a conflict between two retained sources, not an
        executable price; it must not silently enter the execution or signal
        channels under the exit-day participation gate. ``asset_class`` binds
        the guard to the channel's roster rows (stock_daily vs etf_daily).
        """
        if isinstance(bars, pl.DataFrame) and bars.is_empty():
            return
        sample = (
            bars.lazy()
            .filter(~self._before_exit(asset_class))
            .select("source_ticker", "trade_date")
            .head(5)
            .collect()
            .rows()
        )
        if sample:
            raise AppBuilderError(
                "delisted instrument quoted after exit: "
                + ", ".join(f"{ticker} {day}" for ticker, day in sample)
            )

    def _reject_post_exit_events(
        self, events: Iterable[tuple[int, str, date, str]]
    ) -> None:
        """
        Fail closed when a retained corporate-action event lands after an exit.

        The events twin of ``_reject_post_exit_quotes``: for a roster member
        with a frozen ``delist_date``, a dividend whose ex event — cash or
        share distribution, stock or ETF — falls on/after that day, or a share
        conversion effective on/after it, is a conflict between two retained
        sources, not a payable right; it must not mint cash or shares under
        the exit-day participation gate. ``events`` yields
        ``(instrument_id, source_ticker, event day, kind)``; only the market
        event day is checked, so a right registered before the exit keeps its
        later pay date.
        """
        exits = {
            int(str(row["instrument_id"])): str(row["delist_date"])
            for row in self.roster
            if row.get("delist_date")
        }
        offenders = [
            f"{kind} {ticker} {day.isoformat()}"
            for iid, ticker, day, kind in events
            if (delist := exits.get(iid)) is not None and day.isoformat() >= delist
        ]
        if offenders:
            raise AppBuilderError(
                "delisted instrument event after exit: " + ", ".join(offenders[:5])
            )

    def _range(self, dataset: str, query: BarQuery) -> pl.DataFrame:
        frame = self._frames.get(dataset)
        if frame is None:
            raise AppBuilderError(f"dataset not frozen: {dataset}")
        # 票 local-043 C2：迁码别名行按 instrument_id 归并后，查询过滤同样
        # 走 instrument 轴（query.instruments 现码⊂scope，映射到同一 id）。
        columns = self._frame_columns(dataset)
        scope_filter = (
            pl.col("instrument_id").is_in(
                [int(self._ticker_ids[t]) for t in query.instruments]
            )
            if "instrument_id" in columns
            else pl.col("source_ticker").is_in(query.instruments)
        )
        return (
            self._frame_view(dataset)
            .filter(
                scope_filter
                & pl.col("trade_date")
                .cast(pl.Date)
                .is_between(
                    date.fromisoformat(query.start), date.fromisoformat(query.end)
                )
            )
            .sort(
                [
                    "instrument_id",
                    "trade_date",
                    *(
                        ["knowledge_date"]
                        if "knowledge_date" in self._frame_columns(dataset)
                        else []
                    ),
                ]
            )
            .collect()
        )

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        """Require a complete frozen calendar before selecting open sessions."""
        return open_trading_schedule(self._frames["calendar"], start, end)

    def _financial(
        self, dataset: str, instrument_id: int, asof: date
    ) -> pl.DataFrame | None:
        if self._frames.get(dataset) is None:
            return None
        view = self._frame_view(dataset)
        columns = self._frame_columns(dataset)
        if view.select(pl.len()).collect().item() == 0:
            return None
        return _visible_financial_rows(
            view.filter(pl.col("instrument_id") == instrument_id), columns, asof
        ).collect()

    def classification_snapshot(
        self, instrument_ids: Sequence[InstrumentId], asof: date
    ) -> pl.DataFrame:
        """Choose a known revision before testing its half-open effective interval."""
        if "industry_mapping" not in self._frames:
            raise AppBuilderError(
                "missing published industry_mapping; prepare data first"
            )
        visible = (
            self._frame_view("industry_mapping")
            .filter(
                pl.col("instrument_id").is_in(instrument_ids)
                & (pl.col("knowledge_date") <= asof)
            )
            .sort("knowledge_date")
            .unique(["instrument_id", "industry_id", "industry_date"], keep="last")
            .filter(
                (pl.col("industry_date") <= asof)
                & (pl.col("effective_to").is_null() | (pl.col("effective_to") > asof))
            )
            .select("instrument_id", pl.col("industry_id").alias("sector_id"))
            .collect()
        )
        if visible["instrument_id"].n_unique() != visible.height:
            raise AppBuilderError(f"ambiguous classification at {asof}")
        missing = set(map(int, instrument_ids)) - set(visible["instrument_id"])
        if missing:
            raise AppBuilderError(
                f"missing classification at {asof}: {sorted(missing)[:5]}"
            )
        return visible

    def validate_classification(
        self, participation: pl.DataFrame, *, start: str, lag: int
    ) -> None:
        """Reject decisions without a visible classification before execution."""
        eligible = participation.filter(
            (pl.col("trade_date") >= start) & (pl.col("status") == "eligible")
        )
        # ponytail: one batched query per session; materialize intervals if profiles
        # show classification preflight dominates a large sector-dependent run.
        for (day,), frame in eligible.partition_by("trade_date", as_dict=True).items():
            self.classification_snapshot(
                tuple(InstrumentId(iid) for iid in frame["instrument_id"]),
                date.fromisoformat(str(day)) - timedelta(days=lag),
            )

    def financial_snapshot(
        self, instrument_ids: Sequence[InstrumentId], asof: date
    ) -> pl.DataFrame:
        """Select visible statements in a batch instead of scanning once per stock."""
        result = pl.DataFrame(
            {"instrument_id": instrument_ids}, schema={"instrument_id": pl.Int64}
        ).lazy()
        for dataset, period_name, columns in (
            (
                "income_statement",
                "income_report_date",
                ("net_profit", "revenue", "eps"),
            ),
            ("balance_sheet", "balance_report_date", ("net_assets",)),
        ):
            if dataset not in self._frames:
                result = result.with_columns(
                    pl.lit(None, dtype=pl.Date).alias(period_name),
                    *(
                        pl.lit(None, dtype=pl.Float64).alias(column)
                        for column in columns
                    ),
                )
                continue
            view = self._frame_view(dataset).filter(
                pl.col("instrument_id").is_in(instrument_ids)
            )
            names = self._frame_columns(dataset)
            visible = _visible_financial_rows(view, names, asof).select(
                "instrument_id",
                pl.col("report_date").cast(pl.Date).alias(period_name),
                *(
                    pl.col(column).cast(pl.Float64)
                    if column in names
                    else pl.lit(None, dtype=pl.Float64).alias(column)
                    for column in columns
                ),
            )
            result = result.join(
                visible, on="instrument_id", how="left", validate="1:1"
            )
        scope = self._published_scope
        distributions = (
            scope.cash_dividends if scope is not None else self.cash_dividends
        )
        requested = set(instrument_ids)
        share_events = [
            (int(event.instrument_id), event.ex_date)
            for event in distributions
            if event.instrument_id in requested
            and event.share_ratio > 0
            and event.announcement_date <= asof
        ]
        factors = statement_factor_values(result)
        if scope is not None:
            # A published ledger only attests to share changes from its own
            # trading start. Earlier statement or quote bases remain unproved.
            basis_floor = result.select(
                "instrument_id",
                pl.when(pl.col("income_report_date") >= scope.execution_start)
                .then(pl.lit(scope.execution_start))
                .alias("eps_basis_floor"),
            )
            factors = factors.join(basis_floor, on="instrument_id", how="left")
        if not share_events:
            return factors.collect()
        events = pl.DataFrame(
            share_events,
            schema={"instrument_id": pl.Int64, "share_change": pl.Date},
            orient="row",
        ).lazy()
        bases = (
            result.select("instrument_id", "income_report_date")
            .join(events, on="instrument_id")
            .with_columns(
                (pl.col("share_change") <= pl.col("income_report_date")).alias("before")
            )
            .group_by("instrument_id")
            .agg(
                pl.col("share_change")
                .filter(pl.col("before"))
                .max()
                .alias("eps_basis_from"),
                pl.col("share_change")
                .filter(~pl.col("before"))
                .min()
                .alias("eps_basis_until"),
            )
        )
        return factors.join(bases, on="instrument_id", how="left").collect()

    def get_income_statement(
        self,
        instrument_id: int,
        as_of_date: date,
        *,
        allow_experimental_data: bool = False,
    ) -> pl.DataFrame | None:
        """Read the latest report published by the decision cutoff."""
        return self._financial("income_statement", instrument_id, as_of_date)

    def get_balance_sheet(
        self,
        instrument_id: int,
        as_of_date: date,
        *,
        allow_experimental_data: bool = False,
    ) -> pl.DataFrame | None:
        """Read balance-sheet facts under the same publication/version gate."""
        return self._financial("balance_sheet", instrument_id, as_of_date)

    def get_instruments(self, query: InstrumentQuery) -> pl.DataFrame:
        """Reject identities outside the already resolved request scope."""
        raise AppBuilderError(
            "historical identity scope must be resolved before freeze"
        )

    def get_factor(
        self,
        name: str,
        instruments: tuple[str, ...],
        start: str,
        end: str,
        asof: str | None = None,
    ) -> pl.DataFrame:
        """Reject a mutable factor store as a frozen historical source."""
        raise AppBuilderError(
            "mutable derived factors cannot enter a frozen history request"
        )
