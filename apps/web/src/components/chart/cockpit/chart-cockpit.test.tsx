import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
	type Coordinate,
	createChart,
	createSeriesMarkers,
	type Logical,
	type LogicalRange,
	type MouseEventParams,
	type PaneAttachedParameter,
	type Time,
} from "lightweight-charts";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AsOfWatermark } from "./as-of-watermark";
import { ChartCockpit, type CockpitSeriesSpec } from "./chart-cockpit";
import { ChartLegend } from "./chart-legend";
import { broadcastCrosshairTime, joinRangeGroup } from "./cockpit-link";
import { PriceZones } from "./price-zones";
import { ReferenceLinesOverlay } from "./reference-lines-overlay";
import { RightEndLabels, resolveLabelPositions } from "./right-end-labels";

/**
 * lightweight-charts 依赖 canvas 2D，jsdom 无法承载；这里 mock 引擎，
 * 只断言组件对引擎喂养的数据映射与 DOM 交互合同（外部行为），
 * 不测图表库内部实现。
 */

const hoisted = vi.hoisted(() => ({
	setSeriesMarkers: vi.fn<(markers: unknown[]) => void>(),
}));
const seriesDataCalls: unknown[][] = [];
const setVisibleLogicalRange = vi.fn<(range: LogicalRange) => void>();
const scrollToRealTime = vi.fn<() => void>();
const fitContent = vi.fn<() => void>();
const attachPrimitive = vi.fn<(primitive: object) => void>();
// vi.mock 工厂被提升到 const 声明之前，marker 捕获必须经 vi.hoisted 暴露。
let crosshairHandlers: Array<(param: MouseEventParams<Time>) => void> = [];
let clickHandlers: Array<(param: MouseEventParams<Time>) => void> = [];
let logicalRangeHandlers: Array<(range: LogicalRange | null) => void> = [];
const timeScaleStub = {
	applyOptions: vi.fn(),
	getVisibleLogicalRange: vi.fn<() => LogicalRange | null>(() => ({ from: 0 as Logical, to: 100 as Logical })),
	setVisibleLogicalRange,
	scrollToRealTime,
	coordinateToLogical: vi.fn((x: number) => x as Logical),
	timeToCoordinate: vi.fn<(time: Time) => number | null>(() => 42),
	fitContent,
	subscribeVisibleLogicalRangeChange: vi.fn((handler: (range: LogicalRange | null) => void) => {
		logicalRangeHandlers.push(handler);
	}),
};

// pane 桩持久化：stretch 因子与高度调用要跨内容重填断言（视觉门 V3）。
const paneStubs = [
	{
		attachPrimitive,
		setHeight: vi.fn(),
		setStretchFactor: vi.fn(),
		getHeight: vi.fn(() => 247),
		getStretchFactor: vi.fn(() => 3),
	},
	{
		attachPrimitive,
		setHeight: vi.fn(),
		setStretchFactor: vi.fn(),
		getHeight: vi.fn(() => 84),
		getStretchFactor: vi.fn(() => 1),
	},
	{
		attachPrimitive,
		setHeight: vi.fn(),
		setStretchFactor: vi.fn(),
		getHeight: vi.fn(() => 96),
		getStretchFactor: vi.fn(() => 1),
	},
	{
		attachPrimitive,
		setHeight: vi.fn(),
		setStretchFactor: vi.fn(),
		getHeight: vi.fn(() => 96),
		getStretchFactor: vi.fn(() => 1),
	},
];

const seriesAttachPrimitive = vi.fn<(primitive: object) => void>();
const seriesDetachPrimitive = vi.fn<(primitive: object) => void>();
let activePriceScaleMode = 0;

const chartStub = {
	addSeries: vi.fn((_definition: unknown, _options: unknown, _paneIndex?: number) => {
		return {
			setData: vi.fn((data: unknown[]) => {
				seriesDataCalls.push(data);
			}),
			attachPrimitive: seriesAttachPrimitive,
			detachPrimitive: seriesDetachPrimitive,
			priceToCoordinate: vi.fn((price: number) =>
				activePriceScaleMode === 1 ? 200 - Math.round(Math.log10(Math.max(1, price)) * 30) : 200 - price,
			),
			coordinateToPrice: vi.fn((y: number) => 200 - y),
			remove: vi.fn(),
		};
	}),
	removeSeries: vi.fn(),
	panes: vi.fn(() => paneStubs),
	priceScale: vi.fn(() => ({
		applyOptions: vi.fn((opts?: { readonly mode?: number }) => {
			if (opts?.mode !== undefined) activePriceScaleMode = opts.mode;
		}),
	})),
	subscribeCrosshairMove: vi.fn((handler: (param: MouseEventParams<Time>) => void) => {
		crosshairHandlers.push(handler);
	}),
	subscribeClick: vi.fn((handler: (param: MouseEventParams<Time>) => void) => {
		clickHandlers.push(handler);
	}),
	subscribeVisibleLogicalRangeChange: vi.fn((handler: (range: LogicalRange | null) => void) => {
		logicalRangeHandlers.push(handler);
	}),
	setCrosshairPosition: vi.fn(),
	clearCrosshairPosition: vi.fn(),
	takeScreenshot: vi.fn(() => ({ width: 100, height: 50 })),
	applyOptions: vi.fn(),
	remove: vi.fn(),
	timeScale: vi.fn(() => timeScaleStub),
};

vi.mock("lightweight-charts", async (importOriginal) => {
	const actual = await importOriginal<typeof import("lightweight-charts")>();
	return {
		...actual,
		createChart: vi.fn(() => chartStub),
		createSeriesMarkers: vi.fn(() => ({ setMarkers: hoisted.setSeriesMarkers })),
	};
});

const BARS: CockpitSeriesSpec["bars"] = [
	{ time: 100, close: 10, volume: 100 },
	{ time: 200, close: null, volume: null },
	{ time: 300, close: 12, volume: 120 },
];

const SERIES: CockpitSeriesSpec[] = [{ id: "close", bars: BARS, color: "var(--chart-run-1)" }];

function renderCockpit(overrides: Record<string, unknown> = {}) {
	return render(
		<ChartCockpit
			chartId="spec-close"
			rangeId="spec-range"
			ariaLabel="演示收盘价图表（fixture）"
			series={SERIES}
			identity={{ dataSourceName: "fixture", snapshotId: "snap-full-id" }}
			{...overrides}
		/>,
	);
}

const originalCreateObjectURL = URL.createObjectURL;
const originalRevokeObjectURL = URL.revokeObjectURL;

beforeEach(() => {
	vi.clearAllMocks();
	activePriceScaleMode = 0;
	crosshairHandlers = [];
	clickHandlers = [];
	logicalRangeHandlers = [];
	seriesDataCalls.length = 0;
	URL.createObjectURL = vi.fn(() => "blob:mock");
	URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
	cleanup();
	URL.createObjectURL = originalCreateObjectURL;
	URL.revokeObjectURL = originalRevokeObjectURL;
});

