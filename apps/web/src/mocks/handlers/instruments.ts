import { HttpResponse, http, type RequestHandler } from "msw";
import { n3abInstrumentsHandlers } from "./n3ab";

const INSTRUMENTS = [
	{
		asset_class: "stock",
		exchange: "SSE",
		instrument_id: 1000001,
		is_active: true,
		list_date: "2001-08-27",
		name: "贵州茅台",
		ticker: "600519",
	},
	{
		asset_class: "stock",
		exchange: "SZSE",
		instrument_id: 1000002,
		is_active: true,
		list_date: "2018-06-11",
		name: "宁德时代",
		ticker: "300750",
	},
	{
		asset_class: "stock",
		exchange: "SZSE",
		instrument_id: 1000003,
		is_active: true,
		list_date: "2011-06-30",
		name: "比亚迪",
		ticker: "002594",
	},
	{
		asset_class: "etf",
		exchange: "SSE",
		instrument_id: 1000004,
		is_active: true,
		list_date: "2012-05-28",
		name: "沪深300ETF",
		ticker: "510300",
	},
	{
		asset_class: "stock",
		exchange: "SSE",
		instrument_id: 1000005,
		is_active: false,
		list_date: "1999-11-10",
		name: "退市示例",
		ticker: "600006",
	},
] as const;

