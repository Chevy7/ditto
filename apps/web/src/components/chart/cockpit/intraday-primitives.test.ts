import type {
	Coordinate,
	IChartApiBase,
	ISeriesApi,
	SeriesAttachedParameter,
	SeriesType,
	Time,
} from "lightweight-charts";
import { describe, expect, it, vi } from "vitest";
import { formatBarTimestamp } from "./chart-data";
import {
	CollisionPriceLabelsOverlay,
	PRICE_LABEL_PRIORITY,
	resolveCollisionPriceLabels,
} from "./collision-price-labels-overlay";
import { computeBracketGeometry, DecisionBracketLiveBarOverlay } from "./decision-bracket-live-bar-overlay";
import { filterReferenceLinesByCutoff, ReferenceLinesOverlay } from "./reference-lines-overlay";
import { computeVolumeProfileBars, VolumeProfileOverlay } from "./volume-profile-overlay";

function createMockCanvasTarget(width = 800, height = 360) {
	const ops: string[] = [];
	const ctx = {
		save: vi.fn(() => ops.push("save")),
		restore: vi.fn(() => ops.push("restore")),
		beginPath: vi.fn(() => ops.push("beginPath")),
		moveTo: vi.fn((x: number, y: number) => ops.push(`moveTo:${Math.round(x)},${Math.round(y)}`)),
		lineTo: vi.fn((x: number, y: number) => ops.push(`lineTo:${Math.round(x)},${Math.round(y)}`)),
		stroke: vi.fn(() => ops.push("stroke")),
		fill: vi.fn(() => ops.push("fill")),
		fillRect: vi.fn((x: number, y: number, w: number, h: number) =>
			ops.push(`fillRect:${Math.round(x)},${Math.round(y)},${Math.round(w)},${Math.round(h)}`),
		),
		strokeRect: vi.fn((x: number, y: number, w: number, h: number) =>
			ops.push(`strokeRect:${Math.round(x)},${Math.round(y)},${Math.round(w)},${Math.round(h)}`),
		),
		rect: vi.fn(),
		arc: vi.fn(() => ops.push("arc")),
		setLineDash: vi.fn(),
		fillText: vi.fn((text: string) => ops.push(`fillText:${text}`)),
		measureText: vi.fn((text: string) => ({ width: text.length * 7 })),
		fillStyle: "",
		strokeStyle: "",
		lineWidth: 1,
		font: "",
		textBaseline: "alphabetic",
		textAlign: "left",
	};
	const target = {
		useMediaCoordinateSpace: (
			cb: (scope: { context: typeof ctx; mediaSize: { width: number; height: number } }) => void,
		) => {
			cb({ context: ctx, mediaSize: { width, height } });
		},
	};
	return { target, ctx, ops };
}

function createAttachParam(priceMap: (price: number) => number | null, timeMap?: (time: number) => number | null) {
	const requestUpdate = vi.fn();
	const series = {
		priceToCoordinate: vi.fn((price: number) => {
			const v = priceMap(price);
			return v === null ? null : (v as Coordinate);
		}),
	} as unknown as ISeriesApi<SeriesType, Time>;
	const chart = {
		timeScale: () => ({
			timeToCoordinate: vi.fn((time: Time) => {
				const v = timeMap ? timeMap(Number(time)) : 400;
				return v === null ? null : (v as Coordinate);
			}),
		}),
	} as unknown as IChartApiBase<Time>;
	return { chart, series, requestUpdate, horzScaleBehavior: {} as never } as unknown as SeriesAttachedParameter<Time>;
}

describe("Asia/Shanghai formatBarTimestamp", () => {
	it("formats intraday bars as MM-DD HH:mm in Asia/Shanghai and daily bars as YYYY-MM-DD", () => {
		// 2026-10-16 09:45:00+08:00 === 2026-10-16 01:45:00Z
		const unixMorning = Math.floor(Date.parse("2026-10-16T09:45:00+08:00") / 1000);
		expect(formatBarTimestamp(unixMorning, true)).toBe("10-16 09:45");
		expect(formatBarTimestamp(unixMorning, false)).toBe("2026-10-16");

		// 2026-10-16 14:55:00+08:00
		const unixAfternoon = Math.floor(Date.parse("2026-10-16T14:55:00+08:00") / 1000);
		expect(formatBarTimestamp(unixAfternoon, true)).toBe("10-16 14:55");
	});
});

