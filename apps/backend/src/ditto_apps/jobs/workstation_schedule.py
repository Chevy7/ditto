"""Machine-readable schedule for the personal workstation daily close."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ditto_apps.jobs.flows.deploy import SCHEDULE_EOD

type WorkstationStage = Literal["data", "selection", "paper", "eod"]
type WorkstationTrigger = Literal["cron", "after_success"]


@dataclass(frozen=True, slots=True)
class WorkstationScheduleEntry:
    """One fail-closed stage in the single daily workstation chain."""

    stage: WorkstationStage
    owner: str
    trigger: WorkstationTrigger
    depends_on: tuple[WorkstationStage, ...]
    timezone: str = "Asia/Shanghai"
    cron: str | None = None
    fail_closed: bool = True


WORKSTATION_SCHEDULE: tuple[WorkstationScheduleEntry, ...] = (
    WorkstationScheduleEntry(
        stage="data",
        owner="ditto_apps.jobs.flows.eod",
        trigger="cron",
        depends_on=(),
        cron=SCHEDULE_EOD.cron,
        timezone=SCHEDULE_EOD.timezone or "Asia/Shanghai",
    ),
    WorkstationScheduleEntry(
        stage="selection",
        owner="ditto_apps.jobs.flows.eod",
        trigger="after_success",
        depends_on=("data",),
    ),
    WorkstationScheduleEntry(
        stage="paper",
        owner="ditto_apps.jobs.paper_eod",
        trigger="after_success",
        depends_on=("selection",),
    ),
    WorkstationScheduleEntry(
        stage="eod",
        owner="ditto_apps.jobs.eod_evidence",
        trigger="after_success",
        depends_on=("data", "selection", "paper"),
    ),
)

type DataLakeWaveStage = Literal[
    "wave4", "wave1", "wave2", "eod_signal_paper", "wave3", "weekly", "monthly"
]


@dataclass(frozen=True, slots=True)
class WaveScheduleEntry:
    """One decoupled Data Layer v2 schedule entry (4 daily waves + weekly/monthly)."""

    wave: DataLakeWaveStage
    cron: str | None
    trigger: WorkstationTrigger
    depends_on: tuple[DataLakeWaveStage, ...]
    schedule_time_shanghai: str
    timezone: str = "Asia/Shanghai"
    single_table_fault_isolated: bool = True


DATA_LAKE_V2_WAVE_SCHEDULE: tuple[WaveScheduleEntry, ...] = (
    WaveScheduleEntry(
        wave="wave4",
        cron="45 8 * * 1-5",
        trigger="cron",
        depends_on=(),
        schedule_time_shanghai="08:45",
    ),
    WaveScheduleEntry(
        wave="wave1",
        cron="30 17 * * 1-5",
        trigger="cron",
        depends_on=(),
        schedule_time_shanghai="17:30",
    ),
    WaveScheduleEntry(
        wave="wave2",
        cron="15 20 * * 1-5",
        trigger="cron",
        depends_on=(),
        schedule_time_shanghai="20:15",
    ),
    WaveScheduleEntry(
        wave="eod_signal_paper",
        cron="20 20 * * 1-5",
        trigger="after_success",
        depends_on=("wave2",),
        schedule_time_shanghai="20:20",
    ),
    WaveScheduleEntry(
        wave="wave3",
        cron="15 22 * * 1-5",
        trigger="cron",
        depends_on=(),
        schedule_time_shanghai="22:15",
    ),
    WaveScheduleEntry(
        wave="weekly",
        cron="0 3 * * 6",
        trigger="cron",
        depends_on=(),
        schedule_time_shanghai="Sat 03:00",
    ),
    WaveScheduleEntry(
        wave="monthly",
        cron="0 4 1-7 * 6",
        trigger="cron",
        depends_on=(),
        schedule_time_shanghai="First Sat 04:00",
    ),
)

__all__ = [
    "DATA_LAKE_V2_WAVE_SCHEDULE",
    "WORKSTATION_SCHEDULE",
    "WaveScheduleEntry",
    "WorkstationScheduleEntry",
]
