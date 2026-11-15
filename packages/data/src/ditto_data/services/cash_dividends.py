"""Select source-backed implemented cash distributions without guessing events."""

from datetime import date

import polars as pl
from ditto_platform.foundation import logger

from ditto_data.config.data_source import DividendDistributionRuling

_RATIO_EPSILON = 1e-10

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


def cash_adjusted_suspension_marks(
    bars: pl.DataFrame, events: tuple[tuple[int, date, float, float], ...]
) -> pl.DataFrame:
    """Deduct known cash rights from carried cum-dividend quotes, never signal bars."""
    for instrument, ex_date, gross, shares in sorted(events, key=lambda e: e[1]):
        applies = (
            pl.col("is_valuation_only")
            & (pl.col("instrument_id") == instrument)
            & (pl.col("valuation_date") < ex_date)
            & (pl.col("trade_date") >= ex_date)
        )
        bars = bars.with_columns(
            pl.when(applies)
            .then((pl.col(column) - gross) / (1 + shares))
            .otherwise(pl.col(column))
            .alias(column)
            for column in ("open", "high", "low", "close", "pre_close")
        )
    if bars.filter(pl.col("close") <= 0).height:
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
    logger.info(
        "Dividend distribution rulings applied",
        rulings=len(rulings),
        ex_filled=matched.filter(
            pl.col("ruling_ex").is_not_null() & pl.col("ex_dividend_date").is_null()
        ).height,
        non_distribution_dropped=matched.filter(
            pl.col("is_drop").fill_null(False) & pl.col("ex_dividend_date").is_null()
        ).height,
    )
    return (
        pl.concat([others, kept.select(frame.columns)])
        if others.height
        else (kept.select(frame.columns))
    )


def implemented_cash_dividends(
    frame: pl.DataFrame, *, start: str, end: str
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
    # 票 local-027：源端「实施」占位行（事实字段全空、dividend_per_share=0）
    # 无会计主张，先行剔除；有任何事实字段却缺 ex 的行仍走下方 fail-closed
    # ——真矛盾不静默放行（全池首跑实测：37 占位 + 56 送转缺除息日两类）。
    frame = frame.filter(~_fact_free_stubs(frame))
    if frame["ex_dividend_date"].null_count():
        raise ValueError("implemented dividend lacks ex date")
    frame = frame.filter(
        (pl.col("ex_dividend_date") >= date.fromisoformat(start))
        & (
            (pl.col("record_date") <= date.fromisoformat(end))
            | (pl.col("ex_dividend_date") <= date.fromisoformat(end))
        )
    )
    if frame.filter(
        pl.col("stock_dividend_ratio").is_null()
        | ~pl.col("stock_dividend_ratio").is_finite()
        | (pl.col("stock_dividend_ratio") < 0)
    ).height:
        raise ValueError("unknown stock distribution ratio")
    facts += _share_facts(frame)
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
    economic = [fact for fact in facts if fact != "implementation_date"]
    if (
        frame.select(economic)
        .unique()
        .group_by("instrument_id", "ex_dividend_date")
        .len()
        .filter(pl.col("len") > 1)
        .height
    ):
        raise ValueError("conflicting dividend revisions; reconcile source facts")
    return (
        frame.sort(
            ["implementation_date", "source_snapshot_id"], descending=[True, False]
        )
        .unique(subset=economic, keep="first", maintain_order=True)
        .sort("source_snapshot_id")
    )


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
