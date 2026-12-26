import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import {
	detectAshareMarketSession,
	fetchIntradayBars,
	fetchIntradayVolumeProfile,
	fetchLiveMicrostructure,
	fetchLiveQuotes,
	fetchTodayLivePulse,
	intradayQueryKeys,
	isTradingSessionActive,
} from "./intraday";

afterEach(() => {
	server.resetHandlers();
});

describe("A-share market session detection", () => {
	it("classifies historical clock mode and all Shanghai CST session windows deterministically", () => {
		expect(detectAshareMarketSession("historical", Date.parse("2026-10-16T10:15:00+08:00"))).toBe("HISTORICAL");
		// Weekday pre-open 09:15..09:29
		expect(detectAshareMarketSession("live", Date.parse("2026-10-16T09:14:59+08:00"))).toBe("CLOSED");
		expect(detectAshareMarketSession("live", Date.parse("2026-10-16T09:22:00+08:00"))).toBe("PRE_OPEN");
		// Morning continuous 09:30..11:30
		expect(detectAshareMarketSession("live", Date.parse("2026-10-16T09:30:00+08:00"))).toBe("LIVE");
		expect(detectAshareMarketSession("live", Date.parse("2026-10-16T11:30:00+08:00"))).toBe("LIVE");
		// Lunch break 11:31..12:59
		expect(detectAshareMarketSession("live", Date.parse("2026-10-16T12:15:00+08:00"))).toBe("LUNCH_BREAK");
		// Afternoon continuous 13:00..15:00
		expect(detectAshareMarketSession("live", Date.parse("2026-10-16T13:00:00+08:00"))).toBe("LIVE");
		expect(detectAshareMarketSession("live", Date.parse("2026-10-16T15:00:00+08:00"))).toBe("LIVE");
		// Post-close & weekend
		expect(detectAshareMarketSession("live", Date.parse("2026-10-16T15:01:00+08:00"))).toBe("CLOSED");
		expect(detectAshareMarketSession("live", Date.parse("2026-10-17T10:15:00+08:00"))).toBe("CLOSED");
		expect(detectAshareMarketSession("live", Date.parse("2026-10-18T10:15:00+08:00"))).toBe("CLOSED");

		expect(isTradingSessionActive("PRE_OPEN")).toBe(true);
		expect(isTradingSessionActive("LIVE")).toBe(true);
		expect(isTradingSessionActive("LUNCH_BREAK")).toBe(false);
		expect(isTradingSessionActive("CLOSED")).toBe(false);
		expect(isTradingSessionActive("HISTORICAL")).toBe(false);
	});
});