describe("ChartCockpit DOM 合同", () => {
	it("exposes chart interaction contract attributes and focusability", () => {
		renderCockpit();
		const host = screen.getByLabelText("演示收盘价图表（fixture）");
		expect(host).toHaveAttribute("data-chart-interaction-contract", "spec-close");
		expect(host).toHaveAttribute("data-chart-affordances", "crosshair tooltip zoom-pan linked-time-range");
		expect(host).toHaveAttribute("data-chart-linked-time-range", "spec-range");
		expect(host).toHaveAttribute("tabindex", "0");
	});

	it("restores the actual logical window and non-final candle only when the visit closes", () => {
		const onViewClose = vi.fn();
		const first = renderCockpit({ onViewClose });
		const range = { from: -12.52 as Logical, to: 2.31 as Logical };
		act(() => {
			for (const listener of logicalRangeHandlers) listener(range);
			for (const listener of clickHandlers)
				listener({ time: 100 as Time, point: { x: 20, y: 10 } } as MouseEventParams<Time>);
		});
		expect(onViewClose).not.toHaveBeenCalled();
		first.unmount();
		expect(onViewClose).toHaveBeenCalledWith(expect.objectContaining({ range, pinnedTime: 100 }));
		const initialView = onViewClose.mock.calls[0]?.[0];
		const restored = renderCockpit({ initialView });
		expect(setVisibleLogicalRange).toHaveBeenLastCalledWith(range);
		expect(screen.getByRole("img")).toHaveAttribute("data-chart-pinned-time", "100");
		restored.unmount();
		setVisibleLogicalRange.mockClear();
		renderCockpit({ initialView, series: [{ ...SERIES[0], bars: BARS.slice(1) }] });
		expect(screen.getByRole("img")).not.toHaveAttribute("data-chart-pinned-time");
		expect(screen.getByRole("status")).toHaveTextContent(/原.*钉.*失效/);
		expect(setVisibleLogicalRange).not.toHaveBeenCalled();
	});

	it("keeps the initial fit through a same-frame refresh without replacing a later zoom", async () => {
		const chart = () => (
			<ChartCockpit
				chartId="spec-close"
				rangeId="spec-range"
				ariaLabel="首帧"
				identity={{ dataSourceName: "fixture", snapshotId: "snap-full-id" }}
				series={[...SERIES]}
			/>
		);
		const view = render(chart());
		expect(fitContent).toHaveBeenCalled();
		fitContent.mockClear();
		view.rerender(chart());
		expect(fitContent).toHaveBeenCalled();
		await act(() => new Promise<void>((resolve) => window.requestAnimationFrame(() => resolve())));
		const zoomed = { from: -3 as Logical, to: 1 as Logical };
		timeScaleStub.getVisibleLogicalRange.mockReturnValueOnce(zoomed);
		view.rerender(chart());
		expect(setVisibleLogicalRange).toHaveBeenLastCalledWith(zoomed);
	});

	it("keeps the saved window through a same-frame series refresh, then follows user zoom", async () => {
		const range = { from: -12.52 as Logical, to: 2.31 as Logical };
		const initialView = { seriesDatasetKey: "spec-close|close:3:100:300", range, pinnedTime: 100 };
		const chart = () => (
			<ChartCockpit
				chartId="spec-close"
				rangeId="spec-range"
				ariaLabel="演示收盘价图表（fixture）"
				series={[...SERIES]}
				identity={{ dataSourceName: "fixture", snapshotId: "snap-full-id" }}
				initialView={initialView}
			/>
		);
		const view = render(chart());
		expect(createChart).toHaveBeenLastCalledWith(
			expect.anything(),
			expect.objectContaining({ timeScale: expect.objectContaining({ lockVisibleTimeRangeOnResize: true }) }),
		);
		// The chart reports the default window until the first animation frame.
		view.rerender(chart());
		expect(setVisibleLogicalRange).toHaveBeenLastCalledWith(range);
		await act(() => new Promise<void>((resolve) => window.requestAnimationFrame(() => resolve())));
		const zoomed = { from: -3 as Logical, to: 1 as Logical };
		timeScaleStub.getVisibleLogicalRange.mockReturnValueOnce(zoomed);
		view.rerender(chart());
		expect(setVisibleLogicalRange).toHaveBeenLastCalledWith(zoomed);
	});

	it("does not pin a live or missing primary candle even when the comparison has a close", () => {
		renderCockpit({
			onViewClose: vi.fn(),
			series: [
				{ ...SERIES[0], kind: "candle", bars: [...BARS, { time: 400, close: 14, volume: 0, isComplete: false }] },
			],
			comparisonSeries: [{ ...SERIES[0], id: "other", bars: [{ time: 200, close: 11, volume: 0 }] }],
			comparisonActive: true,
		});
		const host = screen.getByRole("img");
		fireEvent.keyDown(host, { key: "Enter" });
		expect(host).not.toHaveAttribute("data-chart-pinned-time");
		act(() => {
			for (const listener of clickHandlers)
				listener({ time: 200 as Time, point: { x: 20, y: 10 } } as MouseEventParams<Time>);
		});
		expect(host).not.toHaveAttribute("data-chart-pinned-time");
	});

	it.each(["Enter", "click"])("rejects a forming minute candle via %s even without a saved view", (action) => {
		const onPinTimeChange = vi.fn();
		const ten = Date.parse("2026-12-15T10:00:00+08:00") / 1000;
		const next = ten + 15 * 60;
		const chart = (close: number, isComplete: boolean) => (
			<ChartCockpit
				chartId="minutes"
				rangeId="minutes"
				ariaLabel="15 分钟"
				timeVisible
				identity={{ dataSourceName: "fixture" }}
				series={[
					{
						...SERIES[0]!,
						kind: "candle",
						bars: [
							{ time: ten, close: 96, volume: 100, isComplete: true },
							{ time: next, close, volume: 150, isComplete },
						],
					},
				]}
				onPinTimeChange={onPinTimeChange}
			/>
		);
		const view = render(chart(96.37, false));
		const host = screen.getByRole("img");
		const pin = (time: number) => {
			act(() => {
				for (const handler of action === "click" ? clickHandlers : crosshairHandlers)
					handler({ time: time as Time, point: { x: 10 as Coordinate, y: 10 as Coordinate }, seriesData: new Map() });
			});
			if (action === "Enter") fireEvent.keyDown(host, { key: "Enter" });
		};
		pin(next);
		expect(onPinTimeChange).not.toHaveBeenCalled();
		expect(host).not.toHaveAttribute("data-chart-pinned-time");
		pin(ten);
		expect(onPinTimeChange).toHaveBeenLastCalledWith(ten);
		expect(screen.queryByTestId("chart-anchor-delta-minutes")).toBeNull();
		view.rerender(chart(98.88, false));
		expect(screen.queryByTestId("chart-anchor-delta-minutes")).toBeNull();
		pin(next);
		expect(onPinTimeChange).toHaveBeenCalledTimes(1);
		expect(host).toHaveAttribute("data-chart-pinned-time", String(ten));
		view.rerender(chart(96.45, true));
		if (action === "click") expect(screen.getByTestId("chart-anchor-delta-minutes")).toHaveTextContent("+0.47%");
		pin(next);
		expect(onPinTimeChange).toHaveBeenLastCalledWith(next);
		expect(host).toHaveAttribute("data-chart-pinned-time", String(next));
	});

	it("still pins a comparison run when the first run has no bars", () => {
		renderCockpit({
			series: [
				{ ...SERIES[0]!, bars: [] },
				{ ...SERIES[0]!, id: "other" },
			],
		});
		const host = screen.getByRole("img");
		fireEvent.keyDown(host, { key: "Enter" });
		expect(host).toHaveAttribute("data-chart-pinned-time", "300");
	});

	it("does not present a linked chart's pin on an unfinished candle", () => {
		renderCockpit({
			series: [{ ...SERIES[0]!, kind: "candle", bars: [{ time: 100, close: 98.88, volume: 120, isComplete: false }] }],
			pinnedTime: 100,
		});
		expect(screen.getByRole("img")).not.toHaveAttribute("data-chart-pinned-time");
		expect(screen.getByTestId("chart-data-window-spec-close")).toHaveTextContent("未完柱");
	});

	it("maps an intraday cutoff to the nearest plotted coordinate", () => {
		const timeToIndex = vi.fn(() => 1);
		const logicalToCoordinate = vi.fn(() => 42);
		const watermark = new AsOfWatermark({
			time: 250 as Time,
			label: "exact cutoff 250",
			lineColor: "red",
			labelColor: "white",
		});
		watermark.attached({
			chart: {
				timeScale: () => ({
					timeToCoordinate: () => null,
					timeToIndex,
					logicalToCoordinate,
				}),
			},
			requestUpdate: vi.fn(),
		} as unknown as PaneAttachedParameter<Time>);
		watermark.updateAllViews();
		expect(timeToIndex).toHaveBeenCalledWith(250, true);
		expect(logicalToCoordinate).toHaveBeenCalledWith(1);
		expect(watermark.paneViews()[0]?.renderer()).not.toBeNull();
	});

	it("suppresses the observation-age badge when as_of is a decision clock", () => {
		const staleCutoff = { time: Date.UTC(2020, 0, 1) / 1000, label: "行情决策" };
		renderCockpit({ asOf: staleCutoff });
		expect(document.querySelector("[data-testid=stale-indicator]")).not.toBeNull();
		cleanup();
		renderCockpit({ asOf: staleCutoff, asOfIsDecisionClock: true });
		expect(screen.getByText(/业务钟 2020-01-01/).parentElement).toContainElement(screen.getByText("键盘与鼠标"));
		expect(document.querySelector("[data-testid=stale-indicator]")).toBeNull();
	});

	it("keeps an out-of-range cutoff at the chart edge without snapping to a candle", () => {
		const timeToIndex = vi.fn();
		const watermark = new AsOfWatermark({
			// 2026-03-27T18:00Z, past the plotted range ending at 200
			time: 1_778_810_400 as Time,
			label: "cutoff past data",
			lineColor: "red",
			labelColor: "white",
		});
		watermark.attached({
			chart: {
				timeScale: () => ({
					timeToCoordinate: () => null,
					timeToIndex,
					logicalToCoordinate: vi.fn(() => 42),
					getVisibleRange: () => ({ from: 100 as Time, to: 200 as Time }),
				}),
			},
			requestUpdate: vi.fn(),
		} as unknown as PaneAttachedParameter<Time>);
		watermark.updateAllViews();
		expect(timeToIndex).not.toHaveBeenCalled();
		const renderer = watermark.paneViews()[0]?.renderer();
		expect(renderer).not.toBeNull();
		let drawnX = -1;
		renderer?.draw({
			useMediaCoordinateSpace: (
				cb: (scope: { context: CanvasRenderingContext2D; mediaSize: { width: number; height: number } }) => void,
			) => {
				const ctx = {
					save: vi.fn(),
					restore: vi.fn(),
					strokeStyle: "",
					lineWidth: 0,
					setLineDash: vi.fn(),
					beginPath: vi.fn(),
					moveTo: vi.fn((x: number) => {
						drawnX = x;
					}),
					lineTo: vi.fn(),
					stroke: vi.fn(),
					font: "",
					measureText: vi.fn(() => ({ width: 10 })),
					fillStyle: "",
					fillText: vi.fn(),
				};
				cb({
					context: ctx as unknown as CanvasRenderingContext2D,
					mediaSize: { width: 300, height: 120 },
				});
			},
		} as never);
		expect(drawnX).toBe(299);
	});

	it("keeps a next-session Shanghai cutoff at the edge despite sharing the UTC day", () => {
		const timeToIndex = vi.fn();
		// Visible range ends at UTC day 20000 +100s; the cutoff sits at
		// 17:00 UTC of the same day, which is already the next session day
		// in Asia/Shanghai (01:00). UTC-day comparison would snap it onto
		// the last candle; the session-day comparison keeps it at the edge.
		const day = 86_400 * 20_000;
		const watermark = new AsOfWatermark({
			time: (day + 61_200) as Time,
			label: "shanghai next-day cutoff",
			lineColor: "red",
			labelColor: "white",
		});
		watermark.attached({
			chart: {
				timeScale: () => ({
					timeToCoordinate: () => null,
					timeToIndex,
					logicalToCoordinate: vi.fn(() => 42),
					getVisibleRange: () => ({ from: (day - 86_400) as Time, to: (day + 100) as Time }),
				}),
			},
			requestUpdate: vi.fn(),
		} as unknown as PaneAttachedParameter<Time>);
		watermark.updateAllViews();
		expect(timeToIndex).not.toHaveBeenCalled();
		const renderer = watermark.paneViews()[0]?.renderer();
		expect(renderer).not.toBeNull();
		let drawnX = -1;
		renderer?.draw({
			useMediaCoordinateSpace: (
				cb: (scope: { context: CanvasRenderingContext2D; mediaSize: { width: number; height: number } }) => void,
			) => {
				const ctx = {
					save: vi.fn(),
					restore: vi.fn(),
					strokeStyle: "",
					lineWidth: 0,
					setLineDash: vi.fn(),
					beginPath: vi.fn(),
					moveTo: vi.fn((x: number) => {
						drawnX = x;
					}),
					lineTo: vi.fn(),
					stroke: vi.fn(),
					font: "",
					measureText: vi.fn(() => ({ width: 10 })),
					fillStyle: "",
					fillText: vi.fn(),
				};
				cb({
					context: ctx as unknown as CanvasRenderingContext2D,
					mediaSize: { width: 300, height: 120 },
				});
			},
		} as never);
		expect(drawnX).toBe(299);
	});

	it("marks the as_of watermark on the host element", () => {
		renderCockpit({ asOf: { time: 250 } });
		expect(screen.getByLabelText("演示收盘价图表（fixture）")).toHaveAttribute("data-chart-as-of", "250");
	});

	it("attaches the as_of watermark primitive to the price pane", () => {
		renderCockpit({ asOf: { time: 250 } });
		expect(attachPrimitive).toHaveBeenCalled();
	});
});

