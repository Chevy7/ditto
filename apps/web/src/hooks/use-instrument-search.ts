import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { searchInstrumentCatalog } from "@/api/instrument-search";
import type { InstrumentAutocompleteOption } from "@/components/data";

/**
 * Reusable live catalog search hook feeding `InstrumentAutocomplete` across features.
 */
export function useInstrumentSearchOptions(extraOptions: readonly InstrumentAutocompleteOption[] = [], enabled = true) {
	const [query, setQuery] = useState("");
	const searchQuery = useQuery({
		queryKey: ["instrument-autocomplete-search", query.trim()],
		queryFn: () => searchInstrumentCatalog(query, 30),
		enabled,
		staleTime: 60_000,
	});

	const options = useMemo<readonly InstrumentAutocompleteOption[]>(() => {
		const map = new Map<number, InstrumentAutocompleteOption>();
		for (const opt of extraOptions) {
			map.set(opt.instrumentId, opt);
		}
		for (const row of searchQuery.data ?? []) {
			if (!map.has(row.instrument_id)) {
				const rawTicker =
					typeof row.ticker === "string" && row.ticker.length > 0 ? row.ticker : String(row.instrument_id);
				const exchangeSuffix =
					row.exchange === "SSE" ? "SH" : row.exchange === "SZSE" ? "SZ" : row.exchange === "BSE" ? "BJ" : row.exchange;
				const tsCode = rawTicker.includes(".") || !exchangeSuffix ? rawTicker : `${rawTicker}.${exchangeSuffix}`;
				map.set(row.instrument_id, {
					instrumentId: row.instrument_id,
					tsCode,
					name: row.name,
					exchange: row.exchange ?? undefined,
					assetClass: row.asset_class ?? undefined,
				});
			}
		}
		return Array.from(map.values());
	}, [extraOptions, searchQuery.data]);

	return {
		options,
		query,
		setQuery,
		isLoading: searchQuery.isFetching,
	};
}
