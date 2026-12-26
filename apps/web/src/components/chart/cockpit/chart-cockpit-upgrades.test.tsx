import type {
	Coordinate,
	IChartApiBase,
	ISeriesApi,
	SeriesAttachedParameter,
	SeriesType,
	Time,
} from "lightweight-charts";
import { describe, expect, it, vi } from "vitest";
import { toCandleSeriesData } from "./chart-data";
import { DrawingToolsOverlay, formatRulerSummary } from "./drawing-tools-overlay";
import { computeLimitProximityLines, computePinnedAnchorDelta, readPersistedDrawings } from "./quant-canvas-primitives";
import { computeVolumeProfileBars, VolumeProfileOverlay } from "./volume-profile-overlay";

function createCanvasTarget(width = 900, height = 360) {
	const fills: Array<{ style: string; x: number; w: number }> = [];
	const texts: string[] = [];
	const ctx = {
		save: vi.fn(),
		restore: vi.fn(),
		beginPath: vi.fn(),
		moveTo: vi.fn(),
		lineTo: vi.fn(),
		stroke: vi.fn(),
		fill: vi.fn(),
		fillRect: vi.fn((x: number, _y: number, w: number) => {
			fills.push({ style: String(ctx.fillStyle), x, w });
		}),
		strokeRect: vi.fn(),
		arc: vi.fn(),
		setLineDash: vi.fn(),
		fillText: vi.fn((text: string) => {
			texts.push(text);
		}),
		measureText: vi.fn((text: string) => ({ width: text.length * 7 })),
		fillStyle: "",
		strokeStyle: "",
		lineWidth: 1,
		font: "",
		textBaseline: "alphabetic",
		textAlign: "left",
	};
	return {
		target: {
			useMediaCoordinateSpace: (
				cb: (scope: { context: typeof ctx; mediaSize: { width: number; height: number } }) => void,
			) => cb({ context: ctx, mediaSize: { width, height } }),
		},
		ctx,
		fills,
		texts,
	};
}

function createAttachParam() {
	const series = {
		priceToCoordinate: vi.fn((price: number) => ((120 - price) * 10) as Coordinate),
	} as unknown as ISeriesApi<SeriesType, Time>;
	const chart = {
		timeScale: () => ({
			timeToCoordinate: vi.fn((t: Time) => ((Number(t) - 1000) * 10) as Coordinate),
		}),
	} as unknown as IChartApiBase<Time>;
	return {
		chart,
		series,
		requestUpdate: vi.fn(),
		horzScaleBehavior: {} as never,
	} as unknown as SeriesAttachedParameter<Time>;
}