describe("ChartCockpit 数据映射", () => {
	it("keeps the first intraday decision window when a plan switch changes the price axis width", () => {
		renderCockpit({ decisionMargin: true, timeVisible: true });
		const scale = vi.mocked(createChart).mock.calls.at(-1)?.[1]?.timeScale;
		expect(scale?.lockVisibleTimeRangeOnResize).toBe(true);
		expect(scale?.rightOffset).toBe(20);
	});

	it("reserves space for daily plan labels in pixels without resetting the user's time window", () => {
		renderCockpit({ decisionMargin: true, timeVisible: false });
		const scale = vi.mocked(createChart).mock.calls.at(-1)?.[1]?.timeScale;
		expect(scale?.fixLeftEdge).not.toBe(true);
		expect(scale?.rightOffsetPixels).toBeGreaterThanOrEqual(170);
		expect(scale?.rightOffset).toBeUndefined();
		expect(timeScaleStub.applyOptions).not.toHaveBeenCalled();
	});

	it("feeds the engine whitespace points at missing closes so gaps are not interpolated", () => {
		renderCockpit();
		const flat = seriesDataCalls.flat();
		expect(flat).toContainEqual({ time: 200 });
		expect(flat).toContainEqual({ time: 100, value: 10 });
		expect(flat).toContainEqual({ time: 300, value: 12 });
	});

	it("splits internal null gaps into separate non-null LineSeries runs plus whitespace anchor so LWC 5.x does not bridge gaps", () => {
		renderCockpit();
		// Anchor whitespace timeline + [t100] run + [t300] run = 3 series; no single run contains both t100 and t300
		expect(chartStub.addSeries).toHaveBeenCalledTimes(3);
		const dataRunsWithValues = seriesDataCalls.filter((pts) =>
			pts.some((p) => typeof p === "object" && p !== null && "value" in p),
		);
		expect(dataRunsWithValues).toEqual([[{ time: 100, value: 10 }], [{ time: 300, value: 12 }]]);
	});

	it("splits freshness-faded series into one engine series per bucket run", () => {
		// ages at nowMs=400s：t100→300s（stale 边界）、t200/t300→aging（连续无缺失）
		renderCockpit({
			freshnessFade: true,
			nowMs: 400 * 1000,
			series: [
				{
					id: "close",
					bars: [
						{ time: 100, close: 10, volume: 1_000 },
						{ time: 200, close: 11, volume: 1_100 },
						{ time: 300, close: 12, volume: 1_200 },
					],
					color: "var(--chart-series-up)",
				},
			],
		});
		expect(chartStub.addSeries).toHaveBeenCalledTimes(2);
		// 第二段（aging）以前段最后一点为连接点，折线不断开。
		expect(seriesDataCalls[1]).toEqual([
			{ time: 100, value: 10 },
			{ time: 200, value: 11 },
			{ time: 300, value: 12 },
		]);
	});

	it("renders each freshness run at its bucket alpha from the token ramp", () => {
		// ages at nowMs=1h：全部 expired（0.25）；base 色走 Mist :root fallback 涨色 → #b93226
		renderCockpit({
			freshnessFade: true,
			nowMs: 3_600 * 1000,
			series: [{ id: "close", bars: BARS, color: "var(--chart-series-up)" }],
		});
		expect(chartStub.addSeries).toHaveBeenCalledWith(
			expect.anything(),
			expect.objectContaining({ color: "rgba(185, 50, 38, 0.25)" }),
			0,
		);
	});

	it("renders overlays on pane 0 and sub-panes after the volume pane", () => {
		renderCockpit({
			series: [{ id: "close", kind: "candle", bars: BARS, color: "var(--chart-series-up)" }],
			showVolumePane: true,
			overlays: [
				{
					id: "ma_5",
					color: "var(--chart-run-1)",
					points: [
						{ time: 100, close: 10, volume: null },
						{ time: 200, close: null, volume: null },
					],
				},
			],
			subPanes: [
				{
					id: "rsi",
					label: "RSI(14)",
					series: [
						{
							id: "rsi",
							color: "var(--chart-run-4)",
							points: [
								{ time: 100, close: 55, volume: null },
								{ time: 200, close: null, volume: null },
							],
						},
					],
				},
				{
					id: "macd",
					label: "MACD(12,26,9)",
					series: [
						{
							id: "macd_histogram",
							color: "var(--chart-series-neutral)",
							kind: "histogram",
							points: [{ time: 100, close: 0.4, volume: null }],
						},
					],
				},
			],
		});
		// 主蜡烛(1) + overlay(1) + 量(1) + RSI 线(1) + MACD 柱(1) = 5 个引擎序列
		expect(chartStub.addSeries).toHaveBeenCalledTimes(5);
		const paneIndexes = chartStub.addSeries.mock.calls.map((call) => call[2]);
		expect(paneIndexes).toEqual([0, 0, 1, 2, 3]);
		expect(screen.getByLabelText("演示收盘价图表（fixture）")).toHaveAttribute("data-chart-panes", "4");
	});

	it("pane 比例经 stretch 因子声明且内容重填后仍成立：主图占主导、量图约 1/4（视觉门 V3）", () => {
		const view = renderCockpit({ showVolumePane: true });
		expect(paneStubs[0]!.setStretchFactor).toHaveBeenCalledWith(3);
		expect(paneStubs[1]!.setStretchFactor).toHaveBeenCalledWith(1);
		// 像素 setHeight 已被 stretch 取代：重填时新 pane 高度未布局（0），
		// 像素换算会除零退化成「量图吸走全部剩余高度」。
		expect(paneStubs[0]!.setHeight).not.toHaveBeenCalled();
		expect(paneStubs[1]!.setHeight).not.toHaveBeenCalled();
		// 内容重填（数据变化重建序列/pane）：主图比例必须再次显式声明。
		view.rerender(
			<ChartCockpit
				chartId="spec-close"
				rangeId="spec-range"
				ariaLabel="演示收盘价图表（fixture）"
				showVolumePane
				series={[{ ...SERIES[0]!, bars: [...BARS, { time: 400, close: 13, volume: 130 }] }]}
				identity={{ dataSourceName: "fixture", snapshotId: "snap-full-id" }}
			/>,
		);
		expect(paneStubs[0]!.setStretchFactor).toHaveBeenLastCalledWith(3);
		expect(paneStubs[1]!.setStretchFactor).toHaveBeenLastCalledWith(1);
	});

	it("主图叠加线在图例有身份标签与读数（视觉门 V4：净值线不再只能靠颜色猜）", () => {
		renderCockpit({
			overlays: [
				{
					id: "etf-nav",
					label: "净值",
					color: "var(--chart-combo-manual)",
					format: (value: number) => value.toFixed(4),
					points: [
						{ time: 100, close: 3.8765, volume: null },
						{ time: 300, close: 3.9, volume: null },
					],
				},
			],
		});
		expect(screen.getByText("净值")).toBeInTheDocument();
		const readout = screen.getByTestId("chart-readout-spec-close-etf-nav");
		// 初始读数锚最晚非空点（time 300）→ 净值 3.9000（4 位小数格式）。
		expect(readout).toHaveTextContent("3.9000");
	});

	it("renders candle specs through the candle series with market up/down colors", () => {
		renderCockpit({
			series: [
				{
					id: "daily",
					kind: "candle",
					color: "var(--chart-combo-model)",
					bars: [
						{ time: 100, open: 10, high: 11, low: 9, close: 10.5, volume: 100 },
						{ time: 200, close: null, volume: null },
					],
				},
			],
		});
		expect(chartStub.addSeries).toHaveBeenCalledWith(
			expect.anything(),
			expect.objectContaining({ upColor: "#b93226", downColor: "#127053" }),
			0,
		);
		expect(seriesDataCalls[0]).toEqual([{ time: 100, open: 10, high: 11, low: 9, close: 10.5 }, { time: 200 }]);
	});
});

describe("ChartCockpit 键盘操作", () => {
	it("anchors readout and End navigation on any populated series when the first is empty", async () => {
		// 多 run 叠加：首个 run 合法空 bars（404），锚点须来自其余序列
		renderCockpit({
			series: [
				{ id: "empty-run", bars: [], color: "var(--chart-run-1)" },
				{
					id: "filled-run",
					color: "var(--chart-run-2)",
					bars: [
						{ time: 100, close: 1, volume: null },
						{ time: 200, close: 1.1, volume: null },
						{ time: 300, close: 1.2, volume: null },
						{ time: 400, close: 1.3, volume: null },
						{ time: 500, close: 1.4, volume: null },
					],
				},
			],
		});
		// 初始读数锚定最晚非空点（第二个序列的 500），不再因首序列为空而恒为 —
		expect(screen.getByTestId("chart-readout-spec-close-filled-run").textContent).toMatch(/\d/u);
		const user = userEvent.setup();
		const host = screen.getByLabelText("演示收盘价图表（fixture）");
		await user.click(host);
		await user.keyboard("{End}");
		// End 由引擎滚动到并集时间轴右端，首序列空 bars 不再让导航失锚
		expect(scrollToRealTime).toHaveBeenCalled();
	});

	it("pans with arrows, zooms with +/-, jumps to the tail with End, resets on dblclick", async () => {
		renderCockpit();
		const user = userEvent.setup();
		const host = screen.getByLabelText("演示收盘价图表（fixture）");
		await user.click(host);
		// 引擎 stub 的可见区间恒为 {0,100}，断言各按键基于该区间的计算结果。
		await user.keyboard("{ArrowRight}");
		expect(setVisibleLogicalRange).toHaveBeenLastCalledWith({ from: 10, to: 110 });
		await user.keyboard("{Shift>}{ArrowLeft}{/Shift}");
		expect(setVisibleLogicalRange).toHaveBeenLastCalledWith({ from: -25, to: 75 });
		await user.keyboard("{ArrowUp}");
		expect(setVisibleLogicalRange).toHaveBeenLastCalledWith({ from: -10, to: 90 });
		await user.keyboard("+");
		expect(setVisibleLogicalRange).toHaveBeenLastCalledWith({ from: 10, to: 90 });
		await user.keyboard("-");
		expect(setVisibleLogicalRange).toHaveBeenLastCalledWith({ from: -12.5, to: 112.5 });
		await user.keyboard("{End}");
		// End 走引擎 real-time 滚动：多序列并集时间轴的右端只有引擎知道
		expect(scrollToRealTime).toHaveBeenCalled();
		await user.keyboard("{Home}");
		expect(setVisibleLogicalRange).toHaveBeenLastCalledWith({ from: -1, to: 99 });
		await user.dblClick(host);
		expect(fitContent).toHaveBeenCalled();
	});

	it("zooms to a shift-drag box selection and ignores tiny selections", () => {
		renderCockpit();
		const host = screen.getByLabelText("演示收盘价图表（fixture）");
		fireEvent.mouseDown(host, { shiftKey: true, button: 0, clientX: 10, clientY: 5 });
		fireEvent.mouseMove(host, { clientX: 60, clientY: 5 });
		expect(screen.getByTestId("chart-selection-spec-close")).toBeInTheDocument();
		fireEvent.mouseUp(host, { clientX: 60, clientY: 5 });
		expect(screen.queryByTestId("chart-selection-spec-close")).not.toBeInTheDocument();
		expect(setVisibleLogicalRange).toHaveBeenLastCalledWith({ from: 10, to: 60 });

		fireEvent.mouseDown(host, { shiftKey: true, button: 0, clientX: 10, clientY: 5 });
		fireEvent.mouseUp(host, { clientX: 14, clientY: 5 });
		expect(setVisibleLogicalRange).toHaveBeenCalledTimes(1);
	});
});

describe("ChartCockpit 缺口标注", () => {
	it("labels the first missing range in the header", () => {
		renderCockpit();
		const chip = screen.getByTestId("chart-gaps-spec-close");
		expect(chip.textContent).toContain("缺口");
		expect(chip.textContent).toContain("1970-01-01 08:03");
	});
});

describe("ChartCockpit 读数口径与副图图例", () => {
	it("labels the cursor date before comparison values while another date is pinned", () => {
		const pinned = Date.UTC(2026, 4, 11) / 1000;
		const hover = Date.UTC(2026, 3, 15) / 1000;
		renderCockpit({
			pinnedTime: pinned,
			series: [
				{
					...SERIES[0]!,
					bars: [
						{ time: hover, close: 100, volume: null },
						{ time: pinned, close: 105, volume: null },
					],
				},
			],
		});
		act(() => {
			for (const handler of crosshairHandlers)
				handler({ time: hover as Time, point: { x: 10 as Coordinate, y: 10 as Coordinate }, seriesData: new Map() });
		});
		const legend = screen.getByTestId("chart-pinned-badge-spec-close").parentElement;
		expect(legend).toHaveTextContent(/已钉柱 2026-05-11.*光标 2026-04-15.*100/);
		act(() => {
			for (const handler of crosshairHandlers) handler({ seriesData: new Map() });
		});
		expect(legend).not.toHaveTextContent("光标");
		expect(legend).toHaveTextContent(/已钉柱 2026-05-11.*105/);
	});

	it("keeps end-labelled series readouts together and the first time tick inside the chart", () => {
		renderCockpit({ showRightEndLabels: true });
		const scale = vi.mocked(createChart).mock.calls.at(-1)?.[1]?.timeScale;
		expect(scale?.fixLeftEdge).toBe(true);
		expect(screen.getByTestId("chart-scale-mode-spec-close").parentElement?.parentElement).toHaveClass("flex-wrap");
	});

	it("formats main-series readout through the per-series formatter", () => {
		renderCockpit({
			series: [{ ...SERIES[0]!, id: "nav", format: (value: number) => value.toFixed(4) }],
		});
		// 默认读数锚定最后一个非空点（t=300, close=12）
		expect(screen.getByTestId("chart-readout-spec-close-nav").textContent).toBe("12.0000");
	});

	it("renders sub-pane readout chips with labels and formatters, gaps as —", () => {
		renderCockpit({
			subPanes: [
				{
					id: "excess",
					label: "超额收益",
					series: [
						{
							id: "excess",
							label: "超额",
							color: "var(--chart-run-2)",
							format: (value: number) => `${value > 0 ? "+" : ""}${(value * 100).toFixed(2)}%`,
							points: [
								{ time: 100, close: 0.012, volume: null },
								{ time: 200, close: null, volume: null },
								{ time: 300, close: -0.005, volume: null },
							],
						},
					],
				},
			],
		});
		// 默认读数锚定主序列最后非空点 t=300 → 副图同时点取值
		expect(screen.getByTestId("chart-readout-spec-close-excess").textContent).toBe("-0.50%");
		expect(screen.getByText("超额")).toBeInTheDocument();
	});

	it("keeps the readout index O(1): crosshair moves resolve values without rescanning", () => {
		renderCockpit({
			subPanes: [
				{
					id: "dd",
					label: "回撤",
					series: [
						{
							id: "dd",
							color: "var(--chart-series-down)",
							points: [
								{ time: 100, close: -1, volume: null },
								{ time: 300, close: -3, volume: null },
							],
						},
					],
				},
			],
		});
		act(() => {
			for (const handler of crosshairHandlers) {
				handler({
					time: 300 as Time,
					point: { x: 10 as Coordinate, y: 10 as Coordinate },
					seriesData: new Map(),
				});
			}
		});
		expect(screen.getByTestId("chart-readout-spec-close-dd").textContent).toBe("-3");
		act(() => {
			for (const handler of crosshairHandlers) {
				handler({ seriesData: new Map() });
			}
		});
		// 离开图表后回落到最后非空点读数
		expect(screen.getByTestId("chart-readout-spec-close-dd").textContent).toBe("-3");
	});
});

