"""Select source-backed implemented cash distributions without guessing events."""

from collections.abc import Callable
from datetime import date
from functools import cache
from importlib.resources import files

import polars as pl
from ditto_platform.foundation import logger
from pydantic import TypeAdapter

from ditto_data.config.data_source import (
    DifferentialDistributionReference,
    DividendAmountRuling,
    DividendDistributionRuling,
    IssuerCashDividend,
)

_RATIO_EPSILON = 1e-10
# 裁决变体匹配的相对容差：覆盖精度对（差 <1e-7）与浮点誊写，不吞并
# 真修订（最小观测修订差 >1e-3）。
_AMOUNT_EPSILON = 1e-6

# 票 local-027：占位行判定的事实字段全集。任一非空（或金额>0）即构成
# 会计主张；全空者仅是源端「ticker+进度标记」噪声，先于 fail-closed 门剔除。
_FACT_CLAIM_COLUMNS = (
    "ex_dividend_date",
    "record_date",
    "pay_date",
    "implementation_date",
    "report_date",
    "share_listing_date",
    "share_tax_knowledge_date",
    "gross_dividend_per_share",
    "stock_dividend_ratio",
    "bonus_ratio",
    "capitalization_ratio",
    "taxable_share_income",
    "share_tax_basis",
    "dividend_yield",
)


# Love Aiko Solar's implementation notice excludes only the issuer's treasury
# account. The pricing formula uses diluted rates, while each eligible
# shareholder receives the full declared cash and shares.
DIFFERENTIAL_DISTRIBUTION_REFERENCES = (
    DifferentialDistributionReference.model_validate(
        {
            "source_ticker": "600732.SH",
            "notice_date": "2023-06-12",
            "record_date": "2023-06-15",
            "ex_date": "2023-06-16",
            "listing_date": "2023-06-16",
            "pay_date": "2023-06-16",
            "cash_per_share": 0.55,
            "share_ratio": 0.4,
            "reference_cash": 0.5472,
            "reference_share_ratio": 0.397966,
            "notice_url": "https://static.cninfo.com.cn/finalpage/2023-06-12/1217034921.PDF",
            "notice_sha256": (
                "d15c58b400930cb3ac75d241a55ec67f545a8e96e980ac96241d503de3176726"
            ),
            "observed_at": "2026-11-18T23:59:22.879856+00:00",
        }
    ),
    DifferentialDistributionReference.model_validate(
        {
            "source_ticker": "601222.SH",
            "notice_date": "2026-10-16",
            "record_date": "2026-10-21",
            "ex_date": "2026-10-22",
            "pay_date": "2026-10-22",
            "cash_per_share": 0.106,
            "reference_cash": 0.104,
            "notice_url": "https://static.cninfo.com.cn/finalpage/2026-10-16/1225606600.PDF",
            "notice_sha256": (
                "f6bff6896252556d31cd3830f566877f1f2e8d3ea3c3d9b79bb7bb59c9ad6cc8"
            ),
            "observed_at": "2026-12-05T02:23:36.358386+00:00",
        }
    ),
    DifferentialDistributionReference.model_validate(
        {
            "source_ticker": "603858.SH",
            "notice_date": "2026-10-28",
            "record_date": "2026-11-04",
            "ex_date": "2026-11-05",
            "pay_date": "2026-11-05",
            "cash_per_share": 0.48,
            "reference_cash": 0.47,
            "notice_url": (
                "https://file.finance.sina.com.cn/"
                "211.154.219.97:9494/MRGG/CNSESH_STOCK/2026/2026-10/2026-10-28/"
                "12665924.PDF"
            ),
            "notice_sha256": (
                "b8248df115c290989a58b9cf1bf0a8ccfc6283cb909eadaac4c35f9564d289a5"
            ),
            "observed_at": "2026-12-05T02:23:36.350279+00:00",
        }
    ),
    DifferentialDistributionReference.model_validate(
        {
            "source_ticker": "601618.SH",
            "notice_date": "2026-11-20",
            "record_date": "2026-11-25",
            "ex_date": "2026-11-26",
            "pay_date": "2026-11-26",
            "cash_per_share": 0.056,
            "reference_cash": 0.055,
            "notice_url": (
                "https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/listedinfo/"
                "announcement/c/new/2026-11-20/601618_20261120_TYYA.pdf"
            ),
            "notice_sha256": (
                "76521e94d836bc5b3397e619a2537ceba04995f998bd81a57f45d414af401176"
            ),
            "observed_at": "2026-12-05T02:23:36.367737+00:00",
        }
    ),
    DifferentialDistributionReference.model_validate(
        {
            "source_ticker": "002601.SZ",
            "notice_date": "2026-11-20",
            "record_date": "2026-11-26",
            "ex_date": "2026-11-27",
            "pay_date": "2026-11-27",
            "cash_per_share": 0.3,
            "reference_cash": 0.2917475,
            "notice_url": "https://static.cninfo.com.cn/finalpage/2026-11-20/1225679899.PDF",
            "notice_sha256": (
                "d1b4b6e5b9e0b944de4a13dc5aa6b935bfe514926325d02a339b621b63fc451d"
            ),
            "observed_at": "2026-12-05T02:23:36.343436+00:00",
        }
    ),
)


