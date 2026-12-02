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

export type SystemSourceHealthItem = {
	readonly datasetId: string;
	readonly reasons: readonly string[];
	readonly selectedSource: string;
	readonly severity: string;
	readonly status: string;
	readonly coverageReason?: string | null;
	readonly rows?: number | null;
	readonly errorCode?: string | null;
	readonly errorPermanent?: boolean | null;
	readonly selectionBlocked?: boolean;
	readonly purpose?: string | undefined;
	readonly nextStep?: string;
};

export type SystemSourceHealthSummary = {
	readonly attentionItems: readonly SystemSourceHealthItem[];
	readonly attentionRequiredCount: number;
	readonly sourceNotes: readonly SystemSourceHealthItem[];
	readonly cutoffEvidenceMissing: boolean;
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

function getCloseReceipts(tradeDate: string) {
	return apiClient.get("/api/v1/ingestion/close-readiness", {
		params: { query: { trade_date: tradeDate, view: "receipt" } },
	});
}

type CloseReceipts = Awaited<ReturnType<typeof getCloseReceipts>>;

const automaticRecovery = new Set(["not_due", "scheduled", "pending", "running", "requeued", "repair_window"]);

function isSourceGap(item: SystemSourceHealthItem): boolean {
	return item.severity !== "info" && (item.status === "missing" || item.status === "stale");
}

function sourceHealthAction(item: SystemSourceHealthItem, close: CloseReceipts | null): SystemSourceHealthItem {
	if (!isSourceGap(item)) return item;
	const core = close?.datasets.some((dataset) => dataset.dataset === item.datasetId && !dataset.ready);
	const etf =
		["etf_daily", "etf_adj", "etf_basic", "etf_reference"].includes(item.datasetId) &&
		Boolean(close?.publication?.scope_issues?.["csi_etf_broad"]);
	const purpose = core
		? "A 股收盘价格与执行"
		: etf
			? "ETF 收盘价格与执行"
			: item.datasetId === "margin_trading"
				? "资金画像 · 两融"
				: item.datasetId === "fund_share"
					? "ETF 份额研究"
					: undefined;
	if (core && close?.calendar_status === "closed") return item;
	if (item.errorPermanent || item.selectionBlocked) {
		return { ...item, purpose, nextStep: "核查来源配置或校验明细" };
	}
	const missedCutoff = close?.deadlines.findLast(
		(receipt) =>
			(core && receipt.missing.includes(item.datasetId)) ||
			(etf && receipt.scope_status?.["csi_etf_broad"] === "open_at_check"),
	);
	const schedule = close?.schedule;
	if (
		schedule &&
		automaticRecovery.has(schedule.status) &&
		(!missedCutoff || Date.parse(schedule.checked_at) >= Date.parse(missedCutoff.checked_at))
	)
		return { ...item, purpose };
	if (missedCutoff) {
		return { ...item, purpose, nextStep: "该用途已错过截止，核查来源和补采进度" };
	}
	return { ...item, purpose };
}

export async function fetchSystemSourceHealth(scope: SystemOverviewScope): Promise<SystemSourceHealthSummary> {
	const response = await apiClient.get("/api/v1/ingestion/catalog/source-health/summary", {
		params: { query: scopedQuery(scope) },
	});
	const shares = response.reports?.find((report) => report.dataset_id === "fund_share")?.selected_source_health;
	const tradeDate = response.trade_dates?.[0] ?? scope.tradeDate ?? "";
	if (scope.tradeDate && tradeDate !== scope.tradeDate) {
		throw new Error("来源健康证据日期与查询不一致");
	}
	const items = response.attention_required.map((item) => ({
		datasetId: item.dataset_id,
		reasons: item.attention_reasons ?? [],
		selectedSource: item.selected_source,
		severity: item.attention_severity,
		status:
			item.selected_freshness_status ?? item.selected_source_health?.freshness_status ?? item.source_selection_status,
		coverageReason: item.selected_source_health?.coverage_reason ?? null,
		rows: item.selected_source_health?.stored_row_count ?? null,
		errorCode: item.selected_source_health?.last_error_code ?? null,
		errorPermanent: item.selected_source_health?.last_error_permanent ?? null,
		selectionBlocked: item.source_selection_status === "blocked",
	}));
	const receipt = tradeDate ? await getCloseReceipts(tradeDate).catch(() => null) : null;
	const close = receipt?.trade_date === tradeDate ? receipt : null;
	const classified = items.map((item) => sourceHealthAction(item, close));
	const attentionItems = classified
		.filter((item) => item.nextStep)
		.sort((left, right) => Number(right.severity === "critical") - Number(left.severity === "critical"));
	const bothVerified = close?.scope_verified_at?.["csi_a_share"] && close.scope_verified_at["csi_etf_broad"];
	if (close?.schedule?.status === "blocked" && close.calendar_status !== "closed" && !bothVerified) {
		attentionItems.unshift({
			datasetId: "收盘夜链",
			selectedSource: "Prefect",
			severity: "critical",
			status: "blocked",
			reasons: close.schedule.issues ?? [],
			purpose: "收盘发布",
			nextStep: "核查夜链部署与工作进程",
		});
	}
	if (close?.calendar_status === "open" && close.deadlines.length > 0) {
		for (const [key, label] of [
			["csi_a_share", "A 股"],
			["csi_etf_broad", "ETF"],
		] as const) {
			const reason = close.publication?.scope_issues?.[key];
			if (reason === "VERSION_UNAVAILABLE" || reason === "VERSION_TARGET_MISMATCH") {
				attentionItems.unshift({
					datasetId: `${label} 规范发布`,
					selectedSource: "规范归档",
					severity: "critical",
					status: "blocked",
					reasons: [reason],
					purpose: `${label} 价格与执行研究`,
					nextStep: "核查发布版本和归档对象",
				});
			}
		}
	}
	return {
		attentionItems,
		attentionRequiredCount: attentionItems.length,
		sourceNotes: classified.filter((item) => !item.nextStep),
		cutoffEvidenceMissing: Boolean(tradeDate && !close),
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
		tradeDate,
	};
}
