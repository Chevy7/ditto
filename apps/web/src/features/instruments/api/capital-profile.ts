import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type CapitalProfile = components["schemas"]["CapitalProfileResponse"];
export type MoneyflowRow = components["schemas"]["MoneyflowRow"];
export type TopListRow = components["schemas"]["TopListRow"];
export type TopInstRow = components["schemas"]["TopInstRow"];

export type CapitalProfileRange = {
	readonly startDate: string;
	readonly endDate: string;
};

export function fetchCapitalProfile(instrumentId: number, range: CapitalProfileRange): Promise<CapitalProfile> {
	return apiClient.get("/api/v1/instruments/{instrument_id}/capital-profile", {
		params: {
			path: { instrument_id: instrumentId },
			query: {
				end_date: range.endDate,
				start_date: range.startDate,
			},
		},
	});
}
