import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

type PlanDTO = components["schemas"]["NextDayPlanResponse"];
type SummaryDTO = components["schemas"]["NextDayPlanSummaryResponse"];
type RecordBody = components["schemas"]["CreateNextDayPlanRequest"];

export type NextDayPlanCandidateNote = {
	readonly instrumentId: number;
	readonly reason: string;
};

export type NextDayPlanScreenerSource = {
	readonly screenerId: string;
	readonly screenerName: string;
	readonly observationDate: string;
	readonly comparisonDate?: string | null | undefined;
	readonly changeKind?: "added" | "exited" | "matched" | undefined;
	readonly hitValue?: number | null | undefined;
	readonly threshold?: number | null | undefined;
};

export type NextDayPlan = {
	readonly planId: string;
	readonly observationDate: string;
	readonly candidateNotes: readonly NextDayPlanCandidateNote[];
	readonly nextDayPlan: string;
	readonly createdAt: string;
	readonly sourceJudgmentId: string | null;
	readonly sourceReviewId: string | null;
	readonly accountId: string | null;
	readonly structuredCondition: string | null;
};

export type NextDayPlanSummary = {
	readonly planId: string;
	readonly observationDate: string;
	readonly createdAt: string;
	readonly candidateCount: number;
	readonly nextDayPlan: string;
	readonly sourceJudgmentId: string | null;
	readonly sourceReviewId: string | null;
};

function toPlan(value: PlanDTO): NextDayPlan {
	return {
		planId: value.plan_id,
		observationDate: value.observation_date,
		candidateNotes: value.candidate_notes.map((note) => ({
			instrumentId: note.instrument_id,
			reason: note.reason,
		})),
		nextDayPlan: value.next_day_plan,
		createdAt: value.created_at,
		sourceJudgmentId: value.source_judgment_id ?? null,
		sourceReviewId: value.source_review_id ?? null,
		accountId: value.account_id ?? null,
		structuredCondition: value.structured_condition ?? null,
	};
}

export async function recordNextDayPlan(body: {
	readonly observationDate: string;
	readonly candidateNotes: readonly NextDayPlanCandidateNote[];
	readonly nextDayPlan: string;
	readonly sourceJudgmentId?: string;
	readonly sourceReviewId?: string;
	readonly accountId?: string | null | undefined;
	readonly screenerSources?: readonly NextDayPlanScreenerSource[] | undefined;
	readonly structuredCondition?: string | null | undefined;
	readonly plannedEntry?: string | number | null | undefined;
	readonly plannedStop?: string | number | null | undefined;
	readonly plannedTarget?: string | number | null | undefined;
	readonly risk1r?: string | number | null | undefined;
	readonly tags?: readonly string[] | undefined;
	readonly signalId?: string | null | undefined;
}): Promise<NextDayPlan> {
	const payload: RecordBody = {
		observation_date: body.observationDate,
		candidate_notes: body.candidateNotes.map((note) => ({
			instrument_id: note.instrumentId,
			reason: note.reason,
		})),
		next_day_plan: body.nextDayPlan,
	};
	if (body.sourceJudgmentId !== undefined) payload.source_judgment_id = body.sourceJudgmentId;
	if (body.sourceReviewId !== undefined) payload.source_review_id = body.sourceReviewId;
	if (body.accountId) payload.account_id = body.accountId;
	if (body.screenerSources && body.screenerSources.length > 0) {
		payload.screener_sources = body.screenerSources.map((src) => {
			const item: NonNullable<RecordBody["screener_sources"]>[number] = {
				screener_id: src.screenerId,
				screener_name: src.screenerName,
				observation_date: src.observationDate,
				change_kind: src.changeKind ?? "matched",
			};
			if (src.comparisonDate) item.comparison_date = src.comparisonDate;
			if (src.hitValue !== undefined && src.hitValue !== null) item.hit_value = src.hitValue;
			if (src.threshold !== undefined && src.threshold !== null) item.threshold = src.threshold;
			return item;
		});
	}
	if (body.structuredCondition) payload.structured_condition = body.structuredCondition;
	if (body.plannedEntry !== undefined && body.plannedEntry !== null) payload.planned_entry = body.plannedEntry;
	if (body.plannedStop !== undefined && body.plannedStop !== null) payload.planned_stop = body.plannedStop;
	if (body.plannedTarget !== undefined && body.plannedTarget !== null) payload.planned_target = body.plannedTarget;
	if (body.risk1r !== undefined && body.risk1r !== null) payload.risk_1r = body.risk1r;
	if (body.tags && body.tags.length > 0) payload.tags = [...body.tags];
	if (body.signalId) payload.signal_id = body.signalId;

	const result = await apiClient.post("/api/v1/markets/next-day-plans", {
		body: payload,
	});
	if (!result.plan_id.startsWith("next-day-plan:sha256:")) {
		throw new Error("次日计划响应身份无效");
	}
	return toPlan(result);
}

export async function listNextDayPlans(observationDate?: string): Promise<NextDayPlanSummary[]> {
	const result = await apiClient.get("/api/v1/markets/next-day-plans", {
		params: observationDate ? { query: { observation_date: observationDate } } : {},
	});
	return result.map((item: SummaryDTO) => ({
		planId: item.plan_id,
		observationDate: item.observation_date,
		createdAt: item.created_at,
		candidateCount: item.candidate_count,
		nextDayPlan: item.next_day_plan,
		sourceJudgmentId: item.source_judgment_id ?? null,
		sourceReviewId: item.source_review_id ?? null,
	}));
}

export async function fetchNextDayPlan(planId: string): Promise<NextDayPlan> {
	const result = await apiClient.get("/api/v1/markets/next-day-plans/{plan_id}", {
		params: { path: { plan_id: planId } },
	});
	if (result.plan_id !== planId) throw new Error("次日计划响应身份不匹配");
	return toPlan(result);
}
