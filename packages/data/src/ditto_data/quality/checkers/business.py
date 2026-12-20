"""L2 Business checker with full expression and ratio-range evaluation."""

from __future__ import annotations

import operator
import re
from collections.abc import Callable
from typing import Any, ClassVar

import polars as pl
from ditto_platform.foundation import logger

from ditto_data.errors.persistence import ValidationError
from ditto_data.quality.quality_types import DQIssue, DQLevel, DQSeverity

__all__ = ["BusinessChecker"]

RangeBound = int | float | str | None

_ENTITY_KEY_CANDIDATES: tuple[str, ...] = (
    "instrument_id",
    "source_ticker",
    "ts_code",
    "symbol",
    "index_code",
    "code",
)
_UNRESTRICTED_LIMIT_RULE: str = "unrestricted"

# Tokenizer for safe L2 DQ YAML boolean expressions (zero eval()).
_TOKEN_RE = re.compile(
    r"\s*(?:"
    + r"(?P<STRING>'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")"
    + r"|(?P<NUMBER>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    + r"|(?P<OP>>=|<=|==|!=|[><+\-*/,()])"
    + r"|(?P<IDENT>[A-Za-z_][A-Za-z0-9_]*)"
    + r")"
)


class _ExprParseError(ValidationError):
    """Internal parse error for unsupported L2 YAML expressions."""


