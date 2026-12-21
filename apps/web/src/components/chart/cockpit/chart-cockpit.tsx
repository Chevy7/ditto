import {
	CandlestickSeries,
	ColorType,
	CrosshairMode,
	createChart,
	createSeriesMarkers,
	HistogramSeries,
	type IChartApi,
	type ISeriesApi,
	type ISeriesPrimitive,
	LineSeries,
	LineStyle,
	type LogicalRange,
	type MouseEventParams,
	PriceScaleMode,
	type SeriesType,
	type Time,
} from "lightweight-charts";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { readWebBuildMetadata } from "@/api/build-metadata";
import { Button } from "@/components/ui/button";
import { withAlpha } from "@/lib/oklch";
import { StaleIndicator } from "@/lib/stale-indicator";
import { AsOfWatermark } from "./as-of-watermark";
import {
	buildPngFooterLines,
	type ChartExportIdentity,
	type CockpitBar,
	directionColorToken,
	FRESHNESS_THRESHOLDS,
	type FreshnessBucket,
	formatBarTimestamp,
	formatReadoutTime,
	lastNonNullClose,
	mergedGapRanges,
	splitByFreshness,
	splitContiguousLineRuns,
	toCandleSeriesData,
	toCsvExport,
	toHistogramSeriesData,
	toLineSeriesData,
	toVolumeSeriesData,
	wrapFooterLine,
} from "./chart-data";
import type { CockpitLineStyle } from "./chart-legend";
import { useChartTheme } from "./chart-theme";
import { broadcastCrosshairTime, broadcastVisibleRange, joinRangeGroup } from "./cockpit-link";
import { type CollisionPriceLabelSpec, CollisionPriceLabelsOverlay } from "./collision-price-labels-overlay";
import {
	DecisionBracketLiveBarOverlay,
	type LiveInFlightBarSpec,
	type OffsetBracketSpec,
} from "./decision-bracket-live-bar-overlay";
import { type ChartDrawingItem, DrawingToolsOverlay } from "./drawing-tools-overlay";
import { PaneBands } from "./pane-bands";
import { PriceZones } from "./price-zones";
import {
	computeIntradaySessionSeamTimes,
	computeLimitProximityLines,
	computePinnedAnchorDelta,
	readPersistedDrawings,
	snapTrialPrice,
	writePersistedDrawings,
} from "./quant-canvas-utils";
import { type ReferenceLineSpec, ReferenceLinesOverlay } from "./reference-lines-overlay";
import { type RightEndLabelItem, RightEndLabels } from "./right-end-labels";
import { VolumeProfileOverlay, type VolumeProfileSpec } from "./volume-profile-overlay";

/**
 * Chart Cockpit 核心 shell：lightweight-charts 5 多 pane 工作台。
 *
 * - 跨 pane 时间轴联动 + 十字线同步：单一 chart 实例的价格/成交量 pane 天然共享；
 *   同 rangeId 的独立 cockpit 实例经 cockpit-link 同步可见区间与十字线时间戳。
 * - 键盘：←/→ 平移、↑/↓ 粗平移、+/− 缩放、Home/End 跳首尾、双击回全区间；容器可聚焦有焦点环。
 * - as_of 水位线（pane primitive）+ stale 徽标；数据缺失渲染断口不插值；
 *   实时序列可开 freshnessFade 按 --data-freshness-* 透明度时变（EOD 图表默认关）。
 * - PNG/CSV 导出携带完整 PIT 身份（裁决 #208-4：snapshot id 不截断）。
 *
 * 交互实现即时更新（无缓动动画），天然满足 prefers-reduced-motion。
 */

export type CockpitSeriesSpec = {
	readonly id: string;
	/** 图例读数标签（缺省用 id；CSV 列名始终用 id）。 */
	readonly label?: string;
	readonly bars: readonly CockpitBar[];
	/** CSS token 引用，如 "var(--chart-run-1)"（canvas 经 useChartTheme 解析）。 */
	readonly color: string;
	readonly lineWidth?: 1 | 2 | 3 | 4;
	/** 线型（与 ChartLegend 同源，默认 solid）。 */
	readonly lineStyle?: CockpitLineStyle;
	/** 序列形态：线（默认，color 生效）或蜡烛（涨跌色走 Market 域 token）。 */
	readonly kind?: "line" | "candle";
	/** 图例读数格式化（与页面 KPI 同口径，如净值 4 位小数、百分比带符号）。 */
	readonly format?: (value: number) => string;
	/** 价格轴（双轴序列，如 IC 左轴 + 滚动 IR 右轴）；缺省右轴。 */
	readonly priceScaleId?: "left" | "right";
};

/** 主图（pane 0）叠加线，如 MA/Donchian 轨道/ETF 净值。 */
export type CockpitOverlay = {
	readonly id: string;
	readonly points: readonly CockpitBar[];
	readonly color: string;
	readonly lineWidth?: 1 | 2 | 3 | 4;
	/** 线型（默认 solid）。 */
	readonly lineStyle?: CockpitLineStyle;
	/** 图例标签（缺省用 id）：叠加线身份在图例可读，不靠颜色猜。 */
	readonly label?: string;
	/** 图例读数格式化（如净值 4 位小数）。 */
	readonly format?: (value: number) => string;
};

/** 独立副图（新 pane），与主图共享时间轴，如 MACD/RSI/ATR/超额/回撤。 */
export type CockpitSubPaneSeries = {
	readonly id: string;
	readonly points: readonly CockpitBar[];
	readonly color: string;
	/** 柱状（如 MACD histogram、回撤水下柱，涨跌色）或线（默认）。 */
	readonly kind?: "line" | "histogram";
	/** 线型（仅 line 序列生效，默认 solid）。 */
	readonly lineStyle?: CockpitLineStyle;
	/** 图例读数标签（缺省用 id）。 */
	readonly label?: string;
	/** 图例读数格式化（与页面 KPI 同口径）。 */
	readonly format?: (value: number) => string;
};

export type CockpitSubPane = {
	readonly id: string;
	readonly label: string;
	readonly series: readonly CockpitSubPaneSeries[];
	/** 相对高度权重（基准 96；pane 实际像素随 stretch 因子分配，主图始终占主导）。 */
	readonly height?: number;
};

/** 主图（pane 0）横向区间底色，如回撤 peak→trough 区间；from/to 为 Unix 秒。 */
export type CockpitBand = {
	readonly id: string;
	readonly from: number;
	readonly to: number;
	/** CSS token 引用（canvas 经 useChartTheme 解析并降透明度）。 */
	readonly color: string;
};

/** 主图（pane 0）时间×价格矩形区（支撑/阻力/ICT FVG/MAE·MFE 带等）。 */
export type CockpitPriceZone = {
	readonly id: string;
	readonly from: number;
	readonly to: number;
	/** 可选 PIT 确认时间戳（如第 3 根 K 线收盘后可见）；Bar Replay 按确认时间防剧透。 */
	readonly confirmedTime?: number | undefined;
	readonly lowPrice: number;
	readonly highPrice: number;
	/** CSS token 引用（canvas 经 useChartTheme 解析）。 */
	readonly color: string;
	readonly label?: string;
};

export type CockpitMarkerKind = "buy" | "sell" | "signal" | "swing_high" | "swing_low";

/** 主序列上的事件标记（买卖点、模型信号日、PA Swing H/L）。 */
export type CockpitMarker = {
	readonly id: string;
	readonly time: number;
	/** 可选 PIT 确认时间戳（如 Swing H/L 需后序 K 线确认）；Bar Replay 按确认时间防剧透。 */
	readonly confirmedTime?: number | undefined;
	readonly direction?: "buy" | "sell" | undefined;
	/** 语义类型；省略时回退 direction（向后兼容）。 */
	readonly kind?: CockpitMarkerKind | undefined;
	/** 标记悬停/图例短标签（如 "买入 400 股" / "模型信号" / "SH"）。 */
	readonly label?: string | undefined;
};

export type ChartCockpitIdentity = {
	readonly dataSourceName: string;
	readonly asOfIso?: string | null;
	readonly snapshotId?: string | null;
	readonly calendarSnapshotIds?: string | null;
	readonly missingSessions?: readonly string[];
	readonly adjustment?: string | null;
	readonly period?: string | null;
	readonly knowledgeCutoff?: string | null;
	readonly publicationCutoff?: string | null;
};

export type ChartCockpitProps = {
	readonly chartId: string;
	readonly rangeId: string;
	readonly ariaLabel: string;
	readonly series: readonly CockpitSeriesSpec[];
	readonly identity: ChartCockpitIdentity;
	readonly showVolumePane?: boolean;
	readonly overlays?: readonly CockpitOverlay[];
	/** 可选基准/标的对比叠加序列（如沪深300），开启时自动切百分比刻度同起点对比。 */
	readonly comparisonSeries?: readonly CockpitSeriesSpec[];
	/** 受控基准对比开关（传入时由外层工具栏同步）。 */
	readonly comparisonActive?: boolean;
	readonly onComparisonActiveChange?: (active: boolean) => void;
	/** 按标的持久化画线标注的 localStorage 键（切股或刷新不丢失）。 */
	readonly drawingPersistenceKey?: string | null;
	/** 启用右侧 17%–25% 决策留白槽（Decision Margin）。 */
	readonly decisionMargin?: boolean;
	/** 涨跌停临近提示配置（距涨跌停 2.5% 内自动浮现天花板/地板线）。 */
	readonly limitBand?: { readonly prevClose: number; readonly limitRatio?: number } | null;
	/** 图上可直接拖拽的 ◇ 试算入场/止损线（吸附 0.01/0.001 价位）。 */
	readonly trialLevels?: {
		readonly entry?: number | null;
		readonly stop?: number | null;
		readonly tickSize?: number;
		readonly onTrialLevelChange?: (kind: "entry" | "stop", price: number) => void;
	} | null;
	readonly subPanes?: readonly CockpitSubPane[];
	readonly bands?: readonly CockpitBand[];
	/** 主图价格区间矩形（支撑/阻力/箱体）。 */
	readonly priceZones?: readonly CockpitPriceZone[];
	/** LWC ISeriesPrimitive #1: 日内/交易参考线（PDH/PDL/PDC/ORB-15/VWAP/止损/计划价）。 */
	readonly referenceLines?: readonly ReferenceLineSpec[];
	/** LWC ISeriesPrimitive #2: 右侧 14% 宽度 32 档成交量分布（VPOC/VAH/VAL，随 PNG 导出保留）。 */
	readonly volumeProfile?: VolumeProfileSpec | null;
	/** LWC ISeriesPrimitive #3: 防碰撞右侧价签优先级引擎（stop > plan/cost > drift > prevClose > note）。 */
	readonly priceLabels?: readonly CollisionPriceLabelSpec[];
	/** LWC ISeriesPrimitive #4: 计划价 ↔ 现价/成交价偏移连接括号（在途空心柱自动由 isComplete=false 派生）。 */
	readonly offsetBracket?: OffsetBracketSpec | null;
	/** 受控钉住交易日（Unix 秒）；传入时由外部状态/URL 驱动钉住竖线，不重置缩放。 */
	readonly pinnedTime?: number | null;
	/** 钉住交易日变更回调（点击或 Enter 钉住，再次点击或 Esc 取消）。 */
	readonly onPinTimeChange?: (time: number | null) => void;
	/** 显式选中的对比区间（Unix 秒），在主图渲染半透明窗带，与滚轮缩放严格解耦。 */
	readonly selectedRange?: { readonly from: number; readonly to: number } | null;
	/** 显式框选对比区间回调（提供时拖拽框选仅更新对比区间，不改写缩放视窗）。 */
	readonly onRangeSelect?: (range: { readonly from: number; readonly to: number } | null) => void;
	/** 开启曲线右端直接标注名称与终值（防重叠并同步进入 PNG 导出）。 */
	readonly showRightEndLabels?: boolean;
	/** 主序列事件标记（买卖点）；点击标记时回调 onMarkerClick。 */
	readonly markers?: readonly CockpitMarker[];
	readonly onMarkerClick?: (marker: CockpitMarker) => void;
	/** 初始定位（Unix 秒）：优先于 fitContent，把该时点滚到可视区中心（下钻定位）。 */
	readonly initialFocusTime?: number | null;
	readonly asOf?: { readonly time: number; readonly label?: string } | null;
	/** as_of 是服务端决策时钟而非数据观测新鲜度时置 true：不渲染
	 * 观测年龄徽标，陈旧状态由页面面板按 stale_reason 表达。 */
	readonly asOfIsDecisionClock?: boolean;
	/** 实时数据透明度时变（live 1.0 → expired 0.25）；默认关闭，EOD 图表只用水位线 + stale 徽标。 */
	readonly freshnessFade?: boolean;
	readonly timeVisible?: boolean;
	readonly height?: number;
	/** 注入当前时间（测试固定新鲜度）；默认 Date.now()。 */
	readonly nowMs?: number;
	readonly exportName?: string;
	readonly hideCsvExport?: boolean;
	readonly beforeExport?: () => Promise<boolean>;
};