export const instrumentsHandlers: RequestHandler[] = [
	http.get("/api/v1/metadata/etf-reference-snapshots", () => HttpResponse.json({ data: [] })),
	http.get("/api/v1/metadata/etf-candidates", () => HttpResponse.json({ data: [] })),
	http.get("/api/v1/metadata/instruments/summary", ({ request }) => {
		const query = new URL(request.url).searchParams;
		const assetClass = query.get("asset_class");
		const exchange = query.get("exchange");
		const isActive = query.get("is_active");
		const search = query.get("search");
		const filtered = INSTRUMENTS.filter(
			(item) =>
				(assetClass == null || item.asset_class === assetClass) &&
				(exchange == null || item.exchange === exchange) &&
				(isActive == null || item.is_active === (isActive === "true")) &&
				(search == null || `${item.ticker} ${item.name}`.toLowerCase().includes(search.toLowerCase())),
		);
		const exchangeCounts: Record<string, number> = {};
		for (const item of filtered) {
			exchangeCounts[item.exchange] = (exchangeCounts[item.exchange] ?? 0) + 1;
		}
		return HttpResponse.json({
			data: {
				total: filtered.length,
				exchange_counts: exchangeCounts,
			},
		});
	}),

	http.get("/api/v1/metadata/instruments", ({ request }) => {
		const query = new URL(request.url).searchParams;
		const assetClass = query.get("asset_class");
		const exchange = query.get("exchange");
		const isActive = query.get("is_active");
		const search = query.get("search");
		const offset = Number(query.get("offset") ?? 0);
		const limit = Number(query.get("limit") ?? 100);
		const filtered = INSTRUMENTS.filter(
			(item) =>
				(assetClass == null || item.asset_class === assetClass) &&
				(exchange == null || item.exchange === exchange) &&
				(isActive == null || item.is_active === (isActive === "true")) &&
				(search == null || `${item.ticker} ${item.name}`.toLowerCase().includes(search.toLowerCase())),
		);
		return HttpResponse.json({
			data: filtered.slice(offset, offset + limit),
			pagination: {
				has_more: offset + limit < filtered.length,
				limit,
				offset,
				total: filtered.length,
			},
		});
	}),

	http.get("/api/v1/metadata/instruments/:id", ({ params }) => {
		const instrumentId = Number(params["id"]);
		const instrument = INSTRUMENTS.find(
			(item) => item.instrument_id === instrumentId || Number(item.ticker) === instrumentId,
		);
		if (!instrument) return HttpResponse.json({ detail: "instrument not found" }, { status: 404 });
		return HttpResponse.json({ data: { ...instrument, instrument_id: instrumentId } });
	}),

	http.post("/api/v1/market/bars", async ({ request }) => {
		const body = (await request.json()) as { instrument_ids?: number[] };
		const instrumentId = body.instrument_ids?.[0] ?? 1000001;
		return HttpResponse.json({
			data: [
				{
					amount: 5632000000,
					close: 1750.2,
					high: 1768.8,
					instrument_id: instrumentId,
					low: 1738.4,
					open: 1744.6,
					trade_date: "2026-03-10",
					turnover_rate: 0.42,
					volume: 3210000,
				},
				{
					amount: 5490000000,
					close: 1746.3,
					high: 1760,
					instrument_id: instrumentId,
					low: 1732.1,
					open: 1752,
					trade_date: "2026-03-09",
					turnover_rate: 0.4,
					volume: 3140000,
				},
			],
		});
	}),

	http.post("/api/v1/market/chart", async ({ request }) => {
		const body = (await request.json()) as {
			instrument_id: number;
			period: string;
			adjustment: string;
			as_of_date?: string | null;
			phase?: "PRE_OPEN" | "POST_CLOSE" | null;
		};
		const daily = [
			{
				trade_date: "2026-03-09",
				first_trade_date: "2026-03-09",
				last_trade_date: "2026-03-09",
				open: 1752,
				high: 1760,
				low: 1732.1,
				close: 1746.3,
				volume: 3140000,
				amount: 5490000000,
			},
			{
				trade_date: "2026-03-10",
				first_trade_date: "2026-03-10",
				last_trade_date: "2026-03-10",
				open: 1744.6,
				high: 1768.8,
				low: 1738.4,
				close: 1750.2,
				volume: 3210000,
				amount: 5632000000,
			},
		];
		const filteredDaily =
			body.as_of_date && body.phase
				? daily.filter((bar) =>
						body.phase === "PRE_OPEN" ? bar.trade_date < body.as_of_date! : bar.trade_date <= body.as_of_date!,
					)
				: daily;
		const weekly = [
			{
				trade_date: "2026-03-10",
				first_trade_date: "2026-03-09",
				last_trade_date: "2026-03-10",
				open: 1752,
				high: 1768.8,
				low: 1732.1,
				close: 1750.2,
				volume: 6350000,
				amount: 11122000000,
			},
		];
		const rawBars = body.period === "daily" ? filteredDaily : weekly;
		const latestDate = rawBars.at(-1)?.trade_date ?? null;
		return HttpResponse.json({
			data: {
				instrument_id: body.instrument_id,
				period: body.period,
				adjustment: body.adjustment,
				as_of: body.as_of_date ? `${body.as_of_date}T08:00:00Z` : "2026-03-10T08:00:00Z",
				knowledge_cutoff: body.as_of_date ? `${body.as_of_date}T08:00:00Z` : "2026-03-10T08:00:00Z",
				publication_cutoff: body.as_of_date ? `${body.as_of_date}T08:00:00Z` : "2026-03-10T08:00:00Z",
				timezone: "Asia/Shanghai",
				calendar_snapshot_ids: ["calendar-exact-1"],
				source_snapshot_ids: ["bars-exact-1"],
				sources: ["tushare"],
				latest_price_date: latestDate,
				stale_reason: null,
				missing_sessions: [],
				bars: rawBars.map((bar) => ({
					...bar,
					source_snapshot_ids: ["bars-exact-1"],
					available_at: "2026-03-10T08:00:00Z",
					published_at: "2026-03-10T08:00:00Z",
					partial: body.period !== "daily",
				})),
			},
		});
	}),

	http.post("/api/v1/market/indicator-series", async ({ request }) => {
		const body = (await request.json()) as { indicators?: string[]; ma_windows?: number[] };
		const trade_dates = ["2026-03-09", "2026-03-10"];
		const series: Array<{ name: string; window: number | null; values: Array<number | null> }> = [];
		for (const indicator of body.indicators ?? []) {
			if (indicator === "ma") {
				for (const window of body.ma_windows ?? [5, 20, 60]) {
					series.push({ name: `ma_${window}`, window, values: [null, 1748.25] });
				}
			}
			if (indicator === "macd") {
				series.push({ name: "macd", window: 26, values: [null, 1.2] });
				series.push({ name: "macd_signal", window: 26, values: [null, 0.8] });
				series.push({ name: "macd_histogram", window: 26, values: [null, 0.4] });
			}
			if (indicator === "rsi") {
				series.push({ name: "rsi", window: 14, values: [null, 55.5] });
			}
			if (indicator === "atr") {
				series.push({ name: "atr", window: 14, values: [null, 12.3] });
			}
			if (indicator === "donchian") {
				series.push({ name: "donchian_high", window: 20, values: [null, 1760] });
				series.push({ name: "donchian_low", window: 20, values: [null, 1732.1] });
			}
		}
		return HttpResponse.json({
			data: {
				instrument_id: 1000001,
				adjustment: "none",
				registry_version: "technical-indicator-registry.v1",
				trade_dates: trade_dates,
				series,
			},
		});
	}),

	http.post("/api/v1/market/etf-nav", async ({ request }) => {
		const body = (await request.json()) as { instrument_id?: number };
		// 本地净值库对 mock 标的无可得数据：空 points 驱动诚实降级态；
		// P4 起响应携带 read_semantics + 覆盖限制（测量时点快照；issue 628）
		return HttpResponse.json({
			data: {
				instrument_id: body.instrument_id ?? 1000001,
				points: [],
				read_semantics: "latest_available",
				data_coverage: {
					dataset: "etf_nav",
					domain: "market",
					status: "partial",
					measured_start: "2013-01-04",
					measured_end: "2026-10-26",
					gaps: ["末端 10-26 后缺（尾部待同类修复）"],
					notes: null,
					measured_at: "2026-10-30",
				},
			},
		});
	}),

	http.get("/api/v1/metadata/instruments/:id/risk-profile", ({ params, request }) => {
		const instrumentId = Number(params["id"]);
		const query = new URL(request.url).searchParams;
		const asOfDate = query.get("as_of_date") ?? "2026-12-11";
		const phase = query.get("phase") === "PRE_OPEN" ? "PRE_OPEN" : "POST_CLOSE";
		const windowDays = Number(query.get("window_days") ?? 30);

		if (instrumentId === 1000004) {
			return HttpResponse.json({
				data: {
					clock: { as_of_date: asOfDate, phase },
					data_available: true,
					window_days: windowDays,
					instrument_id: 1000004,
					ts_code: "510300.SH",
					ticker: "510300",
					name: "沪深300ETF",
					asset_class: "etf",
					exchange: "SSE",
					board: null,
					etf_category: "跨境QDII",
					settlement_cycle: 0,
					limit_pct: 0.1,
					nav_lag_days: 2,
					nav_as_of_date: "2026-12-09",
					nav_premium_rate: null,
					lagged_premium_rate: 0.0185,
					latest_trade_date: asOfDate,
					latest_close: 4.12,
					is_st: false,
					is_suspended: false,
					adj_status: "OK",
					is_quarantined: false,
					quarantine_reasons: [],
					risk_level: "normal",
					risk_flags: [],
					share_float_events: [],
					holder_trade_events: [],
					repurchase_events: [],
					earnings_events: [],
					open_dq_anomalies: [],
				},
			});
		}

		return HttpResponse.json({
			data: {
				clock: { as_of_date: asOfDate, phase },
				data_available: true,
				window_days: windowDays,
				instrument_id: instrumentId,
				ts_code: instrumentId === 1000001 ? "600519.SH" : `${instrumentId}.SH`,
				ticker: instrumentId === 1000001 ? "600519" : String(instrumentId),
				name: instrumentId === 1000001 ? "贵州茅台" : `标的 ${instrumentId}`,
				asset_class: "stock",
				exchange: "SSE",
				board: "主板",
				etf_category: null,
				settlement_cycle: 1,
				limit_pct: 0.1,
				nav_lag_days: null,
				nav_as_of_date: null,
				nav_premium_rate: null,
				lagged_premium_rate: null,
				latest_trade_date: asOfDate,
				latest_close: 1528.5,
				is_st: false,
				is_suspended: false,
				adj_status: instrumentId === 1000002 ? "SUSPECT_JUMP" : "OK",
				is_quarantined: instrumentId === 1000002,
				quarantine_reasons: instrumentId === 1000002 ? ["无除权公告日复权因子异常跳变 1.50x"] : [],
				risk_level: instrumentId === 1000002 ? "high" : "elevated",
				risk_flags: ["UNLOCK_30D", "INSIDER_SELL_30D", "EARNINGS_FORECAST"],
				share_float_events: [
					{
						ann_date: "2026-12-02",
						float_date: "2026-12-20",
						float_share: 12_500_000,
						float_ratio: 0.032,
						holder_name: "首发限售股东甲",
						share_type: "首发原股东限售股份",
					},
				],
				holder_trade_events: [
					{
						ann_date: "2026-12-05",
						holder_name: "大股东乙",
						holder_type: "G",
						in_de: "DE",
						change_vol: 3_000_000,
						change_ratio: 0.015,
						after_share: 50_000_000,
						after_ratio: 0.125,
						avg_price: 1510.0,
						begin_date: "2026-12-01",
						close_date: "2026-12-04",
						trade_stage: "actual",
					},
				],
				repurchase_events: [
					{
						ann_date: "2026-12-01",
						end_date: "2026-12-01",
						exp_date: "2027-06-01",
						proc: "实施",
						vol: 500_000,
						amount: 750_000_000,
					},
				],
				earnings_events: [
					{
						ann_date: "2026-12-08",
						end_date: "2026-12-31",
						event_type: "forecast",
						p_change_min: 0.125,
						p_change_max: 0.18,
						net_profit_min: 82_000_000_000,
						net_profit_max: 86_000_000_000,
						revenue: null,
						n_income: null,
						summary: "预增：高端产品动销稳健",
					},
				],
				open_dq_anomalies:
					instrumentId === 1000002
						? [
								{
									anomaly_id: 901,
									dataset_key: "eq_bars_daily",
									trade_date: "2026-12-09",
									severity: "L2_QUARANTINE_ROW",
									rule_code: "ADJ_FACTOR_UNEXPLAINED_JUMP",
									reason: "非除权日复权因子比值 1.50 超出 ±0.5% 阈值",
									disposition: "quarantined",
									detected_at: "2026-12-09T12:30:00Z",
								},
							]
						: [],
			},
		});
	}),

	http.get("/api/v1/fundamental/indicators", () =>
		HttpResponse.json({
			data: {
				read_semantics: "pit_asof",
				rows: [
					{
						end_date: "2026-09-30",
						ann_date: "2026-10-28",
						roe_ttm: 0.246,
						gross_margin: 0.912,
						net_profit_yoy_q: 0.154,
						revenue_yoy_q: 0.141,
						fcff_ttm: 45_200_000_000,
						profit_dedt_ttm: 60_800_000_000,
					},
					{
						end_date: "2026-06-30",
						ann_date: "2026-08-20",
						roe_ttm: 0.168,
						gross_margin: 0.908,
						net_profit_yoy_q: 0.142,
						revenue_yoy_q: 0.135,
						fcff_ttm: 28_500_000_000,
						profit_dedt_ttm: 40_100_000_000,
					},
				],
			},
		}),
	),
	...n3abInstrumentsHandlers,
];
