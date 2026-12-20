import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

type JudgmentDTO = components["schemas"]["ResearchJudgmentResponse"];
type SummaryDTO = components["schemas"]["ResearchJudgmentSummaryResponse"];
type RecordBody = components["schemas"]["CreateResearchJudgmentRequest"];

export type ResearchJudgment = {
	readonly judgmentId: string;
	readonly runIds: readonly string[];
	readonly judgment: string;
	readonly createdAt: string;
	readonly strategyId: string | null;
	readonly strategyVersion: number | null;
	readonly baselineRunId: string | null;
	readonly variantRunId: string | null;
	readonly selectedStartDate: string | null;
	readonly selectedEndDate: string | null;
	readonly pinnedDate: string | null;
};

export type ResearchJudgmentSummary = {
	readonly judgmentId: string;
	readonly runIds: readonly string[];
	readonly createdAt: string;
	readonly judgment: string;
	readonly strategyId: string | null;
	readonly strategyVersion: number | null;
	readonly baselineRunId: string | null;
	readonly variantRunId: string | null;
	readonly selectedStartDate: string | null;
	readonly selectedEndDate: string | null;
	readonly pinnedDate: string | null;
};

function toJudgment(value: JudgmentDTO): ResearchJudgment {
	return {
		judgmentId: value.judgment_id,
		runIds: value.run_ids,
		judgment: value.judgment,
		createdAt: value.created_at,
		strategyId: value.strategy_id ?? null,
		strategyVersion: value.strategy_version ?? null,
		baselineRunId: value.baseline_run_id ?? null,
		variantRunId: value.variant_run_id ?? null,
		selectedStartDate: value.selected_start_date ?? null,
		selectedEndDate: value.selected_end_date ?? null,
		pinnedDate: value.pinned_date ?? null,
	};
}

export async function recordResearchJudgment(body: {
	readonly runIds: readonly string[];
	readonly judgment: string;
	readonly strategyId?: string;
	readonly strategyVersion?: number;
	readonly baselineRunId?: string | null;
	readonly variantRunId?: string | null;
	readonly selectedStartDate?: string | null;
	readonly selectedEndDate?: string | null;
	readonly pinnedDate?: string | null;
}): Promise<ResearchJudgment> {
	const result = await apiClient.post("/api/v1/research/judgments", {
		body: {
			run_ids: [...body.runIds],
			judgment: body.judgment,
			...(body.strategyId !== undefined && body.strategyVersion !== undefined
				? { strategy_id: body.strategyId, strategy_version: body.strategyVersion }
				: {}),
			...(body.baselineRunId ? { baseline_run_id: body.baselineRunId } : {}),
			...(body.variantRunId ? { variant_run_id: body.variantRunId } : {}),
			...(body.selectedStartDate ? { selected_start_date: body.selectedStartDate } : {}),
			...(body.selectedEndDate ? { selected_end_date: body.selectedEndDate } : {}),
			...(body.pinnedDate ? { pinned_date: body.pinnedDate } : {}),
		} satisfies RecordBody,
	});
	if (!result.judgment_id.startsWith("research-judgment:sha256:")) {
		throw new Error("研究判断响应身份无效");
	}
	return toJudgment(result);
}

export async function listResearchJudgments(limit = 20): Promise<ResearchJudgmentSummary[]> {
	const result = await apiClient.get("/api/v1/research/judgments", {
		params: { query: { limit } },
	});
	return result.map((item: SummaryDTO) => ({
		judgmentId: item.judgment_id,
		runIds: item.run_ids,
		createdAt: item.created_at,
		judgment: item.judgment,
		strategyId: item.strategy_id ?? null,
		strategyVersion: item.strategy_version ?? null,
		baselineRunId: item.baseline_run_id ?? null,
		variantRunId: item.variant_run_id ?? null,
		selectedStartDate: item.selected_start_date ?? null,
		selectedEndDate: item.selected_end_date ?? null,
		pinnedDate: item.pinned_date ?? null,
	}));
}

export async function fetchResearchJudgment(judgmentId: string): Promise<ResearchJudgment> {
	const result = await apiClient.get("/api/v1/research/judgments/{judgment_id}", {
		params: { path: { judgment_id: judgmentId } },
	});
	if (result.judgment_id !== judgmentId) throw new Error("研究判断响应身份不匹配");
	return toJudgment(result);
}
