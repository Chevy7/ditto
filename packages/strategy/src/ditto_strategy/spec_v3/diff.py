"""Field-level structural diff between parent and current StrategySpecV3 versions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast

from ditto_strategy.spec_v3.models import StrategySpecV3

__all__ = [
    "SpecFieldDiff",
    "compute_spec_diff",
]

type DiffChangeType = Literal["added", "removed", "changed"]


@dataclass(frozen=True, slots=True)
class SpecFieldDiff:
    """One deterministic field-level difference across the 5 blocks or metadata."""

    block: str
    path: str
    before: object
    after: object
    change_type: DiffChangeType


def _diff_recursive(
    block: str,
    prefix: str,
    before: object,
    after: object,
    out: list[SpecFieldDiff],
) -> None:
    if before == after:
        return
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        b_map = cast("Mapping[str, object]", before)
        a_map = cast("Mapping[str, object]", after)
        for key in sorted(set(b_map) | set(a_map)):
            child_path = f"{prefix}.{key}" if prefix else str(key)
            if key not in b_map:
                out.append(
                    SpecFieldDiff(
                        block=block,
                        path=child_path,
                        before=None,
                        after=a_map[key],
                        change_type="added",
                    )
                )
            elif key not in a_map:
                out.append(
                    SpecFieldDiff(
                        block=block,
                        path=child_path,
                        before=b_map[key],
                        after=None,
                        change_type="removed",
                    )
                )
            else:
                _diff_recursive(block, child_path, b_map[key], a_map[key], out)
        return
    out.append(
        SpecFieldDiff(
            block=block,
            path=prefix or block,
            before=cast(object, before),
            after=after,
            change_type="changed",
        )
    )


def compute_spec_diff(
    parent: StrategySpecV3,
    current: StrategySpecV3,
) -> tuple[SpecFieldDiff, ...]:
    """Compute ordered field-level diffs relative to ``parent``."""
    diffs: list[SpecFieldDiff] = []
    if parent.name != current.name:
        diffs.append(
            SpecFieldDiff(
                block="meta",
                path="name",
                before=parent.name,
                after=current.name,
                change_type="changed",
            )
        )
    if parent.description != current.description:
        diffs.append(
            SpecFieldDiff(
                block="meta",
                path="description",
                before=parent.description,
                after=current.description,
                change_type="changed",
            )
        )
    if parent.auto_follow_paper != current.auto_follow_paper:
        diffs.append(
            SpecFieldDiff(
                block="meta",
                path="auto_follow_paper",
                before=parent.auto_follow_paper,
                after=current.auto_follow_paper,
                change_type="changed",
            )
        )
    if parent.paper_price_mode != current.paper_price_mode:
        diffs.append(
            SpecFieldDiff(
                block="meta",
                path="paper_price_mode",
                before=parent.paper_price_mode,
                after=current.paper_price_mode,
                change_type="changed",
            )
        )
    parent_blocks = parent.canonical_blocks()
    current_blocks = current.canonical_blocks()
    for block_name in ("universe", "alpha", "regime", "allocation", "execution"):
        _diff_recursive(
            block_name,
            "",
            parent_blocks[block_name],
            current_blocks[block_name],
            diffs,
        )
    return tuple(diffs)
