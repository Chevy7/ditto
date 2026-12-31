import type { SystemDataHealth } from "../api/system";
import { waveEvidence } from "../model/wave-evidence";
import { rememberWave, useWaveTargetStore } from "../stores/wave-inspection-store";

export function useWaveInspection(health: SystemDataHealth | undefined) {
	const origin = useWaveTargetStore();
	const waves = health?.waves ?? [];
	const issue =
		waves.find((w) => w.cutoff_status === "overdue") ??
		waves.find((w) => w.failed_datasets?.length || w.latest_status === "failed");
	const selected = origin
		? waves.find((w) => w.wave === origin.wave && (w.expected_business_date ?? null) === origin.expected_business_date)
		: (issue ?? waves[0]);
	const selectWave = (key: string) => {
		const wave = waves.find((w) => w.wave === key);
		if (wave) rememberWave(wave);
	};
	const changed =
		origin && health && !selected
			? `${origin.schedule_time_shanghai} 原目标数据日 ${origin.expected_business_date ?? "待核"} 已变化或波次已移除，请在运行总览重选。`
			: null;
	const context = selected
		? `计划 ${selected.schedule_time_shanghai} · 目标数据日 ${selected.expected_business_date ?? "待核"}`
		: changed;
	return {
		selected: selected ?? null,
		selectWave,
		changed,
		context: origin || issue ? context : null,
		evidence: health && selected && (origin || issue) ? waveEvidence(health, selected) : null,
	};
}
