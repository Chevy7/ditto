"""Factor orthogonalization via multivariate OLS / QR regression residuals."""

from __future__ import annotations

import numpy as np
import polars as pl

from ditto_features.errors import EvaluationError

__all__ = ["orthogonalize"]

_SUPPORTED_METHODS = ("sequential", "symmetric")
_ORTHOGONALIZATION_ZERO_TOL = 1e-12


def orthogonalize(
    target: pl.DataFrame,
    factors: pl.DataFrame,
    *,
    entity_col: str = "instrument_id",
    date_col: str = "trade_date",
    value_col: str = "value",
    method: str = "sequential",
    min_cross_section: int = 30,
) -> pl.DataFrame:
    """
    Factor orthogonalization via cross-sectional regression residuals.

    For each date cross-section with at least ``min_cross_section`` unique
    entities present across the target and control factors:

    * **sequential** -- Gram-Schmidt sequential OLS residualization of
      ``target`` on the control factors (with intercept), emitting strictly
      one row per ``(date, entity)`` even when ``K >= 2``.
    * **symmetric** -- SVD/QR projection of centered ``target`` orthogonal to
      the full centered control-factor subspace (order-invariant across
      control factors), emitting strictly one row per ``(date, entity)``.

    Args:
        target: ``pl.DataFrame[date, entity, value]`` -- factor to orthogonalise.
        factors: ``pl.DataFrame[date, entity, value, factor_name]`` -- control
            factors in long format.
        entity_col: Name of the entity column.
        date_col: Name of the date column.
        value_col: Name of the value column.
        method: ``"sequential"`` or ``"symmetric"``.
        min_cross_section: Minimum unique entities per date to compute.

    Returns:
        ``pl.DataFrame[date, entity, orthogonalized_value]`` sorted by
        ``(date, entity)``.

    """
    if method not in _SUPPORTED_METHODS:
        raise EvaluationError(
            f"Unknown orthogonalization method: {method!r}",
            field="method",
            value=method,
            supported=_SUPPORTED_METHODS,
        )

    empty_schema = {
        date_col: target.schema[date_col],
        entity_col: target.schema[entity_col],
        "orthogonalized_value": pl.Float64,
    }
    if target.is_empty() or factors.is_empty():
        return pl.DataFrame(schema=empty_schema)

    factor_names = (
        factors.select("factor_name")
        .unique(maintain_order=True)["factor_name"]
        .to_list()
    )
    if not factor_names:
        return pl.DataFrame(schema=empty_schema)

    # Pivot control factors to wide form: strictly 1 row per (date, entity).
    wide_controls = factors.pivot(
        on="factor_name",
        index=[date_col, entity_col],
        values=value_col,
        aggregate_function="last",
    )
    control_cols = [
        str(name) for name in factor_names if str(name) in wide_controls.columns
    ]
    if not control_cols:
        return pl.DataFrame(schema=empty_schema)

    # Deduplicate target per (date, entity) and inner-join with complete controls.
    wide = (
        target.select(
            date_col,
            entity_col,
            pl.col(value_col).cast(pl.Float64).alias("_target"),
        )
        .unique(subset=[date_col, entity_col], keep="last")
        .join(wide_controls, on=[date_col, entity_col], how="inner")
        .drop_nulls(subset=["_target", *control_cols])
        .sort([date_col, entity_col])
    )
    if wide.is_empty():
        return pl.DataFrame(schema=empty_schema)

    dates = wide.select(pl.col(date_col)).unique().sort(date_col)[date_col].to_list()
    frames: list[pl.DataFrame] = []

    for dt in dates:
        cross = wide.filter(pl.col(date_col) == dt)
        n = cross.height
        if n < min_cross_section:
            continue

        y = cross["_target"].to_numpy().astype(np.float64, copy=True)
        x_mat = np.column_stack(
            [
                cross[col].to_numpy().astype(np.float64, copy=False)
                for col in control_cols
            ]
        )

        residuals = (
            _residualize_gram_schmidt(y, x_mat)
            if method == "sequential"
            else _residualize_symmetric_svd(y, x_mat)
        )

        frames.append(
            pl.DataFrame(
                {
                    date_col: [dt] * n,
                    entity_col: cross[entity_col].to_list(),
                    "orthogonalized_value": residuals.tolist(),
                },
                schema=empty_schema,
            )
        )

    if not frames:
        return pl.DataFrame(schema=empty_schema)
    return pl.concat(frames).sort([date_col, entity_col])


def _residualize_gram_schmidt(y: np.ndarray, x_mat: np.ndarray) -> np.ndarray:
    """Sequential Gram-Schmidt orthogonalization with intercept across all controls."""
    # Demean both y and every control column (equivalent to including an intercept).
    y_res = y - np.mean(y)
    basis: list[np.ndarray] = []
    for j in range(x_mat.shape[1]):
        col = x_mat[:, j] - np.mean(x_mat[:, j])
        # Orthogonalize control column j against prior basis vectors so
        # projecting out factor j never re-introduces correlation with 0..j-1.
        for b in basis:
            col = col - float(b @ col) * b
        norm = float(np.linalg.norm(col))
        if norm <= _ORTHOGONALIZATION_ZERO_TOL:
            continue
        unit = col / norm
        basis.append(unit)
        y_res = y_res - float(unit @ y_res) * unit
    return y_res


def _residualize_symmetric_svd(y: np.ndarray, x_mat: np.ndarray) -> np.ndarray:
    """Order-invariant symmetric orthogonalization over the centered control span."""
    y_centered = y - np.mean(y)
    x_centered = x_mat - np.mean(x_mat, axis=0, keepdims=True)
    u, s, _ = np.linalg.svd(x_centered, full_matrices=False)
    if s.size == 0 or float(s[0]) <= _ORTHOGONALIZATION_ZERO_TOL:
        return y_centered
    tol = float(max(x_centered.shape) * np.finfo(np.float64).eps * s[0])
    rank = int(np.count_nonzero(s > tol))
    if rank == 0:
        return y_centered
    u_r = u[:, :rank]
    return y_centered - u_r @ (u_r.T @ y_centered)
