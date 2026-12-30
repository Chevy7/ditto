import { HttpResponse, http, type RequestHandler } from "msw";
import type { components } from "@/api/generated/schema";

type IntradayBarsResponseModel = components["schemas"]["IntradayBarsResponseModel"];
type IntradayVolumeProfileResponse = components["schemas"]["IntradayVolumeProfileResponse"];
type LiveMicrostructureRequest = components["schemas"]["LiveMicrostructureRequest"];
type LiveMicrostructureResponse = components["schemas"]["LiveMicrostructureResponse"];
type LivePulseResponse = components["schemas"]["LivePulseResponse"];
type LiveQuotesRequest = components["schemas"]["LiveQuotesRequest"];
type LiveQuotesResponse = components["schemas"]["LiveQuotesResponse"];

interface MockIntradayBarsInput {
	readonly instrument_id: number;
	readonly period: "5m" | "15m" | "30m" | "60m" | "120m";
	readonly adjustment: "none" | "qfq";
	readonly as_of_date: string | null;
	readonly clock_mode: "live" | "historical";
	readonly overlays: readonly string[];
}

interface MockIntradayVolumeProfileInput {
	readonly instrument_id: number;
	readonly trade_date: string;
	readonly num_bins: number;
}

function buildMockIntradayBars(req: MockIntradayBarsInput): IntradayBarsResponseModel {
	const tradeDate = req.as_of_date ?? "2026-10-16";
	const stepMinutes =
		req.period === "5m" ? 5 : req.period === "15m" ? 15 : req.period === "30m" ? 30 : req.period === "60m" ? 60 : 120;
	const basePrice = 94.5;
	const slots: string[] = [];
	for (let m = 9 * 60 + 30 + stepMinutes; m <= 11 * 60 + 30; m += stepMinutes) {
		const hh = String(Math.floor(m / 60)).padStart(2, "0");
		const mm = String(m % 60).padStart(2, "0");
		slots.push(`${tradeDate}T${hh}:${mm}:00+08:00`);
	}
	for (let m = 13 * 60 + stepMinutes; m <= 15 * 60; m += stepMinutes) {
		const hh = String(Math.floor(m / 60)).padStart(2, "0");
		const mm = String(m % 60).padStart(2, "0");
		slots.push(`${tradeDate}T${hh}:${mm}:00+08:00`);
	}
	const bars = slots.map((barEnd, idx) => {
		const wave = Math.sin(idx * 0.45) * 0.85 + idx * 0.08;
		const open = Number((basePrice + wave - 0.18).toFixed(2));
		const close = Number((basePrice + wave + 0.14).toFixed(2));
		const high = Number((Math.max(open, close) + 0.35).toFixed(2));
		const low = Number((Math.min(open, close) - 0.28).toFixed(2));
		const volume = 180_000 + idx * 14_000;
		const isLastLive = req.clock_mode === "live" && idx === slots.length - 1;
		return {
			trade_date: tradeDate,
			bar_end: barEnd,
			open,
			high,
			low,
			close,
			volume,
			amount: Number((volume * close).toFixed(2)),
			is_complete: !isLastLive,
		};
	});

	const overlays = new Set(req.overlays ?? []);
	const vwapBands = overlays.has("vwap")
		? bars.map((b, idx) => {
				const vwap = Number((basePrice + idx * 0.06).toFixed(3));
				const std = Number((0.42 + idx * 0.015).toFixed(3));
				return {
					trade_date: tradeDate,
					bar_end: b.bar_end,
					vwap,
					std,
					upper_1s: Number((vwap + std).toFixed(3)),
					lower_1s: Number((vwap - std).toFixed(3)),
					upper_2s: Number((vwap + 2 * std).toFixed(3)),
					lower_2s: Number((vwap - 2 * std).toFixed(3)),
					cumulative_volume: (idx + 1) * 200_000,
					caliber: "bar_5m_typical" as const,
				};
			})
		: [];

	const refLevels = overlays.has("reference_lines")
		? [
				{
					trade_date: tradeDate,
					pdh: 96.8,
					pdl: 93.4,
					pdc: 94.6,
					orb15_high: 95.35,
					orb15_low: 94.15,
					orb15_confirmed_at: `${tradeDate}T09:45:00+08:00`,
					orb30_high: 95.6,
					orb30_low: 94.1,
					orb30_confirmed_at: `${tradeDate}T10:00:00+08:00`,
				},
			]
		: [];

	const structureEvents = overlays.has("structure_events")
		? {
				fvgs:
					bars.length >= 4
						? [
								{
									start_time: bars[1]!.bar_end,
									confirmed_time: bars[3]!.bar_end,
									direction: "bullish" as const,
									low_price: Number((basePrice + 0.1).toFixed(2)),
									high_price: Number((basePrice + 0.65).toFixed(2)),
									midpoint: Number((basePrice + 0.375).toFixed(2)),
									mitigation_status: "unmitigated" as const,
									mitigated_at: null,
								},
							]
						: [],
				sweeps:
					bars.length >= 3
						? [
								{
									event_time: bars[2]!.bar_end,
									confirmed_time: bars[2]!.bar_end,
									reference_time: bars[0]!.bar_end,
									direction: "bullish" as const,
									swept_level: Number((basePrice - 0.35).toFixed(2)),
									extreme_price: Number((basePrice - 0.55).toFixed(2)),
									close_price: Number((basePrice + 0.1).toFixed(2)),
								},
							]
						: [],
				wyckoff_events:
					bars.length >= 5
						? [
								{
									bar_end: bars[4]!.bar_end,
									confirmed_time: bars[4]!.bar_end,
									kind: "climax_expansion" as const,
									direction: "up" as const,
									relative_volume: 2.45,
									spread_ratio: 1.62,
									close_position: 0.84,
								},
							]
						: [],
			}
		: null;

	return {
		instrument_id: req.instrument_id,
		ticker: req.instrument_id === 1 ? "600519.SH" : `000${String(req.instrument_id).padStart(3, "0")}.SZ`,
		name: req.instrument_id === 1 ? "贵州茅台" : `标的 ${req.instrument_id}`,
		period: req.period,
		adjustment: req.adjustment,
		as_of_date: req.as_of_date ?? null,
		freshness_semantics: req.clock_mode === "live" ? "intraday_live_overlay" : "intraday_cached_non_pit",
		source: "eltdx",
		degraded_source: null,
		degraded_reason: null,
		fallback_to_daily: false,
		cache_hit: true,
		is_partial_depth: false,
		fetched_at: `${tradeDate}T14:55:00+08:00`,
		bars,
		session_reference_levels: refLevels,
		vwap_bands: vwapBands,
		structure_events: structureEvents,
	};
}

