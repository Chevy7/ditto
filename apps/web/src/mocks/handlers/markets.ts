import { HttpResponse, http, type RequestHandler } from "msw";
import { n3abMarketsHandlers } from "./workbench-fixtures";

export const marketsHandlers: RequestHandler[] = [
	http.get("/api/v1/markets/context", ({ request }) => {
		const query = new URL(request.url).searchParams;
		const asOfDate = query.get("as_of_date") ?? "2026-08-31";
		const asOf = `${asOfDate}T09:00:00Z`;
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
	http.get("/api/v1/markets/next-day-plans", () => HttpResponse.json({ data: [] })),
	http.post("/api/v1/markets/watchlist/quotes", async ({ request }) => {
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
						change_rate: null,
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
					change_rate: changePct,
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
				change_rate: changePct,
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
	http.get("/api/v1/markets/macro-quadrants", ({ request }) => {
		const params = new URL(request.url).searchParams;
		const asOfDate = params.get("as_of_date") ?? "2026-12-11";
		const phase = params.get("phase") === "PRE_OPEN" ? "PRE_OPEN" : "POST_CLOSE";
		const lookbackYears = Number(params.get("lookback_years") ?? 10);
		const isHistorical = asOfDate < "2026-11-01";
		return HttpResponse.json({
			data: {
				clock: { as_of_date: asOfDate, phase },
				data_available: true,
				lookback_years: lookbackYears,
				q1_erp_bands: {
					index_code: "000300.SH",
					latest_date: asOfDate,
					latest_pe_ttm: 12.15,
					latest_earnings_yield: 0.0823,
					latest_cn_10y_yield: 0.0205,
					latest_erp: isHistorical ? 0.0562 : 0.0618,
					p20: 0.041,
					p50: 0.053,
					p80: 0.065,
					current_percentile_rank: isHistorical ? 0.61 : 0.74,
					points: [
						{ trade_date: "2025-06-02", pe_ttm: 13.0, earnings_yield: 0.0769, cn_10y_yield: 0.022, erp: 0.0549 },
						{ trade_date: "2026-06-01", pe_ttm: 12.6, earnings_yield: 0.0794, cn_10y_yield: 0.021, erp: 0.0584 },
						{
							trade_date: asOfDate,
							pe_ttm: 12.15,
							earnings_yield: 0.0823,
							cn_10y_yield: 0.0205,
							erp: isHistorical ? 0.0562 : 0.0618,
						},
					],
				},
				q2_cn_us_spread: {
					latest_date: asOfDate,
					latest_cn_10y: 0.0205,
					latest_us_10y: 0.0428,
					latest_spread: -0.0223,
					latest_usdcny: 7.215,
					fx_symbol: "USDCNY",
					points: [
						{
							obs_date: "2025-06-02",
							cn_10y_yield: 0.022,
							us_10y_yield: 0.044,
							cn_us_10y_spread: -0.022,
							usdcny: 7.24,
						},
						{
							obs_date: "2026-06-01",
							cn_10y_yield: 0.021,
							us_10y_yield: 0.0435,
							cn_us_10y_spread: -0.0225,
							usdcny: 7.23,
						},
						{
							obs_date: asOfDate,
							cn_10y_yield: 0.0205,
							us_10y_yield: 0.0428,
							cn_us_10y_spread: -0.0223,
							usdcny: 7.215,
						},
					],
				},
				q3_fed_liquidity: {
					latest_date: asOfDate,
					latest_fed_net_liquidity_bn_usd: 5840.2,
					latest_walcl_bn_usd: 6810.5,
					latest_wtregen_bn_usd: 750.3,
					latest_rrp_bn_usd: 220.0,
					latest_real_yield_10y: 0.0195,
					latest_gold_close: 2685.4,
					latest_nasdaq_close: 19650.2,
					gold_symbol: "XAUUSD",
					nasdaq_symbol: "IXIC",
					points: [
						{
							obs_date: "2025-06-02",
							walcl_bn_usd: 6900.0,
							wtregen_bn_usd: 780.0,
							rrp_bn_usd: 320.0,
							fed_net_liquidity_bn_usd: 5800.0,
							real_yield_10y: 0.0205,
							gold_close: 2450.0,
							nasdaq_close: 17800.0,
						},
						{
							obs_date: asOfDate,
							walcl_bn_usd: 6810.5,
							wtregen_bn_usd: 750.3,
							rrp_bn_usd: 220.0,
							fed_net_liquidity_bn_usd: 5840.2,
							real_yield_10y: 0.0195,
							gold_close: 2685.4,
							nasdaq_close: 19650.2,
						},
					],
				},
				q4_futures_sentiment: {
					latest_date: asOfDate,
					latest_basis: [
						{
							product: "IM",
							trade_date: asOfDate,
							ticker: "IM2612.CFX",
							spot_index_code: "000852.SH",
							futures_close: 6045.0,
							spot_close: 6120.8,
							basis: -75.8,
							basis_rate: -0.0124,
							annualized_basis_rate: -0.098,
						},
						{
							product: "IC",
							trade_date: asOfDate,
							ticker: "IC2612.CFX",
							spot_index_code: "000905.SH",
							futures_close: 5762.0,
							spot_close: 5810.2,
							basis: -48.2,
							basis_rate: -0.0083,
							annualized_basis_rate: -0.065,
						},
						{
							product: "IF",
							trade_date: asOfDate,
							ticker: "IF2612.CFX",
							spot_index_code: "000300.SH",
							futures_close: 3915.0,
							spot_close: 3920.45,
							basis: -5.45,
							basis_rate: -0.0014,
							annualized_basis_rate: -0.011,
						},
						{
							product: "IH",
							trade_date: asOfDate,
							ticker: "IH2612.CFX",
							spot_index_code: "000016.SH",
							futures_close: 2642.0,
							spot_close: 2640.0,
							basis: 2.0,
							basis_rate: 0.0008,
							annualized_basis_rate: 0.006,
						},
					],
					basis_series: [
						{
							trade_date: "2026-06-01",
							im_annualized_basis: -0.082,
							ic_annualized_basis: -0.055,
							if_annualized_basis: -0.009,
							ih_annualized_basis: 0.004,
						},
						{
							trade_date: asOfDate,
							im_annualized_basis: -0.098,
							ic_annualized_basis: -0.065,
							if_annualized_basis: -0.011,
							ih_annualized_basis: 0.006,
						},
					],
					latest_small_cap_turnover_share: 0.362,
					latest_limit_up_count: 68,
					latest_limit_down_count: 12,
					latest_broken_limit_count: 19,
					sentiment_series: [
						{
							trade_date: "2026-06-01",
							limit_up_count: 54,
							limit_down_count: 18,
							broken_limit_count: 14,
							limit_up_ratio: 0.75,
							small_cap_turnover_share: 0.341,
						},
						{
							trade_date: asOfDate,
							limit_up_count: 68,
							limit_down_count: 12,
							broken_limit_count: 19,
							limit_up_ratio: 0.85,
							small_cap_turnover_share: 0.362,
						},
					],
					alfred_vintages: isHistorical
						? [
								{
									indicator_code: "US_PAYEMS",
									series_id: "PAYEMS",
									obs_date: "2026-08-01",
									realtime_start: "2026-09-04",
									previous_realtime_start: "2026-09-04",
									previous_value: 158920,
									revised_value: 158920,
									revision_delta: 0,
									unit: "thousands",
								},
							]
						: [
								{
									indicator_code: "US_PAYEMS",
									series_id: "PAYEMS",
									obs_date: "2026-08-01",
									realtime_start: "2026-11-06",
									previous_realtime_start: "2026-09-04",
									previous_value: 158920,
									revised_value: 158875,
									revision_delta: -45,
									unit: "thousands",
								},
							],
				},
			},
		});
	}),
	http.get("/api/v1/markets/industry-heatmap", ({ request }) => {
		const params = new URL(request.url).searchParams;
		const asOfDate = params.get("as_of_date") ?? "2026-12-11";
		const phase = params.get("phase") === "PRE_OPEN" ? "PRE_OPEN" : "POST_CLOSE";
		return HttpResponse.json({
			data: {
				clock: { as_of_date: asOfDate, phase },
				data_available: true,
				trade_date: asOfDate,
				total_amount: 1_240_000_000_000,
				total_circ_mv: 68_000_000_000_000,
				industries: [
					{
						industry_code: "801080.SI",
						industry_name: "电子",
						total_amount: 145_000_000_000,
						total_circ_mv: 5_200_000_000_000,
						weighted_change_rate: 0.0245,
						industry_net_flow: 3_420_000_000,
						up_count: 320,
						down_count: 90,
						flat_count: 8,
						suspended_count: 2,
						missing_quote_count: 1,
						leader_concentration: 0.28,
						constituents: [
							{
								instrument_id: 1000002,
								ticker: "300750.SZ",
								name: "宁德时代",
								industry_code: "801080.SI",
								industry_name: "电子",
								status: "active",
								close: 215.6,
								pre_close: 208.1,
								change_rate: 0.036,
								amount: 8_200_000_000,
								circ_mv: 920_000_000_000,
								industry_net_flow: 950_000_000,
								adj_status: "OK",
							},
							{
								instrument_id: 1000010,
								ticker: "002475.SZ",
								name: "立讯精密",
								industry_code: "801080.SI",
								industry_name: "电子",
								status: "flat_zero",
								close: 38.5,
								pre_close: 38.5,
								change_rate: 0,
								amount: 2_100_000_000,
								circ_mv: 270_000_000_000,
								industry_net_flow: 0,
								adj_status: "OK",
							},
							{
								instrument_id: 1000011,
								ticker: "688001.SH",
								name: "停牌科技",
								industry_code: "801080.SI",
								industry_name: "电子",
								status: "suspended",
								close: null,
								pre_close: 42.0,
								change_rate: null,
								amount: 0,
								circ_mv: 18_000_000_000,
								industry_net_flow: null,
								adj_status: "OK",
							},
							{
								instrument_id: 1000012,
								ticker: "688002.SH",
								name: "缺值芯片",
								industry_code: "801080.SI",
								industry_name: "电子",
								status: "missing_quote",
								close: null,
								pre_close: null,
								change_rate: null,
								amount: null,
								circ_mv: 12_000_000_000,
								industry_net_flow: null,
								adj_status: "SUSPECT_JUMP",
							},
						],
					},
					{
						industry_code: "801780.SI",
						industry_name: "银行",
						total_amount: 55_000_000_000,
						total_circ_mv: 11_400_000_000_000,
						weighted_change_rate: -0.0085,
						industry_net_flow: -1_250_000_000,
						up_count: 8,
						down_count: 32,
						flat_count: 2,
						suspended_count: 0,
						missing_quote_count: 0,
						leader_concentration: 0.41,
						constituents: [
							{
								instrument_id: 1000020,
								ticker: "600036.SH",
								name: "招商银行",
								industry_code: "801780.SI",
								industry_name: "银行",
								status: "active",
								close: 36.2,
								pre_close: 36.6,
								change_rate: -0.0109,
								amount: 3_100_000_000,
								circ_mv: 740_000_000_000,
								industry_net_flow: -420_000_000,
								adj_status: "OK",
							},
						],
					},
					{
						industry_code: "UNCLASSIFIED",
						industry_name: "未归类",
						total_amount: 5_000_000_000,
						total_circ_mv: 200_000_000_000,
						weighted_change_rate: 0.002,
						industry_net_flow: null,
						up_count: 1,
						down_count: 0,
						flat_count: 0,
						suspended_count: 0,
						missing_quote_count: 0,
						leader_concentration: 1.0,
						constituents: [
							{
								instrument_id: 1000030,
								ticker: "920001.BJ",
								name: "未归类样本",
								industry_code: "UNCLASSIFIED",
								industry_name: "未归类",
								status: "unclassified",
								close: 14.2,
								pre_close: 14.17,
								change_rate: 0.0021,
								amount: 500_000_000,
								circ_mv: 4_000_000_000,
								industry_net_flow: null,
								adj_status: "OK",
							},
						],
					},
				],
			},
		});
	}),
	http.get("/api/v1/markets/etf-rotation", ({ request }) => {
		const params = new URL(request.url).searchParams;
		const asOfDate = params.get("as_of_date") ?? "2026-12-11";
		const phase = params.get("phase") === "PRE_OPEN" ? "PRE_OPEN" : "POST_CLOSE";
		return HttpResponse.json({
			data: {
				clock: { as_of_date: asOfDate, phase },
				data_available: true,
				trade_date: asOfDate,
				groups: [
					{
						asset_class_group: "broad_index",
						count: 1,
						items: [
							{
								instrument_id: 1000004,
								ticker: "510300.SH",
								name: "沪深300ETF",
								asset_class_group: "broad_index",
								raw_etf_category: "宽基",
								trade_date: asOfDate,
								close: 4.12,
								change_rate: 0.0078,
								amount: 3_600_000_000,
								return_5d: 0.018,
								return_20d: 0.042,
								return_60d: 0.095,
								return_ytd: 0.145,
								slope_r2_20d: 0.81,
								vol_20d: 0.165,
								net_flow_5d_cny: 1_850_000_000,
								share_change_5d: 450_000_000,
								nav_premium_rate: 0.0012,
								lagged_premium_rate: null,
								nav_lag_days: 0,
								nav_as_of_date: asOfDate,
								settlement_cycle: 1,
								limit_rate: 0.1,
								adj_status: "OK",
							},
						],
					},
					{
						asset_class_group: "cross_border_qdii",
						count: 1,
						items: [
							{
								instrument_id: 1000040,
								ticker: "513100.SH",
								name: "纳指ETF",
								asset_class_group: "cross_border_qdii",
								raw_etf_category: "跨境QDII",
								trade_date: asOfDate,
								close: 1.56,
								change_rate: 0.0125,
								amount: 1_900_000_000,
								return_5d: 0.032,
								return_20d: 0.076,
								return_60d: 0.142,
								return_ytd: 0.248,
								slope_r2_20d: 0.88,
								vol_20d: 0.192,
								net_flow_5d_cny: 620_000_000,
								share_change_5d: 400_000_000,
								nav_premium_rate: null,
								lagged_premium_rate: 0.0185,
								nav_lag_days: 2,
								nav_as_of_date: "2026-12-09",
								settlement_cycle: 0,
								limit_rate: 0.1,
								adj_status: "OK",
							},
						],
					},
					{ asset_class_group: "sector_theme", count: 0, items: [] },
					{ asset_class_group: "dividend", count: 0, items: [] },
					{ asset_class_group: "bond", count: 0, items: [] },
					{ asset_class_group: "gold_commodity", count: 0, items: [] },
				],
			},
		});
	}),
	http.get("/api/v1/markets/screener/watched", () =>
		HttpResponse.json({
			data: {
				screeners: [
					{
						screener_id: "mom-20",
						name: "20日斜率动量精选",
						enabled: true,
						universe: {
							asset_class: "stock",
							exclude_st: true,
							exclude_suspended: true,
							exclude_one_word_limit: true,
							exclude_recent_unlock_30d: true,
							exclude_recent_holder_reduce_30d: true,
							min_listing_days: 120,
							min_adv_20d: 50_000_000,
						},
						alpha: {
							top_k: 20,
							factors: [
								{
									name: "mom_20d",
									expression: "cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
									direction: "desc",
									weight: 1,
								},
							],
							filter_rules: [],
						},
						updated_at: "2026-10-16T07:30:00Z",
					},
				],
			},
		}),
	),
	http.get("/api/v1/markets/screener/changes", ({ request }) => {
		const observationDate = new URL(request.url).searchParams.get("observation_date") ?? "2026-10-16";
		return HttpResponse.json({
			data: {
				observation_date: observationDate,
				status: "changes_found",
				comparable_screener_count: 2,
				watched_screener_count: 2,
				temporal_context: {
					observation_date: observationDate,
					basis_close_date: "2026-10-15",
					earliest_executable_date: "2026-10-19",
				},
				items: [
					{
						instrument_id: 600519,
						ticker: "600519.SH",
						name: "贵州茅台",
						close: 1528.5,
						sparkline_10d: [1470, 1485, 1492, 1505, 1512, 1520, 1528.5],
						sources: [
							{
								screener_id: "mom-20",
								screener_name: "20日斜率动量精选",
								change_kind: "added",
								current_date: observationDate,
								comparison_date: "2026-10-15",
								rank: 2,
								prev_rank: 14,
								top_k1: 10,
								buffer_k2: 15,
								score: 1.842,
								prev_score: 1.12,
								hit_value: 1.842,
								threshold: 1.2,
								metric_label: "mom_20d",
							},
						],
					},
					{
						instrument_id: 300750,
						ticker: "300750.SZ",
						name: "宁德时代",
						close: 218.4,
						sparkline_10d: [204, 207, 211, 213, 215, 216, 218.4],
						sources: [
							{
								screener_id: "mom-20",
								screener_name: "20日斜率动量精选",
								change_kind: "added",
								current_date: observationDate,
								comparison_date: "2026-10-15",
								rank: 4,
								prev_rank: 12,
								top_k1: 10,
								buffer_k2: 15,
								score: 1.52,
								prev_score: 0.98,
								hit_value: 1.52,
								threshold: 1.2,
								metric_label: "mom_20d",
							},
						],
					},
					{
						instrument_id: 2594,
						ticker: "002594.SZ",
						name: "比亚迪",
						close: 266.0,
						sparkline_10d: [275, 273, 271, 269, 268, 267, 266.0],
						sources: [
							{
								screener_id: "low-vol",
								screener_name: "低波红利反转",
								change_kind: "exited",
								current_date: observationDate,
								comparison_date: "2026-10-15",
								rank: 18,
								prev_rank: 7,
								top_k1: 10,
								buffer_k2: 15,
								score: 0.41,
								prev_score: 0.89,
								hit_value: 0.41,
								threshold: 0.5,
								metric_label: "vol_20d",
							},
						],
					},
				],
			},
		});
	}),
	...n3abMarketsHandlers,
];