ISSUER_CASH_DIVIDENDS = (
    IssuerCashDividend.model_validate(
        {
            "source_ticker": "600882.SH",
            "report_date": "2026-06-30",
            "notice_date": "2026-11-23",
            "record_date": "2026-11-26",
            "ex_date": "2026-11-27",
            "pay_date": "2026-11-27",
            "cash_per_share": 0.2,
            "reference_cash": 0.2,
            "notice_url": (
                "https://file.finance.sina.com.cn/211.154.219.97:9494/MRGG/CNSESH_"
                "STOCK/2026/2026-11/2026-11-23/12717877.PDF"
            ),
            "notice_sha256": (
                "e6031d78477a0a4a2d23f95860fd10e2e4dc21d4a0bc0fa84ad05c6737e34639"
            ),
            "observed_at": "2026-12-05T02:21:05.480394+00:00",
        }
    ),
    IssuerCashDividend.model_validate(
        {
            "source_ticker": "000333.SZ",
            "report_date": "2026-06-30",
            "notice_date": "2026-11-23",
            "record_date": "2026-11-27",
            "ex_date": "2026-11-30",
            "pay_date": "2026-11-30",
            "cash_per_share": 0.5,
            "reference_cash": 0.4847312,
            "notice_url": (
                "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1123/20261"
                "12301326_c.pdf"
            ),
            "notice_sha256": (
                "aa7d848a2292b644721c2e1b4eefb02c7692cd2389f0d4474a7dd05622b3bf2d"
            ),
            "observed_at": "2026-12-05T02:21:06.450960+00:00",
        }
    ),
    IssuerCashDividend.model_validate(
        {
            "source_ticker": "601816.SH",
            "report_date": "2026-06-30",
            "notice_date": "2026-11-27",
            "record_date": "2026-12-02",
            "ex_date": "2026-12-03",
            "pay_date": "2026-12-03",
            "cash_per_share": 0.0789,
            "reference_cash": 0.0789,
            "notice_url": (
                "https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/listed"
                "info/announcement/c/new/2026-11-27/601816_20261127_CE11.pdf"
            ),
            "notice_sha256": (
                "7b805c31cd2e694a5a87c715018420061a8d9ea52178159590b25af4b8e97900"
            ),
            "observed_at": "2026-12-05T02:21:05.743190+00:00",
        }
    ),
)


@cache
def reviewed_nonholder_distributions() -> tuple[DividendAmountRuling, ...]:
    """Issuer originals are shared by every research profile."""
    path = files("ditto_data.services").joinpath("nonholder_distributions.json")
    return TypeAdapter(tuple[DividendAmountRuling, ...]).validate_json(
        path.read_bytes()
    )


def _amount_ruling_anchor(ruling: DividendAmountRuling, frame: pl.DataFrame) -> pl.Expr:
    event = (pl.col("source_ticker") == ruling.source_ticker) & (
        pl.col("ex_dividend_date") == ruling.ex_date
    )
    terms = ruling.nonholder_distribution
    if terms is None:
        return event
    required = {
        "record_date",
        "share_listing_date",
        "implementation_date",
        "gross_dividend_per_share",
        "dividend_per_share",
        "pay_date",
        "taxable_share_income",
        "stock_dividend_ratio",
        "capitalization_ratio",
        "bonus_ratio",
    }
    if not required.issubset(frame.columns):
        return pl.lit(False)
    return (
        event
        & (pl.col("record_date") == terms.record_date)
        & (pl.col("share_listing_date") == terms.provider_listing_date)
        & (pl.col("implementation_date") == terms.notice_date)
        & (pl.col("stock_dividend_ratio") == terms.provider_share_ratio)
        & (pl.col("capitalization_ratio") == terms.provider_share_ratio)
        & (pl.col("bonus_ratio").fill_null(0.0) == 0)
    )


def _fact_free_stubs(frame: pl.DataFrame) -> pl.Expr:
    """True per row where no fact column carries any claim (source stub row)."""
    claims = [
        pl.col(column).is_not_null()
        for column in _FACT_CLAIM_COLUMNS
        if column in frame.columns
    ]
    # dividend_per_share 的 0.0 与 null 同为无主张（占位行实测形态）。
    if "dividend_per_share" in frame.columns:
        claims.append(pl.col("dividend_per_share") > 0)
    return ~pl.any_horizontal(claims)


# 票 local-030：同公告的净额伴随行（源端把 cash_div 与 dividend 分行返回，
# 601966 形态：每次公告成对出现 gross 完整行 + net 视图行）。net 视图行
# 无任何可入账主张（引擎消费 gross 口径），除权日声明由同事件完整行承载。
_NET_VIEW_COLUMNS = (
    "gross_dividend_per_share",
    "stock_dividend_ratio",
    "record_date",
    "pay_date",
    "implementation_date",
)


def _net_view_rows(frame: pl.DataFrame) -> pl.Expr | None:
    """True per row that is a bare net-view companion (no payable facts)."""
    if not set(_NET_VIEW_COLUMNS).issubset(frame.columns):
        return None
    return pl.all_horizontal(pl.col(_NET_VIEW_COLUMNS).is_null())


