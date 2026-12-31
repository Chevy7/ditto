import { type ReactNode, useId } from "react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { StaleIndicator } from "@/lib/stale-indicator";
import { type CockpitBar, formatBarTimestamp, formatReadoutTime, type GapRange } from "./chart-data";
import type { ChartTheme } from "./chart-theme";
import { formatCompactMoney, formatDayLabel, formatSignedFlow, type Readout } from "./cockpit-readout";
import type {
	ChartCockpitProps,
	ChartDrawingTool,
	ChartScaleMode,
	CockpitOverlay,
	CockpitSeriesSpec,
	CockpitSubPane,
} from "./cockpit-types";
import type { ChartDrawingItem } from "./drawing-tools-overlay";
import type { computePinnedAnchorDelta } from "./quant-canvas-primitives";

type PinnedAnchorDelta = ReturnType<typeof computePinnedAnchorDelta>;

function formatValue(value: number | null | undefined, format?: (value: number) => string): string {
	if (value === null || value === undefined) return "—";
	return format ? format(value) : String(value);
}

export function CockpitCandleDataWindow(props: {
	readonly chartId: string;
	readonly activePriceBar: CockpitBar;
	readonly closePrice: number;
	readonly dataWindowChangePct: number | null;
	readonly timeVisible: boolean;
	readonly pricePrecision?: { readonly precision: number; readonly minMove: number } | undefined;
	readonly pinnedTime: number | null;
	readonly pinnedAnchorDelta: PinnedAnchorDelta;
	readonly onUnpin: () => void;
	readonly inline?: boolean | undefined;
}) {
	const {
		chartId,
		activePriceBar,
		closePrice,
		dataWindowChangePct,
		timeVisible,
		pricePrecision,
		pinnedTime,
		pinnedAnchorDelta,
		onUnpin,
		inline = false,
	} = props;
	const dp = pricePrecision?.precision ?? 2;
	return (
		<div
			data-testid={`chart-data-window-${chartId}`}
			data-pinned={pinnedTime !== null ? String(pinnedTime) : undefined}
			className={
				inline
					? "inline-flex max-w-full shrink-0 flex-wrap items-center gap-x-1.5 whitespace-nowrap font-data text-sm text-[var(--color-foreground-secondary)] tabular-nums"
					: "mb-1 flex items-center gap-x-2 overflow-x-auto whitespace-nowrap border-b border-[var(--color-border-subtle)] pb-1 font-data text-sm text-[var(--color-foreground-secondary)] tabular-nums"
			}
		>
			<span className="font-medium text-[var(--color-foreground)]">
				{pinnedTime !== null && pinnedTime !== activePriceBar.time && "光标 "}
				{timeVisible ? formatBarTimestamp(activePriceBar.time, true) : formatDayLabel(activePriceBar.time)}
			</span>
			<span>O {(activePriceBar.open ?? closePrice).toFixed(dp)}</span>
			<span>H {(activePriceBar.high ?? closePrice).toFixed(dp)}</span>
			<span>L {(activePriceBar.low ?? closePrice).toFixed(dp)}</span>
			<span className="font-medium text-[var(--color-foreground)]">C {closePrice.toFixed(dp)}</span>
			{activePriceBar.isComplete === false && <span>未完柱</span>}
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
				<span
					className={inline ? "inline-flex flex-wrap items-center gap-1.5" : "ml-auto inline-flex items-center gap-1.5"}
				>
					<span className="rounded border border-[var(--brand-accent)] px-1.5 py-0.5 text-[var(--brand-accent)]">
						已钉柱 {timeVisible ? formatBarTimestamp(pinnedTime, true) : formatDayLabel(pinnedTime)}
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
						data-testid={`chart-keep-pin-return-${chartId}`}
						title="保留当前钉柱锚点并返回上一层"
						onClick={() => window.history.back()}
						className="rounded border border-[var(--brand-accent)]/50 bg-[var(--brand-accent-subtle)] px-1.5 py-0.5 text-[var(--brand-accent-stamp-fg)] hover:bg-[var(--interaction-selected-bg)]"
					>
						保留钉柱返回
					</button>
					<button
						type="button"
						data-testid={`chart-unpin-${chartId}`}
						onClick={onUnpin}
						className="rounded border border-[var(--color-border)] bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[var(--color-foreground-secondary)] hover:text-[var(--color-foreground)]"
					>
						取消钉柱
					</button>
				</span>
			)}
		</div>
	);
}