describe("ChartCockpit 主图区间底色", () => {
	it("attaches the bands primitive and feeds resolved token ranges", () => {
		renderCockpit({
			bands: [{ id: "dd-1", from: 100, to: 300, color: "var(--chart-series-down)" }],
		});
		// 主图 pane 挂载水位线 + 底色 + 选区窗带 + 价格区间 + 右端直标 + 钉住日竖线六个 primitive
		expect(attachPrimitive).toHaveBeenCalledTimes(6);
	});
});

describe("ChartCockpit W4 升级（Data Window / 钉住日 / lineStyle / PriceZones / TradingView 署名）", () => {
	it("wraps weekly ranges with a pin, separates cursor values from the pinned day, and shows TradingView attribution", () => {
		const onPinTimeChange = vi.fn();
		const t1 = Date.UTC(2026, 9, 15) / 1000;
		const t2 = Date.UTC(2026, 9, 16) / 1000;
		renderCockpit({
			series: [
				{
					id: "candle",
					kind: "candle",
					color: "var(--chart-run-1)",
					bars: [
						{
							time: t1,
							open: 100,
							high: 105,
							low: 99,
							close: 104,
							volume: 1000,
							amount: 250_000_000,
							relativeVolume: 1.45,
							mainNetInflow: 15_000_000,
						},
						{
							time: t2,
							firstTradeDate: "2026-10-12",
							lastTradeDate: "2026-10-16",
							open: 104,
							high: 110,
							low: 103,
							close: 109.2,
							volume: 1500,
							amount: 320_000_000,
							relativeVolume: 1.8,
							mainNetInflow: -8_500_000,
						},
					],
				},
			],
			overlays: [
				{
					id: "band",
					isBand: true,
					color: "var(--chart-run-1)",
					points: [
						{ time: t1, close: 105, volume: null },
						{ time: t2, close: 111, volume: null },
					],
				},
			],
			onPinTimeChange,
		});

		const dataWindow = screen.getByTestId("chart-data-window-spec-close");
		expect(dataWindow).toHaveTextContent("2026-10-16");
		expect(dataWindow).toHaveTextContent("O 104.00");
		expect(dataWindow).toHaveTextContent("C 109.20");
		expect(dataWindow).toHaveTextContent("+5.00%");
		expect(dataWindow).toHaveTextContent("额 3.20亿");
		expect(dataWindow).toHaveTextContent("量比 1.80x");
		expect(dataWindow.parentElement).toHaveClass("flex-wrap");
		expect(dataWindow).toHaveTextContent("主力 −850.0万");

		// Click t1 to pin it
		act(() => {
			for (const handler of clickHandlers) {
				handler({ time: t1 as Time, point: { x: 10, y: 10 } } as MouseEventParams<Time>);
			}
		});
		expect(onPinTimeChange).toHaveBeenCalledWith(t1);
		expect(screen.getByTestId("chart-data-window-spec-close")).toHaveTextContent("已钉柱 2026-10-15");

		const bands = screen.getByText(/2026-10-15 .*· 已钉住/).parentElement;
		expect(bands).toHaveTextContent("105");
		// Hover t2 previews t2, leaving crosshair reverts to pinned t1 (NOT latest bar!)
		act(() => {
			for (const handler of crosshairHandlers) {
				handler({ time: t2 as Time, point: { x: 20, y: 20 } } as unknown as MouseEventParams<Time>);
			}
		});
		expect(dataWindow).toHaveTextContent("光标 2026-10-16");
		expect(screen.getByTestId("chart-period-spec-close")).toHaveTextContent("区间 2026-10-12 → 2026-10-16");
		expect(dataWindow.parentElement).toHaveClass("flex-wrap");

		expect(bands).toHaveTextContent(/2026-10-16 .*· 悬停预览/);
		expect(bands).toHaveTextContent("111");
		act(() => {
			for (const handler of crosshairHandlers) {
				handler({ time: undefined, point: undefined } as unknown as MouseEventParams<Time>);
			}
		});
		expect(screen.getByTestId("chart-data-window-spec-close")).toHaveTextContent("2026-10-15");

		expect(bands).toHaveTextContent(/2026-10-15 .*· 已钉住/);
		expect(bands).toHaveTextContent("105");
		// Unpin via inline data-window unpin button (covers inline CockpitCandleDataWindow onUnpin callback)
		fireEvent.click(screen.getByTestId("chart-unpin-spec-close"));
		expect(onPinTimeChange).toHaveBeenLastCalledWith(null);

		// Re-pin t1 and unpin via Escape key on chart host
		act(() => {
			for (const handler of clickHandlers) {
				handler({ time: t1 as Time, point: { x: 10, y: 10 } } as MouseEventParams<Time>);
			}
		});
		const host = screen.getByLabelText("演示收盘价图表（fixture）");
		fireEvent.keyDown(host, { key: "Escape", repeat: true });
		expect(onPinTimeChange).toHaveBeenLastCalledWith(t1);
		fireEvent.keyDown(host, { key: "Escape" });
		expect(onPinTimeChange).toHaveBeenLastCalledWith(null);

		// Pin via Enter key on chart host
		fireEvent.keyDown(host, { key: "Enter" });
		expect(onPinTimeChange).toHaveBeenLastCalledWith(t2);

		// TradingView Apache 2.0 attribution footer
		const attribution = screen.getByTestId("chart-tv-attribution-spec-close");
		expect(attribution).toHaveAttribute("href", "https://www.tradingview.com/");
		expect(attribution).toHaveTextContent("TradingView Lightweight Charts");
	});

	it("passes lineStyle to LineSeries and ChartLegend and renders PriceZones primitive", () => {
		renderCockpit({
			series: [
				{ id: "dashed-series", bars: BARS, color: "var(--chart-run-1)", lineStyle: "dashed" },
				{ id: "dotted-series", bars: BARS, color: "var(--chart-run-2)", lineStyle: "dotted" },
			],
			overlays: [{ id: "ma20", points: BARS, color: "var(--chart-run-3)", lineStyle: "dashed" }],
			priceZones: [
				{
					id: "support",
					from: 100,
					to: 300,
					lowPrice: 9.5,
					highPrice: 10.5,
					color: "var(--brand-accent)",
					label: "支撑带",
				},
			],
		});

		const lineCalls = chartStub.addSeries.mock.calls.map((call) => call[1] as { lineStyle?: number });
		expect(lineCalls.some((opts) => opts?.lineStyle === 2)).toBe(true); // LineStyle.Dashed
		expect(lineCalls.some((opts) => opts?.lineStyle === 1)).toBe(true); // LineStyle.Dotted

		// Verify PriceZones coordinate math & canvas drawing
		const ctx = {
			save: vi.fn(),
			restore: vi.fn(),
			fillRect: vi.fn(),
			strokeRect: vi.fn(),
			fillText: vi.fn(),
			fillStyle: "",
			strokeStyle: "",
			lineWidth: 1,
			font: "",
		};
		const zones = new PriceZones({
			zones: [
				{
					from: 100,
					to: 300,
					lowPrice: 9.5,
					highPrice: 10.5,
					fill: "rgba(0,0,0,0.1)",
					borderColor: "#123456",
					label: "支撑带",
				},
			],
			priceToCoordinate: (price) => (price === 10.5 ? (20 as Coordinate) : (60 as Coordinate)),
		});
		zones.attached({
			chart: chartStub as unknown as PaneAttachedParameter<Time>["chart"],
			requestUpdate: vi.fn(),
		} as PaneAttachedParameter<Time>);
		zones.updateAllViews();
		const renderer = zones.paneViews()[0]?.renderer();
		expect(renderer).not.toBeNull();
		renderer?.draw({
			useMediaCoordinateSpace: (
				cb: (scope: { context: typeof ctx; mediaSize: { width: number; height: number } }) => void,
			) => cb({ context: ctx, mediaSize: { width: 200, height: 100 } }),
		} as unknown as Parameters<NonNullable<typeof renderer>["draw"]>[0]);
		expect(ctx.fillRect).toHaveBeenCalled();
		expect(ctx.strokeRect).toHaveBeenCalled();
		expect(ctx.fillText).toHaveBeenCalledWith("支撑带", expect.any(Number), expect.any(Number));
		zones.detached();

		// Verify ChartLegend renders dashed/dotted indicators
		const onToggle = vi.fn();
		render(
			<ChartLegend
				ariaLabel="测试图例"
				onToggle={onToggle}
				items={[
					{ id: "s1", label: "实线", color: "var(--chart-run-1)", visible: true, lineStyle: "solid" },
					{ id: "s2", label: "虚线", color: "var(--chart-run-2)", visible: true, lineStyle: "dashed" },
					{ id: "s3", label: "点线", color: "var(--chart-run-3)", visible: false, lineStyle: "dotted" },
				]}
			/>,
		);
		expect(screen.getByRole("button", { name: "虚线" })).toHaveAttribute("data-legend-line-style", "dashed");
		expect(screen.getByRole("button", { name: "点线" })).toHaveAttribute("data-legend-line-style", "dotted");
	});
});

describe("Chart Cockpit 跨实例联动", () => {
	it("broadcasts visible range to other members of the same range group", () => {
		renderCockpit();
		const applied: LogicalRange[] = [];
		const leave = joinRangeGroup("spec-range", {
			id: "peer",
			applyVisibleRange: (range) => applied.push(range),
			onLinkedCrosshair: () => undefined,
		});
		act(() => {
			for (const handler of logicalRangeHandlers) {
				handler({ from: 5 as Logical, to: 50 as Logical });
			}
		});
		expect(applied).toEqual([{ from: 5, to: 50 }]);
		expect(screen.getByLabelText("演示收盘价图表（fixture）")).toHaveAttribute("data-chart-visible-range", "5.0,50.0");
		leave();
	});

	it("syncs a linked crosshair timestamp onto its own primary series", () => {
		renderCockpit();
		const leave = joinRangeGroup("spec-range", {
			id: "peer",
			applyVisibleRange: () => undefined,
			onLinkedCrosshair: () => undefined,
		});
		// 模拟同组另一成员广播十字线时间戳：本 cockpit 应把该时点的值画上自己的十字线。
		act(() => {
			broadcastCrosshairTime("spec-range", "peer", 300 as Time);
		});
		expect(chartStub.setCrosshairPosition).toHaveBeenCalledWith(12, 300, expect.anything());
		leave();
	});
});