def cash_adjusted_suspension_marks(
    bars: pl.DataFrame, events: tuple[tuple[int, date, float, float], ...]
) -> pl.DataFrame:
    """Deduct known cash rights from carried cum-dividend quotes, never signal bars."""
    if events and bars.filter(pl.col("is_valuation_only").fill_null(False)).height:
        keys = ["instrument_id", "valuation_date"]
        valuation = pl.col("is_valuation_only").fill_null(False)
        indexed = bars.with_row_index("_valuation_row")
        marks = indexed.filter(valuation)
        intervals = marks.group_by(keys).agg(
            pl.col("trade_date").max().alias("_last_mark")
        )
        changes = (
            pl.DataFrame(
                events,
                schema={
                    "instrument_id": pl.Int64,
                    "_ex_date": pl.Date,
                    "_cash": pl.Float64,
                    "_shares": pl.Float64,
                },
                orient="row",
            )
            .with_row_index("_event")
            .join(intervals, on="instrument_id")
            .filter(
                (pl.col("_ex_date") > pl.col("valuation_date"))
                & (pl.col("_ex_date") <= pl.col("_last_mark"))
            )
            .sort("_ex_date", "_event")
            .with_columns((1 + pl.col("_shares")).cum_prod().over(keys).alias("_ratio"))
            .with_columns(
                (pl.col("_cash") * pl.col("_ratio") / (1 + pl.col("_shares")))
                .cum_sum()
                .over(keys)
                .alias("_deduction")
            )
            .select(*keys, "_ex_date", "_ratio", "_deduction")
            .unique(subset=[*keys, "_ex_date"], keep="last", maintain_order=True)
            .sort("_ex_date")
        )
        # Composition of (price - cash) / (1 + shares), reset at each real
        # quote anchor. Backward joins cannot apply a future ex event.
        marks = (
            marks.sort("trade_date")
            .join_asof(
                changes,
                left_on="trade_date",
                right_on="_ex_date",
                by=keys,
                check_sortedness=False,
            )
            .with_columns(
                (
                    (pl.col(column) - pl.col("_deduction").fill_null(0))
                    / pl.col("_ratio").fill_null(1)
                ).alias(column)
                for column in ("open", "high", "low", "close", "pre_close")
            )
        )
        bars = (
            pl.concat([indexed.filter(~valuation), marks.select(indexed.columns)])
            .sort("_valuation_row")
            .drop("_valuation_row")
        )
    if bars.filter((pl.col("close") <= 0) | ~pl.col("close").is_finite()).height:
        raise ValueError("cash dividend exceeds retained suspension valuation")
    return bars


def _ruling_lookup_rows(
    rulings: tuple[DividendDistributionRuling, ...],
) -> tuple[list[dict[str, object | None]], list[dict[str, object | None]]]:
    """按锚分桶成 join 查表行；同锚重复裁决响亮失败。"""
    seen: set[tuple[str, date]] = set()
    record_rows: list[dict[str, object | None]] = []
    announcement_rows: list[dict[str, object | None]] = []
    for ruling in rulings:
        keyed = ruling.record_date or ruling.announcement_date
        key = (ruling.source_ticker, keyed)
        if key in seen:
            raise ValueError(
                "duplicate dividend distribution ruling: "
                + f"{ruling.source_ticker} {keyed}"
            )
        seen.add(key)
        rows = record_rows if ruling.record_date is not None else announcement_rows
        anchor = "record_date" if ruling.record_date is not None else "effective_from"
        rows.append(
            {
                "source_ticker": ruling.source_ticker,
                anchor: keyed,
                "anchor_date": keyed,
                "ruling_ex": ruling.ex_date,
                "is_drop": ruling.ex_date is None,
                "basis": ruling.basis,
            }
        )
    return record_rows, announcement_rows


def apply_dividend_distribution_rulings(
    frame: pl.DataFrame, rulings: tuple[DividendDistributionRuling, ...]
) -> pl.DataFrame:
    """
    Apply adjudicated ex-date rulings before the fail-closed gate (local-027).

    匹配锚：``record_date`` 非空的裁决按 (source_ticker, record_date) 命中
    「实施」行；record 缺失的行退回 (source_ticker, effective_from)。裁决
    逐行生效：``ex_date`` 非空=回填除权日（与行内已有源 ex 不同=真冲突
    响亮失败）；``ex_date`` 缺空=非持有人分配（重整/定向转增/误标未实施），
    仅剔除缺 ex 的噪声变体——同键带源 ex 的孪生行保留为权威事件行。
    未匹配任何裁决的缺 ex 行原样保留，由 ``implemented_cash_dividends``
    的门继续 fail-closed。
    """
    if not rulings:
        return frame

    record_rows, announcement_rows = _ruling_lookup_rows(rulings)
    others = frame.filter(pl.col("div_proc") != "实施")
    implemented = frame.filter(pl.col("div_proc") == "实施").with_row_index("_row")

    def _lookup_schema(key: str) -> dict[str, type[pl.DataType]]:
        return {
            "source_ticker": pl.String,
            key: pl.Date,
            "anchor_date": pl.Date,
            "ruling_ex": pl.Date,
            "is_drop": pl.Boolean,
            "basis": pl.String,
        }

    def anchored(rows: pl.DataFrame, df: pl.DataFrame, column: str) -> pl.DataFrame:
        if rows.is_empty():
            return df.with_columns(
                pl.lit(False).alias("ruled"),
                pl.lit(None, dtype=pl.Date).alias("anchor_date"),
                pl.lit(None, dtype=pl.Date).alias("ruling_ex"),
                pl.lit(False).alias("is_drop"),
                pl.lit(None, dtype=pl.String).alias("basis"),
            )
        return df.join(rows, on=["source_ticker", column], how="left").with_columns(
            pl.col("ruling_ex")
            .is_not_null()
            .or_(pl.col("is_drop"))
            .fill_null(False)
            .alias("ruled")
        )

    # record 锚优先；未命中再退公告锚，二者裁决不同时以 record 为准。
    record_lookup = pl.DataFrame(record_rows, schema=_lookup_schema("record_date"))
    announcement_lookup = pl.DataFrame(
        announcement_rows, schema=_lookup_schema("effective_from")
    )
    record_matched = anchored(record_lookup, implemented, "record_date")
    if announcement_lookup.is_empty():
        matched = record_matched
    else:
        ann_matched = anchored(
            announcement_lookup,
            record_matched.filter(~pl.col("ruled")).drop(
                "ruled", "anchor_date", "ruling_ex", "is_drop", "basis"
            ),
            "effective_from",
        ).select(record_matched.columns)
        matched = pl.concat(
            [
                record_matched.filter(pl.col("ruled")),
                ann_matched,
            ],
            how="vertical_relaxed",
        ).sort("_row")

    # 同键已带源 ex 的行：与回填裁决不同=真冲突；排除裁决只剔缺 ex 的
    # 噪声变体，带 ex 孪生行保留为权威（源端双变体并存形态，如 000972）。
    conflicts = matched.filter(
        pl.col("ruled")
        & pl.col("ex_dividend_date").is_not_null()
        & pl.col("ruling_ex").is_not_null()
        & (pl.col("ruling_ex") != pl.col("ex_dividend_date"))
    )
    if conflicts.height:
        bad = conflicts.row(0, named=True)
        raise ValueError(
            "dividend ruling conflicts with source ex date; re-adjudicate: "
            + f"{bad['source_ticker']} {bad['ex_dividend_date']} != {bad['ruling_ex']}"
        )
    # 排除裁决不得静默吞掉同锚的**其他应付事件**（对抗轴 F1）：现金主张
    # 不同（gross 归一 null≡0.0 后仍 distinct）=真不同应付，逐事件裁定；
    # 送转比率/日期在同锚内的差异是公告修订形态（如 300116 双行），剔除
    # 语义覆盖、无损放行。
    dropped = matched.filter(pl.col("ruled") & pl.col("is_drop").fill_null(False))
    multi_event = dropped.group_by("source_ticker", "anchor_date").agg(
        pl.col("gross_dividend_per_share").fill_null(0.0).n_unique().alias("gross_nu")
    )
    if multi_event.filter(pl.col("gross_nu") > 1).height:
        raise ValueError(
            "drop ruling anchor covers multiple distinct events; "
            + "adjudicate each event separately"
        )
    kept = (
        matched.with_columns(
            pl.coalesce("ex_dividend_date", "ruling_ex").alias("ex_dividend_date")
        )
        .filter(
            ~(pl.col("is_drop").fill_null(False))
            | pl.col("ex_dividend_date").is_not_null()
        )
        .drop("_row", "ruled", "anchor_date", "ruling_ex", "is_drop", "basis")
    )
    # shortcut: loguru 裸 logger 丢弃 kwargs，留证字段须 f-string 内联
    ex_filled = matched.filter(
        pl.col("ruling_ex").is_not_null() & pl.col("ex_dividend_date").is_null()
    ).height
    non_distribution_dropped = matched.filter(
        pl.col("is_drop").fill_null(False) & pl.col("ex_dividend_date").is_null()
    ).height
    logger.info(
        f"Dividend distribution rulings applied rulings={len(rulings)} "
        + f"ex_filled={ex_filled} "
        + f"non_distribution_dropped={non_distribution_dropped}"
    )
    return (
        pl.concat([others, kept.select(frame.columns)])
        if others.height
        else (kept.select(frame.columns))
    )


