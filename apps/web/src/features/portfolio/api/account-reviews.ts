import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

type ReviewDTO = components["schemas"]["AccountReviewResponse"];
type SummaryDTO = components["schemas"]["AccountReviewSummaryResponse"];
type RecordBody = components["schemas"]["CreateAccountReviewRequest"];

export type AccountPeriodReview = {
	readonly reviewId: string;
	readonly accountKind: string;
	readonly accountId: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly createdAt: string;
	readonly sessionId: string | null;
	readonly evidenceIds: readonly string[];
	readonly judgment: string;
	readonly deviation: string;
	readonly improvement: string;
};

export type AccountPeriodReviewSummary = {
	readonly reviewId: string;
	readonly accountKind: string;
	readonly accountId: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly createdAt: string;
	readonly sessionId: string | null;
	readonly evidenceCount: number;
	readonly judgment: string;
};

function toReview(value: ReviewDTO): AccountPeriodReview {
	return {
		reviewId: value.review_id,
		accountKind: value.account_kind,
		accountId: value.account_id,
		startDate: value.start_date,
		endDate: value.end_date,
		createdAt: value.created_at,
		sessionId: value.session_id ?? null,
		evidenceIds: value.evidence_ids,
		judgment: value.judgment,
		deviation: value.deviation,
		improvement: value.improvement,
	};
}

export async function recordAccountReview(body: {
	readonly accountKind: string;
	readonly accountId: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly judgment: string;
	readonly deviation: string;
	readonly improvement: string;
	readonly evidenceIds: readonly string[];
	readonly sessionId?: string;
}): Promise<AccountPeriodReview> {
	const result = await apiClient.post("/api/v1/portfolio/reviews", {
		body: {
			account_kind: body.accountKind,
			account_id: body.accountId,
			start_date: body.startDate,
			end_date: body.endDate,
			judgment: body.judgment,
			deviation: body.deviation,
			improvement: body.improvement,
			evidence_ids: [...body.evidenceIds],
			...(body.sessionId !== undefined ? { session_id: body.sessionId } : {}),
		} satisfies RecordBody,
	});
	if (!result.review_id.startsWith("account-review:sha256:")) {
		throw new Error("账户期间复盘响应身份无效");
	}
	return toReview(result);
}

export async function listAccountReviews(limit = 20): Promise<AccountPeriodReviewSummary[]> {
	const result = await apiClient.get("/api/v1/portfolio/reviews", {
		params: { query: { limit } },
	});
	return result.map((item: SummaryDTO) => ({
		reviewId: item.review_id,
		accountKind: item.account_kind,
		accountId: item.account_id,
		startDate: item.start_date,
		endDate: item.end_date,
		createdAt: item.created_at,
		sessionId: item.session_id ?? null,
		evidenceCount: item.evidence_count,
		judgment: item.judgment,
	}));
}

export async function fetchAccountReview(reviewId: string): Promise<AccountPeriodReview> {
	const result = await apiClient.get("/api/v1/portfolio/reviews/{review_id}", {
		params: { path: { review_id: reviewId } },
	});
	if (result.review_id !== reviewId) throw new Error("账户期间复盘响应身份不匹配");
	return toReview(result);
}