describe("Batch A2B ChartCockpit & LWC Primitives Upgrades", () => {
	it("filters in-flight isComplete=false bars out of toCandleSeriesData into whitespace slots", () => {
		const candles = toCandleSeriesData([
			{ time: 100, open: 10, high: 11, low: 9.5, close: 10.5, volume: 1000, isComplete: true },
			{ time: 200, open: 10.5, high: 11.2, low: 10.4, close: 11.0, volume: 500, isComplete: false },
		]);
		expect(candles).toEqual([{ time: 100, open: 10, high: 11, low: 9.5, close: 10.5 }, { time: 200 }]);
	});

	it("shifts VolumeProfileOverlay left by rightInsetPx and splits non-VPOC bars by Buy/Sell delta", () => {
		const geom = computeVolumeProfileBars(
			{
				vpocPrice: 105.5,
				bins: [
					{ priceLow: 104, priceHigh: 105, totalVolume: 100, buyVolumeEst: 70, sellVolumeEst: 30 },
					{ priceLow: 105, priceHigh: 106, totalVolume: 200, buyVolumeEst: 100, sellVolumeEst: 100 },
				],
			},
			(p) => (120 - p) * 10,
			1000,
			112,
		);
		expect(geom.rightEdgeX).toBe(888);
		const regular = geom.rects.find((r) => !r.isVpoc)!;
		expect(regular.buyRatio).toBeCloseTo(0.7, 5);
		expect(regular.x + regular.width).toBe(888);

		const overlay = new VolumeProfileOverlay({
			profile: {
				vpocPrice: 105.5,
				bins: [
					{ priceLow: 104, priceHigh: 105, totalVolume: 100, buyVolumeEst: 70, sellVolumeEst: 30 },
					{ priceLow: 105, priceHigh: 106, totalVolume: 200, buyVolumeEst: 100, sellVolumeEst: 100 },
				],
			},
			barColor: "#cccccc",
			vpocColor: "#2a5478",
			vpocLineColor: "#2a5478",
			valueAreaLineColor: "#666666",
			rightInsetPx: 112,
			buyColor: "#c0392b",
			sellColor: "#1e8449",
		});
		overlay.attached(createAttachParam());
		const { target, fills } = createCanvasTarget(1000, 360);
		overlay
			.paneViews()[0]
			?.renderer()
			?.draw(target as never);
		// Regular bar splits into sell + buy segments (2 fills) + 1 VPOC bar = 3 fills
		expect(fills).toHaveLength(3);
		expect(fills.some((f) => f.style === "#c0392b")).toBe(true);
		expect(fills.some((f) => f.style === "#1e8449")).toBe(true);
	});

	it("renders horizontal line, trendline, and price-range ruler via DrawingToolsOverlay", () => {
		expect(formatRulerSummary(100, 112.5, 10)).toBe("+12.50 (+12.50%) · 10根");
		expect(formatRulerSummary(100, 95, 5)).toBe("−5.00 (−5.00%) · 5根");

		const overlay = new DrawingToolsOverlay({
			drawings: [
				{ id: "h1", kind: "horizontal", price: 108, label: "阻力位" },
				{ id: "t1", kind: "trendline", startTime: 1010, startPrice: 100, endTime: 1030, endPrice: 110 },
				{ id: "r1", kind: "ruler", startTime: 1010, startPrice: 100, endTime: 1020, endPrice: 105, barsCount: 10 },
			],
			accentColor: "#2a5478",
			upColor: "#c0392b",
			downColor: "#1e8449",
			backgroundColor: "#ffffff",
			textColor: "#111111",
			fillUpColor: "rgba(192,57,43,0.1)",
			fillDownColor: "rgba(30,132,73,0.1)",
		});
		overlay.attached(createAttachParam());
		const { target, texts, ctx } = createCanvasTarget(900, 360);
		overlay
			.paneViews()[0]
			?.renderer()
			?.draw(target as never);
		expect(texts.some((t) => t.includes("阻力位 108.00"))).toBe(true);
		expect(texts.some((t) => t.includes("+5.00 (+5.00%) · 10根"))).toBe(true);
		expect(ctx.arc).toHaveBeenCalledTimes(2);
	});

	it("handles malformed persisted drawings, missing limit prices, and intraday time-visible anchor delta formatting", () => {
		window.localStorage.setItem("bad-json-key", "{not-json");
		expect(readPersistedDrawings("bad-json-key")).toEqual([]);
		window.localStorage.setItem("unknown-kind-key", JSON.stringify([{ id: "u1", kind: "unknown" }]));
		expect(readPersistedDrawings("unknown-kind-key")).toEqual([]);
		window.localStorage.removeItem("bad-json-key");
		window.localStorage.removeItem("unknown-kind-key");

		expect(computeLimitProximityLines({ lastClose: null, prevClose: 10 })).toEqual([]);

		const t1 = Date.UTC(2026, 5, 5, 1, 30) / 1000;
		const t2 = Date.UTC(2026, 5, 5, 5, 15) / 1000;
		const delta = computePinnedAnchorDelta({
			pinnedTime: t1,
			targetTime: t2,
			primarySeries: {
				id: "ohlc",
				bars: [
					{ time: t1, open: 10, high: 11, low: 9.5, close: 10, volume: 100 },
					{ time: t2, open: 10, high: 11.5, low: 10, close: 11, volume: 120 },
				],
			},
			comparisonSeries: undefined,
			timeVisible: true,
		});
		expect(delta?.fromLabel).toBe("06-05 09:30");
		expect(delta?.toLabel).toBe("06-05 13:15");
		expect(delta?.primaryReturnPct).toBeCloseTo(10, 2);
	});
});
