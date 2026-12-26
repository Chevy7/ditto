"""Reject portfolio reads that cross a publication or mix valuation generations."""

from ditto_application.exceptions import AppConflictError


def require_lake_generation(current: int, expected: int | None) -> int:
    if expected is not None and current != expected:
        raise AppConflictError(
            "行情代际已更新。请重新读取账户和计划后再试算",
            code="LAKE_GENERATION_CHANGED",
            details={"expected": expected, "current": current},
        )
    return current
