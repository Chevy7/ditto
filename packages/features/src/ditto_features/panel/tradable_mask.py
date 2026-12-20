"""Native A-share & ETF tradable universe mask for the in-memory factor engine."""

from __future__ import annotations

from dataclasses import dataclass

import polars as pl

__all__ = [
    "TRADABLE_MASK_COL",
    "TradableMaskConfig",
    "TradableMaskSummary",
    "apply_tradable_mask",
    "summarize_tradable_mask",
]

TRADABLE_MASK_COL = "__tradable_mask__"

DEFAULT_ALLOWED_BOARDS: tuple[str, ...] = ("MAIN", "CHINEXT", "STAR", "BSE")
FACE_VALUE_DELISTING_MIN_PRICE: float = 2.0


@dataclass(frozen=True, slots=True)
class TradableMaskConfig:
    """Configurable A-share tradable universe & minefield exclusion switches."""

    exclude_st: bool = True
    exclude_suspended: bool = True
    min_listing_days: int = 60
    exclude_one_word_limit: bool = True
    allowed_boards: tuple[str, ...] | None = DEFAULT_ALLOWED_BOARDS
    min_adv_20d: float = 0.0
    exclude_recent_unlock_30d: bool = False
    exclude_recent_holder_reduce_30d: bool = False
    exclude_recent_earnings_loss_30d: bool = False
    exclude_non_standard_audit: bool = False
    exclude_face_value_delisting_risk: bool = False


@dataclass(frozen=True, slots=True)
class TradableMaskSummary:
    """Row counts before and after applying tradable universe mask."""

    total_rows: int
    eligible_rows: int
    excluded_st: int
    excluded_suspended: int
    excluded_new_listing: int
    excluded_one_word_limit: int
    excluded_board: int
    excluded_low_adv: int
    excluded_unlock: int
    excluded_holder_reduce: int
    excluded_earnings_loss: int
    excluded_non_standard_audit: int = 0
    excluded_face_value_delisting_risk: int = 0


def _bool_col_is_true(panel: pl.DataFrame, col: str) -> pl.Expr:
    if col not in panel.columns:
        return pl.lit(False)
    return pl.col(col).cast(pl.Boolean, strict=False).fill_null(False)


def _build_exclusion_exprs(
    panel: pl.DataFrame,
    cfg: TradableMaskConfig,
) -> tuple[
    pl.Expr,
    pl.Expr,
    pl.Expr,
    pl.Expr,
    pl.Expr,
    pl.Expr,
    pl.Expr,
    pl.Expr,
    pl.Expr,
    pl.Expr,
    pl.Expr,
]:
    ex_st = _bool_col_is_true(panel, "is_st") if cfg.exclude_st else pl.lit(False)
    ex_susp = (
        _bool_col_is_true(panel, "is_suspended")
        if cfg.exclude_suspended
        else pl.lit(False)
    )
    ex_new = (
        (
            pl.col("days_since_list").is_not_null()
            & (
                pl.col("days_since_list").cast(pl.Int64, strict=False)
                < cfg.min_listing_days
            )
        )
        if cfg.min_listing_days > 0 and "days_since_list" in panel.columns
        else pl.lit(False)
    )
    ex_ow = (
        _bool_col_is_true(panel, "is_one_word_limit")
        if cfg.exclude_one_word_limit
        else pl.lit(False)
    )
    if cfg.allowed_boards is not None and "board" in panel.columns:
        normalized_boards = [b.upper() for b in cfg.allowed_boards]
        if normalized_boards:
            ex_board = pl.col("board").is_not_null() & ~pl.col("board").cast(
                pl.String
            ).str.to_uppercase().is_in(normalized_boards)
        else:
            # Explicit empty allowed_boards=() fails closed (excludes every row).
            ex_board = pl.repeat(True, pl.len())
    else:
        ex_board = pl.lit(False)

    adv_col = "eq.adv_20d" if "eq.adv_20d" in panel.columns else "adv_20d"
    ex_adv = (
        (
            pl.col(adv_col).is_null()
            | (pl.col(adv_col).cast(pl.Float64, strict=False) < cfg.min_adv_20d)
        )
        if cfg.min_adv_20d > 0.0 and adv_col in panel.columns
        else pl.lit(False)
    )
    ex_unlock = (
        _bool_col_is_true(panel, "has_recent_unlock_30d")
        if cfg.exclude_recent_unlock_30d
        else pl.lit(False)
    )
    ex_reduce = (
        _bool_col_is_true(panel, "has_recent_holder_reduce_30d")
        if cfg.exclude_recent_holder_reduce_30d
        else pl.lit(False)
    )
    ex_loss = (
        _bool_col_is_true(panel, "has_recent_earnings_loss_30d")
        if cfg.exclude_recent_earnings_loss_30d
        else pl.lit(False)
    )
    ex_audit = (
        _bool_col_is_true(panel, "has_non_standard_audit")
        if cfg.exclude_non_standard_audit
        else pl.lit(False)
    )
    raw_close_col = (
        "eq.raw_close"
        if "eq.raw_close" in panel.columns
        else ("close" if "close" in panel.columns else None)
    )
    ex_face_value = (
        (
            pl.col(raw_close_col).is_not_null()
            & (
                pl.col(raw_close_col).cast(pl.Float64, strict=False)
                < FACE_VALUE_DELISTING_MIN_PRICE
            )
        )
        if cfg.exclude_face_value_delisting_risk and raw_close_col is not None
        else pl.lit(False)
    )
    return (
        ex_st,
        ex_susp,
        ex_new,
        ex_ow,
        ex_board,
        ex_adv,
        ex_unlock,
        ex_reduce,
        ex_loss,
        ex_audit,
        ex_face_value,
    )


