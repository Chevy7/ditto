import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import type { InstrumentLabel } from "../api/instrument-search";
import { instrumentEntityQueries } from "../queries/instrument-entity-queries";

export type InstrumentLabels = ReadonlyMap<number, InstrumentLabel>;
const EMPTY: InstrumentLabels = new Map();
export function useInstrumentLabels(ids: readonly number[]): InstrumentLabels {
	const unique = useMemo(
		() => [...new Set(ids.filter((id) => Number.isSafeInteger(id) && id > 0))].sort((a, b) => a - b),
		[ids],
	);
	return useQuery(instrumentEntityQueries.displayNames(unique)).data ?? EMPTY;
}

export function instrumentCaption(labels: InstrumentLabels, id: number) {
	const item = labels.get(id);
	return item ? `${item.name} ${item.ticker}` : `待解析 #${id}`;
}
