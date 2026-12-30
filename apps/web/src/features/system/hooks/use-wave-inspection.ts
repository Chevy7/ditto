import type { SystemDataHealth } from "../api/system";
import { useWaveTarget } from "../stores/wave-inspection-store";

export function useWaveInspection(health: SystemDataHealth | undefined) {
	const origin = useWaveTarget();
	const waves = health?.waves ?? [];
	const selected = origin
		? waves.find((w) => w.wave === origin.wave && (w.expected_business_date ?? null) === origin.expected_business_date)
		: (waves.find((w) => w.cutoff_status === "overdue") ?? waves[0]);
	const selectWave = (key: string) => {
		const wave = waves.find((w) => w.wave === key);
		if (!wave) return;
		useWaveTarget.setState({
			wave: wave.wave,
			schedule_time_shanghai: wave.schedule_time_shanghai,
			expected_business_date: wave.expected_business_date ?? null,
		});
	};
	const changed =
		origin && health && !selected
			? `${origin.schedule_time_shanghai} 原目标数据日 ${origin.expected_business_date ?? "待核"} 已变化或波次已移除，请在运行总览重选。`
			: null;
	const context = selected
		? `${selected.schedule_time_shanghai} · 目标数据日 ${selected.expected_business_date ?? "待核"}`
		: changed;
	return { selected: selected ?? null, selectWave, changed, context: origin ? context : null };
}