// Pane 高度用 stretch 因子分配（库原生语义），不用像素 setHeight：内容
// effect 重填时新 pane 尚未布局（高度 0），像素换算会除以 0 得到退化的
// stretch 分布，最后一个 pane（量图）吸走全部剩余高度——缩放后量图反超
// 主图的正源。比例：主图始终占主导（3），量图约 1/4（1），指标副图按
// 声明高度相对 96px 基准折算。
const PRICE_PANE_STRETCH = 3;
const VOLUME_PANE_STRETCH = 1;
const SUB_PANE_HEIGHT = 96;
// 空默认值必须用稳定引用：每次渲染新建数组会让内容 effect 失稳（重跑→fitContent 重置区间）。
const EMPTY_OVERLAYS: readonly CockpitOverlay[] = [];
const EMPTY_SUBPANES: readonly CockpitSubPane[] = [];
const EMPTY_BANDS: readonly CockpitBand[] = [];
const EMPTY_PRICE_ZONES: readonly CockpitPriceZone[] = [];
const EMPTY_MARKERS: readonly CockpitMarker[] = [];
const EMPTY_REFERENCE_LINES: readonly ReferenceLineSpec[] = [];
const EMPTY_PRICE_LABELS: readonly CollisionPriceLabelSpec[] = [];
const EMPTY_COMPARISON_SERIES: readonly CockpitSeriesSpec[] = [];

export type ChartScaleMode = "normal" | "log" | "percent";
export type ChartDrawingTool = "pointer" | "horizontal" | "trendline" | "ruler";

function toLwcPriceScaleMode(mode: ChartScaleMode): PriceScaleMode {
	if (mode === "log") return PriceScaleMode.Logarithmic;
	if (mode === "percent") return PriceScaleMode.Percentage;
	return PriceScaleMode.Normal;
}

function toLwcLineStyle(style?: CockpitLineStyle): LineStyle {
	if (style === "dashed") return LineStyle.Dashed;
	if (style === "dotted") return LineStyle.Dotted;
	return LineStyle.Solid;
}

function formatCompactMoney(value: number): string {
	const abs = Math.abs(value);
	const sign = value < 0 ? "−" : "";
	if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)}亿`;
	if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(1)}万`;
	return `${sign}${abs.toFixed(0)}`;
}

function formatSignedFlow(value: number): string {
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	const abs = Math.abs(value);
	if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)}亿`;
	if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(1)}万`;
	return `${sign}${abs.toFixed(0)}`;
}

function formatDayLabel(unixSeconds: number): string {
	if (!Number.isFinite(unixSeconds)) return "";
	return new Date(unixSeconds * 1000).toISOString().slice(0, 10);
}
const AFFORDANCES = "crosshair tooltip zoom-pan linked-time-range";

type Readout = {
	readonly time: number;
	readonly values: readonly (number | null)[];
	readonly overlayValues: readonly (number | null)[];
	readonly subValues: readonly (number | null)[];
	readonly volume: number | null;
};

/** time → close/volume 查找索引：数据变更时构建一次，crosshair mousemove 上 O(1) 读数。 */
type ReadoutIndex = {
	readonly seriesValues: readonly ReadonlyMap<number, number | null>[];
	readonly overlayValues: readonly ReadonlyMap<number, number | null>[];
	readonly subPaneValues: readonly ReadonlyMap<number, number | null>[];
	readonly volume: ReadonlyMap<number, number | null>;
	readonly sortedTimes: readonly number[];
};

function buildCloseIndex(bars: readonly CockpitBar[]): ReadonlyMap<number, number | null> {
	const index = new Map<number, number | null>();
	for (const bar of bars) {
		if (!index.has(bar.time)) index.set(bar.time, bar.close);
	}
	return index;
}

function buildVolumeIndex(bars: readonly CockpitBar[]): ReadonlyMap<number, number | null> {
	const index = new Map<number, number | null>();
	for (const bar of bars) {
		if (!index.has(bar.time)) index.set(bar.time, bar.volume);
	}
	return index;
}

function buildReadoutIndex(
	series: readonly CockpitSeriesSpec[],
	overlays: readonly CockpitOverlay[],
	subPanes: readonly CockpitSubPane[],
): ReadoutIndex {
	const timeSet = new Set<number>();
	for (const spec of series) {
		for (const bar of spec.bars) timeSet.add(bar.time);
	}
	for (const overlay of overlays) {
		for (const pt of overlay.points) timeSet.add(pt.time);
	}
	for (const pane of subPanes) {
		for (const paneSeries of pane.series) {
			for (const pt of paneSeries.points) timeSet.add(pt.time);
		}
	}
	return {
		seriesValues: series.map((spec) => buildCloseIndex(spec.bars)),
		overlayValues: overlays.map((overlay) => buildCloseIndex(overlay.points)),
		subPaneValues: subPanes.flatMap((pane) => pane.series.map((paneSeries) => buildCloseIndex(paneSeries.points))),
		volume: buildVolumeIndex(series[0]?.bars ?? []),
		sortedTimes: [...timeSet].sort((a, b) => a - b),
	};
}

function readoutAtIndex(index: ReadoutIndex, time: number): Readout | null {
	if (index.seriesValues.length === 0 && index.overlayValues.length === 0 && index.subPaneValues.length === 0) {
		return null;
	}
	return {
		time,
		values: index.seriesValues.map((closeByTime) => closeByTime.get(time) ?? null),
		overlayValues: index.overlayValues.map((closeByTime) => closeByTime.get(time) ?? null),
		subValues: index.subPaneValues.map((closeByTime) => closeByTime.get(time) ?? null),
		volume: index.volume.get(time) ?? null,
	};
}

function lastReadoutTime(series: readonly CockpitSeriesSpec[], subPanes: readonly CockpitSubPane[]): number | null {
	// 锚点跨全部序列取最晚非空点：首序列可能合法为空（如 404 run 的空 bars），
	// 不应让初始读数恒为 —（多 run 叠加时其余序列仍有数据）。
	let latest: number | null = null;
	for (const spec of series) {
		const time = lastNonNullClose(spec.bars)?.time;
		if (time !== undefined && (latest === null || time > latest)) latest = time;
	}
	if (latest !== null) return latest;
	return subPanes.length > 0 ? (lastNonNullClose(subPanes[0]?.series[0]?.points ?? [])?.time ?? null) : null;
}

function exportIdentity(
	identity: ChartCockpitIdentity,
	asOf: ChartCockpitProps["asOf"],
	nowMs: number,
): ChartExportIdentity {
	let productVersion = "unknown";
	try {
		productVersion = readWebBuildMetadata().productVersion;
	} catch {
		// 无构建元数据注入的环境（纯静态预览）回落 unknown，不阻断导出。
	}
	return {
		asOf: asOf?.time ?? null,
		asOfIso: identity.asOfIso ?? null,
		snapshotId: identity.snapshotId ?? null,
		calendarSnapshotIds: identity.calendarSnapshotIds ?? null,
		missingSessions: identity.missingSessions ?? [],
		adjustment: identity.adjustment ?? null,
		period: identity.period ?? null,
		knowledgeCutoff: identity.knowledgeCutoff ?? null,
		publicationCutoff: identity.publicationCutoff ?? null,
		dataSourceName: identity.dataSourceName,
		productVersion,
		exportedAtMs: nowMs,
	};
}

function downloadBlob(blob: Blob, filename: string): void {
	const url = URL.createObjectURL(blob);
	const anchor = document.createElement("a");
	anchor.href = url;
	anchor.download = filename;
	anchor.click();
	URL.revokeObjectURL(url);
}

