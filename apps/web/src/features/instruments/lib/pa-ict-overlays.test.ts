// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { CockpitBar } from "@/components/chart";
import {
	buildSmartMoneySubPane,
	computePitIctFvgZones,
	computePitRelativeVolumePane,
	computePitSwingMarkers,
} from "./indicator-overlays";

const BARS: readonly CockpitBar[] = [
	{ time: 100, open: 10, high: 11, low: 9.5, close: 10.5, volume: 1000 },
	{ time: 200, open: 10.5, high: 12, low: 10.2, close: 11.8, volume: 2000 },
	{ time: 300, open: 11.8, high: 15, low: 11.5, close: 14.5, volume: 3000 }, // Swing high (confirmed at time 500) + Bull FVG vs bar 0 (11 < 11.5)
	{ time: 400, open: 14.5, high: 14.2, low: 12.0, close: 12.5, volume: 1500 },
	{ time: 500, open: 12.5, high: 10.8, low: 9.0, close: 9.5, volume: 2500 }, // Confirms swing high at 300; Bear FVG vs bar 2 (11.5 > 10.8)
	{ time: 600, open: 9.5, high: 10.5, low: 9.2, close: 10.0, volume: 1000 },
	{ time: 700, open: 10.0, high: 11.0, low: 9.8, close: 10.8, volume: 1200 }, // Confirms swing low at 500
];

describe("PIT-safe PA/ICT/Smart-Money overlays", () => {
	it("computes Swing H/L with strict post-lookback confirmedTime", () => {
		const markers = computePitSwingMarkers(BARS, 2);
		const swingHigh = markers.find((m) => m.kind === "swing_high");
		const swingLow = markers.find((m) => m.kind === "swing_low");
		expect(swingHigh).toMatchObject({ time: 300, confirmedTime: 500, kind: "swing_high" });
		expect(swingLow).toMatchObject({ time: 500, confirmedTime: 700, kind: "swing_low" });
	});

	it("computes 3-candle ICT FVG zones visible only after the 3rd candle closes", () => {
		const zones = computePitIctFvgZones(BARS);
		expect(zones).toContainEqual(
			expect.objectContaining({
				from: 100,
				confirmedTime: 300,
				lowPrice: 11,
				highPrice: 11.5,
				label: "ICT Bull FVG",
			}),
		);
		expect(zones).toContainEqual(
			expect.objectContaining({
				from: 300,
				confirmedTime: 500,
				lowPrice: 10.8,
				highPrice: 11.5,
				label: "ICT Bear FVG",
			}),
		);
	});

	it("computes Relative Volume strictly against preceding sessions only", () => {
		const pane = computePitRelativeVolumePane(BARS, 2);
		expect(pane).not.toBeNull();
		const pts = pane!.series[0]!.points;
		// Bar 0 has no prior bars -> null
		expect(pts[0]?.close).toBeNull();
		// Bar 1: prior=[1000], vol=2000 => 2.0
		expect(pts[1]?.close).toBeCloseTo(2.0, 5);
		// Bar 2: prior=[1000, 2000], avg=1500, vol=3000 => 2.0
		expect(pts[2]?.close).toBeCloseTo(2.0, 5);
		// Bar 3: prior window=2 => [2000, 3000], avg=2500, vol=1500 => 0.6
		expect(pts[3]?.close).toBeCloseTo(0.6, 5);
	});

	it("maps smart-money net flow sub-pane and returns null on empty data", () => {
		expect(buildSmartMoneySubPane([])).toBeNull();
		const pane = buildSmartMoneySubPane([
			{ trade_date: "2026-12-11", net_mf_amount: -500 },
			{ trade_date: "2026-12-10", net_mf_amount: 1200 },
			{ trade_date: "2026-12-12", net_mf_amount: null },
		]);
		expect(pane?.series[0]?.points).toHaveLength(2);
		expect(pane?.series[0]?.points[0]?.close).toBe(1200);
		expect(pane?.series[0]?.points[1]?.close).toBe(-500);
	});
});
