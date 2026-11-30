export const decisionDataLabels = {
	not_evaluated: "数据未评估",
	not_applicable: "无适用输入",
	input_missing: "必需输入缺证",
	ready: "输入已核验",
	quality_failed: "数据质量检查失败",
} as const;

export type DecisionDataAssessment = keyof typeof decisionDataLabels;

export function decisionDataAssessment(
	data: {
		readonly assessment?: DecisionDataAssessment | null;
		readonly freshness: string;
		readonly dq_state: string;
		readonly required_datasets: readonly string[];
		readonly dataset_states: readonly {
			readonly dataset: string;
			readonly status: string;
			readonly snapshot_id?: string | null;
		}[];
	},
	run: { readonly artifact_id?: string | null; readonly checksum_valid: boolean },
): DecisionDataAssessment {
	if (!run.checksum_valid) return "not_evaluated";
	if (data.dataset_states.some(({ status }) => status === "dq_failed")) return "quality_failed";
	if (data.assessment === "input_missing") return "input_missing";
	if (!run.artifact_id || data.assessment === "not_evaluated") return "not_evaluated";
	if (data.required_datasets.length === 0) {
		return data.assessment === "not_applicable" && data.dataset_states.length === 0
			? "not_applicable"
			: "not_evaluated";
	}
	const available =
		data.freshness === "ready" &&
		data.dq_state === "passed" &&
		data.required_datasets.every((dataset) =>
			data.dataset_states.some((state) => state.dataset === dataset && state.status === "ready" && state.snapshot_id),
		);
	return available && (data.assessment == null || data.assessment === "ready") ? "ready" : "input_missing";
}

export const reconciliationLabels = {
	matched: "对账一致",
	mismatch: "对账不一致",
	unavailable: "尚未对账",
	invalid: "对账证据异常",
} as const;

export function reconciliationAssessment(
	{ status, differences }: { readonly status: string; readonly differences: readonly string[] },
	blockers: readonly string[],
): keyof typeof reconciliationLabels {
	if (blockers.includes("RECONCILIATION_EVIDENCE_INVALID")) return "invalid";
	const value = status.toLowerCase();
	if (differences.length === 0) {
		if (["matched", "reconciled", "ok"].includes(value)) return "matched";
		if (value === "unavailable") return "unavailable";
	}
	if (value === "mismatch" && differences.length > 0 && differences.every((item) => item.trim())) {
		return "mismatch";
	}
	return "invalid";
}

export const reconciliationBlockers = {
	matched: null,
	mismatch: "RECONCILIATION_MISMATCH",
	unavailable: "RECONCILIATION_NOT_EVALUATED",
	invalid: "RECONCILIATION_EVIDENCE_INVALID",
} as const;