describe("intraday typed API adapters", () => {
	it("fetches live quotes, passes AbortSignal, and supports optional symbols/as_of_date", async () => {
		const capturedBodies: unknown[] = [];
		server.use(
			http.post("/api/v1/markets/live/quotes", async ({ request }) => {
				capturedBodies.push(await request.json());
				return HttpResponse.json({
					data: {
						freshness_semantics: "intraday_live_ephemeral",
						market_session: "LIVE",
						short_circuited: false,
						short_circuit_reason: null,
						fetched_at: "2026-10-16T10:15:00+08:00",
						degraded_reason: null,
						items: [
							{
								instrument_id: 1,
								ticker: "600519.SH",
								name: "贵州茅台",
								last_price: 1528.4,
								pre_close: 1500.0,
								open_price: 1505.0,
								high_price: 1532.0,
								low_price: 1502.0,
								change_pct: 1.8933,
								volume_shares: 1200000,
								amount_cny: 1824000000,
								inside_dish_shares: 520000,
								outer_disc_shares: 680000,
								inside_outer_ratio: 1.31,
								is_limit_up: false,
								is_limit_down: false,
								fetched_at: "2026-10-16T10:15:00+08:00",
							},
						],
					},
				});
			}),
		);

		const controller = new AbortController();
		const res = await fetchLiveQuotes(
			{
				clock_mode: "live",
				instrument_ids: [1],
				symbols: ["600519.SH"],
				as_of_date: "2026-10-16",
			},
			controller.signal,
		);
		expect(res.items).toHaveLength(1);
		expect(res.items?.[0]?.last_price).toBe(1528.4);
		expect(capturedBodies[0]).toMatchObject({
			clock_mode: "live",
			instrument_ids: [1],
			symbols: ["600519.SH"],
			as_of_date: "2026-10-16",
		});

		await fetchLiveQuotes({ clock_mode: "live", instrument_ids: [1] });
		expect(capturedBodies[1]).toEqual({ clock_mode: "live", instrument_ids: [1] });
	});

	it("fetches intraday bars, volume profile, live microstructure, and today live pulse via MSW defaults", async () => {
		const bars = await fetchIntradayBars({
			instrument_id: 1,
			period: "15m",
			adjustment: "none",
			clock_mode: "live",
			lookback_days: 5,
			overlays: ["reference_lines", "vwap", "structure_events"],
			refresh: true,
		});
		expect(bars.period).toBe("15m");
		expect(bars.bars?.length).toBeGreaterThan(0);

		const histBars = await fetchIntradayBars({
			instrument_id: 1,
			period: "60m",
			adjustment: "qfq",
			clock_mode: "historical",
			as_of_date: "2026-10-15",
			lookback_days: 10,
			refresh: false,
		});
		expect(histBars.as_of_date).toBe("2026-10-15");

		const vp = await fetchIntradayVolumeProfile({
			instrument_id: 1,
			trade_date: "2026-10-16",
			num_bins: 32,
			as_of_date: "2026-10-16",
		});
		expect(vp.profile.bins).toHaveLength(32);
		expect(vp.profile.vpoc_price).not.toBeNull();

		const vpDefault = await fetchIntradayVolumeProfile({
			instrument_id: 1,
			trade_date: "2026-10-16",
			num_bins: 32,
		});
		expect(vpDefault.trade_date).toBe("2026-10-16");

		const micro = await fetchLiveMicrostructure({
			instrument_ids: [1],
			clock_mode: "live",
			planned_order_cny_by_id: { "1": 50_000 },
			side_by_id: { "1": "buy" },
			as_of_date: "2026-10-16",
		});
		expect(micro.items?.[0]?.buy_levels).toHaveLength(5);

		const microMinimal = await fetchLiveMicrostructure({
			instrument_ids: [1],
			clock_mode: "live",
		});
		expect(microMinimal.items).toHaveLength(1);

		const pulse = await fetchTodayLivePulse({ clock_mode: "live" });
		expect(pulse.short_circuited).toBe(false);
		expect(pulse.up_count).toBeGreaterThan(0);

		const histPulse = await fetchTodayLivePulse({ clock_mode: "historical", as_of_date: "2026-10-15" });
		expect(histPulse.short_circuited).toBe(true);

		const defaultPulse = await fetchTodayLivePulse();
		expect(defaultPulse.market_session).toBe("LIVE");

		// Query key factory coverage
		expect(intradayQueryKeys.liveQuotes([1, 2], "live", null)).toHaveLength(5);
		expect(
			intradayQueryKeys.intradayBars({
				instrumentId: 1,
				period: "15m",
				adjustment: "none",
				clockMode: "live",
				asOfDate: null,
				phase: "POST_CLOSE",
				lookbackDays: 5,
				overlays: ["vwap"],
			}),
		).toHaveLength(7);
		expect(
			intradayQueryKeys.volumeProfile({
				keyInstrumentId: 1,
				tradeDate: "2026-10-16",
				asOfDate: null,
				phase: "POST_CLOSE",
			}),
		).toHaveLength(4);
		expect(intradayQueryKeys.microstructure([1], "live", null)).toHaveLength(4);
		expect(intradayQueryKeys.livePulse("live", null)).toHaveLength(3);
	});
});
