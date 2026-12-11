import { HttpResponse, http, type RequestHandler } from "msw";

export const marketsHandlers: RequestHandler[] = [
	http.get("/api/v1/market/context", ({ request }) => {
		const query = new URL(request.url).searchParams;
		const asOf = query.get("as_of") ?? "2026-08-31T09:00:00Z";
		// 未显式携带 source_snapshot_id 时，服务端解析 observed 快照集并在响应中回传。
		const requestedSnapshotIds = query.getAll("source_snapshot_id");
		const sourceSnapshotIds =
			requestedSnapshotIds.length > 0
				? requestedSnapshotIds
				: [
						"snapshot:stock_daily:2026-09-30",
						"snapshot:index_daily:2026-09-30",
						"snapshot:macro_indicators:2026-09-30",
					];
		return HttpResponse.json({
			data: {
				as_of: asOf,
				data_conflicts: [],
				drivers: [
					{ category: "a_share", contribution: 0.18, direction: "supportive", name: "breadth" },
					{ category: "risk", contribution: -0.08, direction: "pressuring", name: "volatility" },
				],
				evidence_refs: ["dataset://stock_daily/breadth@2026-08-31", "dataset://macro_indicators/surprise@2026-08-31"],
				feature_set_id: "market-regime:sha256:mock-context",
				feature_version: "market-regime.v1",
				impacts: [
					{ direction: "supportive", rationale_driver: "breadth", target: "cyclical", target_domain: "industry" },
					{ direction: "pressuring", rationale_driver: "volatility", target: "drawdown_guard", target_domain: "risk" },
				],
				knowledge_cutoff: asOf,
				metrics: [
					{
						category: "a_share",
						evidence_ref: "dataset://stock_daily/breadth@2026-08-31",
						freshness: "fresh",
						name: "advance_decline_breadth",
						trend: "rising",
						unit: "ratio",
						value: 0.42,
					},
					{
						category: "global",
						evidence_ref: "dataset://index_daily/global@2026-08-31",
						freshness: "fresh",
						name: "global_return_1d",
						trend: "falling",
						unit: "ratio",
						value: -0.006,
					},
					{
						category: "macro",
						evidence_ref: "dataset://macro_indicators/surprise@2026-08-31",
						freshness: "fresh",
						name: "macro_surprise_score",
						trend: "rising",
						unit: "score",
						value: 0.31,
					},
				],
				missing_inputs: [],
				publication_cutoff: asOf,
				regime_label: "risk_on",
				regime_score: 0.28,
				source_snapshot_ids: sourceSnapshotIds,
				source_snapshot_set_id: "snapshot-set:sha256:mock-context",
				status: "ready",
				uncertainties: [],
			},
		});
	}),
	http.get("/api/v1/market/next-day-plans", () => HttpResponse.json({ data: [] })),
	http.post("/api/v1/market/watchlist-quotes", async ({ request }) => {
		const body = (await request.json()) as {
			instrument_ids: number[];
			mode: "latest" | "common_date";
			target_date?: string | null;
			as_of_date?: string | null;
			phase?: "PRE_OPEN" | "POST_CLOSE" | null;
		};
		const commonDate = body.target_date ?? "2026-10-15";
		const catalog: Record<
			number,
			{
				ticker: string;
				name: string;
				asset_class: "stock" | "etf";
				latestDate: string;
				latestClose: number;
				latestPrevClose: number;
				commonClose: number | null;
				commonPrevClose: number | null;
				waitingUpdate: boolean;
			}
		> = {
			1000001: {
				ticker: "600519",
				name: "贵州茅台",
				asset_class: "stock",
				latestDate: "2026-10-16",
				latestClose: 1750.2,
				latestPrevClose: 1730.0,
				commonClose: 1730.0,
				commonPrevClose: 1720.0,
				waitingUpdate: false,
			},
			1000004: {
				ticker: "510300",
				name: "沪深300ETF",
				asset_class: "etf",
				latestDate: "2026-10-15",
				latestClose: 4.12,
				latestPrevClose: 4.08,
				commonClose: 4.12,
				commonPrevClose: 4.08,
				waitingUpdate: true,
			},
			1000005: {
				ticker: "510500",
				name: "中证500ETF",
				asset_class: "etf",
				latestDate: "2026-10-14",
				latestClose: 5.8,
				latestPrevClose: 5.75,
				commonClose: null,
				commonPrevClose: null,
				waitingUpdate: true,
			},
		};
		const items = body.instrument_ids.map((id) => {
			const entry = catalog[id] ?? {
				ticker: String(id),
				name: `标的 ${id}`,
				asset_class: "stock" as const,
				latestDate: "2026-10-16",
				latestClose: 100.0,
				latestPrevClose: 99.0,
				commonClose: 99.0,
				commonPrevClose: 98.0,
				waitingUpdate: false,
			};
			if (body.mode === "common_date") {
				if (entry.commonClose === null) {
					return {
						instrument_id: id,
						ticker: entry.ticker,
						name: entry.name,
						asset_class: entry.asset_class,
						quote_date: null,
						close: null,
						prev_close: null,
						change: null,
						change_pct: null,
						waiting_update: false,
						missing_reason: "NO_QUOTE_ON_DATE",
					};
				}
				const change = Number((entry.commonClose - (entry.commonPrevClose ?? entry.commonClose)).toFixed(4));
				const changePct = entry.commonPrevClose ? Number((change / entry.commonPrevClose).toFixed(6)) : null;
				return {
					instrument_id: id,
					ticker: entry.ticker,
					name: entry.name,
					asset_class: entry.asset_class,
					quote_date: commonDate,
					close: entry.commonClose,
					prev_close: entry.commonPrevClose,
					change,
					change_pct: changePct,
					waiting_update: false,
					missing_reason: null,
				};
			}
			const change = Number((entry.latestClose - entry.latestPrevClose).toFixed(4));
			const changePct = Number((change / entry.latestPrevClose).toFixed(6));
			return {
				instrument_id: id,
				ticker: entry.ticker,
				name: entry.name,
				asset_class: entry.asset_class,
				quote_date: entry.latestDate,
				close: entry.latestClose,
				prev_close: entry.latestPrevClose,
				change,
				change_pct: changePct,
				waiting_update: entry.waitingUpdate,
				missing_reason: null,
			};
		});
		return HttpResponse.json({
			data: {
				mode: body.mode,
				common_trade_date: commonDate,
				asset_class_latest_dates: {
					stock: "2026-10-16",
					etf: "2026-10-15",
				},
				items,
			},
		});
	}),
];