function buildMockVolumeProfile(req: MockIntradayVolumeProfileInput): IntradayVolumeProfileResponse {
	const numBins = Math.max(1, req.num_bins || 32);
	const low = 93.8;
	const high = 97.0;
	const step = (high - low) / numBins;
	const vpocIndex = Math.floor(numBins * 0.55);
	const rawWeights = Array.from(
		{ length: numBins },
		(_, i) => Math.exp(-((i - vpocIndex) ** 2) / 28) * 120_000 + 8_000,
	);
	const totalVolume = rawWeights.reduce((acc, w) => acc + w, 0);
	const bins = rawWeights.map((vol, i) => {
		const priceLow = Number((low + i * step).toFixed(3));
		const priceHigh = Number((low + (i + 1) * step).toFixed(3));
		const priceMid = Number(((priceLow + priceHigh) / 2).toFixed(3));
		return {
			bin_index: i,
			price_low: priceLow,
			price_high: priceHigh,
			price_mid: priceMid,
			total_volume: Math.round(vol),
			buy_volume_est: Math.round(vol * 0.54),
			sell_volume_est: Math.round(vol * 0.46),
			volume_share: Number((vol / totalVolume).toFixed(4)),
		};
	});
	return {
		instrument_id: req.instrument_id,
		ticker: req.instrument_id === 1 ? "600519.SH" : `000${String(req.instrument_id).padStart(3, "0")}.SZ`,
		name: req.instrument_id === 1 ? "贵州茅台" : `标的 ${req.instrument_id}`,
		trade_date: req.trade_date,
		freshness_semantics: "intraday_cached_non_pit",
		fetched_at: `${req.trade_date}T15:05:00+08:00`,
		degraded_reason: null,
		profile: {
			trade_date: req.trade_date,
			num_bins: numBins,
			tick_count: 4280,
			total_volume: Math.round(totalVolume),
			total_amount: Math.round(totalVolume * 95.55),
			tick_vwap: 95.55,
			vpoc_price: bins[vpocIndex]?.price_mid ?? 95.5,
			vah_price: bins[Math.min(numBins - 1, vpocIndex + 6)]?.price_high ?? 96.2,
			val_price: bins[Math.max(0, vpocIndex - 6)]?.price_low ?? 94.8,
			value_area_ratio: 0.7,
			bins,
		},
	};
}

