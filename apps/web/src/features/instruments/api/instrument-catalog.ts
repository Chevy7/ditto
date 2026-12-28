import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type CatalogInstrument = components["schemas"]["Instrument"];
export type InstrumentCatalogFilter = {
	readonly assetClass?: components["schemas"]["AssetClass"];
	readonly exchange?: string;
	readonly isActive?: boolean;
	readonly limit?: number;
	readonly offset?: number;
	readonly search?: string;
};

export type InstrumentCatalog = {
	readonly items: readonly CatalogInstrument[];
	readonly total: number;
};

export type InstrumentCatalogSummary = {
	readonly total: number;
	readonly exchangeCounts: Readonly<Record<string, number>>;
};

export type InstrumentCatalogSummaryFilter = Omit<InstrumentCatalogFilter, "limit" | "offset">;

export async function fetchInstrumentCatalogSummary(
	filter: InstrumentCatalogSummaryFilter = {},
): Promise<InstrumentCatalogSummary> {
	const data = await apiClient.get("/api/v1/instruments/summary", {
		params: {
			query: {
				...(filter.assetClass ? { asset_class: filter.assetClass } : {}),
				...(filter.exchange ? { exchange: filter.exchange } : {}),
				...(filter.isActive === undefined ? {} : { is_active: filter.isActive }),
				...(filter.search ? { search: filter.search } : {}),
			},
		},
	});
	return {
		total: data.total,
		exchangeCounts: data.exchange_counts ?? {},
	};
}

export async function fetchInstrumentCatalog(
	filter: InstrumentCatalogFilter = {},
	signal?: AbortSignal,
): Promise<InstrumentCatalog> {
	const limit = filter.limit ?? 100;
	const offset = filter.offset ?? 0;
	const response = await apiClient.getPayload("/api/v1/instruments", {
		...(signal ? { signal } : {}),
		params: {
			query: {
				...(filter.assetClass ? { asset_class: filter.assetClass } : {}),
				...(filter.exchange ? { exchange: filter.exchange } : {}),
				...(filter.isActive === undefined ? {} : { is_active: filter.isActive }),
				...(filter.search ? { search: filter.search } : {}),
				limit,
				offset,
			},
		},
	});
	const page = response.pagination;
	if (
		page &&
		(!Number.isSafeInteger(page.total) ||
			page.total < 0 ||
			page.offset !== offset ||
			(response.data.length === 0 && page.total > offset) ||
			(response.data.length > 0 && offset + response.data.length > page.total))
	) {
		throw new Error("证券目录分页与结果不一致，请重新检索");
	}
	return {
		items: response.data,
		total: page?.total ?? response.data.length,
	};
}