describe("ChartCockpit 买卖点标记与下钻定位", () => {
	it("maps buy markers to above-bar arrows and sell to below-bar arrows with market colors", () => {
		renderCockpit({
			markers: [
				{ id: "t1", time: 100, direction: "buy", label: "买入" },
				{ id: "t2", time: 300, direction: "sell", label: "卖出" },
			],
		});
		expect(vi.mocked(createSeriesMarkers)).toHaveBeenCalledWith(expect.anything(), [
			expect.objectContaining({ time: 100, position: "aboveBar", shape: "arrowUp", text: "买入" }),
			expect.objectContaining({ time: 300, position: "belowBar", shape: "arrowDown", text: "卖出" }),
		]);
		const host = screen.getByLabelText("演示收盘价图表（fixture）");
		expect(host).toHaveAttribute("data-chart-marker-times", "100,300");
	});

	it("invokes onMarkerClick only when the clicked time hits a marker", () => {
		const onMarkerClick = vi.fn();
		renderCockpit({
			markers: [{ id: "t1", time: 300, direction: "sell" }],
			onMarkerClick,
		});
		act(() => {
			for (const handler of clickHandlers) {
				handler({
					time: 300 as Time,
					point: { x: 5 as Coordinate, y: 5 as Coordinate },
					seriesData: new Map(),
				});
			}
		});
		expect(onMarkerClick).toHaveBeenCalledWith(expect.objectContaining({ id: "t1", direction: "sell" }));
		act(() => {
			for (const handler of clickHandlers) {
				handler({ time: 100 as Time, point: { x: 5 as Coordinate, y: 5 as Coordinate }, seriesData: new Map() });
			}
		});
		expect(onMarkerClick).toHaveBeenCalledTimes(1);
	});

	it("scrolls the initial focus time into the visible center instead of fitContent", () => {
		renderCockpit({ initialFocusTime: 200 });
		// t=200 是第 2 根 bar（index 1）；fixture 仅 3 根 → 可见窗口=序列长度，目标居中
		expect(setVisibleLogicalRange).toHaveBeenLastCalledWith({ from: -0.5, to: 2.5 });
		expect(fitContent).not.toHaveBeenCalled();
	});

	it("falls back to fitContent when the focus time is not in the series", () => {
		renderCockpit({ initialFocusTime: 999 });
		expect(fitContent).toHaveBeenCalled();
	});
});

