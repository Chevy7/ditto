import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type SearchableInstrument = components["schemas"]["Instrument"];

export async function searchInstrumentCatalog(search: string, limit = 30): Promise<readonly SearchableInstrument[]> {
	const trimmed = search.trim();
	const response = await apiClient.getPayload("/api/v1/metadata/instruments", {
		params: {
			query: {
				...(trimmed ? { search: trimmed } : {}),
				is_active: true,
				limit,
				offset: 0,
			},
		},
	});
	return response.data;
}
