import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type SearchableInstrument = components["schemas"]["Instrument"];

export async function searchInstrumentCatalog(search: string, limit = 30): Promise<readonly SearchableInstrument[]> {
	const trimmed = search.trim();
	const data = await apiClient.get("/api/v1/instruments", {
		params: {
			query: trimmed ? { search: trimmed, limit } : { limit },
		},
	});
	return data ?? [];
}

/**
 * Resolves a single instrument identity from the master catalog by numeric ID
 * (`local-206` B10: prevents bare `#id` placeholders on seeded autocomplete controls).
 */
export async function fetchInstrumentById(
	instrumentId: number,
	signal?: AbortSignal,
): Promise<SearchableInstrument | null> {
	if (!Number.isInteger(instrumentId) || instrumentId <= 0) return null;
	try {
		return await apiClient.get("/api/v1/instruments/{instrument_id}", {
			params: { path: { instrument_id: instrumentId } },
			...(signal ? { signal } : {}),
		});
	} catch {
		return null;
	}
}
