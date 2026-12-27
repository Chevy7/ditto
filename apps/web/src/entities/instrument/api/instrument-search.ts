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

export interface InstrumentLabel {
	readonly name: string;
	readonly ticker: string;
}

/** Latest display metadata only. Never used to choose a trading instrument, price or date. */
export async function readInstrumentLabels(
	ids: readonly number[],
	signal: AbortSignal,
): Promise<ReadonlyMap<number, InstrumentLabel>> {
	const labels = new Map<number, InstrumentLabel>();
	// The reference catalog accepts 100 ids per page. One in-flight request per selection.
	const size = 100;
	for (let start = 0; start < ids.length; start += size) {
		const page = ids.slice(start, start + size);
		const accepted = new Set(page);
		const result = await apiClient.get("/api/v1/instruments", {
			params: { query: { instrument_ids: page, limit: page.length } },
			signal,
		});
		for (const row of result ?? []) {
			if (accepted.has(row.instrument_id) && row.ticker?.trim() && row.name?.trim())
				labels.set(row.instrument_id, { name: row.name, ticker: row.ticker });
		}
	}
	return labels;
}