def _ruled_variant_rows(
    ruling: DividendAmountRuling,
    group: pl.DataFrame,
    announcement_axis: pl.Expr,
    on_unverified_cash: Callable[[pl.DataFrame], None] | None,
) -> pl.DataFrame:
    """Collapse each keep variant to its latest-announcement row (local-030)."""
    if ruling.nonholder_distribution:
        ruling.nonholder_distribution.verify_notice()
        gross = pl.col("gross_dividend_per_share")
        net = pl.col("dividend_per_share").fill_null(0.0)
        tax = pl.col("taxable_share_income").fill_null(0.0)
        cash = group.filter(
            (gross.fill_null(0.0) != 0)
            | (net != 0)
            | pl.col("pay_date").is_not_null()
            | (tax != 0)
        )
        supported = (
            gross.is_finite()
            & (gross > 0)
            & net.is_finite()
            & net.is_between(0, gross)
            & (pl.col("pay_date") >= pl.col("ex_dividend_date"))
            & (tax == 0)
        ).fill_null(False)
        disputed = cash.filter(~supported)
        if disputed.height:
            if on_unverified_cash is None:
                raise ValueError(
                    f"unverified cash terms: {ruling.source_ticker} {ruling.ex_date}"
                )
            on_unverified_cash(disputed)
        # The issuer identifies the entire matching stock leg as nonpayable.
        # An independently specified cash leg remains payable on its own terms.
        return cash.filter(supported).with_columns(
            pl.lit(0.0).alias("stock_dividend_ratio"),
            pl.lit(0.0).alias("capitalization_ratio"),
        )
    if not ruling.keep:
        # 空 keep=裁定非应付事件（重整非持有人分配/净负腿），整组剔除。
        # shortcut: loguru 裸 logger 丢弃 kwargs，留证字段须 f-string 内联
        logger.info(
            f"Dividend amount ruling dropped event group {ruling.source_ticker} "
            + f"{ruling.ex_date.isoformat()} rows={group.height}"
        )
        return group.clear()
    gross = pl.col("gross_dividend_per_share").fill_null(0.0)
    ratio = pl.col("stock_dividend_ratio").fill_null(0.0)
    group = group.with_row_index("_ruling_row")
    per_keep_rows: list[pl.DataFrame] = []
    taken: list[int] = []
    for keep_gross, keep_ratio in ruling.keep:
        matched = group.filter(
            ((gross - keep_gross).abs() <= _AMOUNT_EPSILON * max(1.0, abs(keep_gross)))
            & (
                (ratio - keep_ratio).abs()
                <= _AMOUNT_EPSILON * max(1.0, abs(keep_ratio))
            )
        )
        # 对抗轴 F3：keep 变体容差互相重叠时同一物理行不得双计。
        pair = matched.filter(~pl.col("_ruling_row").is_in(taken)) if taken else matched
        if pair.height == 0:
            if matched.height:
                raise ValueError(
                    "dividend amount ruling keep variants overlap: "
                    + f"{ruling.source_ticker} {ruling.ex_date}"
                )
            raise ValueError(
                "dividend amount ruling keeps no variant: "
                + f"{ruling.source_ticker} {ruling.ex_date}"
            )
        taken.extend(pair["_ruling_row"].to_list())
        # 每个 keep 变体按公告轴选晚坍缩为一行（精度对/重复观察）。
        per_keep_rows.append(
            pair.with_columns(announcement_axis)
            .sort(
                ["_announcement", "source_snapshot_id"],
                descending=[True, False],
                nulls_last=True,
            )
            .head(1)
            .drop("_announcement", "_ruling_row")
        )
    return _apply_ruling_overrides(
        pl.concat(per_keep_rows, how="vertical_relaxed"), ruling
    )


