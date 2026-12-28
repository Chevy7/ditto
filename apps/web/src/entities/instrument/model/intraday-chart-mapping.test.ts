import { describe, expect, it } from "vitest";
import {
	anchorFillMinuteBarTime,
	INTRADAY_PERIOD_OPTIONS,
	mapIntradayBarsToCockpit,
	mapVolumeProfileToSpec,
} from "./intraday-chart-mapping";

describe("intraday-chart-mapping", () => {
	it("exposes 5-tier V15 period options 周 | 日 | 60m | 15m | 5m", () => {
		expect(INTRADAY_PERIOD_OPTIONS.map((o) => o.value)).toEqual(["weekly", "daily", "60m", "15m", "5m"]);
		expect(INTRADAY_PERIOD_OPTIONS.map((o) => o.label)).toEqual(["周", "日", "60m", "15m", "5m"]);
	});

	it("maps intraday bars, VWAP bands, session reference lines with causal confirmedTime, and structure events", () => {
		const mapped = mapIntradayBarsToCockpit(
			{
				instrument_id: 1,
				ticker: "600519.SH",
				name: "贵州茅台",
				period: "15m",
				adjustment: "none",
				as_of_date: "2026-10-16",
				freshness_semantics: "intraday_live_overlay",
				source: "eltdx",
				fallback_to_daily: false,
				cache_hit: true,
				is_partial_depth: false,
				fetched_at: "2026-10-16T10:30:00+08:00",
				bars: [
					{
						trade_date: "2026-10-16",
						bar_end: "2026-10-16T09:45:00+08:00",
						open: 95.0,
						high: 95.6,
						low: 94.8,
						close: 95.4,
						volume: 100_000,
						amount: 9_540_000,
						is_complete: true,
					},
					{
						trade_date: "2026-10-16",
						bar_end: "2026-10-16T10:00:00+08:00",
						open: 95.4,
						high: 96.0,
						low: 95.3,
						close: 95.9,
						volume: 120_000,
						amount: 11_508_000,
						is_complete: false,
					},
				],
				vwap_bands: [
					{
						trade_date: "2026-10-16",
						bar_end: "2026-10-16T09:45:00+08:00",
						vwap: 95.2,
						std: 0.3,
						upper_1s: 95.5,
						lower_1s: 94.9,
						upper_2s: 95.8,
						lower_2s: 94.6,
						cumulative_volume: 100_000,
						caliber: "bar_5m_typical",
					},
				],
				session_reference_levels: [
					{
						trade_date: "2026-10-16",
						pdh: 96.8,
						pdl: 93.4,
						pdc: 94.6,
						orb15_high: 95.6,
						orb15_low: 94.8,
						orb15_confirmed_at: "2026-10-16T09:45:00+08:00",
					},
				],
				structure_events: {
					fvgs: [
						{
							start_time: "2026-10-16T09:45:00+08:00",
							confirmed_time: "2026-10-16T10:00:00+08:00",
							direction: "bullish",
							low_price: 95.1,
							high_price: 95.4,
							midpoint: 95.25,
							mitigation_status: "unmitigated",
						},
					],
					sweeps: [
						{
							event_time: "2026-10-16T09:45:00+08:00",
							confirmed_time: "2026-10-16T09:45:00+08:00",
							reference_time: "2026-10-16T09:45:00+08:00",
							direction: "bullish",
							swept_level: 94.8,
							extreme_price: 94.7,
							close_price: 95.4,
						},
					],
					wyckoff_events: [
						{
							bar_end: "2026-10-16T10:00:00+08:00",
							confirmed_time: "2026-10-16T10:00:00+08:00",
							kind: "climax_expansion",
							direction: "up",
							relative_volume: 2.3,
							spread_ratio: 1.5,
							close_position: 0.85,
						},
					],
				},
			},
			{ showReferenceLines: true, showVwap: true, showStructure: true },
		);

		expect(mapped.bars).toHaveLength(2);
		expect(mapped.bars[1]?.isComplete).toBe(false);
		expect(mapped.overlays.filter((line) => line.isBand).map((line) => line.label)).toEqual([
			"VWAP +1σ",
			"VWAP -1σ",
			"VWAP +2σ",
			"VWAP -2σ",
		]);
		expect(mapped.overlays.map((o) => o.id)).toEqual(["vwap", "vwap-u1", "vwap-l1", "vwap-u2", "vwap-l2"]);
		expect(mapped.referenceLines.map((l) => l.id)).toContain("pdh");
		expect(mapped.referenceLines.find((l) => l.id === "orb15-h")?.confirmedTime).toBe(
			Math.floor(Date.parse("2026-10-16T09:45:00+08:00") / 1000),
		);
		expect(mapped.priceZones).toHaveLength(1);
		expect(mapped.markers).toHaveLength(2);
		expect(mapped.priceLabels.length).toBeGreaterThanOrEqual(3);
	});

	it("maps volume profile response and anchors exact fill minute bar in Asia/Shanghai", () => {
		const spec = mapVolumeProfileToSpec({
			instrument_id: 1,
			ticker: "600519.SH",
			name: "贵州茅台",
			trade_date: "2026-10-16",
			freshness_semantics: "intraday_cached_non_pit",
			fetched_at: "2026-10-16T15:05:00+08:00",
			profile: {
				trade_date: "2026-10-16",
				num_bins: 2,
				tick_count: 100,
				total_volume: 300,
				total_amount: 28_500,
				tick_vwap: 95.0,
				vpoc_price: 95.2,
				vah_price: 95.5,
				val_price: 94.8,
				value_area_ratio: 0.7,
				bins: [
					{
						bin_index: 0,
						price_low: 94.5,
						price_high: 95.0,
						price_mid: 94.75,
						total_volume: 100,
						buy_volume_est: 50,
						sell_volume_est: 50,
						volume_share: 0.33,
					},
					{
						bin_index: 1,
						price_low: 95.0,
						price_high: 95.5,
						price_mid: 95.25,
						total_volume: 200,
						buy_volume_est: 120,
						sell_volume_est: 80,
						volume_share: 0.67,
					},
				],
			},
		});
		expect(spec?.bins).toHaveLength(2);
		expect(spec?.vpocPrice).toBe(95.2);

		const t0940 = Math.floor(Date.parse("2026-10-16T09:40:00+08:00") / 1000);
		const t0945 = Math.floor(Date.parse("2026-10-16T09:45:00+08:00") / 1000);
		const t0950 = Math.floor(Date.parse("2026-10-16T09:50:00+08:00") / 1000);
		const bars = [
			{ time: t0940, close: 95, volume: 100 },
			{ time: t0945, close: 95.2, volume: 100 },
			{ time: t0950, close: 95.4, volume: 100 },
		];
		// Fill at 09:42:15 falls inside bar ending 09:45:00
		expect(anchorFillMinuteBarTime(bars, "2026-10-16", "09:42:15")).toBe(t0945);
		expect(anchorFillMinuteBarTime(bars, "2026-10-16", null)).toBe(t0940);
		expect(anchorFillMinuteBarTime([], "2026-10-16", "09:42:15")).toBeNull();
		expect(anchorFillMinuteBarTime(bars, "2026-10-16", "invalid")).toBe(t0940);
		expect(anchorFillMinuteBarTime(bars, "2026-10-16", "14:55:00")).toBe(t0950);
	});

	it("handles null/empty responses, disabled overlays, bearish structures, orb30, and null volume profile", () => {
		expect(
			mapIntradayBarsToCockpit(null, { showReferenceLines: true, showVwap: true, showStructure: true }).bars,
		).toEqual([]);
		expect(mapVolumeProfileToSpec(null)).toBeNull();
		expect(
			mapVolumeProfileToSpec({
				instrument_id: 1,
				ticker: "600519.SH",
				name: "贵州茅台",
				trade_date: "2026-10-16",
				freshness_semantics: "intraday_cached_non_pit",
				fetched_at: "2026-10-16T15:00:00+08:00",
				profile: {
					trade_date: "2026-10-16",
					num_bins: 0,
					tick_count: 0,
					total_volume: 0,
					total_amount: 0,
					value_area_ratio: 0.7,
					bins: [],
				},
			}),
		).toBeNull();

		const mapped = mapIntradayBarsToCockpit(
			{
				instrument_id: 1,
				ticker: "600519.SH",
				name: "贵州茅台",
				period: "5m",
				adjustment: "none",
				as_of_date: "2026-10-16",
				freshness_semantics: "intraday_live_overlay",
				source: "eltdx",
				fallback_to_daily: false,
				cache_hit: true,
				is_partial_depth: false,
				fetched_at: "2026-10-16T10:30:00+08:00",
				bars: [
					{
						trade_date: "2026-10-16",
						bar_end: "invalid-date",
						open: 95,
						high: 96,
						low: 94,
						close: 95,
						volume: 100,
						amount: 9500,
						is_complete: true,
					},
					{
						trade_date: "2026-10-16",
						bar_end: "2026-10-16T10:00:00+08:00",
						open: 95,
						high: 96,
						low: 94,
						close: 94.5,
						volume: 100,
						amount: 9450,
						is_complete: true,
					},
				],
				vwap_bands: [],
				session_reference_levels: [
					{
						trade_date: "2026-10-16",
						pdh: null,
						pdl: null,
						pdc: null,
						orb15_high: null,
						orb15_low: null,
						orb30_high: 96.2,
						orb30_low: 93.8,
						orb30_confirmed_at: "2026-10-16T10:00:00+08:00",
					},
				],
				structure_events: {
					fvgs: [
						{
							start_time: "2026-10-16T09:50:00+08:00",
							confirmed_time: "2026-10-16T10:00:00+08:00",
							direction: "bearish",
							low_price: 94.6,
							high_price: 95.1,
							midpoint: 94.85,
							mitigation_status: "mitigated",
						},
					],
					sweeps: [
						{
							event_time: "2026-10-16T10:00:00+08:00",
							confirmed_time: "2026-10-16T10:00:00+08:00",
							reference_time: "2026-10-16T09:45:00+08:00",
							direction: "bearish",
							swept_level: 96.0,
							extreme_price: 96.1,
							close_price: 94.5,
						},
					],
					wyckoff_events: [
						{
							bar_end: "2026-10-16T10:00:00+08:00",
							confirmed_time: "2026-10-16T10:00:00+08:00",
							kind: "absorption_narrow",
							direction: "down",
							relative_volume: 1.9,
							spread_ratio: 0.6,
							close_position: 0.2,
						},
					],
				},
			},
			{ showReferenceLines: true, showVwap: false, showStructure: true },
		);

		expect(mapped.bars).toHaveLength(1);
		expect(mapped.overlays).toHaveLength(0);
		expect(mapped.referenceLines.some((l) => l.id.includes("orb30"))).toBe(true);
		expect(mapped.priceZones).toHaveLength(1);
		expect(mapped.markers.length).toBeGreaterThanOrEqual(2);
	});
});
