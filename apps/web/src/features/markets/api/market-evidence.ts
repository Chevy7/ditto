import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/features/shell";
import { sessionDateTime } from "@/lib/iso-calendar-date";

export type MacroIndicator = components["schemas"]["Indicator"];
export type MarketContext = components["schemas"]["MarketContextResponse"];

export type MarketContextScope = {
	readonly sourceSnapshotIds: readonly string[];
	readonly asOfDate?: string;
	readonly phase?: QueryClockPhase;
	readonly asOf?: string;
};

function assertMarketContextScope(scope: MarketContextScope): void {
	// 空快照集合法：服务端解析 observed 快照集；非空时仍要求唯一精确身份。
	if (new Set(scope.sourceSnapshotIds).size !== scope.sourceSnapshotIds.length) {
		throw new Error("market context requires unique exact source snapshot IDs");
	}
	if ((scope.asOfDate !== undefined) !== (scope.phase !== undefined)) {
		throw new Error("market context requires paired asOfDate and phase");
	}
}

function marketBoundary(scope: MarketContextScope) {
	if (scope.asOfDate && scope.phase) return { as_of_date: scope.asOfDate, phase: scope.phase };
	// A standalone timestamp follows the same 15:00 Shanghai close as clock_from_cutoff.
	const instant = scope.asOf;
	const local = instant && /(?:Z|[+-]\d{2}:\d{2})$/.test(instant) ? sessionDateTime(instant) : null;
	if (!local) throw new Error("缺少业务钟或带时区的市场观察时间");
	const phase: QueryClockPhase = local.slice(11) >= "15:00" ? "POST_CLOSE" : "PRE_OPEN";
	return { as_of_date: local.slice(0, 10), phase };
}

export function fetchMarketContext(scope: MarketContextScope, signal?: AbortSignal): Promise<MarketContext> {
	assertMarketContextScope(scope);
	const boundary = marketBoundary(scope);
	// openapi-fetch 跳过空数组参数，因此空快照集不会发出 source_snapshot_id 查询参数。
	return apiClient.get("/api/v1/markets/context", {
		...(signal ? { signal } : {}),
		params: {
			query: {
				...boundary,
				source_snapshot_id: [...scope.sourceSnapshotIds],
			},
		},
	});
}

export type MacroEvidenceRange = {
	readonly endDate: string;
	readonly startDate: string;
};

export function fetchMacroEvidence(range: MacroEvidenceRange): Promise<readonly MacroIndicator[]> {
	return apiClient.get("/api/v1/markets/macro/indicators/metadata", {
		params: {
			query: {
				end_date: range.endDate,
				start_date: range.startDate,
			},
		},
	});
}

export const H10_RATE_COLUMNS = [
	{ code: "FX_USDCNY_H10", label: "人民币/美元" },
	{ code: "FX_JPYUSD_H10", label: "日元/美元" },
	{ code: "FX_EURUSD_H10", label: "美元/欧元" },
	{ code: "FX_GBPUSD_H10", label: "美元/英镑" },
] as const;

export async function fetchH10Rates(startDate: string, endDate: string) {
	const rows = await apiClient.post("/api/v1/markets/macro/indicators", {
		body: {
			indicators: H10_RATE_COLUMNS.map(({ code }) => code),
			start_date: startDate,
			end_date: endDate,
		},
	});
	return [...new Set(rows.map((row) => row.date))]
		.sort((left, right) => right.localeCompare(left))
		.slice(0, 5)
		.map((date) => ({
			date,
			values: H10_RATE_COLUMNS.map(({ code }) => rows.find((row) => row.date === date && row.code === code)?.value),
		}));
}