describe("ReferenceLinesOverlay (ISeriesPrimitive)", () => {
	it("filters out future unconfirmed reference levels during replay", () => {
		const t0945 = Math.floor(Date.parse("2026-10-16T09:45:00+08:00") / 1000);
		const t1000 = Math.floor(Date.parse("2026-10-16T10:00:00+08:00") / 1000);
		const filtered = filterReferenceLinesByCutoff(
			[
				{ id: "pdh", label: "PDH", price: 96.8, color: "var(--brand-accent)" },
				{ id: "orb15", label: "ORB-15 H", price: 95.3, color: "var(--brand-accent)", confirmedTime: t0945 },
				{ id: "orb30", label: "ORB-30 H", price: 95.6, color: "var(--brand-accent)", confirmedTime: t1000 },
			],
			t0945,
		);
		expect(filtered.map((l) => l.id)).toEqual(["pdh", "orb15"]);
	});

	it("attaches, draws lines + risk band, and detaches cleanly without autoscale distortion", () => {
		const overlay = new ReferenceLinesOverlay({
			levels: [
				{
					id: "plan",
					label: "计划",
					price: 95.0,
					bandLowPrice: 90.0,
					bandFill: "rgba(148,91,18,0.08)",
					color: "#2a5478",
					lineStyle: "dashed",
				},
				{ id: "pdc", label: "昨收", price: 94.0, color: "#57606e", lineStyle: "dotted" },
			],
		});
		const param = createAttachParam((p) => (100 - p) * 20);
		overlay.attached(param);
		overlay.updateAllViews();
		expect(overlay.autoscaleInfo?.()).toBeNull();

		const views = overlay.paneViews();
		expect(views.length).toBeGreaterThan(0);
		const { target, ctx } = createMockCanvasTarget();
		for (const view of views) {
			view.renderer()?.draw(target as never);
		}
		expect(ctx.fillRect).toHaveBeenCalled();
		expect(ctx.stroke).toHaveBeenCalled();

		overlay.detached();
		overlay.updateAllViews();
		expect(overlay.paneViews().every((v) => v.renderer() === null)).toBe(true);
	});
});

describe("VolumeProfileOverlay (ISeriesPrimitive)", () => {
	it("constrains horizontal profile bars strictly within right 14% width and highlights VPOC", () => {
		const bars = computeVolumeProfileBars(
			{
				vpocPrice: 95.5,
				vahPrice: 96.2,
				valPrice: 94.8,
				bins: [
					{ priceLow: 94.5, priceHigh: 95.0, totalVolume: 50_000 },
					{ priceLow: 95.0, priceHigh: 95.5, totalVolume: 100_000 },
					{ priceLow: 95.5, priceHigh: 96.0, totalVolume: 200_000 },
				],
			},
			(price) => (100 - price) * 40,
			1000,
		);
		expect(bars.maxBarWidth).toBe(140); // exact 14% of 1000px
		expect(bars.rects).toHaveLength(3);
		const maxRect = bars.rects.find((r) => r.isVpoc);
		expect(maxRect?.width).toBe(140);
		expect(maxRect?.x).toBe(860); // right-anchored at 1000 - 140
	});

	it("renders profile bars, VPOC line, and VAH/VAL lines on series canvas (PNG-exportable)", () => {
		const overlay = new VolumeProfileOverlay({
			profile: {
				vpocPrice: 95.75,
				vahPrice: 96.2,
				valPrice: 94.8,
				bins: [
					{ priceLow: 95.0, priceHigh: 95.5, totalVolume: 80_000 },
					{ priceLow: 95.5, priceHigh: 96.0, totalVolume: 160_000 },
				],
			},
			barColor: "rgba(17,19,24,0.1)",
			vpocColor: "rgba(42,84,120,0.34)",
			vpocLineColor: "#2a5478",
			valueAreaLineColor: "#57606e",
		});
		overlay.attached(createAttachParam((p) => (100 - p) * 40));
		overlay.updateAllViews();

		const { target, ctx } = createMockCanvasTarget(800, 320);
		overlay
			.paneViews()[0]
			?.renderer()
			?.draw(target as never);
		expect(ctx.fillRect).toHaveBeenCalledTimes(2);
		expect(ctx.stroke).toHaveBeenCalled();
	});
});