def summarize_tradable_mask(
    panel: pl.DataFrame,
    config: TradableMaskConfig | None = None,
) -> TradableMaskSummary:
    """Compute tradable mask exclusion counts over ``panel`` (e.g. window-trimmed)."""
    cfg = config if config is not None else TradableMaskConfig()
    if panel.is_empty():
        return TradableMaskSummary(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    (
        ex_st,
        ex_susp,
        ex_new,
        ex_ow,
        ex_board,
        ex_adv,
        ex_unlock,
        ex_reduce,
        ex_loss,
        ex_audit,
        ex_face_value,
    ) = _build_exclusion_exprs(panel, cfg)
    mask_expr = (
        pl.col(TRADABLE_MASK_COL)
        if TRADABLE_MASK_COL in panel.columns
        else ~(
            ex_st
            | ex_susp
            | ex_new
            | ex_ow
            | ex_board
            | ex_adv
            | ex_unlock
            | ex_reduce
            | ex_loss
            | ex_audit
            | ex_face_value
        )
    )
    counts = panel.select(
        mask_expr.cast(pl.Int64).sum().alias("eligible"),
        ex_st.cast(pl.Int64).sum().alias("st"),
        ex_susp.cast(pl.Int64).sum().alias("susp"),
        ex_new.cast(pl.Int64).sum().alias("new"),
        ex_ow.cast(pl.Int64).sum().alias("ow"),
        ex_board.cast(pl.Int64).sum().alias("board"),
        ex_adv.cast(pl.Int64).sum().alias("adv"),
        ex_unlock.cast(pl.Int64).sum().alias("unlock"),
        ex_reduce.cast(pl.Int64).sum().alias("reduce"),
        ex_loss.cast(pl.Int64).sum().alias("loss"),
        ex_audit.cast(pl.Int64).sum().alias("audit"),
        ex_face_value.cast(pl.Int64).sum().alias("face_value"),
    ).row(0, named=True)
    return TradableMaskSummary(
        total_rows=panel.height,
        eligible_rows=int(counts["eligible"] or 0),
        excluded_st=int(counts["st"] or 0),
        excluded_suspended=int(counts["susp"] or 0),
        excluded_new_listing=int(counts["new"] or 0),
        excluded_one_word_limit=int(counts["ow"] or 0),
        excluded_board=int(counts["board"] or 0),
        excluded_low_adv=int(counts["adv"] or 0),
        excluded_unlock=int(counts["unlock"] or 0),
        excluded_holder_reduce=int(counts["reduce"] or 0),
        excluded_earnings_loss=int(counts["loss"] or 0),
        excluded_non_standard_audit=int(counts["audit"] or 0),
        excluded_face_value_delisting_risk=int(counts["face_value"] or 0),
    )


def apply_tradable_mask(
    panel: pl.DataFrame,
    config: TradableMaskConfig | None = None,
) -> tuple[pl.DataFrame, TradableMaskSummary]:
    """Attach boolean ``__tradable_mask__`` column and return exclusion counts."""
    cfg = config if config is not None else TradableMaskConfig()
    if panel.is_empty():
        empty = panel.with_columns(
            pl.lit(True, dtype=pl.Boolean).alias(TRADABLE_MASK_COL)
        )
        return empty, TradableMaskSummary(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)

    (
        ex_st,
        ex_susp,
        ex_new,
        ex_ow,
        ex_board,
        ex_adv,
        ex_unlock,
        ex_reduce,
        ex_loss,
        ex_audit,
        ex_face_value,
    ) = _build_exclusion_exprs(panel, cfg)

    mask_expr = ~(
        ex_st
        | ex_susp
        | ex_new
        | ex_ow
        | ex_board
        | ex_adv
        | ex_unlock
        | ex_reduce
        | ex_loss
        | ex_audit
        | ex_face_value
    )
    masked = panel.with_columns(mask_expr.alias(TRADABLE_MASK_COL))
    return masked, summarize_tradable_mask(masked, cfg)
