import { apiClient } from "@/api/transport";

export type SystemCatalogAsset = {
	readonly datasetId: string;
	readonly freshnessAt: string;
	readonly namespace: string;
	readonly rowCount: number | null;
	readonly schemaHash: string;
	readonly source: string;
	readonly storageUri: string;
};

export type SystemSourceHealthSummary = {
	readonly attentionItems: readonly {
		readonly datasetId: string;
		readonly reasons: readonly string[];
		readonly selectedSource: string;
		readonly severity: string;
		readonly status: string;
		readonly coverageReason?: string | null;
		readonly rows?: number | null;
		readonly errorCode?: string | null;
	}[];
	readonly attentionRequiredCount: number;
	readonly failoverCount: number;
	readonly fundShare?: {
		readonly freshness: string;
		readonly completedAt: string | null;
		readonly rows: number | null;
		readonly gap: string | null;
	} | null;
	readonly noFallbackSourceCount: number;
	readonly selectedSources: readonly { readonly count: number; readonly source: string }[];
	readonly statusCounts: readonly { readonly count: number; readonly status: string }[];
	readonly totalReports: number;
	readonly tradeDate: string;
};

export type SystemOverviewScope = {
	readonly datasetIds: readonly string[];
	readonly tradeDate?: string;
};

export const systemOverviewKeys = {
	all: ["system", "catalog-overview"] as const,
	assets: () => [...systemOverviewKeys.all, "assets"] as const,
	scope: (scope: SystemOverviewScope) =>
		[...systemOverviewKeys.all, scope.tradeDate ?? null, ...scope.datasetIds] as const,
	sourceHealth: (scope: SystemOverviewScope) => [...systemOverviewKeys.scope(scope), "source-health"] as const,
};

function scopedQuery(scope: SystemOverviewScope) {
	return {
		...(scope.datasetIds.length ? { dataset_ids: [...scope.datasetIds] } : {}),
		...(scope.tradeDate ? { trade_dates: [scope.tradeDate] } : {}),
	};
}

export async function fetchSystemCatalogAssets(): Promise<readonly SystemCatalogAsset[]> {
	const response = await apiClient.get("/api/v1/ingestion/catalog/assets", {
		params: { query: { limit: 100, offset: 0 } },
	});
	return response.map((item) => ({
		datasetId: item.asset.dataset_id,
		freshnessAt: item.freshness_at,
		namespace: item.asset.namespace,
		rowCount: item.schema_fingerprint.row_count ?? null,
		schemaHash: item.schema_fingerprint.schema_hash,
		source: item.source,
		storageUri: item.storage_uri,
	}));
}

export async function fetchSystemSourceHealth(scope: SystemOverviewScope): Promise<SystemSourceHealthSummary> {
	const response = await apiClient.get("/api/v1/ingestion/catalog/source-health/summary", {
		params: { query: scopedQuery(scope) },
	});
	const shares = response.reports?.find((report) => report.dataset_id === "fund_share")?.selected_source_health;
	return {
		attentionItems: response.attention_required.map((item) => ({
			datasetId: item.dataset_id,
			reasons: item.attention_reasons ?? [],
			selectedSource: item.selected_source,
			severity: item.attention_severity,
			status: item.source_selection_status,
			coverageReason: item.selected_source_health?.coverage_reason ?? null,
			rows: item.selected_source_health?.stored_row_count ?? null,
			errorCode: item.selected_source_health?.last_error_code ?? null,
		})),
		attentionRequiredCount: response.attention_required.length,
		failoverCount: response.failover_count,
		fundShare: shares
			? {
					freshness: shares.freshness_status,
					completedAt: shares.freshness_at ?? null,
					rows: shares.row_count ?? null,
					gap: shares.coverage_gap ?? null,
				}
			: null,
		noFallbackSourceCount: response.no_fallback_source_count,
		selectedSources: response.selected_source_counts.map((item) => ({ count: item.count, source: item.source })),
		statusCounts: response.status_counts.map((item) => ({ count: item.count, status: item.status })),
		totalReports: response.total_reports,
		tradeDate: response.trade_dates?.[0] ?? scope.tradeDate ?? "",
	};
}
