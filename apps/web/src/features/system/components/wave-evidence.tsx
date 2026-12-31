import { useNavigate } from "@tanstack/react-router";
import { Button } from "@/components/ui/button";
import type { WaveEvidenceModel } from "../model/wave-evidence";
import { rememberWave } from "../stores/wave-inspection-store";

export function WaveEvidence({ evidence }: { readonly evidence: WaveEvidenceModel }) {
	return (
		<div className="space-y-1 wrap-anywhere text-(--text-secondary)">
			{(evidence.overdue || evidence.failures) && (
				<p className="font-medium text-(--status-warn-fg)">
					{evidence.overdue}
					{evidence.failures}
				</p>
			)}
			{evidence.impact && <p>{evidence.impact}</p>}
			<p className="flex flex-wrap justify-between gap-x-3 tabular-nums">
				<span>{evidence.timing}</span>
				<span>{evidence.nextRun}</span>
			</p>
		</div>
	);
}

export function WaveInspectionSummary({
	evidence,
	refreshing,
	onRefresh,
}: {
	readonly evidence: WaveEvidenceModel;
	readonly refreshing: boolean;
	readonly onRefresh: () => void;
}) {
	const navigate = useNavigate();
	return (
		<section aria-label="波次核对" className="space-y-1 py-2 text-sm">
			<div className="flex flex-wrap items-center justify-between gap-1">
				<h2 className="font-semibold text-(--text-primary)">{evidence.summary}</h2>
				<Button
					type="button"
					size="xs"
					variant="secondary"
					onClick={() => {
						rememberWave(evidence.wave);
						void navigate({ to: "/system" });
					}}
				>
					只读查看波次详情
				</Button>
				<Button
					type="button"
					size="xs"
					variant="outline"
					disabled={refreshing}
					onClick={() => {
						rememberWave(evidence.wave);
						onRefresh();
					}}
				>
					只读刷新波次
				</Button>
			</div>
			<WaveEvidence evidence={evidence} />
			<p className="flex flex-wrap gap-x-3 tabular-nums text-(--text-secondary)">
				<span>最近启动 {evidence.lastRun}</span>
				<span>表最后成功 {evidence.lastSuccess}</span>
			</p>
		</section>
	);
}
