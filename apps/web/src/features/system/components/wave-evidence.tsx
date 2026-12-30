import { Button } from "@/components/ui/button";
import type { WaveEvidenceModel } from "../model/wave-evidence";

export function WaveEvidence({ evidence }: { readonly evidence: WaveEvidenceModel }) {
	return (
		<div className="space-y-1 wrap-anywhere text-(--text-secondary)">
			{evidence.failures && <p className="font-medium text-(--status-warn-fg)">{evidence.failures}</p>}
			<p className="tabular-nums">{evidence.timing}</p>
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
	return (
		<section aria-label="波次核对" className="space-y-1 py-2 text-sm">
			<div className="flex flex-wrap items-center justify-between gap-1">
				<h2 className="font-semibold text-(--text-primary)">{evidence.summary}</h2>
				<Button type="button" size="xs" variant="outline" disabled={refreshing} onClick={onRefresh}>
					只读刷新波次
				</Button>
			</div>
			<WaveEvidence evidence={evidence} />
		</section>
	);
}