describe("CollisionPriceLabelsOverlay (ISeriesPrimitive)", () => {
	it("moves a price badge clear of visible candle wicks on zoom without moving its price", () => {
		const overlay = new CollisionPriceLabelsOverlay({
			labels: [{ id: "plan", label: "计划+试算入场", price: 60, valueText: "60.00", color: "#123", priority: 1 }],
			avoidCandles: true,
			backgroundColor: "#fff",
			textColor: "#111",
			solidTextColor: "#eee",
		});
		let tail = 600;
		const param = createAttachParam(
			(p) => (70 - p) * 10,
			(t) => tail - (40 - t) * 8,
		);
		const scale = param.chart.timeScale();
		const dataByIndex = vi.fn((i: number) =>
			i <= 40 && i >= 0 ? { time: i, high: i < 34 ? 59.5 : 62, low: i < 34 ? 54 : 61 } : null,
		);
		Object.assign(param.series, { dataByIndex });
		Object.assign(scale, {
			getVisibleLogicalRange: () => ({ from: 0, to: 40 + (800 - tail) / 8 }),
			options: () => ({ barSpacing: 8 }),
		});
		Object.assign(param.chart, { timeScale: () => scale });
		overlay.attached(param);
		const paint = () => {
			overlay.updateAllViews();
			const { ctx, target } = createMockCanvasTarget(800, 320);
			overlay
				.paneViews()[0]
				?.renderer()
				?.draw(target as never);
			const [x, y, width] = ctx.fillRect.mock.calls[0]!;
			return { x, y, right: x + width };
		};
		const original = paint();
		expect(original.right).toBe(794);
		tail = 792;
		const zoomed = paint();
		expect(zoomed.right).toBeLessThan(736);
		expect(zoomed.y).toBe(original.y);
		tail = 600;
		expect(paint()).toEqual(original);
	});
	it("resolves collisions with >=4px vertical gap and drops lowest priority first (stop > plan > drift > prevClose > note)", () => {
		const tightPaneHeight = 64; // fits at most 2 labels of height 22 + 4px gap
		const resolved = resolveCollisionPriceLabels(
			[
				{
					id: "note",
					label: "手记",
					price: 95.0,
					valueText: "95.00",
					color: "#57606e",
					priority: PRICE_LABEL_PRIORITY.note,
					rawY: 30,
				},
				{
					id: "prevClose",
					label: "昨收",
					price: 95.0,
					valueText: "95.00",
					color: "#57606e",
					priority: PRICE_LABEL_PRIORITY.prevClose,
					rawY: 30,
				},
				{
					id: "drift",
					label: "偏离",
					price: 95.0,
					valueText: "+1.65",
					color: "#945b12",
					priority: PRICE_LABEL_PRIORITY.drift,
					rawY: 30,
				},
				{
					id: "plan",
					label: "计划",
					price: 95.0,
					valueText: "94.80",
					color: "#2a5478",
					priority: PRICE_LABEL_PRIORITY.plan,
					rawY: 30,
				},
				{
					id: "stop",
					label: "止损",
					price: 95.0,
					valueText: "91.00",
					color: "#b32624",
					priority: PRICE_LABEL_PRIORITY.stop,
					rawY: 30,
				},
			],
			tightPaneHeight,
		);
		expect(resolved.map((r) => r.id)).toEqual(["stop", "plan"]);
		expect(resolved[1]!.top - (resolved[0]!.top + resolved[0]!.height)).toBeGreaterThanOrEqual(4);
	});

	it("keeps the first and last visible price rows connected inside the padded label lane", () => {
		const row = { label: "试算", price: 60, valueText: "60.00", color: "#2a5478", priority: 0 as const };
		const resolved = resolveCollisionPriceLabels(
			[
				{ ...row, id: "first", rawY: 0.5 },
				{ ...row, id: "last", rawY: 319.5 },
			],
			320,
		);
		expect(resolved.map((p) => p.offscreen)).toEqual([null, null]);
		expect(resolved[0]?.top).toBeGreaterThan(0);
		expect(resolved[1]?.centerY).toBeLessThan(319);
	});
	it("marks offscreen labels with ↑/↓ indicators and renders elbow connectors for shifted in-frame labels", () => {
		const resolved = resolveCollisionPriceLabels(
			[
				{ id: "highStop", label: "止损", price: 120, valueText: "120.00", color: "#b32624", priority: 0, rawY: -40 },
				{ id: "lowPlan", label: "计划", price: 70, valueText: "70.00", color: "#2a5478", priority: 1, rawY: 420 },
				{ id: "midA", label: "成本", price: 95, valueText: "95.00", color: "#2a5478", priority: 1, rawY: 160 },
				{ id: "midB", label: "偏离", price: 94.9, valueText: "+0.10", color: "#945b12", priority: 2, rawY: 162 },
			],
			320,
		);
		expect(resolved.find((r) => r.id === "highStop")?.offscreen).toBe("above");
		expect(resolved.find((r) => r.id === "lowPlan")?.offscreen).toBe("below");
		const midA = resolved.find((r) => r.id === "midA")!;
		const midB = resolved.find((r) => r.id === "midB")!;
		expect(Math.abs(midB.centerY - midA.centerY)).toBeGreaterThanOrEqual(26);

		const overlay = new CollisionPriceLabelsOverlay({
			labels: [
				{ id: "stop", label: "止损", price: 91, valueText: "91.00", color: "#b32624", priority: 0 },
				{ id: "plan", label: "计划", price: 91.2, valueText: "91.20", color: "#2a5478", priority: 1, solid: true },
			],
			backgroundColor: "#fcfcfd",
			textColor: "#111318",
			solidTextColor: "#fcfcfd",
		});
		overlay.attached(createAttachParam((p) => (100 - p) * 20));
		overlay.updateAllViews();
		const { target, ctx } = createMockCanvasTarget(800, 320);
		overlay
			.paneViews()[0]
			?.renderer()
			?.draw(target as never);
		expect(ctx.fillText).toHaveBeenCalled();
		expect(ctx.stroke).toHaveBeenCalled();
	});
});