def _apply_ruling_overrides(
    kept: pl.DataFrame, ruling: DividendAmountRuling
) -> pl.DataFrame:
    """
    Apply adjudicated fact corrections to kept rows.

    票 #766 残留清偿：``share_listing_date``/``ratio_override`` 是公告权威
    对保留行的上市日/送转比修正（源端变体仅载总转增比或错误上市日），
    仅对 ratio>0 的保留行生效。``announcement_date`` 修正实施公告日
    （重写 implementation_date——builder 公告轴来源），对全部保留行生效；
    置值须早于登记日由下游 Distribution 不变量终判。送转类两字段任一
    非空而保留行无送转腿=响亮失败（配置 typo 防护）。ratio_override 置
    纯转增形（bonus=0、cap=value），与分解和校验同构。
    """
    if (
        ruling.share_listing_date is None
        and ruling.ratio_override is None
        and ruling.announcement_date is None
    ):
        return kept
    share_rows = pl.col("stock_dividend_ratio").fill_null(0.0) > 0
    if (
        ruling.share_listing_date is not None or ruling.ratio_override is not None
    ) and not kept.filter(share_rows).height:
        raise ValueError(
            "dividend amount ruling overrides target no share variants: "
            + f"{ruling.source_ticker} {ruling.ex_date}"
        )
    assignments: list[pl.Expr] = []
    if ruling.announcement_date is not None:
        assignments.append(
            pl.lit(ruling.announcement_date).alias("implementation_date")
        )
    if ruling.share_listing_date is not None:
        assignments.append(
            pl.when(share_rows)
            .then(pl.lit(ruling.share_listing_date))
            .otherwise(pl.col("share_listing_date"))
            .alias("share_listing_date")
        )
    if ruling.ratio_override is not None:
        assignments.extend(
            [
                pl.when(share_rows)
                .then(pl.lit(ruling.ratio_override))
                .otherwise(pl.col("stock_dividend_ratio"))
                .alias("stock_dividend_ratio"),
                pl.when(share_rows)
                .then(pl.lit(0.0))
                .otherwise(pl.col("bonus_ratio"))
                .alias("bonus_ratio"),
                pl.when(share_rows)
                .then(pl.lit(ruling.ratio_override))
                .otherwise(pl.col("capitalization_ratio"))
                .alias("capitalization_ratio"),
            ]
        )
    return kept.with_columns(assignments)


def apply_dividend_amount_rulings(
    frame: pl.DataFrame,
    rulings: tuple[DividendAmountRuling, ...],
    *,
    end: str,
    on_unverified_cash: Callable[[pl.DataFrame], None] | None = None,
) -> pl.DataFrame:
    """
    Keep adjudicated economic variants for same-event conflict groups (local-030).

    匹配锚：``(source_ticker, ex_dividend_date)``。组内行按 (gross, ratio)
    归一（null≡0.0，与引擎门内归一同语义）后与 ``keep`` 变体相对容差匹配
    ——每个 keep 变体按公告轴选晚坍缩为一行（重复观察/精度对不重复入账），
    缺席变体行剔除；空 ``keep``=整组剔除（裁定非应付事件，票 #766 残留
    清偿）。可选 ``share_listing_date``/``ratio_override`` 对保留后的送转行
    做公告权威修正。裁决行打 ``_amount_ruled`` 标记，下游冲突门的「变体
    缺席最新公告」撤回判定对其豁免（裁决即终局）。

    裁剪稳健（对抗轴 F1）：冻结帧受 roster 成员与 ``knowledge_date <= end``
    窗口约束——``ex_date > end`` 的窗口外裁决与 ticker 不在帧内的子池外
    裁决直接跳过（合法的历史窗口/子池回测不因裁决清单崩溃）；窗口内且
    ticker 在帧内却锚不到组/keep 无匹配=响亮失败（配置 typo 防护）。
    非「实施」行不受影响。
    """
    if not rulings:
        return frame
    if not {"source_ticker", "ex_dividend_date"}.issubset(frame.columns):
        raise ValueError("amount rulings require source_ticker and ex columns")
    # 与撤回门同一公告轴（行级 coalesce，对抗轴 F4 一致性）。
    announcement_axis = (
        pl.coalesce("knowledge_date", "implementation_date")
        if "knowledge_date" in frame.columns
        else pl.col("implementation_date")
    ).alias("_announcement")
    window_end = date.fromisoformat(end)
    frame_tickers = frame["source_ticker"].unique().to_list()
    applicable = [
        ruling
        for ruling in rulings
        if ruling.source_ticker in frame_tickers
        and (
            ruling.ex_date <= window_end
            or (ruling.issuer_notice and ruling.issuer_notice.notice_date <= window_end)
        )
    ]
    seen: set[tuple[str, date]] = set()
    for ruling in applicable:
        key = (ruling.source_ticker, ruling.ex_date)
        if key in seen and (
            not ruling.nonholder_distribution
            or frame.filter(
                pl.col("source_ticker") == ruling.source_ticker,
                pl.col("ex_dividend_date") == ruling.ex_date,
                pl.col("div_proc") == "实施",
            ).height
        ):
            raise ValueError(
                "duplicate dividend amount ruling: "
                + f"{ruling.source_ticker} {ruling.ex_date}"
            )
        seen.add(key)
    skipped = len(rulings) - len(applicable)
    if not applicable:
        if skipped:
            logger.info(
                "Dividend amount rulings skipped (outside window/roster) "
                + f"rulings={skipped}"
            )
        return frame
    implemented = frame.filter(pl.col("div_proc") == "实施")
    others = frame.filter(pl.col("div_proc") != "实施").with_columns(
        pl.lit(False).alias("_amount_ruled")
    )
    ungoverned = implemented.with_columns(pl.lit(False).alias("_amount_ruled"))
    kept: list[pl.DataFrame] = [others] if others.height else []
    for ruling in applicable:
        anchor = _amount_ruling_anchor(ruling, ungoverned)
        group = ungoverned.filter(anchor)
        if group.is_empty() and (
            ruling.ex_date > window_end or ruling.nonholder_distribution
        ):
            continue
        if group.height == 0:
            raise ValueError(
                "dividend amount ruling anchors no rows: "
                + f"{ruling.source_ticker} {ruling.ex_date}"
            )
        kept.append(
            _ruled_variant_rows(
                ruling, group, announcement_axis, on_unverified_cash
            ).with_columns(pl.lit(True).alias("_amount_ruled"))
        )
        # 对抗轴 F1：ex 为 null 的行 anchor 比较为 null，~null=null 会被
        # filter 丢弃——fill_null 后仅移除本裁决组，同 ticker 缺 ex 行留给
        # distribution 裁决与门 fail-closed。
        ungoverned = ungoverned.filter(~anchor.fill_null(False))
    kept.append(ungoverned)
    result = pl.concat(kept, how="vertical_relaxed")
    # shortcut: loguru 裸 logger 丢弃 kwargs，留证字段须 f-string 内联
    rows_kept = result.filter(pl.col("_amount_ruled")).height
    logger.info(
        f"Dividend amount rulings applied rulings={len(applicable)} "
        + f"skipped_out_of_scope={skipped} rows_before={implemented.height} "
        + f"rows_kept={rows_kept}"
    )
    return result.select([*frame.columns, "_amount_ruled"])


