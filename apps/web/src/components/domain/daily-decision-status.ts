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
		readonly dataset_states: readonly { readonly status: string }[];
	},
	run: { readonly artifact_id?: string | null; readonly checksum_valid: boolean },
): DecisionDataAssessment {
	if (data.assessment) return data.assessment;
	if (!run.checksum_valid) return "not_evaluated";
	if (data.dataset_states.some(({ status }) => status === "dq_failed")) return "quality_failed";
	if (!run.artifact_id || data.dataset_states.length === 0) return "not_evaluated";
	return data.freshness === "ready" && data.dq_state === "passed" ? "ready" : "input_missing";
}

export const reconciliationLabels = {
	matched: "对账一致",
	mismatch: "对账不一致",
	unavailable: "尚未对账",
	invalid: "对账证据异常",
} as const;

export function reconciliationAssessment({
	status,
	differences,
}: {
	readonly status: string;
	readonly differences: readonly string[];
}): keyof typeof reconciliationLabels {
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
