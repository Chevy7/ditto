"""Data-layer runtime helpers for Data Layer v2 CLI and read-only proxy probe."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.guards import (
    FuyaoEmergencyFallbackGuard,
    validate_explicit_data_roots,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.proxy_probe import (
    ProxyProbeReport,
    TushareProxyProbe,
)
from ditto_data.state.backup import SQLiteBackupService
from ditto_data.state.control_store import StateControlStore

__all__ = [
    "LakeV2RuntimeBundle",
    "build_lake_v2_runtime",
    "run_readonly_proxy_probe",
]


@dataclass(frozen=True, slots=True)
class LakeV2RuntimeBundle:
    """Assembled Tier 1 Parquet + Tier 2 SQLite runtime handles for explicit roots."""

    data_root: Path
    state_root: Path
    lake_root: Path
    control_store: StateControlStore
    partition_reader: LakePartitionReader
    hot_cache: LakeHotCache
    partition_writer: LakePartitionWriter
    query_service: LakeQueryService
    backup_service: SQLiteBackupService
    fallback_guard: FuyaoEmergencyFallbackGuard
    cn_bond_provider: CnBondYieldProvider


def build_lake_v2_runtime(
    *,
    data_root: Path,
    state_root: Path,
) -> LakeV2RuntimeBundle:
    """Build Data Layer v2 storage/control services for explicit absolute roots."""
    validated_data, validated_state = validate_explicit_data_roots(
        data_root=data_root,
        state_root=state_root,
    )
    lake_root = validated_data / "lake"
    store = StateControlStore(validated_state)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, control_store=store)
    writer = LakePartitionWriter(lake_root=lake_root, control_store=store)
    query_svc = LakeQueryService(cache=cache, control_store=store)
    backup = SQLiteBackupService(
        db_path=store.db_path,
        backup_dir=validated_state / "backups",
    )
    fallback = FuyaoEmergencyFallbackGuard(state_root=validated_state)
    bond = CnBondYieldProvider(provider_mode="auto")
    return LakeV2RuntimeBundle(
        data_root=validated_data,
        state_root=validated_state,
        lake_root=lake_root,
        control_store=store,
        partition_reader=reader,
        hot_cache=cache,
        partition_writer=writer,
        query_service=query_svc,
        backup_service=backup,
        fallback_guard=fallback,
        cn_bond_provider=bond,
    )


def run_readonly_proxy_probe(
    *,
    base_url: str,
    token: str | None = None,
    probe_date: date | None = None,
) -> Mapping[str, object]:
    """Run read-only M1 Tushare proxy probe without leaking credentials."""
    resolved_token = token
    if not resolved_token:
        try:
            import keyring  # noqa: PLC0415 - optional platform keyring backend

            resolved_token = keyring.get_password("tushare", "token")
        except ImportError:
            resolved_token = None
    if not resolved_token:
        msg = "Tushare token not configured in argument or system keyring"
        raise RuntimeError(msg)
    settings = DataSourceSettings(http_base_url=base_url, tushare_token=resolved_token)
    with TushareClient(settings=settings, token=resolved_token) as client:
        probe = TushareProxyProbe(
            client,
            base_url=base_url,
            redact_secrets=(resolved_token,),
        )
        report: ProxyProbeReport = probe.run(
            probe_trade_date=probe_date or date.today()
        )
    return report.to_dict()
