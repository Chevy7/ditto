"""Canonical qualification shared by research builds, reads and exports."""

from __future__ import annotations

from ditto_data.services.canonical_data import CanonicalDataService

from ditto_application.exceptions import AppQueryError


def validate_research_input_versions(
    inputs: tuple[dict[str, str | int | list[str]], ...],
    canonical: CanonicalDataService,
) -> None:
    """Saved qualification must still match every exact canonical publication."""
    identities: set[str] = set()
    for item in inputs:
        identity = item.get("data_version_id")
        if item.get("input_kind") == "universe":
            if isinstance(identity, str):
                bound = canonical.bind(identity)
                if not bound.manifest.inputs.scope_key.startswith(
                    "historical-universe-"
                ) or item.get("source_snapshot_ids") != list(
                    bound.manifest.inputs.source_observations
                ):
                    raise AppQueryError("历史名册来源与固定版本不一致")
                canonical.assert_usable(identity)
            continue
        if (
            not isinstance(identity, str)
            or not item.get("run_id")
            or not item.get("manifest_hash")
        ):
            raise AppQueryError("研究输入缺少固定运行及规范版本身份, 需重新构建")
        bound = canonical.bind(identity)
        if item.get("data_limitations") != list(
            bound.manifest.inputs.limitations
        ) or item.get("source_snapshot_ids") != list(
            bound.manifest.inputs.source_observations
        ):
            raise AppQueryError("研究输入的来源或数据限制与固定版本不一致")
        identities.add(identity)
    if not identities:
        raise AppQueryError("研究快照缺少规范数据输入")
    for identity in identities:
        canonical.assert_usable(identity)