def _reject_retired_variants(frame: pl.DataFrame, economic: list[str]) -> None:
    """
    Fail closed on economic variants absent from their latest announcement.

    票 local-028/030 冲突门：经济变体缺席最新公告=公告修订撤回/替换。
    公告轴行级 coalesce（knowledge_date 优先、行值缺失退 implementation_date）；
    金额裁决行（``_amount_ruled``）已逐事件终局，豁免本判定。
    """
    announcement_axis = (
        pl.coalesce("knowledge_date", "implementation_date")
        if "knowledge_date" in frame.columns
        else pl.col("implementation_date")
    ).alias("_announcement")
    variant_columns = [
        fact for fact in economic if fact not in ("instrument_id", "ex_dividend_date")
    ]
    adjudicated = (
        frame.filter(~pl.col("_amount_ruled").fill_null(False))
        if "_amount_ruled" in frame.columns
        else frame
    )
    retired_variants = (
        adjudicated.with_columns(announcement_axis)
        .select(
            "instrument_id",
            "ex_dividend_date",
            "_announcement",
            pl.struct(variant_columns).alias("_variant"),
        )
        .unique()
        .join(
            adjudicated.with_columns(announcement_axis)
            .filter(
                pl.col("_announcement")
                == pl.col("_announcement")
                .max()
                .over("instrument_id", "ex_dividend_date")
            )
            .select(
                "instrument_id",
                "ex_dividend_date",
                pl.struct(variant_columns).alias("_variant"),
            )
            .unique(),
            on=["instrument_id", "ex_dividend_date", "_variant"],
            how="anti",
        )
        # 无公告轴值的行不构成撤回证据（无法判定新旧）。
        .filter(pl.col("_announcement").is_not_null())
    )
    if retired_variants.height:
        raise ValueError("conflicting dividend revisions; reconcile source facts")


