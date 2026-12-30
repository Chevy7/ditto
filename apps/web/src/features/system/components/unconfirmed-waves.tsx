import { useState } from "react";
import { Button } from "@/components/ui/button";
import type { SystemDataHealth } from "../api/system";
import { pendingWaveEvidence, type WaveAttempt } from "../model/wave-evidence";
import { useUnconfirmedWaveStore } from "../stores/wave-inspection-store";

export function UnconfirmedWaves({
	pending,
	health,
	selected,
	refreshing,
	onInspect,
}: {
	readonly pending: readonly WaveAttempt[];
	readonly health: SystemDataHealth | undefined;
	readonly selected: string | undefined;
	readonly refreshing: boolean;
	readonly onInspect: (wave: string) => Promise<SystemDataHealth | undefined>;
}) {
	const [checked, setChecked] = useState<WaveAttempt | null>(null);
	return pending.map((attempt) => {
		const { wave } = attempt;
		const evidence = pendingWaveEvidence(health, attempt);
		return (
			<div key={wave} className="flex flex-wrap items-center gap-2 px-4 py-1 text-sm text-(--status-warn-fg)">
				<span>
					{evidence.label} 回执待核，原目标数据日 {evidence.targetDate}。暂停重复执行。{evidence.guidance}
				</span>
				<Button
					type="button"
					size="xs"
					variant="outline"
					disabled={refreshing}
					onClick={async () => {
						setChecked(null);
						const result = await onInspect(wave);
						if (pendingWaveEvidence(result, attempt).canConfirm) setChecked(attempt);
					}}
				>
					核对 {wave} 进度
				</Button>
				{checked === attempt && selected === wave && evidence.canConfirm && (
					<Button
						type="button"
						size="xs"
						variant="outline"
						disabled={refreshing}
						onClick={() => {
							setChecked(null);
							useUnconfirmedWaveStore.setState((waves) => waves.filter((entry) => entry !== attempt), true);
						}}
					>
						已核实 {wave} 未在执行
					</Button>
				)}
			</div>
		);
	});
}