class _SafeRuleExprParser:
    """Recursive-descent compiler turning L2 DQ rule strings into Polars Exprs."""

    def __init__(self, expr_text: str, available_columns: set[str]) -> None:
        self._tokens = self._tokenize(expr_text)
        self._pos = 0
        self._available = available_columns
        self.missing_columns: set[str] = set()

    @staticmethod
    def _tokenize(text: str) -> list[tuple[str, str]]:
        tokens: list[tuple[str, str]] = []
        pos = 0
        n = len(text)
        while pos < n:
            if text[pos].isspace():
                pos += 1
                continue
            match = _TOKEN_RE.match(text, pos)
            if not match:
                raise _ExprParseError(
                    f"Unexpected token at offset {pos}: {text[pos:]!r}"
                )
            kind = match.lastgroup
            if kind is None:
                raise _ExprParseError(
                    f"Unexpected token at offset {pos}: {text[pos:]!r}"
                )
            value = match.group(kind)
            if kind == "IDENT":
                upper = value.upper()
                if upper in {"AND", "OR", "NOT", "IN"}:
                    tokens.append((upper, upper))
                else:
                    tokens.append(("IDENT", value))
            else:
                tokens.append((kind, value))
            pos = match.end()
        return tokens

    def _peek(self) -> tuple[str, str] | None:
        if self._pos >= len(self._tokens):
            return None
        return self._tokens[self._pos]

    def _consume(
        self, expected_kind: str | None = None, expected_val: str | None = None
    ) -> tuple[str, str]:
        tok = self._peek()
        if tok is None:
            raise _ExprParseError("Unexpected end of expression")
        if expected_kind is not None and tok[0] != expected_kind:
            raise _ExprParseError(f"Expected {expected_kind}, got {tok}")
        if expected_val is not None and tok[1] != expected_val:
            raise _ExprParseError(f"Expected {expected_val!r}, got {tok}")
        self._pos += 1
        return tok

    def parse(self) -> pl.Expr:
        expr = self._parse_or()
        if self._peek() is not None:
            raise _ExprParseError(f"Trailing token: {self._peek()}")
        return expr

    def _parse_or(self) -> pl.Expr:
        left = self._parse_and()
        while (tok := self._peek()) is not None and tok[0] == "OR":
            self._consume("OR")
            left = left | self._parse_and()
        return left

    def _parse_and(self) -> pl.Expr:
        left = self._parse_not()
        while (tok := self._peek()) is not None and tok[0] == "AND":
            self._consume("AND")
            left = left & self._parse_not()
        return left

    def _parse_not(self) -> pl.Expr:
        if (tok := self._peek()) is not None and tok[0] == "NOT":
            self._consume("NOT")
            return ~self._parse_not()
        return self._parse_comparison()

    _CMP_OPS: ClassVar[dict[str, Callable[[pl.Expr, pl.Expr], pl.Expr]]] = {
        ">=": operator.ge,
        "<=": operator.le,
        ">": operator.gt,
        "<": operator.lt,
        "==": operator.eq,
        "!=": operator.ne,
    }

    def _parse_comparison(self) -> pl.Expr:
        left = self._parse_additive()
        tok = self._peek()
        if tok is None:
            return left
        if tok[0] == "IN":
            self._consume("IN")
            return left.is_in(self._parse_literal_list())
        if (
            tok[0] == "NOT"
            and self._pos + 1 < len(self._tokens)
            and self._tokens[self._pos + 1][0] == "IN"
        ):
            self._consume("NOT")
            self._consume("IN")
            return ~left.is_in(self._parse_literal_list())
        if tok[0] == "OP" and tok[1] in self._CMP_OPS:
            op = self._consume("OP")[1]
            return self._CMP_OPS[op](left, self._parse_additive())
        return left

    def _parse_literal_list(self) -> list[str | float]:
        self._consume("OP", "(")
        items: list[str | float] = []
        while True:
            tok = self._peek()
            if tok is None:
                raise _ExprParseError("Unterminated IN (...) list")
            if tok[0] == "STRING":
                self._consume("STRING")
                items.append(tok[1][1:-1])
            elif tok[0] == "NUMBER":
                self._consume("NUMBER")
                items.append(float(tok[1]))
            elif tok[0] == "OP" and tok[1] == "-":
                self._consume("OP", "-")
                num_tok = self._consume("NUMBER")
                items.append(-float(num_tok[1]))
            else:
                raise _ExprParseError(f"Expected literal in IN list, got {tok}")
            next_tok = self._peek()
            if next_tok is not None and next_tok[0] == "OP" and next_tok[1] == ",":
                self._consume("OP", ",")
                continue
            break
        self._consume("OP", ")")
        return items

    def _parse_additive(self) -> pl.Expr:
        left = self._parse_multiplicative()
        while (
            (tok := self._peek()) is not None
            and tok[0] == "OP"
            and tok[1] in {"+", "-"}
        ):
            op = self._consume("OP")[1]
            right = self._parse_multiplicative()
            left = left + right if op == "+" else left - right
        return left

    def _parse_multiplicative(self) -> pl.Expr:
        left = self._parse_unary()
        while (
            (tok := self._peek()) is not None
            and tok[0] == "OP"
            and tok[1] in {"*", "/"}
        ):
            op = self._consume("OP")[1]
            right = self._parse_unary()
            left = left * right if op == "*" else left / right
        return left

    def _parse_unary(self) -> pl.Expr:
        if (tok := self._peek()) is not None and tok[0] == "OP" and tok[1] == "-":
            self._consume("OP", "-")
            return -self._parse_unary()
        return self._parse_primary()

    def _parse_primary(self) -> pl.Expr:
        tok = self._peek()
        if tok is None:
            raise _ExprParseError("Unexpected end of expression")
        if tok[0] == "OP" and tok[1] == "(":
            self._consume("OP", "(")
            expr = self._parse_or()
            self._consume("OP", ")")
            return expr
        if tok[0] == "NUMBER":
            self._consume("NUMBER")
            return pl.lit(float(tok[1]))
        if tok[0] == "STRING":
            self._consume("STRING")
            return pl.lit(tok[1][1:-1])
        if tok[0] == "IDENT":
            col = self._consume("IDENT")[1]
            if col not in self._available:
                self.missing_columns.add(col)
            return pl.col(col)
        raise _ExprParseError(f"Unexpected primary token: {tok}")


def _coerce_range_bound(value: object, dtype: pl.DataType) -> RangeBound:
    if value is None or isinstance(value, int | float):
        return value
    if not isinstance(value, str):
        return str(value)
    if not dtype.is_numeric():
        return value
    try:
        return float(value)
    except ValueError:
        return value


