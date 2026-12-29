import { LineStyle, PriceScaleMode } from "lightweight-charts";
import type { CockpitBar } from "./chart-data";
import type { CockpitLineStyle } from "./chart-legend";
import type { CollisionPriceLabelSpec } from "./collision-price-labels-overlay";
import type { OffsetBracketSpec } from "./decision-bracket-live-bar-overlay";
import type { ReferenceLineSpec } from "./reference-lines-overlay";
import type { VolumeProfileSpec } from "./volume-profile-overlay";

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
	readonly isBand?: boolean;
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

export type CockpitView = {
	readonly seriesDatasetKey: string;
	readonly range: { readonly from: number; readonly to: number };
	readonly pinnedTime: number | null;
};

export type ChartCockpitProps = {
	/** 同一来源与快照下的主图。图层切换不触发逐帧保存。 */
	readonly initialView?: CockpitView | undefined;
	readonly onViewClose?: ((view: CockpitView) => void) | undefined;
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
		readonly entryLabel?: string;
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
	/** 品种最小变动价位精度（如股票 0.01 -> precision=2，ETF 0.001 -> precision=3）。 */
	readonly pricePrecision?: { readonly precision: number; readonly minMove: number } | undefined;
	readonly height?: number;
	/** 注入当前时间（测试固定新鲜度）；默认 Date.now()。 */
	readonly nowMs?: number;
	readonly exportName?: string;
	readonly hideCsvExport?: boolean;
	readonly beforeExport?: () => Promise<boolean>;
};

export type ChartScaleMode = "normal" | "log" | "percent";
export type ChartDrawingTool = "pointer" | "horizontal" | "trendline" | "ruler";

// Pane 高度用 stretch 因子分配（库原生语义），不用像素 setHeight：比例上主图占主导（3），
// 量图约 1/4（1），指标副图按声明高度相对 96px 基准折算。
export const PRICE_PANE_STRETCH = 3;
export const VOLUME_PANE_STRETCH = 1;
export const SUB_PANE_HEIGHT = 96;
export const AFFORDANCES = "crosshair tooltip zoom-pan linked-time-range";

// 空默认值保持稳定引用：避免每次渲染新建数组导致内容 effect 重跑并重置缩放视窗。
export const EMPTY_OVERLAYS: readonly CockpitOverlay[] = [];
export const EMPTY_SUBPANES: readonly CockpitSubPane[] = [];
export const EMPTY_BANDS: readonly CockpitBand[] = [];
export const EMPTY_PRICE_ZONES: readonly CockpitPriceZone[] = [];
export const EMPTY_MARKERS: readonly CockpitMarker[] = [];
export const EMPTY_REFERENCE_LINES: readonly ReferenceLineSpec[] = [];
export const EMPTY_PRICE_LABELS: readonly CollisionPriceLabelSpec[] = [];
export const EMPTY_COMPARISON_SERIES: readonly CockpitSeriesSpec[] = [];

export function toLwcPriceScaleMode(mode: ChartScaleMode): PriceScaleMode {
	if (mode === "log") return PriceScaleMode.Logarithmic;
	if (mode === "percent") return PriceScaleMode.Percentage;
	return PriceScaleMode.Normal;
}

export function toLwcLineStyle(style?: CockpitLineStyle): LineStyle {
	if (style === "dashed") return LineStyle.Dashed;
	if (style === "dotted") return LineStyle.Dotted;
	return LineStyle.Solid;
}
