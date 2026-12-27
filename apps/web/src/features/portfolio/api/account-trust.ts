import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type AccountPerformanceSummaryDto = components["schemas"]["AccountPerformanceSummaryResponse"];
export type SevenTermEquityConservationDto = components["schemas"]["SevenTermEquityConservationResponse"];
export type PendingCorporateActionDto = components["schemas"]["PendingCorporateActionResponse"];
export type PendingCorporateActionListDto = components["schemas"]["PendingCorporateActionListResponse"];

export async function fetchAccountPerformanceSummary(params: {
	readonly accountId: string;
	readonly ledgerView?: "working" | "historical" | undefined;
	readonly endDate: string;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
	readonly startDate?: string | undefined;
}): Promise<AccountPerformanceSummaryDto> {
	return apiClient.get("/api/v1/portfolio/accounts/{account_id}/performance-summary", {
		params: {
			path: { account_id: params.accountId },
			query: {
				end_date: params.endDate,
				phase: params.phase ?? "POST_CLOSE",
				...(params.ledgerView ? { ledger_view: params.ledgerView } : {}),
				...(params.startDate ? { start_date: params.startDate } : {}),
			},
		},
	});
}

export async function fetchPendingCorporateActions(params: {
	readonly accountId: string;
	readonly ledgerView?: "working" | "historical" | undefined;
	readonly asOfDate: string;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
}): Promise<PendingCorporateActionListDto> {
	return apiClient.get("/api/v1/portfolio/accounts/{account_id}/pending-corporate-actions", {
		params: {
			path: { account_id: params.accountId },
			query: {
				as_of_date: params.asOfDate,
				phase: params.phase ?? "POST_CLOSE",
				...(params.ledgerView ? { ledger_view: params.ledgerView } : {}),
			},
		},
	});
}