describe("ChartCockpit 导出", () => {
	it("exports CSV with PIT identity columns via download", async () => {
		renderCockpit({ asOf: { time: 250 } });
		const user = userEvent.setup();
		await user.click(screen.getByTestId("chart-tools-export-trigger-spec-close"));
		await user.click(screen.getByTestId("chart-export-csv-spec-close"));
		expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
		const blob = vi.mocked(URL.createObjectURL).mock.calls[0]?.[0] as Blob;
		const text = await blob.text();
		expect(text.split("\n")[0]).toBe(
			"time,close_close,volume,as_of,snapshot_id,knowledge_cutoff,publication_cutoff,data_source,exported_at,product_version,missing_sessions",
		);
		expect(text).toContain("snap-full-id");
		expect(URL.revokeObjectURL).toHaveBeenCalled();
	});

	it("bounds CSV filenames by UTF-8 bytes without dropping distinctions or shortening the snapshot", async () => {
		const names: string[] = [];
		const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
			names.push(this.download);
		});
		const user = userEvent.setup();
		const prefix = `strategy-v3-nav-核心质量动量${"沪深".repeat(50)}`;
		try {
			for (const [index, suffix] of ["track1", "track2", "track1"].entries()) {
				const chartId = prefix + suffix;
				const identity = { dataSourceName: "工作室", snapshotId: chartId };
				const view = renderCockpit({ chartId, identity });
				await user.click(screen.getByTestId(`chart-tools-export-trigger-${chartId}`));
				await user.click(screen.getByTestId(`chart-export-csv-${chartId}`));
				await vi.waitFor(() => expect(names).toHaveLength(index + 1));
				const blob = vi.mocked(URL.createObjectURL).mock.calls[index]?.[0];
				if (!(blob instanceof Blob)) throw new Error("CSV download missing");
				expect(await blob.text()).toContain(chartId);
				view.unmount();
			}
			for (const name of names) {
				expect(new TextEncoder().encode(name).byteLength).toBeLessThanOrEqual(200);
				expect(name).toMatch(/^strategy-v3-nav-核心质量动量[^:\uFFFD]+\.csv$/u);
			}
			expect(names[0]).not.toBe(names[1]);
			expect(names[0]).toBe(names[2]);

			renderCockpit({ exportName: "backtest-multi-run-compare" });
			await user.click(screen.getAllByTestId("chart-tools-export-trigger-spec-close").at(-1)!);
			await user.click(screen.getByTestId("chart-export-csv-spec-close"));
			expect(names[3]).toBe("backtest-multi-run-compare.csv");
		} finally {
			click.mockRestore();
		}
	});

	it("checks current permission before exporting CSV or PNG", async () => {
		const beforeExport = vi.fn(async () => false);
		renderCockpit({ beforeExport });
		const user = userEvent.setup();
		await user.click(screen.getByTestId("chart-tools-export-trigger-spec-close"));
		await user.click(screen.getByTestId("chart-export-csv-spec-close"));
		await user.click(screen.getByTestId("chart-export-png-spec-close"));
		expect(beforeExport).toHaveBeenCalledTimes(2);
		expect(URL.createObjectURL).not.toHaveBeenCalled();
	});

	it("exports PNG composed from the screenshot with a footer band", async () => {
		const contextStub = {
			fillStyle: "",
			font: "",
			fillRect: vi.fn(),
			drawImage: vi.fn(),
			fillText: vi.fn(),
			// 固定小宽度：fixture footer 两行不触发换行（换行行为另测）
			measureText: vi.fn(() => ({ width: 5 })),
		};
		const toBlob = vi.fn((callback: (blob: Blob | null) => void) => {
			callback(new Blob(["png"], { type: "image/png" }));
		});
		const createElement = document.createElement.bind(document);
		vi.spyOn(document, "createElement").mockImplementation((tagName: string) => {
			const element = createElement(tagName);
			if (tagName === "canvas") {
				const canvas = element as HTMLCanvasElement;
				canvas.getContext = (() => contextStub) as unknown as HTMLCanvasElement["getContext"];
				canvas.toBlob = toBlob;
			}
			return element;
		});
		try {
			renderCockpit({ asOf: { time: 250 } });
			const user = userEvent.setup();
			await user.click(screen.getByTestId("chart-tools-export-trigger-spec-close"));
			await user.click(screen.getByTestId("chart-export-png-spec-close"));
			expect(toBlob).toHaveBeenCalledTimes(1);
			// footer 两行 PIT 溯源文本绘制在截图下方
			expect(contextStub.fillText).toHaveBeenCalledTimes(2);
			expect(contextStub.fillRect).toHaveBeenCalled();
			expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
		} finally {
			vi.mocked(document.createElement).mockRestore();
		}
	});

	it("wraps long multi-run footer identities to the canvas width when exporting PNG", async () => {
		const contextStub = {
			fillStyle: "",
			font: "",
			fillRect: vi.fn(),
			drawImage: vi.fn(),
			fillText: vi.fn(),
			// 1px/字符：画布宽 100 → 可用宽 88，长身份必然换行
			measureText: vi.fn<(text: string) => TextMetrics>((text) => ({ width: text.length }) as TextMetrics),
		};
		const toBlob = vi.fn((callback: (blob: Blob | null) => void) => {
			callback(new Blob(["png"], { type: "image/png" }));
		});
		let download: HTMLAnchorElement | undefined;
		const createElement = document.createElement.bind(document);
		vi.spyOn(document, "createElement").mockImplementation((tagName: string) => {
			const element = createElement(tagName);
			if (element instanceof HTMLAnchorElement) download = element;
			if (tagName === "canvas") {
				const canvas = element as HTMLCanvasElement;
				canvas.getContext = (() => contextStub) as unknown as HTMLCanvasElement["getContext"];
				canvas.toBlob = toBlob;
			}
			return element;
		});
		try {
			const longRunIds = Array.from({ length: 8 }, () => `research-run-${"a".repeat(64)}`).join(" · ");
			renderCockpit({
				exportName: `comparison:${longRunIds}`,
				identity: { dataSourceName: longRunIds, snapshotId: null },
			});
			const user = userEvent.setup();
			await user.click(screen.getByTestId("chart-tools-export-trigger-spec-close"));
			await user.click(screen.getByTestId("chart-export-png-spec-close"));
			expect(toBlob).toHaveBeenCalledTimes(1);
			await vi.waitFor(() => expect(download?.download).toMatch(/^comparison_[^:]+\.png$/u));
			expect(new TextEncoder().encode(download?.download).byteLength).toBeLessThanOrEqual(200);
			const drawn = contextStub.fillText.mock.calls.map((call) => call[0] as string);
			// 超宽身份换行成多行，且每行都在可用宽度内（不再被右缘裁掉）
			expect(drawn.length).toBeGreaterThan(2);
			for (const line of drawn) {
				expect(line.length).toBeLessThanOrEqual(88);
			}
			expect(drawn.join("")).toContain("research-run-");
		} finally {
			vi.mocked(document.createElement).mockRestore();
		}
	});

	it("clears pinnedTime and notifies onPinTimeChange(null) when chartId changes or series truncates the pinned day", () => {
		const onPinTimeChange = vi.fn();
		const fullSeries = [
			{
				id: "close",
				kind: "candle" as const,
				color: "var(--chart-series-up)",
				bars: [
					{ time: 100, open: 10, high: 11, low: 9, close: 10.5, volume: 1000 },
					{ time: 200, open: 10.5, high: 12, low: 10, close: 11.5, volume: 1200 },
				],
			},
		];
		const view = renderCockpit({ series: fullSeries, onPinTimeChange });
		const host = screen.getByLabelText("演示收盘价图表（fixture）");

		// Pin latest bar (time = 200) via Enter.
		fireEvent.keyDown(host, { key: "Enter" });
		expect(screen.getByTestId("chart-data-window-spec-close")).toHaveAttribute("data-pinned", "200");
		expect(onPinTimeChange).toHaveBeenLastCalledWith(200);

		// Truncate series to drop time = 200 -> pinned state clears automatically.
		view.rerender(
			<ChartCockpit
				chartId="spec-close"
				rangeId="spec-range"
				ariaLabel="演示收盘价图表（fixture）"
				series={[
					{
						id: "close",
						kind: "candle",
						color: "var(--chart-series-up)",
						bars: [{ time: 100, open: 10, high: 11, low: 9, close: 10.5, volume: 1000 }],
					},
				]}
				identity={{ dataSourceName: "fixture", snapshotId: null }}
				onPinTimeChange={onPinTimeChange}
			/>,
		);
		expect(screen.getByTestId("chart-data-window-spec-close")).not.toHaveAttribute("data-pinned");
		expect(onPinTimeChange).toHaveBeenLastCalledWith(null);

		// Pin time = 100, then switch chartId -> pinned state clears cleanly.
		fireEvent.keyDown(host, { key: "Enter" });
		expect(screen.getByTestId("chart-data-window-spec-close")).toHaveAttribute("data-pinned", "100");
		view.rerender(
			<ChartCockpit
				chartId="spec-close-next"
				rangeId="spec-range"
				ariaLabel="演示收盘价图表（fixture）"
				series={fullSeries}
				identity={{ dataSourceName: "fixture", snapshotId: null }}
				onPinTimeChange={onPinTimeChange}
			/>,
		);
		expect(screen.getByTestId("chart-data-window-spec-close-next")).not.toHaveAttribute("data-pinned");
		expect(onPinTimeChange).toHaveBeenLastCalledWith(null);
	});

	it("supports controlled pinnedTime driven externally without clearing while series loads", () => {
		const onPinTimeChange = vi.fn();
		const view = renderCockpit({
			series: [{ id: "nav", label: "净值", color: "var(--chart-run-1)", bars: [] }],
			pinnedTime: 300,
			onPinTimeChange,
		});
		const host = screen.getByLabelText("演示收盘价图表（fixture）");
		expect(host).toHaveAttribute("data-chart-pinned-time", "300");
		expect(onPinTimeChange).not.toHaveBeenCalled();

		// When series arrives, controlled pin remains intact; clicking unpin notifies parent.
		view.rerender(
			<ChartCockpit
				chartId="spec-close"
				rangeId="spec-range"
				ariaLabel="演示收盘价图表（fixture）"
				series={[
					{
						id: "nav",
						label: "净值",
						color: "var(--chart-run-1)",
						bars: [
							{ time: 100, close: 100, volume: null },
							{ time: 200, close: 105, volume: null },
							{ time: 300, close: 110, volume: null },
						],
					},
				]}
				identity={{ dataSourceName: "fixture", snapshotId: null }}
				pinnedTime={300}
				onPinTimeChange={onPinTimeChange}
			/>,
		);
		expect(screen.getByTestId("chart-pinned-badge-spec-close")).toHaveTextContent("已钉柱");
		fireEvent.click(screen.getByTestId("chart-unpin-spec-close"));
		expect(onPinTimeChange).toHaveBeenCalledWith(null);
	});

	it("decouples drag range selection from viewport zoom when onRangeSelect is provided", () => {
		const onRangeSelect = vi.fn();
		timeScaleStub.coordinateToLogical.mockImplementation((x: number) => Math.floor(x / 50) as Logical);
		renderCockpit({
			series: [
				{
					id: "nav",
					label: "变体",
					color: "var(--chart-run-1)",
					bars: [
						{ time: 1000, close: 100, volume: null },
						{ time: 2000, close: 101, volume: null },
						{ time: 3000, close: 104, volume: null },
						{ time: 4000, close: 103, volume: null },
					],
				},
			],
			selectedRange: { from: 1000, to: 3000 },
			onRangeSelect,
			showRightEndLabels: true,
		});
		const host = screen.getByLabelText("演示收盘价图表（fixture）");
		expect(host).toHaveAttribute("data-chart-selected-range", "1000,3000");
		expect(host).toHaveAttribute("data-chart-right-end-labels", "true");

		setVisibleLogicalRange.mockClear();
		vi.spyOn(host, "getBoundingClientRect").mockReturnValue({
			left: 0,
			top: 0,
			right: 300,
			bottom: 200,
			width: 300,
			height: 200,
			x: 0,
			y: 0,
			toJSON: () => ({}),
		});

		// Arm drag-select mode and drag without Shift -> fires onRangeSelect without calling setVisibleLogicalRange
		fireEvent.click(screen.getByTestId("chart-tools-export-trigger-spec-close"));
		fireEvent.click(screen.getByTestId("chart-range-select-toggle-spec-close"));
		fireEvent.mouseDown(host, { button: 0, clientX: 50 });
		fireEvent.mouseMove(host, { clientX: 150 });
		fireEvent.mouseUp(host);

		expect(onRangeSelect).toHaveBeenCalledWith({ from: 2000, to: 4000 });
		expect(setVisibleLogicalRange).not.toHaveBeenCalled();

		// Clear selection button notifies onRangeSelect(null)
		fireEvent.click(screen.getByTestId("chart-range-select-clear-spec-close"));
		expect(onRangeSelect).toHaveBeenLastCalledWith(null);
	});

	it("separates overlapping right-end labels without overflowing pane height", () => {
		const positioned = resolveLabelPositions(
			[
				{
					item: { id: "a", label: "Baseline", valueText: "102.0", value: 102, color: "#111" },
					rawY: 95,
				},
				{
					item: { id: "b", label: "Variant 1", valueText: "101.9", value: 101.9, color: "#222" },
					rawY: 96,
				},
				{
					item: { id: "c", label: "Variant 2", valueText: "101.8", value: 101.8, color: "#333" },
					rawY: 97,
				},
			],
			18,
			120,
		);
		expect(positioned).toHaveLength(3);
		expect(positioned[1]!.y - positioned[0]!.y).toBeGreaterThanOrEqual(18);
		expect(positioned[2]!.y - positioned[1]!.y).toBeGreaterThanOrEqual(18);
		expect(positioned[2]!.y).toBeLessThanOrEqual(110);

		const primitive = new RightEndLabels({
			items: [{ id: "a", label: "VeryLongSeriesNameHere", valueText: "105.00", value: 105, color: "#00f" }],
			priceToCoordinate: () => 50,
			backgroundColor: "#fff",
			borderColor: "#ccc",
			textColor: "#000",
		});
		const requestUpdate = vi.fn();
		primitive.attached({
			chart: chartStub as unknown as PaneAttachedParameter<Time>["chart"],
			requestUpdate,
		} as PaneAttachedParameter<Time>);
		primitive.updateAllViews();
		const renderer = primitive.paneViews()[0]!.renderer();
		expect(renderer).not.toBeNull();
		const fillText = vi.fn();
		const ctx = {
			save: vi.fn(),
			restore: vi.fn(),
			measureText: vi.fn(() => ({ width: 80 })),
			beginPath: vi.fn(),
			rect: vi.fn(),
			fill: vi.fn(),
			stroke: vi.fn(),
			arc: vi.fn(),
			fillText,
			font: "",
			textBaseline: "",
			fillStyle: "",
			strokeStyle: "",
			lineWidth: 1,
		};
		renderer!.draw({
			useMediaCoordinateSpace: (
				cb: (scope: { context: typeof ctx; mediaSize: { width: number; height: number } }) => void,
			) => cb({ context: ctx, mediaSize: { width: 400, height: 200 } }),
		} as unknown as Parameters<NonNullable<typeof renderer>["draw"]>[0]);
		expect(fillText).toHaveBeenCalledTimes(1);
		expect(String(fillText.mock.calls[0]![0])).toContain("105.00");
		primitive.detached();
	});

	it("projects each dual-axis RightEndLabelItem through its own priceToCoordinate handler", () => {
		const rightScale = vi.fn(() => 40);
		const leftScale = vi.fn(() => 140);
		const primitive = new RightEndLabels({
			items: [
				{
					id: "ic",
					label: "Rank IC",
					value: 0.05,
					valueText: "+0.050",
					color: "#3b82f6",
					priceToCoordinate: rightScale,
				},
				{
					id: "ir",
					label: "Rolling IR",
					value: 1.8,
					valueText: "+1.80",
					color: "#f59e0b",
					priceToCoordinate: leftScale,
				},
			],
			priceToCoordinate: () => 0,
			backgroundColor: "#111",
			borderColor: "#333",
			textColor: "#eee",
		});
		primitive.updateAllViews();
		expect(rightScale).toHaveBeenCalledWith(0.05);
		expect(leftScale).toHaveBeenCalledWith(1.8);
	});

	it("maps signal, swing_high, and swing_low CockpitMarker kinds distinctly from buy/sell arrows", () => {
		vi.mocked(createSeriesMarkers).mockClear();
		render(
			<ChartCockpit
				chartId="markers-v3"
				rangeId="markers-v3"
				ariaLabel="信号与摆动高低点标记测试"
				series={[{ id: "ohlc", kind: "candle", color: "var(--chart-series-up)", bars: BARS }]}
				markers={[
					{ id: "sig-buy", time: 100, kind: "signal", direction: "buy", label: "模型信号" },
					{ id: "sh", time: 200, kind: "swing_high", label: "SH" },
					{ id: "sl", time: 300, kind: "swing_low", label: "SL" },
				]}
				identity={{ dataSourceName: "test-lake" }}
			/>,
		);
		const lastCall = vi.mocked(createSeriesMarkers).mock.calls.at(-1);
		expect(lastCall?.[1]).toEqual([
			expect.objectContaining({ time: 100, shape: "square", position: "aboveBar", text: "模型信号" }),
			expect.objectContaining({ time: 200, shape: "circle", position: "aboveBar", text: "SH" }),
			expect.objectContaining({ time: 300, shape: "circle", position: "belowBar", text: "SL" }),
		]);
	});

	it("displays Asia/Shanghai MM-DD HH:mm Data Window and cleanly detaches/re-attaches 4 ISeriesPrimitives across removeSeries", () => {
		seriesAttachPrimitive.mockClear();
		seriesDetachPrimitive.mockClear();
		const t1015 = Math.floor(Date.parse("2026-10-16T10:15:00+08:00") / 1000);
		const t1030 = Math.floor(Date.parse("2026-10-16T10:30:00+08:00") / 1000);
		const minuteBars = [
			{ time: t1015, open: 95.0, high: 95.8, low: 94.9, close: 95.6, volume: 120_000, isComplete: true },
			{ time: t1030, open: 95.6, high: 96.4, low: 95.4, close: 96.2, volume: 95_000, isComplete: false },
		];
		const props = {
			chartId: "intraday-prim",
			pricePrecision: { precision: 3, minMove: 0.001 },
			rangeId: "intraday-prim",
			ariaLabel: "分钟图原语测试",
			timeVisible: true,
			series: [{ id: "ohlc", kind: "candle" as const, color: "var(--chart-series-up)", bars: minuteBars }],
			referenceLines: [{ id: "pdh", label: "PDH", price: 96.8, color: "var(--brand-accent)" }],
			volumeProfile: {
				vpocPrice: 95.5,
				vahPrice: 96.1,
				valPrice: 95.0,
				bins: [{ priceLow: 95.0, priceHigh: 96.0, totalVolume: 215_000 }],
			},
			priceLabels: [
				{
					id: "stop",
					label: "止损",
					price: 93.0,
					valueText: "93.00",
					color: "var(--status-danger-fg)",
					priority: 0 as const,
				},
			],
			offsetBracket: {
				planPrice: 94.8,
				measurePrice: 96.2,
				label: "偏离 +1.40",
				color: "var(--status-warn-fg)",
				planColor: "var(--brand-accent)",
			},
			identity: { dataSourceName: "eltdx", period: "15m" },
		};

		const { rerender, unmount } = render(<ChartCockpit {...props} />);
		expect(screen.queryByTestId("chart-readout-intraday-prim-ohlc")).not.toBeInTheDocument();
		expect(screen.getByTestId("chart-data-window-intraday-prim")).toHaveTextContent("C 96.200");
		expect(screen.getByTestId("chart-data-window-intraday-prim")).toHaveTextContent("未完柱");
		expect(screen.getByTestId("chart-data-window-intraday-prim").textContent).toContain("10-16 10:30");
		expect(seriesAttachPrimitive).toHaveBeenCalledTimes(4);

		// Re-render with updated bars triggers removeSeries -> must detach old 4 primitives before re-attaching 4 new ones
		rerender(
			<ChartCockpit
				{...props}
				series={[
					{
						id: "ohlc",
						kind: "candle",
						color: "var(--chart-series-up)",
						bars: [
							...minuteBars,
							{ time: t1030 + 900, open: 96.2, high: 96.9, low: 96.1, close: 96.7, volume: 110_000, isComplete: false },
						],
					},
				]}
			/>,
		);
		expect(seriesDetachPrimitive).toHaveBeenCalledTimes(4);
		expect(seriesAttachPrimitive).toHaveBeenCalledTimes(8);

		unmount();
		expect(seriesDetachPrimitive).toHaveBeenCalledTimes(8);
	});

	it("updates referenceLines and priceLabels in-place without calling fitContent (preserves zoom window across dual-object switch)", () => {
		const bars = [
			{ time: Date.UTC(2026, 9, 14) / 1000, open: 58, high: 61, low: 57, close: 60, volume: 1000 },
			{ time: Date.UTC(2026, 9, 15) / 1000, open: 60, high: 62, low: 59, close: 61, volume: 1200 },
		];
		const stableSeries: CockpitSeriesSpec[] = [{ id: "ohlc", kind: "candle", color: "var(--chart-series-up)", bars }];
		const { rerender } = render(
			<ChartCockpit
				chartId="dual-switch-preserve"
				rangeId="dual-switch-preserve"
				ariaLabel="双对象原地切换保持视口"
				series={stableSeries}
				referenceLines={[
					{ id: "cand", label: "明日候选观察价", price: 60, color: "var(--brand-accent)", lineStyle: "dashed" },
				]}
				priceLabels={[]}
				identity={{ dataSourceName: "daily", period: "daily" }}
			/>,
		);
		const fitCountBefore = fitContent.mock.calls.length;
		const seriesCallsBefore = seriesDataCalls.length;

		// Switch from tomorrow_candidate -> today_plan (updates referenceLines + priceLabels ONLY)
		rerender(
			<ChartCockpit
				chartId="dual-switch-preserve"
				rangeId="dual-switch-preserve"
				ariaLabel="双对象原地切换保持视口"
				series={stableSeries}
				referenceLines={[
					{ id: "entry", label: "计划入场", price: 60, color: "var(--brand-accent)", lineStyle: "solid" },
					{ id: "stop", label: "结构止损", price: 55, color: "var(--market-down-fg)", lineStyle: "dashed" },
				]}
				priceLabels={[
					{
						id: "lbl-entry",
						label: "计划入场",
						price: 60,
						valueText: "60.00",
						color: "var(--brand-accent)",
						priority: 1,
						solid: true,
					},
				]}
				identity={{ dataSourceName: "daily", period: "daily" }}
			/>,
		);

		// ZERO extra fitContent calls and ZERO series rebuilds!
		expect(fitContent).toHaveBeenCalledTimes(fitCountBefore);
		expect(seriesDataCalls.length).toBe(seriesCallsBefore);
	});

	it("draws by price over empty time on the main pane without inventing a candle", async () => {
		const user = userEvent.setup();
		const onPinTimeChange = vi.fn();
		renderCockpit({ onPinTimeChange });
		const click = (paneIndex: number, y: number) =>
			act(() => {
				for (const handler of clickHandlers) {
					handler({ paneIndex, point: { x: 135 as Coordinate, y: y as Coordinate }, seriesData: new Map() });
				}
			});
		const clear = () => screen.queryByTestId("chart-draw-clear-spec-close");
		click(0, 90);
		await user.click(screen.getByTestId("chart-tools-export-trigger-spec-close"));
		await user.click(screen.getByTestId("chart-draw-trendline-spec-close"));
		click(0, 90);
		click(0, 80);
		await user.click(screen.getByTestId("chart-draw-horizontal-spec-close"));
		click(1, 90);
		click(0, Number.NaN);
		expect(clear()).not.toBeInTheDocument();
		click(0, 90);
		expect(clear()).toHaveTextContent("清除(1)");
		expect(screen.getByTestId("chart-draw-horizontal-spec-close")).toHaveAttribute("aria-pressed", "false");
		expect(onPinTimeChange).not.toHaveBeenCalled();
	});

	it("exercises scale modes (log/percent/normal), benchmark comparison toggle, and interactive horizontal/trendline/ruler drawing tools", async () => {
		const user = userEvent.setup();
		const t1 = Date.UTC(2026, 9, 13) / 1000;
		const t2 = Date.UTC(2026, 9, 14) / 1000;
		const t3 = Date.UTC(2026, 9, 15) / 1000;
		const bars = [
			{ time: t1, open: 58, high: 61, low: 57, close: 60, volume: 1000 },
			{ time: t2, open: 60, high: 62, low: 59, close: 61, volume: 1200 },
			{ time: t3, open: 61, high: 64, low: 60, close: 63, volume: 1400 },
		];
		render(
			<ChartCockpit
				chartId="a2b-draw-scale"
				rangeId="a2b-draw-scale"
				ariaLabel="画线与坐标缩放测试"
				series={[{ id: "ohlc", kind: "candle", color: "var(--chart-series-up)", bars }]}
				comparisonSeries={[
					{
						id: "csi300",
						kind: "line",
						label: "沪深300",
						color: "var(--brand-accent)",
						bars: [
							{ time: t1, open: 3800, high: 3800, low: 3800, close: 3800, volume: 0 },
							{ time: t2, open: 3840, high: 3840, low: 3840, close: 3840, volume: 0 },
							{ time: t3, open: 3900, high: 3900, low: 3900, close: 3900, volume: 0 },
						],
					},
				]}
				identity={{ dataSourceName: "daily", period: "daily" }}
			/>,
		);

		// Scale modes + benchmark overlay toggle
		await user.click(screen.getByTestId("chart-compare-toggle-a2b-draw-scale"));
		expect(screen.getByTestId("chart-compare-toggle-a2b-draw-scale")).toHaveTextContent("已叠加基准");
		await user.click(screen.getByTestId("chart-scale-log-a2b-draw-scale"));
		expect(screen.getByTestId("chart-compare-toggle-a2b-draw-scale")).toHaveTextContent("对比基准");
		await user.click(screen.getByTestId("chart-scale-percent-a2b-draw-scale"));
		await user.click(screen.getByTestId("chart-scale-normal-a2b-draw-scale"));

		// Horizontal line drawing (1 click)
		await user.click(screen.getByTestId("chart-tools-export-trigger-a2b-draw-scale"));
		await user.click(screen.getByTestId("chart-draw-horizontal-a2b-draw-scale"));
		act(() => {
			for (const h of clickHandlers) {
				h({ time: t2 as Time, point: { x: 100 as Coordinate, y: 80 as Coordinate } } as MouseEventParams<Time>);
			}
		});
		expect(screen.getByTestId("chart-draw-clear-a2b-draw-scale")).toHaveTextContent("清除(1)");

		// Trendline drawing (2 clicks)
		await user.click(screen.getByTestId("chart-draw-trendline-a2b-draw-scale"));
		act(() => {
			for (const h of clickHandlers) {
				h({ time: t1 as Time, point: { x: 40 as Coordinate, y: 120 as Coordinate } } as MouseEventParams<Time>);
				h({ time: t3 as Time, point: { x: 180 as Coordinate, y: 60 as Coordinate } } as MouseEventParams<Time>);
			}
		});
		expect(screen.getByTestId("chart-draw-clear-a2b-draw-scale")).toHaveTextContent("清除(2)");

		// Ruler drawing (2 clicks)
		await user.click(screen.getByTestId("chart-draw-ruler-a2b-draw-scale"));
		act(() => {
			for (const h of clickHandlers) {
				h({ time: t1 as Time, point: { x: 40 as Coordinate, y: 120 as Coordinate } } as MouseEventParams<Time>);
				h({ time: t2 as Time, point: { x: 100 as Coordinate, y: 90 as Coordinate } } as MouseEventParams<Time>);
			}
		});
		expect(screen.getByTestId("chart-draw-clear-a2b-draw-scale")).toHaveTextContent("清除(3)");

		// Clear all drawings
		await user.click(screen.getByTestId("chart-draw-clear-a2b-draw-scale"));
		expect(screen.queryByTestId("chart-draw-clear-a2b-draw-scale")).not.toBeInTheDocument();
	});

	it("resets drawings and active drawing tool when chartId switches to another instrument", async () => {
		const user = userEvent.setup();
		const t1 = Date.UTC(2026, 9, 13) / 1000;
		const t2 = Date.UTC(2026, 9, 14) / 1000;
		const barsA = [
			{ time: t1, open: 100, high: 102, low: 99, close: 101, volume: 1000 },
			{ time: t2, open: 101, high: 103, low: 100, close: 102, volume: 1200 },
		];
		const barsB = [
			{ time: t1, open: 10, high: 11, low: 9.8, close: 10.5, volume: 5000 },
			{ time: t2, open: 10.5, high: 11.2, low: 10.2, close: 11.0, volume: 6000 },
		];
		const { rerender } = render(
			<ChartCockpit
				chartId="inst-600519"
				rangeId="inst-600519"
				ariaLabel="标的A画线隔离"
				series={[{ id: "ohlc", kind: "candle", color: "var(--chart-series-up)", bars: barsA }]}
				identity={{ dataSourceName: "daily", period: "daily" }}
			/>,
		);

		await user.click(screen.getByTestId("chart-tools-export-trigger-inst-600519"));
		await user.click(screen.getByTestId("chart-draw-horizontal-inst-600519"));
		act(() => {
			for (const h of clickHandlers) {
				h({ time: t2 as Time, point: { x: 100 as Coordinate, y: 80 as Coordinate } } as MouseEventParams<Time>);
			}
		});
		expect(screen.getByTestId("chart-draw-clear-inst-600519")).toHaveTextContent("清除(1)");

		rerender(
			<ChartCockpit
				chartId="inst-000001"
				rangeId="inst-000001"
				ariaLabel="标的B画线隔离"
				series={[{ id: "ohlc", kind: "candle", color: "var(--chart-series-up)", bars: barsB }]}
				identity={{ dataSourceName: "daily", period: "daily" }}
			/>,
		);
		expect(screen.queryByTestId("chart-draw-clear-inst-000001")).not.toBeInTheDocument();
	});

	it("preserves both instruments' persisted drawings in localStorage when switching chartId and drawingPersistenceKey together", () => {
		const keyA = "ditto.test.drawings.instA";
		const keyB = "ditto.test.drawings.instB";
		const drawA = [{ id: "h-a", kind: "horizontal", price: 1500, label: "水平线" }];
		const drawB = [{ id: "h-b", kind: "horizontal", price: 120, label: "水平线" }];
		window.localStorage.setItem(keyA, JSON.stringify(drawA));
		window.localStorage.setItem(keyB, JSON.stringify(drawB));
		const t1 = Date.UTC(2026, 9, 13) / 1000;
		const bars = [{ time: t1, open: 100, high: 102, low: 99, close: 101, volume: 1000 }];

		const { rerender } = render(
			<ChartCockpit
				chartId="inst-a"
				rangeId="inst-a"
				drawingPersistenceKey={keyA}
				ariaLabel="标的A持久化画线"
				series={[{ id: "ohlc", kind: "candle", color: "var(--chart-series-up)", bars }]}
				identity={{ dataSourceName: "daily", period: "daily" }}
			/>,
		);
		expect(screen.getByTestId("chart-tools-export-trigger-inst-a")).toHaveTextContent("(1)");

		rerender(
			<ChartCockpit
				chartId="inst-b"
				rangeId="inst-b"
				drawingPersistenceKey={keyB}
				ariaLabel="标的B持久化画线"
				series={[{ id: "ohlc", kind: "candle", color: "var(--chart-series-up)", bars }]}
				identity={{ dataSourceName: "daily", period: "daily" }}
			/>,
		);
		expect(screen.getByTestId("chart-tools-export-trigger-inst-b")).toHaveTextContent("(1)");
		expect(JSON.parse(window.localStorage.getItem(keyA) ?? "[]")).toEqual(drawA);
		expect(JSON.parse(window.localStorage.getItem(keyB) ?? "[]")).toEqual(drawB);
		window.localStorage.removeItem(keyA);
		window.localStorage.removeItem(keyB);
	});

	it("drags entry/stop trial handles across host and window listeners and terminates cleanly on mouseup/mouseleave", () => {
		const onTrialLevelChange = vi.fn();
		const t1 = Date.UTC(2026, 9, 13) / 1000;
		const bars = [{ time: t1, open: 100, high: 105, low: 95, close: 102, volume: 1000 }];
		render(
			<ChartCockpit
				chartId="trial-drag-window"
				rangeId="trial-drag-window"
				ariaLabel="拖拽试算止损测试"
				series={[{ id: "ohlc", kind: "candle", color: "var(--chart-series-up)", bars }]}
				trialLevels={{ entry: 100, stop: 95, tickSize: 0.01, onTrialLevelChange }}
				identity={{ dataSourceName: "daily", period: "daily" }}
			/>,
		);
		const entryBtn = screen.getByTestId("chart-trial-drag-entry-trial-drag-window");
		const stopBtn = screen.getByTestId("chart-trial-drag-stop-trial-drag-window");
		const host = screen.getByRole("img", { name: "拖拽试算止损测试" });

		fireEvent.keyDown(entryBtn, { key: "ArrowUp" });
		expect(onTrialLevelChange).toHaveBeenCalledWith("entry", 100.01);
		onTrialLevelChange.mockClear();

		// Drag entry via window mousemove + host mousemove, then release on window mouseup
		fireEvent.mouseDown(entryBtn);
		fireEvent.mouseMove(window, { clientY: 90 });
		fireEvent.mouseMove(host, { clientY: 92 });
		expect(onTrialLevelChange).toHaveBeenCalledTimes(2);
		expect(onTrialLevelChange).toHaveBeenCalledWith("entry", expect.any(Number));
		onTrialLevelChange.mockClear();
		fireEvent.mouseUp(window);
		fireEvent.mouseMove(host, { clientY: 50 });
		expect(onTrialLevelChange).not.toHaveBeenCalled();

		// Drag stop and release via host mouseUp + mouseLeave
		fireEvent.mouseDown(stopBtn);
		fireEvent.mouseUp(host);
		fireEvent.mouseDown(stopBtn);
		fireEvent.mouseLeave(host);
		fireEvent.mouseMove(host, { clientY: 60 });
		expect(onTrialLevelChange).not.toHaveBeenCalled();
	});

	it("converts pointer deltas on the candle even while a 3000 point benchmark owns a line", () => {
		const change = vi.fn();
		const t = Date.UTC(2026, 9, 13) / 1000;
		const row = (p: number) => ({ time: t, open: p, high: p, low: p, close: p, volume: 1000 });
		const start = chartStub.addSeries.mock.results.length;
		render(
			<ChartCockpit
				chartId="relative-axis"
				rangeId="relative-axis"
				ariaLabel="基准对照"
				comparisonActive
				series={[{ id: "stock", kind: "candle", color: "var(--chart-series-up)", bars: [row(60)] }]}
				comparisonSeries={[{ id: "index", kind: "line", color: "var(--brand-accent)", bars: [row(3000)] }]}
				trialLevels={{ entry: 60, stop: 55, tickSize: 0.01, onTrialLevelChange: change }}
				identity={{ dataSourceName: "daily", period: "daily" }}
			/>,
		);
		const candle = chartStub.addSeries.mock.results[start]?.value;
		const comparison = chartStub.addSeries.mock.results[start + 1]?.value;
		if (!candle || !comparison) throw new Error("expected both scales");
		candle.priceToCoordinate.mockReturnValue(0.5);
		candle.coordinateToPrice.mockImplementation((y: number) => 60 - (y - 0.5));
		comparison.coordinateToPrice.mockReturnValue(3000);
		const entry = screen.getByTestId("chart-trial-drag-entry-relative-axis");
		fireEvent.mouseDown(entry, { clientY: 16 });
		fireEvent.mouseMove(window, { clientX: 50, clientY: 16 });
		expect(change).not.toHaveBeenCalled();
		fireEvent.mouseMove(window, { clientX: 50, clientY: 17 });
		fireEvent.mouseUp(window);
		expect(candle.coordinateToPrice).toHaveBeenCalledWith(1.5);
		expect(comparison.coordinateToPrice).not.toHaveBeenCalled();
		expect(change).toHaveBeenCalledWith("entry", 59);
	});

	it("tracks the ordinate used by the final canvas pass after the first price scale layout", async () => {
		const bars = [{ time: Date.UTC(2026, 9, 13) / 1000, open: 60, high: 65, low: 55, close: 62, volume: 1000 }];
		render(
			<ChartCockpit
				chartId="late-layout"
				identity={{ dataSourceName: "daily", period: "daily" }}
				rangeId="late-layout"
				height={520}
				ariaLabel="首帧价格坐标"
				series={[{ id: "prices", kind: "candle", color: "var(--chart-series-up)", bars }]}
				trialLevels={{ entry: 60, stop: 55, tickSize: 0.01, onTrialLevelChange: vi.fn() }}
			/>,
		);
		const source = chartStub.addSeries.mock.results.at(-1)?.value;
		const primitive = seriesAttachPrimitive.mock.calls.flat().find((o) => o instanceof ReferenceLinesOverlay);
		if (!source || !(primitive instanceof ReferenceLinesOverlay)) throw new Error("missing reference levels");
		const entry = screen.getByTestId("chart-trial-drag-entry-late-layout");
		const stop = screen.getByTestId("chart-trial-drag-stop-late-layout");
		primitive.attached({ series: source, requestUpdate: vi.fn() });
		paneStubs[0]?.getHeight.mockReturnValue(510);
		for (const [y60, y55] of [
			[229, 274],
			[340, 476],
			[152, 255],
			[340, 476],
		] as const) {
			source.priceToCoordinate.mockImplementation((price: number) => (price === 60 ? y60 : y55));
			await act(async () => {
				primitive.updateAllViews();
				await new Promise<void>((done) => window.requestAnimationFrame(() => done()));
			});
			expect(Number.parseFloat(entry.style.top) + 10).toBe(y60);
			expect(Number.parseFloat(stop.style.top) + 10).toBe(y55);
		}
		source.priceToCoordinate.mockImplementation((p: number) => (p === 60 ? 0 : 509));
		primitive.updateAllViews();
		for (const [button, y] of [
			[entry, 0.5],
			[stop, 509.5],
		] as const) {
			expect(button).toHaveAttribute("data-edge", "inside");
			expect(button.querySelector("[data-price-anchor]")).toBeInTheDocument();
			expect(
				Number.parseFloat(button.style.top) + Number.parseFloat(button.style.getPropertyValue("--trial-anchor")),
			).toBe(y);
		}
		source.priceToCoordinate.mockReturnValue(128);
		primitive.updateAllViews();
		expect(entry.style.top).toBe(stop.style.top);
		expect(entry.style.left).not.toBe(stop.style.left);
		source.priceToCoordinate.mockImplementation((p: number) => (p === 60 ? -12 : 688));
		primitive.updateAllViews();
		expect(entry).toHaveAttribute("data-edge", "above");
		expect(stop).toHaveAttribute("data-edge", "below");
		expect(stop.style.top).toBe("489px");
		source.priceToCoordinate.mockReturnValue(Number.NaN);
		primitive.updateAllViews();
		expect(entry.style.visibility).toBe("hidden");
		paneStubs[0]?.getHeight.mockReturnValue(247);
	});

	it("re-synchronizes trial drag handle Y coordinates after priceScale mode switches without pan/zoom", () => {
		const onTrialLevelChange = vi.fn();
		const t1 = Date.UTC(2026, 9, 13) / 1000;
		const bars = [{ time: t1, open: 100, high: 105, low: 95, close: 102, volume: 1000 }];
		render(
			<ChartCockpit
				chartId="trial-scale-sync"
				rangeId="trial-scale-sync"
				ariaLabel="刻度切换试算句柄同步"
				series={[{ id: "ohlc", kind: "candle", color: "var(--chart-series-up)", bars }]}
				trialLevels={{ entry: 100, stop: 90, tickSize: 0.01, onTrialLevelChange }}
				identity={{ dataSourceName: "daily", period: "daily" }}
			/>,
		);
		const entryBtn = screen.getByTestId("chart-trial-drag-entry-trial-scale-sync");
		const primary = chartStub.addSeries.mock.results.at(-1)?.value;
		const attached = seriesAttachPrimitive.mock.calls.flat().find((o) => o instanceof ReferenceLinesOverlay);
		if (!primary || !(attached instanceof ReferenceLinesOverlay)) throw new Error("missing trial scale");
		attached.attached({ series: primary, requestUpdate: vi.fn() });
		attached.updateAllViews();
		// Linear mode (0): entryY = 200 - 100 = 100 -> style.top = (100 - 10)px = 90px
		expect(entryBtn.style.top).toBe("90px");

		fireEvent.click(screen.getByTestId("chart-scale-log-trial-scale-sync"));
		attached.updateAllViews();
		// Logarithmic mode (1): entryY = 200 - log10(100)*30 = 140 -> style.top = (140 - 10)px = 130px
		expect(entryBtn.style.top).toBe("130px");

		fireEvent.click(screen.getByTestId("chart-scale-normal-trial-scale-sync"));
		attached.updateAllViews();
		expect(entryBtn.style.top).toBe("90px");
	});

	it("zooms visible logical range on ctrl/meta/alt wheel while ignoring unmodified wheel events", () => {
		setVisibleLogicalRange.mockClear();
		const { container } = renderCockpit();
		const host = container.querySelector('[data-chart-interaction-contract="spec-close"]');
		expect(host).not.toBeNull();
		const chartHost = host as HTMLElement;

		// Unmodified wheel event must be ignored
		const plainWheel = new WheelEvent("wheel", { deltaY: 120, cancelable: true, bubbles: true });
		chartHost.dispatchEvent(plainWheel);
		expect(plainWheel.defaultPrevented).toBe(false);
		expect(setVisibleLogicalRange).not.toHaveBeenCalled();

		// ctrl+wheel zooms out (1.15x span around center 50)
		const zoomOut = new WheelEvent("wheel", { ctrlKey: true, deltaY: 120, cancelable: true, bubbles: true });
		chartHost.dispatchEvent(zoomOut);
		expect(zoomOut.defaultPrevented).toBe(true);
		const outRange = setVisibleLogicalRange.mock.calls.at(-1)?.[0];
		expect(outRange?.from).toBeCloseTo(-7.5, 6);
		expect(outRange?.to).toBeCloseTo(107.5, 6);

		// meta+wheel zooms in (0.87x span around center 50)
		const zoomIn = new WheelEvent("wheel", { metaKey: true, deltaY: -120, cancelable: true, bubbles: true });
		chartHost.dispatchEvent(zoomIn);
		expect(zoomIn.defaultPrevented).toBe(true);
		const inRange = setVisibleLogicalRange.mock.calls.at(-1)?.[0];
		expect(inRange?.from).toBeCloseTo(6.5, 6);
		expect(inRange?.to).toBeCloseTo(93.5, 6);
	});
});
