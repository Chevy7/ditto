import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type CapitalProfile = components["schemas"]["CapitalProfileResponse"];
export type MoneyflowRow = components["schemas"]["MoneyflowRow"];
export type TopListRow = components["schemas"]["TopListRow"];
export type TopInstRow = components["schemas"]["TopInstRow"];

export type CapitalProfileRange = {
	readonly startDate: string;
	readonly endDate: string;
	readonly asOfDate?: string | undefined;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
};

export function fetchCapitalProfile(instrumentId: number, range: CapitalProfileRange): Promise<CapitalProfile> {
	return apiClient.get("/api/v1/instruments/{instrument_id}/capital-profile", {
		params: {
			path: { instrument_id: instrumentId },
			query: {
				end_date: range.endDate,
				start_date: range.startDate,
				...(range.asOfDate ? { as_of_date: range.asOfDate } : {}),
				...(range.phase ? { phase: range.phase } : {}),
			},
		},
	});
}