describe("DecisionBracketLiveBarOverlay (ISeriesPrimitive)", () => {
	it("computes brass connector bracket when |measureY - planY| exceeds threshold and renders hollow in-flight bar", () => {
		const geom = computeBracketGeometry({
			planY: 200,
			measureY: 130,
			paneWidth: 800,
			paneHeight: 320,
		});
		expect(geom).not.toBeNull();
		expect(geom?.deltaPx).toBe(70);
		// The marker and the brass stroke must both clear the right-hand plan/PDH label lane.
		expect(geom?.xRight).toBeLessThanOrEqual(800 - 170);
		expect(computeBracketGeometry({ planY: 200, measureY: 130, paneWidth: 195, paneHeight: 320 })).toBeNull();
		expect(computeBracketGeometry({ planY: 200, measureY: 192, paneWidth: 800, paneHeight: 320 })).toBeNull();

		const overlay = new DecisionBracketLiveBarOverlay({
			bracket: {
				planPrice: 94.8,
				measurePrice: 96.8,
				label: "偏离 +2.00",
				color: "#945b12",
				planColor: "#2a5478",
			},
			liveBar: {
				time: 1_760_000_000,
				open: 96.2,
				high: 97.1,
				low: 96.0,
				close: 96.8,
				isComplete: false,
			},
			backgroundColor: "#fcfcfd",
			upColor: "#b93226",
			downColor: "#127053",
		});
		overlay.attached(
			createAttachParam(
				(p) => (100 - p) * 40,
				() => 680,
			),
		);
		overlay.updateAllViews();
		const { target, ctx } = createMockCanvasTarget(800, 320);
		overlay
			.paneViews()[0]
			?.renderer()
			?.draw(target as never);
		expect(ctx.fillRect).toHaveBeenCalled(); // hollow fill with backgroundColor
		expect(ctx.strokeRect).toHaveBeenCalled(); // hollow 1.7px stroke
		expect(ctx.arc).toHaveBeenCalled(); // hollow plan circle ○
		expect(ctx.stroke).toHaveBeenCalled(); // brass bracket
		expect(ctx.fillText).toHaveBeenCalledWith("偏离 +2.00", expect.any(Number), expect.any(Number));
	});
});
