import { useQueries, useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import type { InstrumentAutocompleteOption } from "@/components/data";
import { fetchInstrumentById, type SearchableInstrument, searchInstrumentCatalog } from "../api/instrument-search";

function formatSearchableOption(row: SearchableInstrument): InstrumentAutocompleteOption {
	const rawTicker = typeof row.ticker === "string" && row.ticker.length > 0 ? row.ticker : String(row.instrument_id);
	const exchangeSuffix =
		row.exchange === "SSE" ? "SH" : row.exchange === "SZSE" ? "SZ" : row.exchange === "BSE" ? "BJ" : row.exchange;
	const tsCode = rawTicker.includes(".") || !exchangeSuffix ? rawTicker : `${rawTicker}.${exchangeSuffix}`;
	return {
		instrumentId: row.instrument_id,
		tsCode,
		name: row.name,
		exchange: row.exchange ?? undefined,
		assetClass: row.asset_class ?? undefined,
	};
}

function isPlaceholderOption(opt: InstrumentAutocompleteOption): boolean {
	const name = opt.name.trim();
	const code = opt.tsCode.trim();
	return (
		name.length === 0 ||
		name.startsWith("#") ||
		name === String(opt.instrumentId) ||
		code.startsWith("#") ||
		code === String(opt.instrumentId)
	);
}

/**
 * Reusable live catalog search hook feeding `InstrumentAutocomplete` across features.
 * Automatically resolves placeholder seed IDs (`#id`) against the master table (`local-206` B10)
 * and overrides placeholder labels whenever catalog hits arrive.
 */
export function useInstrumentSearchOptions(extraOptions: readonly InstrumentAutocompleteOption[] = [], enabled = true) {
	const [query, setQuery] = useState("");
	const searchQuery = useQuery({
		queryKey: ["instrument-autocomplete-search", query.trim()],
		queryFn: () => searchInstrumentCatalog(query, 30),
		enabled,
		staleTime: 60_000,
	});

	const catalogById = useMemo(() => {
		const map = new Map<number, InstrumentAutocompleteOption>();
		for (const row of searchQuery.data ?? []) {
			map.set(row.instrument_id, formatSearchableOption(row));
		}
		return map;
	}, [searchQuery.data]);

	// Identify seeded placeholder options not yet resolved by the live catalog slice.
	const unresolvedSeedIds = useMemo(() => {
		const ids: number[] = [];
		for (const opt of extraOptions) {
			if (opt.instrumentId > 0 && isPlaceholderOption(opt) && !catalogById.has(opt.instrumentId)) {
				ids.push(opt.instrumentId);
			}
		}
		return ids;
	}, [extraOptions, catalogById]);

	const seedQueries = useQueries({
		queries: unresolvedSeedIds.map((instrumentId) => ({
			queryKey: ["instrument-seed-identity", instrumentId],
			queryFn: ({ signal }: { readonly signal: AbortSignal }) => fetchInstrumentById(instrumentId, signal),
			enabled: enabled && instrumentId > 0,
			staleTime: 5 * 60 * 1000,
			retry: 0,
		})),
	});

	const resolvedSeedsById = useMemo(() => {
		const map = new Map<number, InstrumentAutocompleteOption>();
		for (const result of seedQueries) {
			if (result.data) {
				map.set(result.data.instrument_id, formatSearchableOption(result.data));
			}
		}
		return map;
	}, [seedQueries]);

	const options = useMemo<readonly InstrumentAutocompleteOption[]>(() => {
		const map = new Map<number, InstrumentAutocompleteOption>();
		for (const opt of extraOptions) {
			const resolved = catalogById.get(opt.instrumentId) ?? resolvedSeedsById.get(opt.instrumentId);
			map.set(opt.instrumentId, resolved && isPlaceholderOption(opt) ? resolved : opt);
		}
		for (const [id, opt] of catalogById.entries()) {
			const existing = map.get(id);
			if (!existing || isPlaceholderOption(existing)) {
				map.set(id, opt);
			}
		}
		return Array.from(map.values());
	}, [extraOptions, catalogById, resolvedSeedsById]);

	return {
		options,
		query,
		setQuery,
		isLoading: searchQuery.isFetching || seedQueries.some((q) => q.isFetching),
	};
}