export const intradayHandlers: RequestHandler[] = [
	http.post("/api/v1/markets/live/quotes", async ({ request }) => {
		const body = (await request.json()) as LiveQuotesRequest;
		if (body.clock_mode === "historical") {
			return HttpResponse.json({
				data: {
					freshness_semantics: "intraday_live_ephemeral",
					market_session: "HISTORICAL",
					short_circuited: true,
					short_circuit_reason: "historical_clock_mode",
					fetched_at: "2026-10-16T10:15:00+08:00",
					degraded_reason: null,
					items: [],
				} satisfies LiveQuotesResponse,
			});
		}
		const ids = body.instrument_ids ?? [1];
		const items = ids.map((id, idx) => {
			const preClose = Number((18.5 + (id % 20) * 2.1 + idx).toFixed(2));
			const lastPrice = Number((preClose * (1 + (idx % 2 === 0 ? 0.0185 : -0.0082))).toFixed(2));
			return {
				instrument_id: id,
				ticker: id === 1 ? "600519.SH" : `000${String(id).padStart(3, "0")}.SZ`,
				name: id === 1 ? "贵州茅台" : `模拟标的 ${id}`,
				last_price: lastPrice,
				pre_close: preClose,
				open_price: Number((preClose * 1.003).toFixed(2)),
				high_price: Number((Math.max(preClose, lastPrice) * 1.012).toFixed(2)),
				low_price: Number((Math.min(preClose, lastPrice) * 0.992).toFixed(2)),
				change_rate: Number(((lastPrice - preClose) / preClose).toFixed(4)),
				volume_shares: 820_000 + idx * 50_000,
				amount_cny: Number(((820_000 + idx * 50_000) * lastPrice).toFixed(2)),
				inside_dish_shares: 380_000,
				outer_disc_shares: 440_000,
				inside_outer_ratio: 1.158,
				is_limit_up: false,
				is_limit_down: false,
				fetched_at: "2026-10-16T10:15:00+08:00",
			};
		});
		return HttpResponse.json({
			data: {
				freshness_semantics: "intraday_live_ephemeral",
				market_session: "LIVE",
				short_circuited: false,
				short_circuit_reason: null,
				fetched_at: "2026-10-16T10:15:00+08:00",
				degraded_reason: null,
				items,
			} satisfies LiveQuotesResponse,
		});
	}),

	http.get("/api/v1/instruments/:instrument_id/intraday/bars", ({ params, request }) => {
		const url = new URL(request.url);
		const period = (url.searchParams.get("period") ?? "5m") as MockIntradayBarsInput["period"];
		const adjustment = (url.searchParams.get("adjustment") ?? "none") as MockIntradayBarsInput["adjustment"];
		const clockMode = (url.searchParams.get("clock_mode") ?? "live") as MockIntradayBarsInput["clock_mode"];
		const overlays = url.searchParams.getAll("overlays");
		const day = url.searchParams.get("as_of_date");
		// The backend applies clock_daily_end_bound before reading the minute cache.
		const cutoff =
			day && url.searchParams.get("phase") === "PRE_OPEN"
				? new Date(Date.parse(day) - 86_400_000).toISOString().slice(0, 10)
				: day;
		return HttpResponse.json({
			data: buildMockIntradayBars({
				instrument_id: Number(params["instrument_id"]),
				period,
				adjustment,
				as_of_date: cutoff,
				clock_mode: clockMode,
				overlays,
			}),
		});
	}),

	http.get("/api/v1/instruments/:instrument_id/intraday/volume-profile", ({ params, request }) => {
		const url = new URL(request.url);
		return HttpResponse.json({
			data: buildMockVolumeProfile({
				instrument_id: Number(params["instrument_id"]),
				trade_date: url.searchParams.get("trade_date") ?? "2026-10-16",
				num_bins: Number(url.searchParams.get("num_bins") ?? "32"),
			}),
		});
	}),

	http.post("/api/v1/markets/live/microstructure", async ({ request }) => {
		const body = (await request.json()) as LiveMicrostructureRequest;
		if (body.clock_mode === "historical") {
			return HttpResponse.json({
				data: {
					freshness_semantics: "intraday_live_ephemeral",
					market_session: "HISTORICAL",
					short_circuited: true,
					short_circuit_reason: "historical_clock_mode",
					fetched_at: "2026-10-16T10:15:00+08:00",
					degraded_reason: null,
					items: [],
				} satisfies LiveMicrostructureResponse,
			});
		}
		const items = body.instrument_ids.map((id) => {
			const mid = 96.4;
			const buyLevels = [0, 1, 2, 3, 4].map((lvl) => {
				const price = Number((mid - 0.02 * (lvl + 1)).toFixed(2));
				const volume = 3_200 + lvl * 900;
				return { price, volume_shares: volume, amount_cny: Number((price * volume).toFixed(2)) };
			});
			const sellLevels = [0, 1, 2, 3, 4].map((lvl) => {
				const price = Number((mid + 0.02 * (lvl + 1)).toFixed(2));
				const volume = 2_800 + lvl * 750;
				return { price, volume_shares: volume, amount_cny: Number((price * volume).toFixed(2)) };
			});
			const bidDepth = buyLevels.reduce((s, x) => s + x.amount_cny, 0);
			const askDepth = sellLevels.reduce((s, x) => s + x.amount_cny, 0);
			const side = body.side_by_id?.[String(id)] ?? "buy";
			const sameSideDepth = side === "buy" ? askDepth : bidDepth;
			const planned = body.planned_order_cny_by_id?.[String(id)] ?? 0;
			const ratio = planned > 0 && sameSideDepth > 0 ? planned / sameSideDepth : null;
			const spreadBps = Number((((sellLevels[0]!.price - buyLevels[0]!.price) / mid) * 10_000).toFixed(2));
			const reasons: string[] = [];
			if (ratio !== null && ratio > 0.25) reasons.push("订单金额占同侧 5 档深度超过 25%，建议拆单或限价");
			if (spreadBps > 30) reasons.push("盘口点差超过 30 bps");
			return {
				instrument_id: id,
				ticker: id === 1 ? "600519.SH" : `000${String(id).padStart(3, "0")}.SZ`,
				name: id === 1 ? "贵州茅台" : `标的 ${id}`,
				last_price: mid,
				pre_close: 95.1,
				change_rate: 0.0137,
				buy_levels: buyLevels,
				sell_levels: sellLevels,
				spread_bps: spreadBps,
				obi_5: Number(((bidDepth - askDepth) / (bidDepth + askDepth)).toFixed(4)),
				bid_depth_5_cny: Number(bidDepth.toFixed(2)),
				ask_depth_5_cny: Number(askDepth.toFixed(2)),
				same_side_depth_5_cny: Number(sameSideDepth.toFixed(2)),
				order_to_depth_ratio: ratio !== null ? Number(ratio.toFixed(4)) : null,
				liquidity_warning: reasons.length > 0,
				warning_reasons: reasons,
				volume_ratio: 1.42,
				volume_comparison_points: [
					{ time_label: "09:35", curr_cum_volume_shares: 120_000, prev_cum_volume_shares: 88_000 },
					{ time_label: "10:00", curr_cum_volume_shares: 340_000, prev_cum_volume_shares: 240_000 },
				],
				auction_summary: {
					trade_date: "2026-10-16",
					pre_close: 95.1,
					open_price: 95.6,
					open_change_rate: 0.0053,
					open_volume_shares: 48_000,
					open_amount_cny: 4_588_800,
					scale_normalized: 1,
					frozen: true,
				},
				fetched_at: "2026-10-16T10:15:00+08:00",
			};
		});
		return HttpResponse.json({
			data: {
				freshness_semantics: "intraday_live_ephemeral",
				market_session: "LIVE",
				short_circuited: false,
				short_circuit_reason: null,
				fetched_at: "2026-10-16T10:15:00+08:00",
				degraded_reason: null,
				items,
			} satisfies LiveMicrostructureResponse,
		});
	}),

	http.get("/api/v1/today/live-pulse", ({ request }) => {
		const url = new URL(request.url);
		const clockMode = url.searchParams.get("clock_mode") ?? "live";
		if (clockMode === "historical") {
			return HttpResponse.json({
				data: {
					freshness_semantics: "intraday_live_ephemeral",
					market_session: "HISTORICAL",
					short_circuited: true,
					short_circuit_reason: "historical_clock_mode",
					fetched_at: "2026-10-16T10:15:00+08:00",
					degraded_reason: null,
					up_count: null,
					down_count: null,
					neutral_count: null,
					suspended_count: null,
					total_count: null,
					up_ratio: null,
					limit_up_count: null,
					limit_down_count: null,
					total_amount_cny: null,
					total_volume_shares: null,
					total_market_cap_cny: null,
				} satisfies LivePulseResponse,
			});
		}
		return HttpResponse.json({
			data: {
				freshness_semantics: "intraday_live_ephemeral",
				market_session: "LIVE",
				short_circuited: false,
				short_circuit_reason: null,
				fetched_at: "2026-10-16T10:15:00+08:00",
				degraded_reason: null,
				up_count: 3420,
				down_count: 1520,
				neutral_count: 180,
				suspended_count: 24,
				total_count: 5144,
				up_ratio: 0.6649,
				limit_up_count: 68,
				limit_down_count: 7,
				total_amount_cny: 812_400_000_000,
				total_volume_shares: 68_500_000_000,
				total_market_cap_cny: 86_200_000_000_000,
			} satisfies LivePulseResponse,
		});
	}),
];