export function ChartCockpit(props: ChartCockpitProps) {
	const {
		chartId,
		rangeId,
		ariaLabel,
		series,
		identity,
		showVolumePane = false,
		overlays = EMPTY_OVERLAYS,
		comparisonSeries = EMPTY_COMPARISON_SERIES,
		comparisonActive,
		onComparisonActiveChange,
		drawingPersistenceKey = null,
		decisionMargin = false,
		limitBand = null,
		trialLevels = null,
		subPanes = EMPTY_SUBPANES,
		bands = EMPTY_BANDS,
		priceZones = EMPTY_PRICE_ZONES,
		referenceLines = EMPTY_REFERENCE_LINES,
		volumeProfile = null,
		priceLabels = EMPTY_PRICE_LABELS,
		offsetBracket = null,
		pinnedTime: controlledPinnedTime,
		selectedRange = null,
		onRangeSelect,
		showRightEndLabels = false,
		markers = EMPTY_MARKERS,
		initialFocusTime = null,
		asOf = null,
		asOfIsDecisionClock = false,
		freshnessFade = false,
		timeVisible = false,
		height = 320,
		nowMs,
		exportName,
		hideCsvExport = false,
		beforeExport,
	} = props;
	const theme = useChartTheme();
	const themeRef = useRef(theme);
	themeRef.current = theme;
	const hostRef = useRef<HTMLDivElement | null>(null);
	const chartRef = useRef<IChartApi | null>(null);
	const watermarkRef = useRef<AsOfWatermark | null>(null);
	const pinnedWatermarkRef = useRef<AsOfWatermark | null>(null);
	const bandsRef = useRef<PaneBands | null>(null);
	const selectionBandRef = useRef<PaneBands | null>(null);
	const priceZonesRef = useRef<PriceZones | null>(null);
	const rightEndLabelsRef = useRef<RightEndLabels | null>(null);
	const primarySeriesRef = useRef<ISeriesApi<SeriesType, Time> | null>(null);
	const contentSeriesRef = useRef<ISeriesApi<SeriesType, Time>[]>([]);
	const lastVisibleRangeRef = useRef<LogicalRange | null>(null);
	const prevDatasetKeyRef = useRef<string | null>(null);
	const [scaleMode, setScaleMode] = useState<ChartScaleMode>("normal");
	const [uncontrolledShowComparison, setUncontrolledShowComparison] = useState(false);
	const showComparison = comparisonActive !== undefined ? comparisonActive : uncontrolledShowComparison;
	const setShowComparison = useCallback(
		(next: boolean | ((prev: boolean) => boolean)) => {
			const resolved = typeof next === "function" ? next(showComparison) : next;
			if (comparisonActive === undefined) setUncontrolledShowComparison(resolved);
			onComparisonActiveChange?.(resolved);
		},
		[comparisonActive, onComparisonActiveChange, showComparison],
	);
	const [drawingTool, setDrawingTool] = useState<ChartDrawingTool>("pointer");
	const [drawingsState, setDrawingsState] = useState<{
		readonly key: string | null | undefined;
		readonly items: readonly ChartDrawingItem[];
	}>(() => ({
		key: drawingPersistenceKey,
		items: readPersistedDrawings(drawingPersistenceKey),
	}));
	const drawings = useMemo<readonly ChartDrawingItem[]>(
		() =>
			drawingsState.key === drawingPersistenceKey ? drawingsState.items : readPersistedDrawings(drawingPersistenceKey),
		[drawingPersistenceKey, drawingsState],
	);
	const updateDrawings = useCallback(
		(updater: readonly ChartDrawingItem[] | ((prev: readonly ChartDrawingItem[]) => readonly ChartDrawingItem[])) => {
			setDrawingsState((prev) => {
				const base = prev.key === drawingPersistenceKey ? prev.items : readPersistedDrawings(drawingPersistenceKey);
				const nextItems = typeof updater === "function" ? updater(base) : updater;
				return { key: drawingPersistenceKey, items: nextItems };
			});
		},
		[drawingPersistenceKey],
	);
	const updateDrawingsRef = useRef(updateDrawings);
	updateDrawingsRef.current = updateDrawings;
	const [draggingTrial, setDraggingTrial] = useState<"entry" | "stop" | null>(null);
	const [trialCoords, setTrialCoords] = useState<{ readonly entryY: number | null; readonly stopY: number | null }>({
		entryY: null,
		stopY: null,
	});

	useEffect(() => {
		setDrawingsState((prev) =>
			prev.key === drawingPersistenceKey
				? prev
				: { key: drawingPersistenceKey, items: readPersistedDrawings(drawingPersistenceKey) },
		);
	}, [drawingPersistenceKey]);

	useEffect(() => {
		if (!drawingPersistenceKey || drawingsState.key !== drawingPersistenceKey) return;
		writePersistedDrawings(drawingPersistenceKey, drawingsState.items);
	}, [drawingPersistenceKey, drawingsState]);
	const pendingAnchorRef = useRef<{ readonly time: number; readonly price: number } | null>(null);
	const drawingToolRef = useRef<ChartDrawingTool>("pointer");
	drawingToolRef.current = drawingTool;
	const effectiveScaleMode: ChartScaleMode = showComparison && comparisonSeries.length > 0 ? "percent" : scaleMode;
	const effectiveSeries = useMemo(
		() => (showComparison && comparisonSeries.length > 0 ? [...series, ...comparisonSeries] : series),
		[series, comparisonSeries, showComparison],
	);
	const seriesDatasetKey = useMemo(
		() =>
			`${chartId}|${series.map((spec) => `${spec.id}:${spec.bars.length}:${spec.bars[0]?.time ?? ""}:${spec.bars.at(-1)?.time ?? ""}`).join("|")}`,
		[chartId, series],
	);
	const attachedSeriesPrimitivesRef = useRef<{
		readonly series: ISeriesApi<SeriesType, Time>;
		readonly primitives: readonly ISeriesPrimitive<Time>[];
	} | null>(null);
	const detachSeriesPrimitives = useCallback(() => {
		const active = attachedSeriesPrimitivesRef.current;
		if (!active) return;
		if (typeof active.series.detachPrimitive === "function") {
			for (const primitive of active.primitives) {
				active.series.detachPrimitive(primitive);
			}
		}
		attachedSeriesPrimitivesRef.current = null;
	}, []);
	const applyingLinkedRangeRef = useRef(false);
	const applyingLinkedCrosshairRef = useRef(false);
	const propsRef = useRef(props);
	propsRef.current = props;

	const [visibleRangeLabel, setVisibleRangeLabel] = useState("");
	// 诊断契约：各 pane 实际像素高度（主图应始终占主导；量图约 1/4）。
	const [paneHeightsLabel, setPaneHeightsLabel] = useState("");
	const publishPaneHeights = useCallback(() => {
		const chart = chartRef.current;
		if (!chart || chart.panes().length === 0) return;
		setPaneHeightsLabel(
			chart
				.panes()
				.map((pane) => `${pane.getHeight()}:${pane.getStretchFactor().toFixed(3)}`)
				.join(","),
		);
	}, []);
	// 读数索引随数据重建一次；mousemove 联动回调经 ref 取最新索引，O(1) 查值。
	const readoutIndex = useMemo(
		() => buildReadoutIndex(effectiveSeries, overlays, subPanes),
		[effectiveSeries, overlays, subPanes],
	);
	const readoutIndexRef = useRef(readoutIndex);
	readoutIndexRef.current = readoutIndex;
	const initialReadout = useMemo(
		() => readoutAtIndex(readoutIndex, lastReadoutTime(effectiveSeries, subPanes) ?? 0),
		[readoutIndex, effectiveSeries, subPanes],
	);
	// 十字线分离“悬停预览”与“点击/Enter 钉住日”：移出悬停回到钉住日（无钉住则回最新有效点）。
	const isControlledPinned = controlledPinnedTime !== undefined;
	const [hoverTime, setHoverTime] = useState<number | null>(null);
	const [uncontrolledPinnedTime, setUncontrolledPinnedTime] = useState<number | null>(null);
	const pinnedTime = isControlledPinned ? (controlledPinnedTime ?? null) : uncontrolledPinnedTime;
	const [selection, setSelection] = useState<{ readonly from: number; readonly to: number } | null>(null);
	const [dragSelectArmed, setDragSelectArmed] = useState(false);
	const updatePinnedTime = useCallback(
		(next: number | null) => {
			if (!isControlledPinned) {
				setUncontrolledPinnedTime(next);
			}
			propsRef.current.onPinTimeChange?.(next);
		},
		[isControlledPinned],
	);
	const updatePinnedTimeRef = useRef(updatePinnedTime);
	updatePinnedTimeRef.current = updatePinnedTime;
	const pinnedTimeRef = useRef<number | null>(null);
	pinnedTimeRef.current = pinnedTime;
	const effectiveReadoutTime = hoverTime ?? pinnedTime;
	const activeReadout =
		effectiveReadoutTime === null ? initialReadout : readoutAtIndex(readoutIndex, effectiveReadoutTime);
	const primaryBars = series[0]?.bars ?? [];
	const activeBarIndex = activeReadout ? primaryBars.findIndex((bar) => bar.time === activeReadout.time) : -1;
	const activePriceBar = activeBarIndex >= 0 ? primaryBars[activeBarIndex] : undefined;
	const previousPriceBar = useMemo(() => {
		if (activeBarIndex <= 0) return null;
		for (let idx = activeBarIndex - 1; idx >= 0; idx -= 1) {
			const candidate = primaryBars[idx];
			if (candidate && candidate.close !== null) return candidate;
		}
		return null;
	}, [activeBarIndex, primaryBars]);
	const dataWindowChangePct =
		activePriceBar && activePriceBar.close !== null && previousPriceBar?.close
			? ((activePriceBar.close - previousPriceBar.close) / previousPriceBar.close) * 100
			: null;
	const showCandleDataWindow =
		activePriceBar !== undefined &&
		activePriceBar.close !== null &&
		(series[0]?.kind === "candle" || activePriceBar.open !== undefined);
	// 新鲜度时变的「当前时刻」：注入 nowMs（测试）固定，否则随 30s 心跳推进，
	// 使 live→expired 分档在会话中随数据老化刷新。
	const [effectiveNowMs, setEffectiveNowMs] = useState(() => nowMs ?? Date.now());
	useEffect(() => {
		if (!freshnessFade || nowMs !== undefined) return;
		const timer = window.setInterval(() => setEffectiveNowMs(Date.now()), 30_000);
		return () => window.clearInterval(timer);
	}, [freshnessFade, nowMs]);

	const stale = asOf !== null && effectiveNowMs - asOf.time * 1000 >= FRESHNESS_THRESHOLDS.stale;
	// 缺口标注跨全部序列并集：任一序列的内部断点都要在状态条可见，不只看首序列
	const gaps = useMemo(() => mergedGapRanges(series.map((spec) => spec.bars)), [series]);

	const applyLinkedCrosshair = useCallback((time: Time | null) => {
		const chart = chartRef.current;
		if (!chart) return;
		if (time === null) {
			chart.clearCrosshairPosition();
			setHoverTime(null);
			return;
		}
		const seconds = typeof time === "number" ? time : null;
		if (seconds === null) return;
		const readoutRow = readoutAtIndex(readoutIndexRef.current, seconds);
		const lastValue =
			readoutRow?.values.find((value) => value !== null) ??
			lastNonNullClose(propsRef.current.series[0]?.bars ?? [])?.close;
		if (primarySeriesRef.current && lastValue !== null && lastValue !== undefined) {
			applyingLinkedCrosshairRef.current = true;
			chart.setCrosshairPosition(lastValue, time, primarySeriesRef.current);
			window.setTimeout(() => {
				applyingLinkedCrosshairRef.current = false;
			}, 0);
			if (readoutRow) setHoverTime(readoutRow.time);
		}
	}, []);

	const hasLeftPriceScale = series.some((spec) => spec.priceScaleId === "left");

	// 图表实例生命周期：仅在 rangeId/chartId/结构性轴选项变化时重建；主题切换原地 applyOptions 不销毁缩放状态。
	useEffect(() => {
		const host = hostRef.current;
		if (!host) return;
		const initialTheme = themeRef.current;
		const crosshairLabelBg = initialTheme.resolve("var(--action-primary-bg)");
		const chart = createChart(host, {
			autoSize: true,
			layout: {
				background: { type: ColorType.Solid, color: initialTheme.background },
				textColor: initialTheme.axisText,
				panes: {
					separatorColor: initialTheme.axisLine,
					separatorHoverColor: initialTheme.crosshair,
					enableResize: true,
				},
				attributionLogo: false,
			},
			grid: { vertLines: { color: initialTheme.grid }, horzLines: { color: initialTheme.grid } },
			crosshair: {
				mode: CrosshairMode.Normal,
				vertLine: { color: initialTheme.crosshair, style: LineStyle.Dashed, labelBackgroundColor: crosshairLabelBg },
				horzLine: { color: initialTheme.crosshair, style: LineStyle.Dashed, labelBackgroundColor: crosshairLabelBg },
			},
			// 左轴默认不可见（LWC 把显式 left 序列当 overlay 渲染、无刻度）；
			// 有序列声明左轴时启用，保证数值参照系（12_ditto_data_views_spec §15.3）。
			...(hasLeftPriceScale ? { leftPriceScale: { borderColor: initialTheme.axisLine, visible: true } } : {}),
			rightPriceScale: { borderColor: initialTheme.axisLine },
			...(timeVisible
				? {
						localization: {
							timeFormatter: (time: Time) => (typeof time === "number" ? formatBarTimestamp(time, true) : String(time)),
						},
					}
				: {}),
			timeScale: {
				borderColor: initialTheme.axisLine,
				timeVisible,
				secondsVisible: false,
				rightOffset: decisionMargin ? 20 : showRightEndLabels ? 18 : 4,
			},
		});
		chartRef.current = chart;
		const watermark = new AsOfWatermark({
			time: 0 as Time,
			label: "",
			lineColor: initialTheme.crosshair,
			labelColor: initialTheme.axisText,
		});
		watermarkRef.current = watermark;
		chart.panes()[0]?.attachPrimitive(watermark);
		const paneBands = new PaneBands({ ranges: [] });
		bandsRef.current = paneBands;
		chart.panes()[0]?.attachPrimitive(paneBands);
		const selectionBand = new PaneBands({ ranges: [] });
		selectionBandRef.current = selectionBand;
		chart.panes()[0]?.attachPrimitive(selectionBand);
		const priceZonesPrimitive = new PriceZones({ zones: [], priceToCoordinate: () => null });
		priceZonesRef.current = priceZonesPrimitive;
		chart.panes()[0]?.attachPrimitive(priceZonesPrimitive);
		const rightEndLabelsPrimitive = new RightEndLabels({
			items: [],
			priceToCoordinate: () => null,
			backgroundColor: initialTheme.background,
			borderColor: initialTheme.axisLine,
			textColor: initialTheme.axisText,
		});
		rightEndLabelsRef.current = rightEndLabelsPrimitive;
		chart.panes()[0]?.attachPrimitive(rightEndLabelsPrimitive);
		const pinnedWatermark = new AsOfWatermark({
			time: 0 as Time,
			label: "",
			lineColor: "transparent",
			labelColor: "transparent",
		});
		pinnedWatermarkRef.current = pinnedWatermark;
		chart.panes()[0]?.attachPrimitive(pinnedWatermark);

		const timeScale = chart.timeScale();
		timeScale.subscribeVisibleLogicalRangeChange((range) => {
			if (range) {
				lastVisibleRangeRef.current = range;
				setVisibleRangeLabel(`${range.from.toFixed(1)},${range.to.toFixed(1)}`);
			}
			publishPaneHeights();
			if (range && !applyingLinkedRangeRef.current) {
				broadcastVisibleRange(rangeId, chartId, range);
			}
		});
		chart.subscribeCrosshairMove((param: MouseEventParams<Time>) => {
			const seconds = typeof param.time === "number" ? param.time : null;
			if (applyingLinkedCrosshairRef.current) return;
			if (seconds === null || !param.point) {
				setHoverTime(null);
				broadcastCrosshairTime(rangeId, chartId, null);
				return;
			}
			setHoverTime(seconds);
			broadcastCrosshairTime(rangeId, chartId, param.time ?? null);
		});
		// 点击时点：画线模式优先落点；否则优先命中事件标记（买卖点）或切换钉住交易日。
		chart.subscribeClick((param: MouseEventParams<Time>) => {
			const seconds = typeof param.time === "number" ? param.time : null;
			if (seconds === null || !param.point) return;
			const activeTool = drawingToolRef.current;
			if (activeTool !== "pointer") {
				const primary = primarySeriesRef.current;
				const coordToPrice =
					primary && typeof primary.coordinateToPrice === "function" ? primary.coordinateToPrice(param.point.y) : null;
				const fallbackPrice = readoutAtIndex(readoutIndexRef.current, seconds)?.values[0] ?? null;
				const price = coordToPrice !== null && Number.isFinite(coordToPrice) ? coordToPrice : fallbackPrice;
				if (price !== null && Number.isFinite(price)) {
					if (activeTool === "horizontal") {
						updateDrawingsRef.current((prev) => [
							...prev,
							{ id: `h-${Date.now()}-${prev.length}`, kind: "horizontal", price, label: "水平线" },
						]);
						setDrawingTool("pointer");
						return;
					}
					const pending = pendingAnchorRef.current;
					if (!pending) {
						pendingAnchorRef.current = { time: seconds, price };
						return;
					}
					const timeline = readoutIndexRef.current.sortedTimes;
					const i1 = timeline.indexOf(pending.time);
					const i2 = timeline.indexOf(seconds);
					const barsCount = i1 >= 0 && i2 >= 0 ? Math.abs(i2 - i1) : 1;
					const nextItem: ChartDrawingItem =
						activeTool === "trendline"
							? {
									id: `t-${Date.now()}`,
									kind: "trendline",
									startTime: pending.time,
									startPrice: pending.price,
									endTime: seconds,
									endPrice: price,
								}
							: {
									id: `r-${Date.now()}`,
									kind: "ruler",
									startTime: pending.time,
									startPrice: pending.price,
									endTime: seconds,
									endPrice: price,
									barsCount,
								};
					pendingAnchorRef.current = null;
					updateDrawingsRef.current((prev) => [...prev, nextItem]);
					setDrawingTool("pointer");
					return;
				}
			}
			const hit = propsRef.current.markers?.find((marker) => marker.time === seconds);
			if (hit) {
				propsRef.current.onMarkerClick?.(hit);
				return;
			}
			const nextPin = pinnedTimeRef.current === seconds ? null : seconds;
			updatePinnedTimeRef.current(nextPin);
		});

		const leave = joinRangeGroup(rangeId, {
			id: chartId,
			applyVisibleRange: (range: LogicalRange) => {
				const current = timeScale.getVisibleLogicalRange();
				if (current && Math.abs(current.from - range.from) < 0.01 && Math.abs(current.to - range.to) < 0.01) {
					return;
				}
				applyingLinkedRangeRef.current = true;
				timeScale.setVisibleLogicalRange(range);
				window.setTimeout(() => {
					applyingLinkedRangeRef.current = false;
				}, 0);
			},
			onLinkedCrosshair: applyLinkedCrosshair,
		});

		return () => {
			detachSeriesPrimitives();
			leave();
			chart.remove();
			chartRef.current = null;
			primarySeriesRef.current = null;
			contentSeriesRef.current = [];
			watermarkRef.current = null;
			pinnedWatermarkRef.current = null;
			bandsRef.current = null;
			selectionBandRef.current = null;
			priceZonesRef.current = null;
			rightEndLabelsRef.current = null;
			prevDatasetKeyRef.current = null;
		};
	}, [
		rangeId,
		chartId,
		applyLinkedCrosshair,
		publishPaneHeights,
		timeVisible,
		showRightEndLabels,
		hasLeftPriceScale,
		detachSeriesPrimitives,
		decisionMargin,
	]);

	// 零销毁原地主题与刻度切换：保留当前缩放区间、十字星与拖拽状态。
	useEffect(() => {
		const chart = chartRef.current;
		if (!chart || typeof chart.applyOptions !== "function") return;
		const crosshairLabelBg = theme.resolve("var(--action-primary-bg)");
		chart.applyOptions({
			layout: {
				background: { type: ColorType.Solid, color: theme.background },
				textColor: theme.axisText,
				panes: { separatorColor: theme.axisLine, separatorHoverColor: theme.crosshair, enableResize: true },
			},
			grid: { vertLines: { color: theme.grid }, horzLines: { color: theme.grid } },
			crosshair: {
				mode: CrosshairMode.Normal,
				vertLine: { color: theme.crosshair, style: LineStyle.Dashed, labelBackgroundColor: crosshairLabelBg },
				horzLine: { color: theme.crosshair, style: LineStyle.Dashed, labelBackgroundColor: crosshairLabelBg },
			},
			...(hasLeftPriceScale ? { leftPriceScale: { borderColor: theme.axisLine, visible: true } } : {}),
			rightPriceScale: { borderColor: theme.axisLine, mode: toLwcPriceScaleMode(effectiveScaleMode) },
			timeScale: { borderColor: theme.axisLine },
		});
		if (typeof chart.priceScale === "function") {
			chart.priceScale("right").applyOptions({ mode: toLwcPriceScaleMode(effectiveScaleMode) });
		}
	}, [theme, effectiveScaleMode, hasLeftPriceScale]);

	const effectiveReferenceLines = useMemo(() => {
		const primaryTail = lastNonNullClose(series[0]?.bars ?? [])?.close ?? null;
		const limitLines = limitBand
			? computeLimitProximityLines({
					lastClose: primaryTail,
					prevClose: limitBand.prevClose,
					limitRatio: limitBand.limitRatio,
				})
			: [];
		const trialLines: ReferenceLineSpec[] = [];
		if (trialLevels?.entry != null && Number.isFinite(trialLevels.entry)) {
			trialLines.push({
				id: "trial-entry-drag",
				price: trialLevels.entry,
				label: `◇ 试算入场 ${trialLevels.entry.toFixed((trialLevels.tickSize ?? 0.01) < 0.01 ? 3 : 2)}`,
				color: "var(--status-warn-fg)",
				lineStyle: "dashed",
			});
		}
		if (trialLevels?.stop != null && Number.isFinite(trialLevels.stop)) {
			trialLines.push({
				id: "trial-stop-drag",
				price: trialLevels.stop,
				label: `◇ 试算止损 ${trialLevels.stop.toFixed((trialLevels.tickSize ?? 0.01) < 0.01 ? 3 : 2)}`,
				color: "var(--status-danger-fg)",
				lineStyle: "dashed",
			});
		}
		if (limitLines.length === 0 && trialLines.length === 0) return referenceLines;
		return [...referenceLines, ...limitLines, ...trialLines];
	}, [limitBand, referenceLines, series, trialLevels?.entry, trialLevels?.stop, trialLevels?.tickSize]);

	const sessionSeamBands = useMemo(() => {
		if (!timeVisible) return EMPTY_BANDS;
		const seams = computeIntradaySessionSeamTimes(series[0]?.bars ?? []);
		return seams.map((t, idx) => ({
			id: `session-seam-${idx}`,
			from: t,
			to: t,
			color: "var(--border-strong)",
		}));
	}, [series, timeVisible]);

	const pinnedAnchorDelta = useMemo(() => {
		const latestTime = lastNonNullClose(series[0]?.bars ?? [])?.time ?? null;
		const targetTime = hoverTime ?? latestTime;
		return computePinnedAnchorDelta({
			pinnedTime,
			targetTime,
			primarySeries: series[0],
			comparisonSeries: showComparison ? comparisonSeries[0] : undefined,
			timeVisible,
		});
	}, [comparisonSeries, hoverTime, pinnedTime, series, showComparison, timeVisible]);

	const syncTrialCoords = useCallback(() => {
		void visibleRangeLabel;
		void seriesDatasetKey;
		void effectiveScaleMode;
		void height;
		const primary = primarySeriesRef.current;
		if (!primary || typeof primary.priceToCoordinate !== "function" || !trialLevels) {
			setTrialCoords({ entryY: null, stopY: null });
			return;
		}
		const rawEntry =
			trialLevels.entry != null && Number.isFinite(trialLevels.entry)
				? (primary.priceToCoordinate(trialLevels.entry) as unknown)
				: null;
		const entryY = typeof rawEntry === "number" && Number.isFinite(rawEntry) ? rawEntry : null;
		const rawStop =
			trialLevels.stop != null && Number.isFinite(trialLevels.stop)
				? (primary.priceToCoordinate(trialLevels.stop) as unknown)
				: null;
		const stopY = typeof rawStop === "number" && Number.isFinite(rawStop) ? rawStop : null;
		setTrialCoords({ entryY, stopY });
	}, [effectiveScaleMode, height, seriesDatasetKey, trialLevels, visibleRangeLabel]);
	const syncTrialCoordsRef = useRef(syncTrialCoords);
	syncTrialCoordsRef.current = syncTrialCoords;

	useEffect(() => {
		syncTrialCoords();
	}, [syncTrialCoords]);

	useEffect(() => {
		if (!draggingTrial) return;
		const onWindowMouseMove = (event: MouseEvent) => {
			const host = hostRef.current;
			const primary = primarySeriesRef.current;
			const cb = propsRef.current.trialLevels?.onTrialLevelChange;
			if (!host || !primary || !cb || typeof primary.coordinateToPrice !== "function") return;
			const bounds = host.getBoundingClientRect();
			const y = event.clientY - bounds.top;
			const rawPrice = primary.coordinateToPrice(y);
			if (rawPrice !== null && Number.isFinite(rawPrice) && rawPrice > 0) {
				cb(draggingTrial, snapTrialPrice(rawPrice, propsRef.current.trialLevels?.tickSize ?? 0.01));
			}
		};
		const onWindowMouseUp = () => {
			setDraggingTrial(null);
		};
		window.addEventListener("mousemove", onWindowMouseMove);
		window.addEventListener("mouseup", onWindowMouseUp);
		return () => {
			window.removeEventListener("mousemove", onWindowMouseMove);
			window.removeEventListener("mouseup", onWindowMouseUp);
		};
	}, [draggingTrial]);

	const attachDecisionPrimitives = useCallback(() => {
		const primaryForPrimitives = primarySeriesRef.current;
		detachSeriesPrimitives();
		const chart = chartRef.current;
		if (chart) {
			const timeScale = chart.timeScale() as { applyOptions?: (opts: { rightOffset: number }) => void };
			if (typeof timeScale.applyOptions === "function") {
				timeScale.applyOptions({
					rightOffset: decisionMargin ? 20 : showRightEndLabels || priceLabels.length > 0 ? 18 : 4,
				});
			}
		}
		if (!primaryForPrimitives || typeof primaryForPrimitives.attachPrimitive !== "function") return;
		const nextPrimitives: ISeriesPrimitive<Time>[] = [];
		if (effectiveReferenceLines.length > 0) {
			const refOverlay = new ReferenceLinesOverlay({
				levels: effectiveReferenceLines.map((level) => ({
					...level,
					color: theme.resolve(level.color),
					...(level.bandFill ? { bandFill: theme.resolve(level.bandFill) } : {}),
				})),
			});
			primaryForPrimitives.attachPrimitive(refOverlay);
			nextPrimitives.push(refOverlay);
		}
		if (volumeProfile && volumeProfile.bins.length > 0) {
			const vpOverlay = new VolumeProfileOverlay({
				profile: volumeProfile,
				barColor: theme.resolve("var(--chart-vpoc-bar)"),
				vpocColor: theme.resolve("var(--chart-vpoc)"),
				vpocLineColor: theme.resolve("var(--brand-accent)"),
				valueAreaLineColor: theme.axisText,
				rightInsetPx: priceLabels.length > 0 || offsetBracket !== null ? 112 : 0,
				buyColor: withAlpha(theme.up, 0.3),
				sellColor: withAlpha(theme.down, 0.3),
			});
			primaryForPrimitives.attachPrimitive(vpOverlay);
			nextPrimitives.push(vpOverlay);
		}
		if (priceLabels.length > 0) {
			const labelsOverlay = new CollisionPriceLabelsOverlay({
				labels: priceLabels.map((item) => ({
					...item,
					color: theme.resolve(item.color),
				})),
				backgroundColor: theme.background,
				textColor: theme.resolve("var(--text-primary)"),
				solidTextColor: theme.resolve("var(--action-primary-fg)"),
			});
			primaryForPrimitives.attachPrimitive(labelsOverlay);
			nextPrimitives.push(labelsOverlay);
		}
		const tailBar = series[0]?.kind === "candle" ? series[0].bars.at(-1) : undefined;
		const liveBarSpec: LiveInFlightBarSpec | null =
			tailBar && tailBar.isComplete === false && tailBar.close !== null
				? {
						time: tailBar.time,
						open: tailBar.open ?? tailBar.close,
						high: tailBar.high ?? Math.max(tailBar.open ?? tailBar.close, tailBar.close),
						low: tailBar.low ?? Math.min(tailBar.open ?? tailBar.close, tailBar.close),
						close: tailBar.close,
						isComplete: false,
					}
				: null;
		if (offsetBracket || liveBarSpec) {
			const decisionOverlay = new DecisionBracketLiveBarOverlay({
				bracket: offsetBracket
					? {
							...offsetBracket,
							color: theme.resolve(offsetBracket.color),
							planColor: theme.resolve(offsetBracket.planColor),
						}
					: null,
				liveBar: liveBarSpec,
				backgroundColor: theme.background,
				upColor: theme.up,
				downColor: theme.down,
			});
			primaryForPrimitives.attachPrimitive(decisionOverlay);
			nextPrimitives.push(decisionOverlay);
		}
		if (drawings.length > 0) {
			const drawingOverlay = new DrawingToolsOverlay({
				drawings,
				accentColor: theme.resolve("var(--brand-accent)"),
				upColor: theme.up,
				downColor: theme.down,
				backgroundColor: theme.background,
				textColor: theme.resolve("var(--text-primary)"),
				fillUpColor: withAlpha(theme.up, 0.1),
				fillDownColor: withAlpha(theme.down, 0.1),
			});
			primaryForPrimitives.attachPrimitive(drawingOverlay);
			nextPrimitives.push(drawingOverlay);
		}
		if (nextPrimitives.length > 0) {
			attachedSeriesPrimitivesRef.current = { series: primaryForPrimitives, primitives: nextPrimitives };
		}
	}, [
		decisionMargin,
		detachSeriesPrimitives,
		drawings,
		effectiveReferenceLines,
		offsetBracket,
		priceLabels,
		series,
		showRightEndLabels,
		theme,
		volumeProfile,
	]);

	const attachDecisionPrimitivesRef = useRef(attachDecisionPrimitives);
	attachDecisionPrimitivesRef.current = attachDecisionPrimitives;
	const skipNextPrimitiveAttachRef = useRef(false);

	// 内容 effect：序列/水位线/成交量随数据、新鲜度或主题更新；同主数据集内切换指标/主题保留缩放区间。
	useEffect(() => {
		const chart = chartRef.current;
		if (!chart) return;
		const isSameDataset = prevDatasetKeyRef.current === seriesDatasetKey;
		const preservedRange = isSameDataset
			? (chart.timeScale().getVisibleLogicalRange() ?? lastVisibleRangeRef.current)
			: null;
		prevDatasetKeyRef.current = seriesDatasetKey;

		detachSeriesPrimitives();
		for (const existing of contentSeriesRef.current) {
			chart.removeSeries(existing);
		}
		contentSeriesRef.current = [];

		let primary: ISeriesApi<"Line", Time> | null = null;
		let primaryCandle: ISeriesApi<"Candlestick", Time> | null = null;
		const seriesApiById = new Map<string, ISeriesApi<"Line", Time>>();
		const addGapSafeLineSeries = (
			points: readonly CockpitBar[],
			options: Parameters<typeof chart.addSeries<"Line">>[1],
			paneIndex: number,
		): ISeriesApi<"Line", Time> => {
			const runs = splitContiguousLineRuns(points);
			if (runs.length <= 1) {
				const single = chart.addSeries(LineSeries, options, paneIndex);
				single.setData(toLineSeriesData(points));
				contentSeriesRef.current.push(single);
				return single;
			}
			// Preserve full whitespace timeline so LWC 5.x reserves gap width without drawing a connecting bridge line.
			const anchor = chart.addSeries(
				LineSeries,
				{
					color: "transparent",
					lineVisible: false,
					priceLineVisible: false,
					lastValueVisible: false,
					crosshairMarkerVisible: false,
					...(options?.priceScaleId ? { priceScaleId: options.priceScaleId } : {}),
				},
				paneIndex,
			);
			const sortedTimeline = [...points].sort((a, b) => a.time - b.time).map((bar) => ({ time: bar.time as Time }));
			anchor.setData(sortedTimeline);
			contentSeriesRef.current.push(anchor);
			let lastSeries: ISeriesApi<"Line", Time> = anchor;
			for (const run of runs) {
				const runSeries = chart.addSeries(LineSeries, options, paneIndex);
				runSeries.setData(toLineSeriesData(run));
				contentSeriesRef.current.push(runSeries);
				lastSeries = runSeries;
			}
			return lastSeries;
		};

		for (const spec of effectiveSeries) {
			if (spec.kind === "candle") {
				// 蜡烛为 EOD 语义：不做 freshness 分段（时变透明度仅用于实时线序列）。
				const candle = chart.addSeries(
					CandlestickSeries,
					{
						upColor: theme.up,
						downColor: theme.down,
						wickUpColor: theme.up,
						wickDownColor: theme.down,
						borderVisible: false,
						priceLineVisible: false,
						lastValueVisible: false,
					},
					0,
				);
				candle.setData(toCandleSeriesData(spec.bars));
				contentSeriesRef.current.push(candle);
				primaryCandle ??= candle;
				continue;
			}
			const baseColor = theme.resolve(spec.color);
			const segments: Array<{ bucket: FreshnessBucket; points: readonly CockpitBar[] }> = freshnessFade
				? splitByFreshness(spec.bars, effectiveNowMs)
				: [{ bucket: "live", points: spec.bars }];
			for (const segment of segments) {
				const line = addGapSafeLineSeries(
					segment.points,
					{
						color: withAlpha(baseColor, theme.freshness[segment.bucket]),
						lineWidth: spec.lineWidth ?? 2,
						lineStyle: toLwcLineStyle(spec.lineStyle),
						priceLineVisible: false,
						lastValueVisible: false,
						crosshairMarkerVisible: true,
						...(spec.priceScaleId ? { priceScaleId: spec.priceScaleId } : {}),
					},
					0,
				);
				seriesApiById.set(spec.id, line);
				if (!primary) {
					primary = line;
				}
			}
		}
		primarySeriesRef.current = primary ?? primaryCandle;
		syncTrialCoordsRef.current();
		// 绑定 4 个 LWC 5.x ISeriesPrimitive 原语至主序列（同时允许后续轻量原地刷新，不触发 fitContent 重置缩放窗口）。
		attachDecisionPrimitivesRef.current();
		skipNextPrimitiveAttachRef.current = true;
		// 主 pane 比例在每次内容重填时都显式声明：重填会重建 pane，旧的
		// stretch 随销毁丢失，不重设会回退均分（主图不再占主导）。
		chart.panes()[0]?.setStretchFactor(PRICE_PANE_STRETCH);

		// 主图叠加线（MA/Donchian/净值等）：pane 0，断口拆段防止 LWC 5.x 桥接缺失区间。
		for (const overlay of overlays) {
			addGapSafeLineSeries(
				overlay.points,
				{
					color: theme.resolve(overlay.color),
					lineWidth: overlay.lineWidth ?? 1,
					lineStyle: toLwcLineStyle(overlay.lineStyle),
					priceLineVisible: false,
					lastValueVisible: false,
					crosshairMarkerVisible: false,
				},
				0,
			);
		}

		let nextPaneIndex = 1;
		const primarySpec = series[0];
		if (showVolumePane && primarySpec) {
			const volume = chart.addSeries(
				HistogramSeries,
				{ priceFormat: { type: "volume" }, priceLineVisible: false, lastValueVisible: false },
				nextPaneIndex,
			);
			volume.setData(
				toVolumeSeriesData(primarySpec.bars, (direction) =>
					withAlpha(theme.resolve(directionColorToken(direction)), 0.55),
				),
			);
			contentSeriesRef.current.push(volume);
			chart.panes()[nextPaneIndex]?.setStretchFactor(VOLUME_PANE_STRETCH);
			nextPaneIndex += 1;
		}

		// 指标副图（MACD/RSI/ATR 等）：新 pane，与主图共享时间轴与十字线。
		for (const pane of subPanes) {
			for (const paneSeries of pane.series) {
				if (paneSeries.kind === "histogram") {
					const histogram = chart.addSeries(
						HistogramSeries,
						{ priceLineVisible: false, lastValueVisible: false },
						nextPaneIndex,
					);
					histogram.setData(
						toHistogramSeriesData(paneSeries.points, (direction) =>
							withAlpha(theme.resolve(directionColorToken(direction)), 0.6),
						),
					);
					contentSeriesRef.current.push(histogram);
					continue;
				}
				addGapSafeLineSeries(
					paneSeries.points,
					{
						color: theme.resolve(paneSeries.color),
						lineWidth: 2,
						lineStyle: toLwcLineStyle(paneSeries.lineStyle),
						priceLineVisible: false,
						lastValueVisible: false,
						crosshairMarkerVisible: false,
					},
					nextPaneIndex,
				);
			}
			chart.panes()[nextPaneIndex]?.setStretchFactor((pane.height ?? SUB_PANE_HEIGHT) / SUB_PANE_HEIGHT);
			nextPaneIndex += 1;
		}

		// 主图区间底色（如回撤 peak→trough 与 A 股分时 09:30/13:00 休市接缝）：低透明度填充，逐带解析 token。
		const mergedBands = sessionSeamBands.length > 0 ? [...bands, ...sessionSeamBands] : bands;
		bandsRef.current?.updateOptions({
			ranges: mergedBands.map((band) => ({
				from: band.from,
				to: band.to,
				fill: withAlpha(theme.resolve(band.color), band.id.startsWith("session-seam-") ? 0.22 : 0.12),
			})),
		});

		// 主图价格区间矩形（支撑/阻力/箱体）：按主序列坐标映射低高价。
		const activeSeriesForZones = primarySeriesRef.current;
		priceZonesRef.current?.updateOptions({
			zones: priceZones.map((zone) => {
				const resolved = theme.resolve(zone.color);
				return {
					from: zone.from,
					to: zone.to,
					lowPrice: zone.lowPrice,
					highPrice: zone.highPrice,
					fill: withAlpha(resolved, 0.14),
					borderColor: withAlpha(resolved, 0.55),
					labelColor: resolved,
					...(zone.label ? { label: zone.label } : {}),
				};
			}),
			priceToCoordinate: (price) =>
				typeof activeSeriesForZones?.priceToCoordinate === "function"
					? activeSeriesForZones.priceToCoordinate(price)
					: null,
		});

		// 右端直接标注：每条非蜡烛主序列使用各自 ISeriesApi.priceToCoordinate，双轴图表各自精准投影。
		if (showRightEndLabels && activeSeriesForZones) {
			const labelItems: RightEndLabelItem[] = [];
			for (const spec of effectiveSeries) {
				if (spec.kind === "candle") continue;
				const last = lastNonNullClose(spec.bars);
				if (!last || last.close === null) continue;
				const ownSeries = seriesApiById.get(spec.id) ?? activeSeriesForZones;
				labelItems.push({
					id: spec.id,
					label: spec.label ?? spec.id,
					value: last.close,
					valueText: spec.format ? spec.format(last.close) : last.close.toFixed(2),
					color: theme.resolve(spec.color),
					priceToCoordinate: (price) =>
						typeof ownSeries.priceToCoordinate === "function" ? ownSeries.priceToCoordinate(price) : null,
				});
			}
			rightEndLabelsRef.current?.updateOptions({
				items: labelItems,
				priceToCoordinate: (price) =>
					typeof activeSeriesForZones.priceToCoordinate === "function"
						? activeSeriesForZones.priceToCoordinate(price)
						: null,
				backgroundColor: theme.background,
				borderColor: theme.axisLine,
				textColor: theme.axisText,
			});
		} else {
			rightEndLabelsRef.current?.updateOptions({
				items: [],
				priceToCoordinate: () => null,
				backgroundColor: theme.background,
				borderColor: theme.axisLine,
				textColor: theme.axisText,
			});
		}

		// 主序列事件标记（买卖点、模型信号、Swing H/L）：信号采用 --chart-combo-model 方形与买卖箭头清晰区分。
		if (primarySeriesRef.current) {
			createSeriesMarkers(
				primarySeriesRef.current,
				[...markers]
					.sort((a, b) => a.time - b.time)
					.map((marker) => {
						const kind: CockpitMarkerKind = marker.kind ?? marker.direction ?? "buy";
						if (kind === "signal") {
							const isSellSignal = marker.direction === "sell";
							return {
								time: marker.time as Time,
								position: isSellSignal ? ("belowBar" as const) : ("aboveBar" as const),
								shape: "square" as const,
								color: theme.resolve("var(--chart-combo-model)"),
								text: marker.label ?? "信号",
							};
						}
						if (kind === "swing_high") {
							return {
								time: marker.time as Time,
								position: "aboveBar" as const,
								shape: "circle" as const,
								color: theme.resolve("var(--chart-run-5)"),
								text: marker.label ?? "SH",
							};
						}
						if (kind === "swing_low") {
							return {
								time: marker.time as Time,
								position: "belowBar" as const,
								shape: "circle" as const,
								color: theme.resolve("var(--chart-run-7)"),
								text: marker.label ?? "SL",
							};
						}
						const isBuy = kind === "buy";
						return {
							time: marker.time as Time,
							position: isBuy ? ("aboveBar" as const) : ("belowBar" as const),
							shape: isBuy ? ("arrowUp" as const) : ("arrowDown" as const),
							color: theme.resolve(directionColorToken(isBuy ? "up" : "down")),
							text: marker.label ?? "",
						};
					}),
			);
		}

		if (asOf) {
			watermarkRef.current?.updateOptions({
				time: asOf.time as Time,
				label: asOf.label ?? `as_of ${formatReadoutTime(asOf.time)}`,
				lineColor: theme.crosshair,
				labelColor: theme.axisText,
			});
		} else {
			watermarkRef.current?.updateOptions({
				time: 0 as Time,
				label: "",
				lineColor: "transparent",
				labelColor: "transparent",
			});
		}

		if (!freshnessFade) {
			const timeScale = chart.timeScale();
			if (preservedRange) {
				timeScale.setVisibleLogicalRange(preservedRange);
			} else if (initialFocusTime !== null) {
				// 下钻定位：把目标时点滚到可视区中心（约 60 根可见），优先于 fitContent。
				const bars = series[0]?.bars ?? [];
				const index = bars.findIndex((bar) => bar.time === initialFocusTime);
				if (index >= 0) {
					const span = Math.min(60, Math.max(bars.length, 1));
					timeScale.setVisibleLogicalRange({
						from: index - span / 2,
						to: index + span / 2,
					});
				} else {
					timeScale.fitContent();
				}
			} else {
				timeScale.fitContent();
			}
		}
		// 内容填充后发布一次 pane 高度诊断（fitContent/定位也会经订阅发布）。
		window.requestAnimationFrame(publishPaneHeights);
	}, [
		series,
		effectiveSeries,
		seriesDatasetKey,
		overlays,
		subPanes,
		bands,
		priceZones,
		markers,
		initialFocusTime,
		asOf,
		freshnessFade,
		effectiveNowMs,
		theme,
		showVolumePane,
		showRightEndLabels,
		publishPaneHeights,
		detachSeriesPrimitives,
		sessionSeamBands,
	]);

	// 轻量原地刷新参考线 / 价格标签 / 筹码分布 / 偏移框（双对象原地切换不销毁序列、不调用 fitContent，100% 保留缩放窗口与十字星）。
	useEffect(() => {
		if (skipNextPrimitiveAttachRef.current) {
			skipNextPrimitiveAttachRef.current = false;
			return;
		}
		attachDecisionPrimitives();
	}, [attachDecisionPrimitives]);

	// 非受控模式下：当序列已加载且不含已钉住的交易日，或 chartId 切换时清除陈旧钉住状态。
	useEffect(() => {
		if (isControlledPinned || pinnedTime === null) return;
		const hasAnyBars = series.some((spec) => spec.bars.length > 0);
		if (!hasAnyBars) return;
		const existsInSeries = series.some((spec) => spec.bars.some((bar) => bar.time === pinnedTime));
		if (!existsInSeries) {
			updatePinnedTime(null);
		}
	}, [isControlledPinned, pinnedTime, series, updatePinnedTime]);

	const prevChartIdRef = useRef(chartId);
	useEffect(() => {
		if (prevChartIdRef.current !== chartId) {
			prevChartIdRef.current = chartId;
			if (!drawingPersistenceKey) {
				setDrawingsState({ key: undefined, items: [] });
			}
			setDrawingTool("pointer");
			pendingAnchorRef.current = null;
			if (!isControlledPinned && pinnedTime !== null) {
				updatePinnedTime(null);
			}
		}
	}, [chartId, drawingPersistenceKey, isControlledPinned, pinnedTime, updatePinnedTime]);

	// 显式对比选区半透明窗带（与滚轮缩放严格解耦，图表重建时随实例依赖同步回填）。
	useEffect(() => {
		void chartId;
		void rangeId;
		void timeVisible;
		void showRightEndLabels;
		if (selectedRange && Number.isFinite(selectedRange.from) && Number.isFinite(selectedRange.to)) {
			const accent = theme.resolve("var(--brand-accent)");
			selectionBandRef.current?.updateOptions({
				ranges: [
					{
						from: Math.min(selectedRange.from, selectedRange.to),
						to: Math.max(selectedRange.from, selectedRange.to),
						fill: withAlpha(accent, 0.14),
					},
				],
			});
		} else {
			selectionBandRef.current?.updateOptions({ ranges: [] });
		}
	}, [selectedRange, theme, chartId, rangeId, timeVisible, showRightEndLabels]);

	// 钉住交易日竖虚线同步（图表重建时同步回填，非有限时间戳安全清空）。
	useEffect(() => {
		void chartId;
		void rangeId;
		void timeVisible;
		void showRightEndLabels;
		if (pinnedTime !== null && Number.isFinite(pinnedTime)) {
			const accent = theme.resolve("var(--brand-accent)");
			const dayLabel = formatDayLabel(pinnedTime);
			pinnedWatermarkRef.current?.updateOptions({
				time: pinnedTime as Time,
				label: dayLabel ? `钉住 ${dayLabel}` : "",
				lineColor: accent,
				labelColor: accent,
			});
		} else {
			pinnedWatermarkRef.current?.updateOptions({
				time: 0 as Time,
				label: "",
				lineColor: "transparent",
				labelColor: "transparent",
			});
		}
	}, [pinnedTime, theme, chartId, rangeId, timeVisible, showRightEndLabels]);

	const handleKeyDown = useCallback(
		(event: React.KeyboardEvent<HTMLDivElement>) => {
			if (event.key === "Enter") {
				const candidate = hoverTime ?? activeReadout?.time ?? null;
				if (candidate !== null) {
					updatePinnedTime(pinnedTime === candidate ? null : candidate);
					event.preventDefault();
				}
				return;
			}
			if (event.key === "Escape" && pinnedTime !== null) {
				updatePinnedTime(null);
				event.preventDefault();
				return;
			}
			const chart = chartRef.current;
			if (!chart) return;
			const timeScale = chart.timeScale();
			const range = timeScale.getVisibleLogicalRange();
			if (!range) return;
			const span = range.to - range.from;
			const step = event.shiftKey ? span * 0.25 : span * 0.1;
			if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
				timeScale.setVisibleLogicalRange({ from: range.from - step, to: range.to - step });
			} else if (event.key === "ArrowRight" || event.key === "ArrowDown") {
				timeScale.setVisibleLogicalRange({ from: range.from + step, to: range.to + step });
			} else if (event.key === "Home") {
				timeScale.setVisibleLogicalRange({ from: -1, to: span - 1 });
			} else if (event.key === "End") {
				// 跳到数据右端：多序列并集时间轴的总长度只有引擎知道（最大序列长度 ≠ 并集长度），
				// 用引擎的 real-time 滚动而非自行推算逻辑位置
				timeScale.scrollToRealTime();
			} else if (event.key === "+" || event.key === "=") {
				const center = (range.from + range.to) / 2;
				const zoomed = span * 0.8;
				timeScale.setVisibleLogicalRange({ from: center - zoomed / 2, to: center + zoomed / 2 });
			} else if (event.key === "-" || event.key === "_") {
				const center = (range.from + range.to) / 2;
				const zoomed = span * 1.25;
				timeScale.setVisibleLogicalRange({ from: center - zoomed / 2, to: center + zoomed / 2 });
			} else {
				return;
			}
			event.preventDefault();
		},
		[hoverTime, activeReadout, pinnedTime, updatePinnedTime],
	);

	const handleDoubleClick = useCallback(() => {
		chartRef.current?.timeScale().fitContent();
	}, []);

	// 区间框选：未提供 onRangeSelect 时 Shift+拖拽缩放到所选逻辑区间；
	// 提供 onRangeSelect 时（如 12-03 多运行对比），Shift+拖拽或启用“框选对比区间”仅更新对比选区，不改写缩放视窗。
	const selectionRef = useRef<{ from: number; to: number } | null>(null);
	const beginSelection = useCallback(
		(event: React.MouseEvent<HTMLDivElement>) => {
			if (event.button !== 0) return;
			const shouldCapture = event.shiftKey || (Boolean(onRangeSelect) && dragSelectArmed);
			if (!shouldCapture) return;
			const bounds = event.currentTarget.getBoundingClientRect();
			const x = event.clientX - bounds.left;
			selectionRef.current = { from: x, to: x };
			setSelection({ from: x, to: x });
			event.stopPropagation();
			event.preventDefault();
		},
		[onRangeSelect, dragSelectArmed],
	);
	const moveSelection = useCallback((event: React.MouseEvent<HTMLDivElement>) => {
		if (selectionRef.current === null) return;
		const bounds = event.currentTarget.getBoundingClientRect();
		const next = { from: selectionRef.current.from, to: event.clientX - bounds.left };
		selectionRef.current = next;
		setSelection(next);
	}, []);
	const finishSelection = useCallback(() => {
		const selectionRect = selectionRef.current;
		selectionRef.current = null;
		setSelection(null);
		const chart = chartRef.current;
		if (!chart || !selectionRect || Math.abs(selectionRect.to - selectionRect.from) < 8) return;
		const timeScale = chart.timeScale();
		const fromLogical = timeScale.coordinateToLogical(Math.min(selectionRect.from, selectionRect.to));
		const toLogical = timeScale.coordinateToLogical(Math.max(selectionRect.from, selectionRect.to));
		if (fromLogical === null || toLogical === null || toLogical <= fromLogical) return;
		if (onRangeSelect) {
			const timeline = readoutIndexRef.current.sortedTimes;
			if (timeline.length === 0) return;
			const startIdx = Math.max(0, Math.min(timeline.length - 1, Math.round(fromLogical)));
			const endIdx = Math.max(0, Math.min(timeline.length - 1, Math.round(toLogical)));
			const fromTime = timeline[Math.min(startIdx, endIdx)];
			const toTime = timeline[Math.max(startIdx, endIdx)];
			if (fromTime !== undefined && toTime !== undefined && toTime > fromTime) {
				onRangeSelect({ from: fromTime, to: toTime });
			}
			return;
		}
		timeScale.setVisibleLogicalRange({ from: fromLogical, to: toLogical });
	}, [onRangeSelect]);
	const cancelSelection = useCallback(() => {
		selectionRef.current = null;
		setSelection(null);
	}, []);

	const handleExportPng = useCallback(() => {
		const chart = chartRef.current;
		if (!chart) return;
		const shot = chart.takeScreenshot();
		const footerLines = buildPngFooterLines(exportIdentity(identity, asOf, nowMs ?? Date.now()));
		const canvas = document.createElement("canvas");
		const ctx = canvas.getContext("2d");
		if (!ctx) return;
		const hostWidth = hostRef.current?.clientWidth ?? 0;
		const dpr = hostWidth > 0 ? Math.max(1, Math.min(3, Math.round(shot.width / hostWidth))) : 1;
		const fontPx = 12 * dpr;
		const lineHeight = 16 * dpr;
		const padX = 6 * dpr;
		const footerFont = `${fontPx}px "Geist Mono", sans-serif`;
		ctx.font = footerFont;
		// footer 行按画布宽换行：多 run 身份可达数百字符，单行绘制会被右缘裁掉
		const wrapped = footerLines.flatMap((line) =>
			wrapFooterLine((text) => ctx.measureText(text).width, line, shot.width - padX * 2),
		);
		const footerHeight = 12 * dpr + wrapped.length * lineHeight;
		canvas.width = shot.width;
		canvas.height = shot.height + footerHeight;
		ctx.fillStyle = theme.background;
		ctx.fillRect(0, 0, canvas.width, canvas.height);
		ctx.drawImage(shot, 0, 0);
		ctx.fillStyle = theme.axisText;
		// 重设 canvas 尺寸会重置 2D 状态（字体/填充），换行测量后须重设
		ctx.font = footerFont;
		wrapped.forEach((line, index) => {
			ctx.fillText(line, padX, shot.height + 14 * dpr + index * lineHeight);
		});
		canvas.toBlob((blob) => {
			if (blob) {
				downloadBlob(blob, `${exportName ?? chartId}.png`);
			}
		}, "image/png");
	}, [identity, asOf, nowMs, theme, chartId, exportName]);

	const handleExportCsv = useCallback(() => {
		const csv = toCsvExport(
			series.map((spec) => ({ id: spec.id, bars: spec.bars })),
			exportIdentity(identity, asOf, nowMs ?? Date.now()),
		);
		downloadBlob(new Blob([csv], { type: "text/csv;charset=utf-8;" }), `${exportName ?? chartId}.csv`);
	}, [series, identity, asOf, nowMs, chartId, exportName]);

	async function exportIfAllowed(exportChart: () => void): Promise<void> {
		if (!beforeExport || (await beforeExport())) exportChart();
	}

	// 副图读数芯片与 subValues 同序（subPanes.flatMap(series)），供图例逐条展示。
	const subPaneChips = subPanes.flatMap((pane) =>
		pane.series.map((paneSeries) => ({ paneSeries, paneLabel: pane.label })),
	);
	const formatValue = (value: number | null | undefined, format?: (value: number) => string): string => {
		if (value === null || value === undefined) return "—";
		return format ? format(value) : String(value);
	};

	return (
		<div className="rounded-[var(--radius-lg)] border border-[var(--color-border)] bg-[var(--color-surface-1)] p-3">
			{showCandleDataWindow && activePriceBar && activePriceBar.close !== null && (
				<div
					data-testid={`chart-data-window-${chartId}`}
					data-pinned={pinnedTime !== null ? String(pinnedTime) : undefined}
					className="mb-1.5 flex items-center gap-x-2.5 overflow-x-auto whitespace-nowrap border-b border-[var(--color-border-subtle)] pb-1.5 font-data text-[var(--text-xs)] text-[var(--color-foreground-secondary)] tabular-nums"
				>
					<span className="font-medium text-[var(--color-foreground)]">
						{timeVisible ? formatBarTimestamp(activePriceBar.time, true) : formatDayLabel(activePriceBar.time)}
					</span>
					<span>O {(activePriceBar.open ?? activePriceBar.close).toFixed(2)}</span>
					<span>H {(activePriceBar.high ?? activePriceBar.close).toFixed(2)}</span>
					<span>L {(activePriceBar.low ?? activePriceBar.close).toFixed(2)}</span>
					<span className="font-medium text-[var(--color-foreground)]">C {activePriceBar.close.toFixed(2)}</span>
					{dataWindowChangePct !== null && (
						<span
							className={
								dataWindowChangePct > 0
									? "text-[var(--color-market-up)]"
									: dataWindowChangePct < 0
										? "text-[var(--color-market-down)]"
										: "text-[var(--color-market-flat)]"
							}
						>
							{dataWindowChangePct > 0 ? "+" : dataWindowChangePct < 0 ? "−" : ""}
							{Math.abs(dataWindowChangePct).toFixed(2)}%
						</span>
					)}
					{activePriceBar.amount != null && <span>额 {formatCompactMoney(activePriceBar.amount)}</span>}
					{activePriceBar.relativeVolume != null && <span>量比 {activePriceBar.relativeVolume.toFixed(2)}x</span>}
					{activePriceBar.mainNetInflow != null && <span>主力 {formatSignedFlow(activePriceBar.mainNetInflow)}</span>}
					{pinnedTime !== null && (
						<span className="ml-auto inline-flex items-center gap-1.5">
							<span className="rounded border border-[var(--brand-accent)] px-1.5 py-0.5 text-[var(--brand-accent)]">
								已钉住 {timeVisible ? formatBarTimestamp(pinnedTime, true) : formatDayLabel(pinnedTime)}
							</span>
							{pinnedAnchorDelta && (
								<span
									data-testid={`chart-anchor-delta-${chartId}`}
									className="rounded border border-(--border-subtle) bg-(--surface-canvas) px-1.5 py-0.5 font-tabular text-(--text-primary)"
								>
									{pinnedAnchorDelta.fromLabel} → {pinnedAnchorDelta.toLabel} Δ{" "}
									{pinnedAnchorDelta.primaryReturnPct >= 0 ? "+" : "−"}
									{Math.abs(pinnedAnchorDelta.primaryReturnPct).toFixed(2)}%
									{pinnedAnchorDelta.excessReturnPct !== null &&
										` · 超额 ${pinnedAnchorDelta.excessReturnPct >= 0 ? "+" : "−"}${Math.abs(pinnedAnchorDelta.excessReturnPct).toFixed(2)}%`}
								</span>
							)}
							<button
								type="button"
								data-testid={`chart-unpin-${chartId}`}
								onClick={() => updatePinnedTime(null)}
								className="rounded border border-[var(--color-border)] bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[var(--color-foreground-secondary)] hover:text-[var(--color-foreground)]"
							>
								取消钉住
							</button>
						</span>
					)}
				</div>
			)}
			<div className="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[var(--text-xs)] text-[var(--color-foreground-secondary)]">
				{!showCandleDataWindow && pinnedTime !== null && (
					<span
						data-testid={`chart-pinned-badge-${chartId}`}
						className="inline-flex items-center gap-1.5 font-data text-[var(--brand-accent)]"
					>
						<span>已钉住 {formatDayLabel(pinnedTime)}</span>
						<button
							type="button"
							data-testid={`chart-unpin-${chartId}`}
							onClick={() => updatePinnedTime(null)}
							className="rounded border border-[var(--color-border)] px-1.5 py-0.5 text-[var(--color-foreground-secondary)] hover:text-[var(--color-foreground)]"
						>
							取消钉住
						</button>
					</span>
				)}
				{effectiveSeries.map((spec, index) => (
					<span key={spec.id} className="inline-flex items-center gap-1.5">
						<span
							aria-hidden="true"
							className="inline-block size-2 rounded-full"
							style={{ background: theme.resolve(spec.color) }}
						/>
						<span className="font-medium">{spec.label ?? spec.id}</span>
						<span className="tabular-nums" data-testid={`chart-readout-${chartId}-${spec.id}`}>
							{activeReadout ? formatValue(activeReadout.values[index], spec.format) : "—"}
						</span>
					</span>
				))}
				{overlays.map((overlay, index) => (
					<span key={overlay.id} className="inline-flex items-center gap-1.5">
						<span
							aria-hidden="true"
							className="inline-block h-0.5 w-3 rounded-full"
							style={{ background: theme.resolve(overlay.color) }}
						/>
						<span className="font-medium">{overlay.label ?? overlay.id}</span>
						<span className="tabular-nums" data-testid={`chart-readout-${chartId}-${overlay.id}`}>
							{activeReadout ? formatValue(activeReadout.overlayValues[index], overlay.format) : "—"}
						</span>
					</span>
				))}
				{subPaneChips.map(({ paneSeries }, index) => (
					<span key={paneSeries.id} className="inline-flex items-center gap-1.5">
						<span
							aria-hidden="true"
							className="inline-block size-2 rounded-full"
							style={{ background: theme.resolve(paneSeries.color) }}
						/>
						<span className="font-medium">{paneSeries.label ?? paneSeries.id}</span>
						<span className="tabular-nums" data-testid={`chart-readout-${chartId}-${paneSeries.id}`}>
							{activeReadout ? formatValue(activeReadout.subValues[index], paneSeries.format) : "—"}
						</span>
					</span>
				))}
				{activeReadout && (
					<span className="tabular-nums">
						{formatReadoutTime(activeReadout.time)}
						{activeReadout.volume !== null && ` · vol ${activeReadout.volume}`}
					</span>
				)}
				{activePriceBar?.firstTradeDate && activePriceBar.lastTradeDate && (
					<span className="tabular-nums" data-testid={`chart-period-${chartId}`}>
						区间 {activePriceBar.firstTradeDate} → {activePriceBar.lastTradeDate}
						{activePriceBar.partial && " · 未完成"}
					</span>
				)}
				{asOf && (
					<span className="inline-flex items-center gap-1.5">
						{!asOfIsDecisionClock && <StaleIndicator isStale={stale} />}
						<span className="tabular-nums">as_of {formatReadoutTime(asOf.time)}</span>
					</span>
				)}
				{gaps.length > 0 && (
					<span className="tabular-nums" data-testid={`chart-gaps-${chartId}`}>
						{gaps.length > 1 ? `缺口 ${gaps.length} 处 · 首处 ` : "缺口 "}
						{formatReadoutTime(gaps[0]!.from)} → {formatReadoutTime(gaps[0]!.to)}
					</span>
				)}
				<span className="ml-auto inline-flex flex-wrap items-center gap-1.5">
					<fieldset
						aria-label="价格刻度模式"
						data-testid={`chart-scale-mode-${chartId}`}
						className="m-0 inline-flex items-center rounded-(--radius-3) border border-(--color-border-subtle) bg-(--color-surface-0) p-0.5"
					>
						{(
							[
								{ value: "normal", label: "线性" },
								{ value: "log", label: "对数" },
								{ value: "percent", label: "%" },
							] as const
						).map((opt) => (
							<button
								key={opt.value}
								type="button"
								aria-pressed={effectiveScaleMode === opt.value}
								data-testid={`chart-scale-${opt.value}-${chartId}`}
								onClick={() => {
									setScaleMode(opt.value);
									if (opt.value !== "percent" && showComparison) setShowComparison(false);
								}}
								className={[
									"min-h-6 min-w-6 rounded-(--radius-2) px-2 font-data text-xs transition-colors",
									effectiveScaleMode === opt.value
										? "bg-(--surface-panel-elevated) font-semibold text-(--color-foreground)"
										: "text-(--color-foreground-tertiary) hover:text-(--color-foreground)",
								].join(" ")}
							>
								{opt.label}
							</button>
						))}
					</fieldset>
					{comparisonSeries.length > 0 && (
						<Button
							variant={showComparison ? "default" : "outline"}
							size="xs"
							type="button"
							aria-pressed={showComparison}
							data-testid={`chart-compare-toggle-${chartId}`}
							onClick={() => setShowComparison((prev) => !prev)}
						>
							{showComparison ? "已叠加基准" : "对比基准"}
						</Button>
					)}
					<fieldset
						aria-label="画线工具"
						data-testid={`chart-drawing-toolbar-${chartId}`}
						className="m-0 inline-flex items-center rounded-(--radius-3) border border-(--color-border-subtle) bg-(--color-surface-0) p-0.5"
					>
						{(
							[
								{ value: "horizontal", label: "水平线" },
								{ value: "trendline", label: "趋势线" },
								{ value: "ruler", label: "测距" },
							] as const
						).map((tool) => {
							const active = drawingTool === tool.value;
							return (
								<button
									key={tool.value}
									type="button"
									aria-pressed={active}
									data-testid={`chart-draw-${tool.value}-${chartId}`}
									onClick={() => {
										pendingAnchorRef.current = null;
										setDrawingTool(active ? "pointer" : tool.value);
									}}
									className={[
										"min-h-6 min-w-6 rounded-(--radius-2) px-2 text-xs transition-colors",
										active
											? "bg-(--brand-accent) font-medium text-(--brand-accent-fg)"
											: "text-(--color-foreground-tertiary) hover:text-(--color-foreground)",
									].join(" ")}
								>
									{tool.label}
								</button>
							);
						})}
						{drawings.length > 0 && (
							<button
								type="button"
								data-testid={`chart-draw-clear-${chartId}`}
								onClick={() => {
									pendingAnchorRef.current = null;
									updateDrawings([]);
									setDrawingTool("pointer");
								}}
								className="min-h-6 min-w-6 rounded-(--radius-2) px-2 text-xs text-(--color-risk-critical-fg) hover:bg-(--color-interaction-hover-subtle-bg)"
							>
								清除({drawings.length})
							</button>
						)}
					</fieldset>
					{onRangeSelect && (
						<>
							<Button
								variant={dragSelectArmed ? "default" : "outline"}
								size="xs"
								type="button"
								aria-pressed={dragSelectArmed}
								data-testid={`chart-range-select-toggle-${chartId}`}
								onClick={() => setDragSelectArmed((prev) => !prev)}
							>
								{dragSelectArmed ? "框选区间中" : "框选对比区间"}
							</Button>
							{selectedRange && (
								<Button
									variant="outline"
									size="xs"
									type="button"
									data-testid={`chart-range-select-clear-${chartId}`}
									onClick={() => onRangeSelect(null)}
								>
									清除选区
								</Button>
							)}
						</>
					)}
					<Button
						variant="outline"
						size="xs"
						type="button"
						data-testid={`chart-export-png-${chartId}`}
						onClick={() => void exportIfAllowed(handleExportPng)}
					>
						PNG
					</Button>
					{!hideCsvExport && (
						<Button
							variant="outline"
							size="xs"
							type="button"
							data-testid={`chart-export-csv-${chartId}`}
							onClick={() => void exportIfAllowed(handleExportCsv)}
						>
							CSV
						</Button>
					)}
				</span>
			</div>
			<div className="relative w-full">
				<div
					ref={hostRef}
					role="img"
					// biome-ignore lint/a11y/noNoninteractiveTabindex: 图表宿主必须可聚焦以承载键盘平移/缩放/首尾跳转（图表交互合同）。
					tabIndex={0}
					aria-label={ariaLabel}
					className="relative w-full touch-none rounded-[var(--radius-md)] focus-visible:outline-2 focus-visible:outline-(--border-focus) focus-visible:outline-offset-2"
					style={{ height }}
					data-chart-interaction-contract={chartId}
					data-chart-affordances={AFFORDANCES}
					data-chart-linked-time-range={rangeId}
					data-chart-panes={1 + (showVolumePane ? 1 : 0) + subPanes.length}
					data-chart-pane-heights={paneHeightsLabel}
					data-chart-visible-range={visibleRangeLabel}
					data-chart-as-of={asOf ? String(asOf.time) : undefined}
					data-chart-pinned-time={pinnedTime !== null ? String(pinnedTime) : undefined}
					data-chart-selected-range={selectedRange ? `${selectedRange.from},${selectedRange.to}` : undefined}
					data-chart-right-end-labels={showRightEndLabels ? "true" : undefined}
					data-chart-marker-times={markers.length > 0 ? markers.map((marker) => marker.time).join(",") : undefined}
					onKeyDown={handleKeyDown}
					onDoubleClick={handleDoubleClick}
					onMouseDownCapture={beginSelection}
					onMouseMove={(event) => {
						if (draggingTrial && trialLevels?.onTrialLevelChange && primarySeriesRef.current) {
							const bounds = event.currentTarget.getBoundingClientRect();
							const y = event.clientY - bounds.top;
							const rawPrice =
								typeof primarySeriesRef.current.coordinateToPrice === "function"
									? primarySeriesRef.current.coordinateToPrice(y)
									: null;
							if (rawPrice !== null && Number.isFinite(rawPrice) && rawPrice > 0) {
								trialLevels.onTrialLevelChange(draggingTrial, snapTrialPrice(rawPrice, trialLevels.tickSize ?? 0.01));
							}
							return;
						}
						moveSelection(event);
					}}
					onMouseUp={() => {
						if (draggingTrial) {
							setDraggingTrial(null);
							return;
						}
						finishSelection();
					}}
					onMouseLeave={() => {
						if (draggingTrial) setDraggingTrial(null);
						cancelSelection();
					}}
				>
					{selection && (
						<div
							data-testid={`chart-selection-${chartId}`}
							aria-hidden="true"
							className="pointer-events-none absolute inset-y-0 border border-[var(--chart-crosshair)] bg-[var(--chart-crosshair)]"
							style={{
								left: Math.min(selection.from, selection.to),
								width: Math.abs(selection.to - selection.from),
							}}
						/>
					)}
				</div>
				{trialLevels?.onTrialLevelChange && trialCoords.entryY !== null && (
					<button
						type="button"
						aria-label="拖拽调整试算入场价"
						data-testid={`chart-trial-drag-entry-${chartId}`}
						onMouseDown={(e) => {
							e.stopPropagation();
							setDraggingTrial("entry");
						}}
						style={{ top: Math.max(4, Math.min(height - 24, trialCoords.entryY - 10)) }}
						className="absolute right-2 z-20 cursor-ns-resize rounded-(--radius-2) border border-(--status-warn-fg) bg-(--status-warn-bg) px-1.5 py-0.5 font-data text-xs font-medium text-(--status-warn-fg)"
					>
						◇ 入场 {trialLevels.entry?.toFixed((trialLevels.tickSize ?? 0.01) < 0.01 ? 3 : 2)}
					</button>
				)}
				{trialLevels?.onTrialLevelChange && trialCoords.stopY !== null && (
					<button
						type="button"
						aria-label="拖拽调整试算止损价"
						data-testid={`chart-trial-drag-stop-${chartId}`}
						onMouseDown={(e) => {
							e.stopPropagation();
							setDraggingTrial("stop");
						}}
						style={{ top: Math.max(4, Math.min(height - 24, trialCoords.stopY - 10)) }}
						className="absolute right-2 z-20 cursor-ns-resize rounded-(--radius-2) border border-(--status-danger-fg) bg-(--status-danger-bg) px-1.5 py-0.5 font-data text-xs font-medium text-(--status-danger-fg)"
					>
						◇ 止损 {trialLevels.stop?.toFixed((trialLevels.tickSize ?? 0.01) < 0.01 ? 3 : 2)}
					</button>
				)}
			</div>
			{/* 读数时间/缺口/键盘提示用条内已审计的 secondary 色：quaternary 在 surface-1 上 4.38:1 跌穿 AA */}
			<div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 text-[var(--text-xs)] text-[var(--color-foreground-secondary)]">
				<p>
					键盘：←/→ 平移 · ↑/↓ 粗平移 · +/− 缩放 · Home/End 首尾 · 点击/Enter 钉住 · Esc 取消钉住 ·{" "}
					{onRangeSelect ? "Shift+拖拽框选对比区间（滚轮缩放不改选区）" : "Shift+拖拽框选缩放"} · 双击复位；断口 =
					数据缺失（不插值）
				</p>
				<a
					href="https://www.tradingview.com/"
					target="_blank"
					rel="noreferrer noopener"
					data-testid={`chart-tv-attribution-${chartId}`}
					className="shrink-0 underline decoration-[var(--color-border-strong)] underline-offset-2 hover:text-[var(--color-foreground)]"
				>
					Charts powered by TradingView Lightweight Charts™
				</a>
			</div>
		</div>
	);
}