def _coerce_float_bound(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


class BusinessChecker:
    """L2 business rule checker."""

    def check(
        self,
        df: pl.DataFrame,
        rules: list[dict[str, Any]],
        context: dict[str, Any] | None = None,
    ) -> list[DQIssue]:
        """Execute L2 business checks."""
        issues: list[DQIssue] = []

        for rule in rules:
            issue = self._check_rule(df, rule, context)
            if issue:
                issues.append(issue)

        return issues

    def _check_rule(
        self,
        df: pl.DataFrame,
        rule: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> DQIssue | None:
        """Check a single rule."""
        rule_type = rule.get("rule")

        if rule_type == "positive":
            return self._check_positive(df, rule)
        if rule_type == "expression":
            return self._check_expression(df, rule)
        if rule_type == "range_check":
            return self._check_range(df, rule)
        if rule_type == "no_zero_volume":
            return self._check_no_zero_volume(df, rule)
        if rule_type == "volume_amount_consistency":
            return self._check_volume_amount_consistency(df, rule)

        return None

    @staticmethod
    def _raise_unknown_columns(
        rule_name: str, missing: list[str] | set[str], available: list[str]
    ) -> None:
        missing_sorted = sorted(set(missing))
        msg = (
            f"BusinessChecker rule {rule_name!r} references unknown column(s): "
            f"{missing_sorted} (available: {sorted(available)})"
        )
        raise ValueError(msg)

    def _check_positive(self, df: pl.DataFrame, rule: dict[str, Any]) -> DQIssue | None:
        """Check positive values (exempting exact volume==0 & O/H/L==0 placeholders)."""
        columns = rule.get("columns", [])
        missing = [col for col in columns if col not in df.columns]
        if missing:
            self._raise_unknown_columns("positive", missing, df.columns)
        has_volume = "volume" in df.columns

        for col in columns:
            if has_volume and col in {"open", "high", "low"}:
                is_zero_vol_placeholder = (
                    (pl.col("volume") == 0.0) & (pl.col(col) == 0.0)
                ).fill_null(False)
                bad_expr = (pl.col(col) <= 0) & (~is_zero_vol_placeholder)
            else:
                bad_expr = pl.col(col) <= 0
            invalid_count = df.filter(bad_expr).height
            if invalid_count > 0:
                logger.warning(
                    "dq_rule_positive",
                    event="dq_check",
                    rule="positive",
                    column=col,
                    invalid_count=invalid_count,
                )
                return DQIssue(
                    level=DQLevel.BUSINESS,
                    severity=DQSeverity.WARNING,
                    rule_name="positive",
                    message=rule.get("message", f"{col} has non-positive values"),
                    affected_rows=invalid_count,
                )

        return None

    @classmethod
    def _check_ohlc_consistency(
        cls, df: pl.DataFrame, rule: dict[str, Any]
    ) -> DQIssue | None:
        required_cols = ["open", "high", "low", "close"]
        missing = [col for col in required_cols if col not in df.columns]
        if missing:
            cls._raise_unknown_columns(
                str(rule.get("name", "ohlc_consistency")), missing, df.columns
            )
        ohlc_bad = (
            (pl.col("high") < pl.col("open"))
            | (pl.col("high") < pl.col("close"))
            | (pl.col("low") > pl.col("open"))
            | (pl.col("low") > pl.col("close"))
        )
        if "volume" in df.columns:
            is_zero_vol_placeholder = (
                (pl.col("volume") == 0.0)
                & (pl.col("open") == 0.0)
                & (pl.col("high") == 0.0)
                & (pl.col("low") == 0.0)
            ).fill_null(False)
            ohlc_bad = ohlc_bad & (~is_zero_vol_placeholder)
        bad_count = df.filter(ohlc_bad).height
        if bad_count <= 0:
            return None
        logger.warning(
            "dq_rule_ohlc_consistency",
            event="dq_check",
            rule="ohlc_consistency",
            bad_count=bad_count,
        )
        return DQIssue(
            level=DQLevel.BUSINESS,
            severity=DQSeverity.WARNING,
            rule_name="ohlc_consistency",
            message=rule.get("message", "OHLC relationship violated"),
            affected_rows=bad_count,
        )

    def _check_expression(
        self, df: pl.DataFrame, rule: dict[str, Any]
    ) -> DQIssue | None:
        """Check expression-based L2 rules (OHLC consistency & general YAML expr)."""
        name = str(rule.get("name", "expression"))
        if "ohlc" in name.lower():
            return self._check_ohlc_consistency(df, rule)

        expr_text = rule.get("expr")
        if not isinstance(expr_text, str) or not expr_text.strip():
            return None

        parser = _SafeRuleExprParser(expr_text, set(df.columns))
        try:
            valid_expr = parser.parse()
        except _ExprParseError as exc:
            logger.warning(
                "dq_rule_expression_parse_failed",
                event="dq_check",
                rule=name,
                expr=expr_text,
                error=str(exc),
            )
            return None

        if parser.missing_columns:
            self._raise_unknown_columns(name, parser.missing_columns, df.columns)

        # Rows where expression evaluates to False violate the invariant
        # (null comparisons are skipped so nullable columns avoid false positives).
        bad_count = df.filter(~valid_expr).height
        if bad_count > 0:
            logger.warning(
                "dq_rule_expression_violated",
                event="dq_check",
                rule=name,
                expr=expr_text,
                bad_count=bad_count,
            )
            return DQIssue(
                level=DQLevel.BUSINESS,
                severity=DQSeverity.WARNING,
                rule_name=name,
                message=rule.get("message", f"Expression rule '{name}' violated"),
                affected_rows=bad_count,
            )

        return None

    def _check_range(self, df: pl.DataFrame, rule: dict[str, Any]) -> DQIssue | None:
        """Check absolute min/max and prior-close ratio bounds."""
        column = rule.get("column")
        if not column:
            return None
        if column not in df.columns:
            self._raise_unknown_columns("range_check", [str(column)], df.columns)

        dtype = df.schema[column]
        min_val = _coerce_range_bound(rule.get("min"), dtype)
        max_val = _coerce_range_bound(rule.get("max"), dtype)
        min_ratio = _coerce_float_bound(rule.get("min_ratio"))
        max_ratio = _coerce_float_bound(rule.get("max_ratio"))

        bad_count = 0

        # 1. Absolute min / max range check
        abs_conditions: list[pl.Expr] = []
        if min_val is not None:
            abs_conditions.append(pl.col(column) < min_val)
        if max_val is not None:
            abs_conditions.append(pl.col(column) > max_val)

        if abs_conditions:
            abs_cond = abs_conditions[0]
            for cond in abs_conditions[1:]:
                abs_cond = abs_cond | cond
            bad_count += df.filter(abs_cond).height

        # 2. Ratio check against pre_close or prior session value
        if min_ratio is not None or max_ratio is not None:
            bad_count += self._count_ratio_violations(
                df,
                column=column,
                min_ratio=min_ratio,
                max_ratio=max_ratio,
            )

        if bad_count > 0:
            logger.warning(
                "dq_rule_range",
                event="dq_check",
                rule="range_check",
                column=column,
                bad_count=bad_count,
            )
            return DQIssue(
                level=DQLevel.BUSINESS,
                severity=DQSeverity.WARNING,
                rule_name="range_check",
                message=rule.get("message", f"{column} out of range"),
                affected_rows=bad_count,
            )

        return None

    @staticmethod
    def _with_ratio_column(df: pl.DataFrame, column: str) -> pl.DataFrame:
        if "pre_close" in df.columns:
            return df.with_columns(
                pl.when(pl.col("pre_close") > 0)
                .then(pl.col(column) / pl.col("pre_close"))
                .otherwise(None)
                .alias("_dq_ratio")
            )
        entity_col = next(
            (col for col in _ENTITY_KEY_CANDIDATES if col in df.columns),
            None,
        )
        has_trade_date = "trade_date" in df.columns
        if entity_col is not None and has_trade_date:
            ordered = df.sort([entity_col, "trade_date"])
            prev_expr = pl.col(column).shift(1).over(entity_col)
        elif entity_col is not None:
            ordered = df
            prev_expr = pl.col(column).shift(1).over(entity_col)
        elif has_trade_date:
            ordered = df.sort("trade_date")
            prev_expr = pl.col(column).shift(1)
        else:
            ordered = df
            prev_expr = pl.col(column).shift(1)
        return ordered.with_columns(prev_expr.alias("_dq_prev")).with_columns(
            pl.when(pl.col("_dq_prev") > 0)
            .then(pl.col(column) / pl.col("_dq_prev"))
            .otherwise(None)
            .alias("_dq_ratio")
        )

    @classmethod
    def _count_ratio_violations(
        cls,
        df: pl.DataFrame,
        *,
        column: str,
        min_ratio: float | None,
        max_ratio: float | None,
    ) -> int:
        if df.is_empty():
            return 0
        working = cls._with_ratio_column(df, column)
        if "limit_rule" in working.columns:
            working = working.filter(
                pl.col("limit_rule").cast(pl.String).fill_null("")
                != _UNRESTRICTED_LIMIT_RULE
            )
        ratio_conds: list[pl.Expr] = []
        if min_ratio is not None:
            ratio_conds.append(pl.col("_dq_ratio") < min_ratio)
        if max_ratio is not None:
            if "limit_rule" in working.columns:
                # Pre-registration-era A-share IPO first day had a +44% cap
                # (1.44x, +0.02 tick rounding headroom -> 1.46x).
                eff_max = (
                    pl.when(
                        pl.col("limit_rule").cast(pl.String).fill_null("")
                        == "ipo_44pct"
                    )
                    .then(pl.lit(max(max_ratio, 1.46)))
                    .otherwise(pl.lit(max_ratio))
                )
                ratio_conds.append(pl.col("_dq_ratio") > eff_max)
            else:
                ratio_conds.append(pl.col("_dq_ratio") > max_ratio)
        if not ratio_conds:
            return 0
        combined = ratio_conds[0]
        for cond in ratio_conds[1:]:
            combined = combined | cond
        return working.filter(combined).height

    def _check_no_zero_volume(
        self, df: pl.DataFrame, rule: dict[str, Any]
    ) -> DQIssue | None:
        """Check no zero volume."""
        column = rule.get("column", "volume")
        if column not in df.columns:
            self._raise_unknown_columns("no_zero_volume", [str(column)], df.columns)

        zero_count = df.filter(pl.col(column) == 0).height

        if zero_count > 0:
            logger.warning(
                "dq_rule_no_zero_volume",
                event="dq_check",
                rule="no_zero_volume",
                column=column,
                zero_count=zero_count,
            )
            return DQIssue(
                level=DQLevel.BUSINESS,
                severity=DQSeverity.WARNING,
                rule_name="no_zero_volume",
                message=rule.get("message", f"{column} has zero values"),
                affected_rows=zero_count,
            )

        return None

    def _check_volume_amount_consistency(
        self, df: pl.DataFrame, rule: dict[str, Any]
    ) -> DQIssue | None:
        """Check volume/amount consistency (amount positive when volume positive)."""
        missing = [col for col in ("volume", "amount") if col not in df.columns]
        if missing:
            self._raise_unknown_columns(
                "volume_amount_consistency", missing, df.columns
            )

        inconsistent = df.filter(
            (pl.col("volume") > 0) & (pl.col("amount") <= 0)
        ).height

        if inconsistent > 0:
            logger.warning(
                "dq_rule_volume_amount_inconsistent",
                event="dq_check",
                rule="volume_amount_consistency",
                inconsistent_count=inconsistent,
            )
            return DQIssue(
                level=DQLevel.BUSINESS,
                severity=DQSeverity.WARNING,
                rule_name="volume_amount_consistency",
                message=rule.get(
                    "message", f"Found {inconsistent} volume/amount inconsistencies"
                ),
                affected_rows=inconsistent,
            )

        return None