def _drop_claim_free_rows(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Strip stub and net-view companion rows that carry no payable claim.

    票 local-027：事实字段全空的占位行剔除。票 local-030：同公告的净额
    伴随行与孤立事件声明行（gross/ratio/日期链全空）无可入账主张——前者
    由同事件完整行承载权利，后者是源端残缺申报（全池 359 组实测，含 net
    带预告金额的形态：净额无法换算税前口径，引擎不消费），统一剔除并
    留证。逐组 (ticker, ex) 明细留证（对抗轴 F3：形状增长可对账、非静默）。
    """
    frame = frame.filter(~_fact_free_stubs(frame))
    net_view = _net_view_rows(frame)
    if net_view is not None and frame.filter(net_view).height:
        dropping = frame.filter(net_view)
        identity_columns = (
            ["source_ticker", "ex_dividend_date"]
            if "source_ticker" in dropping.columns
            else ["ex_dividend_date"]
        )
        identities = dropping.select(identity_columns).unique()
        samples = [
            "@".join(str(value) for value in row.values())
            for row in identities.head(5).iter_rows(named=True)
        ]
        # shortcut: loguru 裸 logger 丢弃 kwargs，留证字段须 f-string 内联
        logger.info(
            f"Dividend net-view companion rows dropped rows={dropping.height} "
            + f"groups={identities.height} samples={samples}"
        )
        frame = frame.filter(~net_view)
    return frame


def implemented_cash_dividends(
    frame: pl.DataFrame,
    *,
    start: str,
    end: str,
    valuation_bars: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Require independent dates, share ratios and issuer tax evidence."""
    facts = [
        "instrument_id",
        "div_proc",
        "record_date",
        "ex_dividend_date",
        "pay_date",
        "implementation_date",
        "gross_dividend_per_share",
        "stock_dividend_ratio",
    ]
    if not set(facts).issubset(frame.columns):
        raise ValueError(
            "retained dividend lacks implementation/cash/share facts; recollect v4"
        )
    frame = frame.filter(pl.col("div_proc") == "实施")
    frame = _drop_claim_free_rows(frame)
    if frame["ex_dividend_date"].null_count():
        raise ValueError("implemented dividend lacks ex date")
    original_columns = frame.columns
    needed = pl.col("ex_dividend_date") >= date.fromisoformat(start)
    if valuation_bars is not None and "is_valuation_only" in valuation_bars.columns:
        intervals = (
            valuation_bars.filter(pl.col("is_valuation_only"))
            .group_by("instrument_id", "valuation_date")
            .agg(pl.col("trade_date").max().alias("_valuation_end"))
        )
        carried = (
            frame.filter(~needed)
            .join(intervals, on="instrument_id")
            .filter(
                (pl.col("ex_dividend_date") > pl.col("valuation_date"))
                & (pl.col("ex_dividend_date") <= pl.col("_valuation_end"))
            )
            .select("instrument_id", "ex_dividend_date")
            .unique()
            .with_columns(pl.lit(True).alias("_carried"))
        )
        frame = frame.join(
            carried, on=["instrument_id", "ex_dividend_date"], how="left"
        )
        needed = needed | pl.col("_carried").fill_null(False)
    frame = frame.filter(
        needed
        & (
            (pl.col("record_date") <= date.fromisoformat(end))
            | (pl.col("ex_dividend_date") <= date.fromisoformat(end))
        )
    ).select(original_columns)
    if frame.filter(
        pl.col("stock_dividend_ratio").is_null()
        | ~pl.col("stock_dividend_ratio").is_finite()
        | (pl.col("stock_dividend_ratio") < 0)
    ).height:
        raise ValueError("unknown stock distribution ratio")
    # 票 local-030：纯资本公积转增（无送股）源端不申报 bonus_ratio——
    # 分解列 null≡0.0 归一（cap=ratio、listing 齐的 1,543 组实测形态）；
    # 分解和校验（bonus+cap≈ratio）守住「全缺」与「分解矛盾」的 fail-closed。
    if {"bonus_ratio", "capitalization_ratio"}.issubset(frame.columns):
        frame = frame.with_columns(
            pl.col("bonus_ratio").fill_null(0.0),
            pl.col("capitalization_ratio").fill_null(0.0),
        )
    facts += _share_facts(frame)
    # 票 local-030：纯送转事件（ratio>0）源端不申报现金总额——gross
    # null≡0.0（无现金腿语义，848 组实测）。变体级填充（对抗轴 F2 精确
    # 化）：仅当同 (instrument_id, ex, ratio) 变体内没有非 null gross 行
    # 时才归一——「同 ratio 的现金行孪生变体」（0.3,0.5)+(null,0.5) 形态）
    # 保持 null 由下方门响亮失败（防现金腿静默零化/送转比双计）；ratio
    # 独立的拆分申报（现金腿 ratio=0 + 送转腿 ratio>0）各自成分独立、
    # 送转腿照常归一；带 pay_date 主张的 null-gross 行不归一（有现金
    # 支付主张却缺总额=真缺申报）。
    # 现金腿判定用 gross > 0（0.0 与 null 同为无现金主张——纯送转事件
    # 跨公告 0.0/null 孪生归一放行，797 组实测形态）。
    cash_claimed_pairs = (
        frame.filter(pl.col("gross_dividend_per_share") > 0)
        .select("instrument_id", "ex_dividend_date", "stock_dividend_ratio")
        .unique()
        .with_columns(pl.lit(True).alias("_variant_has_cash"))
    )
    frame = (
        frame.join(
            cash_claimed_pairs,
            on=["instrument_id", "ex_dividend_date", "stock_dividend_ratio"],
            how="left",
        )
        .with_columns(
            pl.when(
                (pl.col("stock_dividend_ratio") > 0)
                & pl.col("gross_dividend_per_share").is_null()
                & pl.col("pay_date").is_null()
                & ~pl.col("_variant_has_cash").fill_null(False)
            )
            .then(pl.lit(0.0))
            .otherwise(pl.col("gross_dividend_per_share"))
            .alias("gross_dividend_per_share")
        )
        .drop("_variant_has_cash")
    )
    if frame.filter(
        pl.col("gross_dividend_per_share").is_null()
        | ~pl.col("gross_dividend_per_share").is_finite()
        | (pl.col("gross_dividend_per_share") < 0)
    ).height:
        raise ValueError("unknown gross dividend")
    frame = frame.filter(
        (pl.col("gross_dividend_per_share") > 0) | (pl.col("stock_dividend_ratio") > 0)
    )
    if (
        frame.select("record_date", "implementation_date")
        .null_count()
        .sum_horizontal()
        .sum()
    ):
        raise ValueError("unknown dividend implementation dates")
    if frame.filter(
        (pl.col("gross_dividend_per_share") > 0) & pl.col("pay_date").is_null()
    ).height:
        raise ValueError("unknown dividend implementation dates")
    # 票 local-028：同事件公告时间戳修订变体（601939 2008 实施公告日双行）
    # 选晚放行——经济事实全同、仅实施公告日不同=同一事件的公告修订，
    # 晚者=更正后的实施公告；经济事实差异仍 fail-closed。
    # 票 local-030：经济事实不同的多行分三类——①同一公告宣告的多笔应付
    # （年报+特别分红同除权日，601966/601088 形态）放行全部；②多笔被
    # 多个公告重复宣告（301308/002043 形态：金额不变、公告逐次补全），
    # 以最新公告为准——全部变体在最新公告齐现=无撤回，放行全集；③有
    # 变体缺席最新公告=公告修订撤回/替换（002709 0.1→0.3、000738
    # 0.021→0.041 形态），仍 fail-closed 等逐事件裁定（金额裁决清单在
    # config，证据随票）。判定细节见 ``_reject_retired_variants``。
    economic = [fact for fact in facts if fact != "implementation_date"]
    _reject_retired_variants(frame, economic)
    selected = frame.sort(
        ["implementation_date", "source_snapshot_id"], descending=[True, False]
    ).unique(subset=economic, keep="first", maintain_order=True)
    if "_amount_ruled" in selected.columns:
        selected = selected.drop("_amount_ruled")
    return _merge_same_record_payables(selected).sort("source_snapshot_id")


def _merge_same_record_payables(selected: pl.DataFrame) -> pl.DataFrame:
    """
    Collapse multi-pay declarations sharing one record/ex date into one payable.

    票 local-033 第二批：年报+特别分红同登记日（601318 0.2+1.0、600188
    3.07+1.23+送0.5、601828 0.034+0.046 等全池 12 组）是同一权益分派的
    分项申报——下游 Distribution 身份=（instrument, record），多行必撞
    ``conflicting dividend revision``。按（instrument, record, ex）合并：
    gross/ratio/分解列求和（与跳变合计口径一致、分解和不变量保持）、
    pay/listing 取最大（单上市日模型下较早腿流通时点保守推迟=已接受
    折衷）、公告轴（implementation/knowledge）取最晚腿——合计应付仅在
    最后一腿宣告后可知（PIT，对抗轴 E1）。同最新公告齐现的矛盾主张按
    分项求和语义处理（对抗轴 W2：与门④「同一公告多笔放行全部」一脉，
    钉测试）。其余事实取最大 gross 腿锚。合并留证日志。
    """
    identity = ["instrument_id", "record_date", "ex_dividend_date"]
    multi = selected.group_by(identity).len().filter(pl.col("len") > 1).height
    if not multi:
        return selected
    maximized = [
        name
        for name in (
            "pay_date",
            "share_listing_date",
            "implementation_date",
            "knowledge_date",
        )
        if name in selected.columns
    ]
    summed_extra = [
        name
        for name in ("bonus_ratio", "capitalization_ratio")
        if name in selected.columns
    ]
    anchor = (
        selected.sort(
            ["gross_dividend_per_share", "source_snapshot_id"],
            descending=[True, False],
            nulls_last=True,
        )
        .group_by(identity)
        .agg(pl.all().first())
        .drop(
            "gross_dividend_per_share",
            "stock_dividend_ratio",
            *maximized,
            *summed_extra,
        )
    )
    summed = selected.group_by(identity).agg(
        pl.col("gross_dividend_per_share").sum(),
        pl.col("stock_dividend_ratio").sum(),
        *[pl.col(name).sum() for name in summed_extra],
        *[pl.col(name).max() for name in maximized],
    )
    merged = summed.join(anchor, on=identity, how="left")
    # shortcut: loguru 裸 logger 丢弃 kwargs，留证字段须 f-string 内联
    logger.info(f"Dividend same-record multi-pay declarations merged groups={multi}")
    return merged.select(selected.columns)


def _share_facts(frame: pl.DataFrame) -> list[str]:
    """
    Validate share-only requirements without inventing facts for cash events.

    票 local-029 裁决 A（税会分离）：ratio/listing 是送转入账的必要事实，
    永远强制；发行商税务证据缺省视为无税假设放行，有值时整组校验一致性
    ——补税会计仅在证据供给（StockDistributionTerms 通道）时生效。
    """
    shares = frame.filter(pl.col("stock_dividend_ratio") > 0)
    share_facts = [
        "bonus_ratio",
        "capitalization_ratio",
        "share_listing_date",
        "taxable_share_income",
        "share_tax_basis",
        "share_tax_knowledge_date",
    ]
    listing_facts = [
        "bonus_ratio",
        "capitalization_ratio",
        "share_listing_date",
    ]
    tax_facts = [
        "taxable_share_income",
        "share_tax_basis",
        "share_tax_knowledge_date",
    ]
    if shares.height:
        if not set(share_facts).issubset(frame.columns):
            raise ValueError("share accounting requires listing dates and share ratios")
        if shares.filter(pl.any_horizontal(pl.col(listing_facts).is_null())).height:
            raise ValueError("share accounting requires listing dates and share ratios")
        if shares.filter(
            (pl.col("share_listing_date") < pl.col("ex_dividend_date"))
            | (pl.col("bonus_ratio") < 0)
            | ~pl.col("bonus_ratio").is_finite()
            | (pl.col("capitalization_ratio") < 0)
            | ~pl.col("capitalization_ratio").is_finite()
            | (
                (
                    pl.col("bonus_ratio")
                    + pl.col("capitalization_ratio")
                    - pl.col("stock_dividend_ratio")
                ).abs()
                > _RATIO_EPSILON
            )
        ).height:
            raise ValueError("invalid stock distribution listing/ratios")
        # 税务证据按组供给：任一非 NULL 即视为申报，三字段必须全且一致。
        declared = shares.filter(pl.any_horizontal(pl.col(tax_facts).is_not_null()))
        if (
            declared.height
            and declared.filter(
                pl.any_horizontal(pl.col(tax_facts).is_null())
                | (pl.col("share_tax_basis").str.len_chars() == 0)
                | (pl.col("share_tax_knowledge_date") >= pl.col("record_date"))
                | (pl.col("taxable_share_income") < 0)
                | ~pl.col("taxable_share_income").is_finite()
            ).height
        ):
            raise ValueError("incomplete or invalid issuer tax evidence")
        return share_facts
    return []