export function CockpitReadoutToolbar(props: {
	readonly wrapReadouts: boolean;
	readonly chartId: string;
	readonly theme: ChartTheme;
	readonly candleDataWindow?: ReactNode | undefined;
	readonly pinnedTime: number | null;
	readonly onUnpin: () => void;
	readonly effectiveSeries: readonly CockpitSeriesSpec[];
	readonly overlays: readonly CockpitOverlay[];
	readonly subPanes: readonly CockpitSubPane[];
	readonly activeReadout: Readout | null;
	readonly activePriceBar: CockpitBar | undefined;
	readonly asOf: ChartCockpitProps["asOf"];
	readonly stale: boolean;
	readonly gaps: readonly GapRange[];
	readonly effectiveScaleMode: ChartScaleMode;
	readonly onSelectScaleMode: (mode: ChartScaleMode) => void;
	readonly hasComparisonSeries: boolean;
	readonly showComparison: boolean;
	readonly onToggleComparison: () => void;
	readonly drawingTool: ChartDrawingTool;
	readonly onSelectDrawingTool: (tool: ChartDrawingTool) => void;
	readonly drawings: readonly ChartDrawingItem[];
	readonly onClearDrawings: () => void;
	readonly onRangeSelect: ChartCockpitProps["onRangeSelect"];
	readonly dragSelectArmed: boolean;
	readonly onToggleDragSelect: () => void;
	readonly selectedRange: ChartCockpitProps["selectedRange"];
	readonly onExportPng: () => void;
	readonly hideCsvExport: boolean;
	readonly onExportCsv: () => void;
}) {
	const {
		chartId,
		theme,
		candleDataWindow,
		pinnedTime,
		onUnpin,
		effectiveSeries,
		overlays,
		subPanes,
		activeReadout,
		activePriceBar,
		asOf,
		stale,
		gaps,
		effectiveScaleMode,
		onSelectScaleMode,
		hasComparisonSeries,
		showComparison,
		onToggleComparison,
		drawingTool,
		onSelectDrawingTool,
		drawings,
		onClearDrawings,
		onRangeSelect,
		dragSelectArmed,
		onToggleDragSelect,
		selectedRange,
		onExportPng,
		hideCsvExport,
		onExportCsv,
	} = props;
	const subPaneChips = subPanes.flatMap((pane) =>
		pane.series.map((paneSeries) => ({ paneSeries, paneLabel: pane.label })),
	);
	const firstGap = gaps[0];
	const bandId = useId();
	const isBand = (overlay: CockpitOverlay) => overlay.isBand === true;
	const renderOverlay = (overlay: CockpitOverlay, index: number, expanded = false) => (
		<span key={overlay.id} className="inline-flex items-center gap-1.5">
			<span
				aria-hidden="true"
				className="inline-block h-0.5 w-3 rounded-full"
				style={{ background: theme.resolve(overlay.color) }}
			/>
			<span className="font-medium">{overlay.label ?? overlay.id}</span>
			<span className="tabular-nums" data-testid={expanded ? undefined : `chart-readout-${chartId}-${overlay.id}`}>
				{activeReadout ? formatValue(activeReadout.overlayValues[index], overlay.format) : "—"}
			</span>
		</span>
	);
	const bands = overlays.flatMap((overlay, index) => (isBand(overlay) ? [renderOverlay(overlay, index)] : []));

	return (
		<div
			className={`@container mb-0 flex min-h-5 items-center gap-x-2.5 overflow-x-auto whitespace-nowrap text-sm text-[var(--color-foreground-secondary)] ${props.wrapReadouts ? "flex-wrap" : "flex-nowrap"}`}
		>
			{candleDataWindow}
			{!candleDataWindow && pinnedTime !== null && (
				<span
					data-testid={`chart-pinned-badge-${chartId}`}
					className="inline-flex items-center gap-1.5 font-data text-[var(--brand-accent)]"
				>
					<span>已钉柱 {formatDayLabel(pinnedTime)}</span>
					<button
						type="button"
						data-testid={`chart-keep-pin-return-${chartId}`}
						title="保留当前钉柱锚点并返回上一层"
						onClick={() => window.history.back()}
						className="rounded border border-[var(--brand-accent)]/50 bg-[var(--brand-accent-subtle)] px-1.5 py-0.5 text-[var(--brand-accent-stamp-fg)] hover:bg-[var(--interaction-selected-bg)]"
					>
						保留钉柱返回
					</button>
					<button
						type="button"
						data-testid={`chart-unpin-${chartId}`}
						onClick={onUnpin}
						className="rounded border border-[var(--color-border)] px-1.5 py-0.5 text-[var(--color-foreground-secondary)] hover:text-[var(--color-foreground)]"
					>
						取消钉柱
					</button>
				</span>
			)}
			{activeReadout && !candleDataWindow && (
				<span className="tabular-nums">
					{pinnedTime !== null && activeReadout.time !== pinnedTime && "光标 "}
					{formatReadoutTime(activeReadout.time)}
					{activeReadout.volume !== null && ` · vol ${activeReadout.volume}`}
				</span>
			)}
			{effectiveSeries.map((spec, index) =>
				candleDataWindow && index === 0 ? null : (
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
				),
			)}
			{overlays.map((overlay, index) => (isBand(overlay) ? null : renderOverlay(overlay, index)))}
			{bands.length > 0 && (
				<>
					<div className="hidden shrink-0 items-center gap-2 @min-[84rem]:flex">{bands}</div>
					<button
						type="button"
						popoverTarget={bandId}
						className="shrink-0 text-(--text-link) underline @min-[84rem]:hidden"
					>
						带线 {bands.length} 条
					</button>
					<div
						popover="auto"
						id={bandId}
						className="m-auto rounded-(--radius-2) border border-(--border-default) bg-(--surface-panel-base) p-3 text-(--text-primary)"
					>
						<p>
							{activeReadout ? formatReadoutTime(activeReadout.time) : "暂无读数"} ·{" "}
							{pinnedTime === null
								? "点击图中柱可固定时刻"
								: activeReadout?.time === pinnedTime
									? "已钉住"
									: "悬停预览"}
						</p>
						<div className="grid gap-2">
							{overlays.map((overlay, index) => (isBand(overlay) ? renderOverlay(overlay, index, true) : null))}
						</div>
					</div>
				</>
			)}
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
			{activePriceBar?.firstTradeDate &&
				activePriceBar.lastTradeDate &&
				(!candleDataWindow ||
					activePriceBar.firstTradeDate !== activePriceBar.lastTradeDate ||
					activePriceBar.partial) && (
					<span className="tabular-nums" data-testid={`chart-period-${chartId}`}>
						区间 {activePriceBar.firstTradeDate} → {activePriceBar.lastTradeDate}
						{activePriceBar.partial && " · 未完成"}
					</span>
				)}
			{asOf && (
				<span className="inline-flex items-center gap-1.5">
					<StaleIndicator isStale={stale} />
					<span className="tabular-nums">数据截至 {formatReadoutTime(asOf.time)}</span>
				</span>
			)}
			{firstGap && (
				<span className="tabular-nums" data-testid={`chart-gaps-${chartId}`}>
					{gaps.length > 1 ? `缺口 ${gaps.length} 处 · 首处 ` : "缺口 "}
					{formatReadoutTime(firstGap.from)} → {formatReadoutTime(firstGap.to)}
				</span>
			)}
			<span className="ml-auto inline-flex max-w-full flex-wrap items-center justify-end gap-1.5">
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
							onClick={() => onSelectScaleMode(opt.value)}
							className={[
								"min-h-6 min-w-6 rounded-(--radius-2) px-2 font-data text-sm transition-colors",
								effectiveScaleMode === opt.value
									? "bg-(--surface-panel-elevated) font-semibold text-(--color-foreground)"
									: "text-(--color-foreground-tertiary) hover:text-(--color-foreground)",
							].join(" ")}
						>
							{opt.label}
						</button>
					))}
				</fieldset>
				{hasComparisonSeries && (
					<Button
						variant={showComparison ? "default" : "outline"}
						size="xs"
						type="button"
						aria-pressed={showComparison}
						data-testid={`chart-compare-toggle-${chartId}`}
						onClick={onToggleComparison}
					>
						{showComparison ? "已叠加基准" : "对比基准"}
					</Button>
				)}
				<Popover>
					<PopoverTrigger
						data-testid={`chart-tools-export-trigger-${chartId}`}
						className="inline-flex min-h-6 items-center gap-1 rounded-(--radius-3) border border-(--border-default) bg-(--surface-panel-base) px-2 text-sm font-medium text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary)"
					>
						工具与导出{drawings.length > 0 ? ` (${drawings.length})` : ""}
					</PopoverTrigger>
					<PopoverContent align="end" className="w-72 space-y-2.5 text-sm">
						<div className="space-y-1.5">
							<span className="text-xs font-medium text-(--text-secondary)">画线工具</span>
							<fieldset
								aria-label="画线工具"
								data-testid={`chart-drawing-toolbar-${chartId}`}
								className="m-0 flex flex-wrap items-center gap-1 border-0 p-0"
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
											onClick={() => onSelectDrawingTool(active ? "pointer" : tool.value)}
											className={[
												"min-h-6 min-w-6 rounded-(--radius-2) border px-2 text-sm transition-colors",
												active
													? "border-(--brand-accent) bg-(--brand-accent) font-medium text-(--brand-accent-fg)"
													: "border-(--border-subtle) text-(--color-foreground-secondary) hover:text-(--color-foreground)",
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
										onClick={onClearDrawings}
										className="min-h-6 min-w-6 rounded-(--radius-2) px-2 text-sm text-(--color-risk-critical-fg) hover:bg-(--color-interaction-hover-subtle-bg)"
									>
										清除({drawings.length})
									</button>
								)}
							</fieldset>
						</div>
						{onRangeSelect && (
							<div className="flex flex-wrap items-center gap-1.5 border-t border-(--border-subtle) pt-2">
								<Button
									variant={dragSelectArmed ? "default" : "outline"}
									size="xs"
									type="button"
									aria-pressed={dragSelectArmed}
									data-testid={`chart-range-select-toggle-${chartId}`}
									onClick={onToggleDragSelect}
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
							</div>
						)}
						<div className="flex items-center gap-2 border-t border-(--border-subtle) pt-2">
							<Button
								variant="outline"
								size="xs"
								type="button"
								data-testid={`chart-export-png-${chartId}`}
								onClick={onExportPng}
							>
								导出 PNG
							</Button>
							{!hideCsvExport && (
								<Button
									variant="outline"
									size="xs"
									type="button"
									data-testid={`chart-export-csv-${chartId}`}
									onClick={onExportCsv}
								>
									导出 CSV
								</Button>
							)}
						</div>
					</PopoverContent>
				</Popover>
			</span>
		</div>
	);
}
