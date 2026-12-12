"""Lake v2 data-version qualification shared by research builds, reads, and exports."""

from __future__ import annotations

from ditto_application.exceptions import AppQueryError
from ditto_application.lake_market import LakeMarketReader

__all__ = [
    "parse_lake_version_id",
    "validate_research_input_versions",
    "verify_lake_input_version",
]


def parse_lake_version_id(identity: str) -> tuple[str, int] | None:
    """Parse ``lake-v2:{dataset_key}:gen-{gen}`` into ``(dataset_key, generation)``."""
    prefix = "lake-v2:"
    if not identity.startswith(prefix):
        return None
    rest = identity.removeprefix(prefix)
    dataset_key, sep, gen_part = rest.rpartition(":gen-")
    if not sep or not dataset_key or not gen_part.isdigit():
        return None
    return dataset_key, int(gen_part)


def _assert_lake_version_usable(
    identity: str,
    lake_market: LakeMarketReader,
) -> None:
    parsed = parse_lake_version_id(identity)
    if parsed is None:
        raise AppQueryError(
            "研究输入数据版本标识格式无效",
            details={"data_version_id": identity},
        )
    dataset_key, pinned_gen = parsed
    wm = lake_market.control_store.get_watermark(dataset_key)
    if wm is None:
        raise AppQueryError(
            "研究输入对应的 Lake v2 数据集水位不存在",
            details={"dataset_key": dataset_key, "data_version_id": identity},
        )
    if wm.status == "failed":
        raise AppQueryError(
            "研究输入对应的 Lake v2 数据集处于失败状态",
            details={"dataset_key": dataset_key, "data_version_id": identity},
        )
    current_gen = lake_market.control_store.latest_generation_id(dataset_key)
    if pinned_gen > 0 and max(current_gen, wm.lake_generation_id) < pinned_gen:
        raise AppQueryError(
            "研究输入绑定的 Lake v2 代次在本地存储中已缺失",
            details={
                "dataset_key": dataset_key,
                "pinned_generation": pinned_gen,
                "current_generation": max(current_gen, wm.lake_generation_id),
            },
        )


def verify_lake_input_version(
    lake_market: LakeMarketReader,
    data_version_id: str,
) -> str:
    """Verify that one bound Lake v2 ``data_version_id`` is intact and usable."""
    normalized = data_version_id.removeprefix("canonical:")
    _assert_lake_version_usable(normalized, lake_market)
    return normalized


def validate_research_input_versions(
    inputs: tuple[dict[str, str | int | list[str]], ...],
    lake_market: LakeMarketReader,
) -> None:
    """Saved qualification must still match every bound Lake v2 input identity."""
    identities: set[str] = set()
    for item in inputs:
        identity = item.get("data_version_id")
        if item.get("input_kind") == "universe":
            sources = item.get("source_snapshot_ids")
            if (
                not item.get("universe_id")
                or not isinstance(sources, list)
                or not sources
                or any(type(source) is not str or not source for source in sources)
            ):
                raise AppQueryError("历史名册来源与固定版本不一致")
            if isinstance(identity, str) and identity:
                _assert_lake_version_usable(identity, lake_market)
            continue
        if (
            not isinstance(identity, str)
            or not identity
            or not item.get("run_id")
            or not item.get("manifest_hash")
        ):
            raise AppQueryError("研究输入缺少固定运行及 Lake v2 版本身份, 需重新构建")
        sources = item.get("source_snapshot_ids")
        if (
            not isinstance(sources, list)
            or not sources
            or any(type(source) is not str or not source for source in sources)
        ):
            raise AppQueryError("研究输入缺少来源版本证据")
        identities.add(identity)
    if not identities:
        raise AppQueryError("研究快照缺少规范数据输入")
    for identity in sorted(identities):
        _assert_lake_version_usable(identity, lake_market)
