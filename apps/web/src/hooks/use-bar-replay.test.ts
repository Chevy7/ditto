import { act, fireEvent, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type {
	CockpitBar,
	CockpitMarker,
	CockpitOverlay,
	CockpitPriceZone,
	CockpitSubPane,
} from "@/components/chart/cockpit";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { useBarReplay } from "./use-bar-replay";

const BARS: readonly CockpitBar[] = [
	{ time: 100, open: 10, high: 11, low: 9.5, close: 10.5, volume: 1000 },
	{ time: 200, open: 10.5, high: 12, low: 10, close: 11.8, volume: 1200 },
	{ time: 300, open: 11.8, high: 13, low: 11.5, close: 12.6, volume: 1400 },
	{ time: 400, open: 12.6, high: 13.5, low: 12, close: 13.2, volume: 1600 },
	{ time: 500, open: 13.2, high: 14, low: 12.8, close: 13.9, volume: 1800 },
];

const OVERLAYS: readonly CockpitOverlay[] = [
	{
		id: "ma5",
		color: "var(--chart-run-1)",
		points: BARS.map((b) => ({ time: b.time, close: b.close, volume: null })),
	},
];

const SUB_PANES: readonly CockpitSubPane[] = [
	{
		id: "rvol",
		label: "RVOL",
		series: [
			{
				id: "rvol-line",
				color: "var(--chart-run-2)",
				points: BARS.map((b) => ({ time: b.time, close: 1.2, volume: null })),
			},
		],
	},
];

const MARKERS: readonly CockpitMarker[] = [
	{ id: "sig-1", time: 200, kind: "signal", direction: "buy", label: "信号" },
	{ id: "sh-1", time: 200, confirmedTime: 400, kind: "swing_high", label: "SH" },
	{ id: "buy-1", time: 500, kind: "buy", label: "买入" },
];

const ZONES: readonly CockpitPriceZone[] = [
	{
		id: "fvg-1",
		from: 200,
		to: 500,
		confirmedTime: 300,
		lowPrice: 11,
		highPrice: 11.5,
		color: "var(--chart-combo-model)",
	},
	{
		id: "fvg-2",
		from: 400,
		to: 500,
		confirmedTime: 500,
		lowPrice: 12.5,
		highPrice: 13,
		color: "var(--chart-combo-manual)",
	},
];

describe("useBarReplay", () => {
	it("returns full series when inactive and strictly truncates bars/overlays/subPanes/markers/zones by PIT cutoffTime when active", () => {
		const { result } = renderHook(() =>
			useBarReplay({
				bars: BARS,
				overlays: OVERLAYS,
				subPanes: SUB_PANES,
				markers: MARKERS,
				priceZones: ZONES,
			}),
		);

		expect(result.current.replayActive).toBe(false);
		expect(result.current.visibleBars).toHaveLength(5);
		expect(result.current.visibleMarkers).toHaveLength(3);
		expect(result.current.visiblePriceZones).toHaveLength(2);

		// Start replay at bar index 1 (time = 200): unconfirmed Swing High (confirmedTime=400) and FVG (confirmedTime=300) MUST stay hidden.
		act(() => result.current.startReplay(1));
		expect(result.current.replayActive).toBe(true);
		expect(result.current.cutoffTime).toBe(200);
		expect(result.current.visibleBars.map((b) => b.time)).toEqual([100, 200]);
		expect(result.current.visibleOverlays[0]?.points.map((p) => p.time)).toEqual([100, 200]);
		expect(result.current.visibleSubPanes[0]?.series[0]?.points.map((p) => p.time)).toEqual([100, 200]);
		expect(result.current.visibleMarkers.map((m) => m.id)).toEqual(["sig-1"]);
		expect(result.current.visiblePriceZones).toEqual([]);

		// Step forward to bar index 2 (time = 300): FVG-1 becomes visible and clamped to to=300.
		act(() => result.current.step(1));
		expect(result.current.cutoffTime).toBe(300);
		expect(result.current.visiblePriceZones).toEqual([
			{
				id: "fvg-1",
				from: 200,
				to: 300,
				confirmedTime: 300,
				lowPrice: 11,
				highPrice: 11.5,
				color: "var(--chart-combo-model)",
			},
		]);
		expect(result.current.visibleMarkers.map((m) => m.id)).toEqual(["sig-1"]);

		// Step forward to bar index 3 (time = 400): Swing High confirms and becomes visible.
		act(() => result.current.step(1));
		expect(result.current.visibleMarkers.map((m) => m.id)).toEqual(["sig-1", "sh-1"]);

		// Seek to 0 and test bounds.
		act(() => result.current.seekToIndex(-10));
		expect(result.current.cutoffIndex).toBe(0);
		expect(result.current.canStepBack).toBe(false);
		expect(result.current.canStepForward).toBe(true);

		// Toggle off restores everything.
		act(() => result.current.toggleReplay());
		expect(result.current.replayActive).toBe(false);
		expect(result.current.visibleBars).toHaveLength(5);
	});

	it("takes over global [ and ] shortcuts while active and restores QueryClock handler on stop", () => {
		const globalClockStep = vi.fn();
		const detachGlobal = attachGlobalShortcuts({ onStepClock: globalClockStep });

		try {
			const { result, unmount } = renderHook(() => useBarReplay({ bars: BARS }));

			// Inactive: global clock handles [ and ].
			fireEvent.keyDown(window, { key: "[" });
			expect(globalClockStep).toHaveBeenCalledWith(-1);
			globalClockStep.mockClear();

			// Active: Bar Replay takes over [ and ].
			act(() => result.current.startReplay(2));
			fireEvent.keyDown(window, { key: "]" });
			expect(globalClockStep).not.toHaveBeenCalled();
			expect(result.current.cutoffIndex).toBe(3);

			fireEvent.keyDown(window, { key: "[" });
			expect(globalClockStep).not.toHaveBeenCalled();
			expect(result.current.cutoffIndex).toBe(2);

			// Stop replay: global clock regains [ and ].
			act(() => result.current.stopReplay());
			fireEvent.keyDown(window, { key: "]" });
			expect(globalClockStep).toHaveBeenCalledWith(1);

			unmount();
		} finally {
			detachGlobal();
		}
	});

	it("handles empty bar arrays safely without throwing", () => {
		const { result } = renderHook(() => useBarReplay({ bars: [] }));
		act(() => {
			result.current.startReplay();
			result.current.step(1);
			result.current.seekToIndex(2);
			result.current.toggleReplay();
		});
		expect(result.current.replayActive).toBe(false);
		expect(result.current.cutoffTime).toBeNull();
		expect(result.current.visibleBars).toEqual([]);
	});

	it("truncates intraday referenceLines by confirmedTime and hides full-day volumeProfile during replay", () => {
		const t0935 = Math.floor(Date.parse("2026-10-16T09:35:00+08:00") / 1000);
		const t0945 = Math.floor(Date.parse("2026-10-16T09:45:00+08:00") / 1000);
		const t1000 = Math.floor(Date.parse("2026-10-16T10:00:00+08:00") / 1000);
		const minuteBars: readonly CockpitBar[] = [
			{ time: t0935, open: 95, high: 95.4, low: 94.8, close: 95.2, volume: 1000 },
			{ time: t0945, open: 95.2, high: 95.7, low: 95.1, close: 95.6, volume: 1200 },
			{ time: t1000, open: 95.6, high: 96.1, low: 95.5, close: 96.0, volume: 1500 },
		];
		const referenceLines = [
			{ id: "pdc", label: "昨收", price: 94.6, color: "var(--chart-axis-text)" },
			{ id: "orb15", label: "ORB-15 H", price: 95.7, color: "var(--brand-accent)", confirmedTime: t0945 },
			{ id: "orb30", label: "ORB-30 H", price: 96.1, color: "var(--brand-accent)", confirmedTime: t1000 },
		];
		const volumeProfile = {
			vpocPrice: 95.6,
			vahPrice: 96.0,
			valPrice: 95.0,
			bins: [{ priceLow: 95.0, priceHigh: 96.0, totalVolume: 3700 }],
		};

		const { result } = renderHook(() =>
			useBarReplay({
				bars: minuteBars,
				referenceLines,
				volumeProfile,
			}),
		);

		expect(result.current.visibleReferenceLines).toHaveLength(3);
		expect(result.current.visibleVolumeProfile).toEqual(volumeProfile);

		// At 09:35: only PDH/PDC (no confirmedTime) visible; ORB-15/30 and full-day VPOC MUST NOT leak!
		act(() => result.current.startReplay(0));
		expect(result.current.visibleReferenceLines.map((l) => l.id)).toEqual(["pdc"]);
		expect(result.current.visibleVolumeProfile).toBeNull();

		// Step to 09:45: ORB-15 appears, ORB-30 still hidden, VPOC still hidden
		act(() => result.current.step(1));
		expect(result.current.visibleReferenceLines.map((l) => l.id)).toEqual(["pdc", "orb15"]);
		expect(result.current.visibleVolumeProfile).toBeNull();

		// Exit replay: full overlays restored
		act(() => result.current.stopReplay());
		expect(result.current.visibleReferenceLines).toHaveLength(3);
		expect(result.current.visibleVolumeProfile).toEqual(volumeProfile);
	});
});
