import { useCallback, useEffect, useMemo, useState } from "react";
import { formatLevelPrice } from "@/lib/format-market";
import { FRESHNESS_THRESHOLDS, formatReadoutTime, mergedGapRanges } from "./chart-data";
import { useChartTheme } from "./chart-theme";
import { exportCockpitCsv, exportCockpitPng, exportIfAllowed } from "./cockpit-export";
import { deriveActiveCandleWindow } from "./cockpit-readout";
import { CockpitCandleDataWindow, CockpitReadoutToolbar } from "./cockpit-toolbar";
import {
	AFFORDANCES,
	type ChartCockpitProps,
	EMPTY_COMPARISON_SERIES,
	EMPTY_MARKERS,
	EMPTY_OVERLAYS,
	EMPTY_SUBPANES,
} from "./cockpit-types";
import { snapTrialPrice, trialDigits } from "./quant-canvas-primitives";
import { useCockpitInteraction } from "./use-cockpit-interaction";
import { useCockpitLifecycle } from "./use-cockpit-lifecycle";

export type {
	ChartCockpitIdentity,
	ChartCockpitProps,
	ChartDrawingTool,
	ChartScaleMode,
	CockpitBand,
	CockpitMarker,
	CockpitMarkerKind,
	CockpitOverlay,
	CockpitPriceZone,
	CockpitSeriesSpec,
	CockpitSubPane,
	CockpitSubPaneSeries,
} from "./cockpit-types";

/**
 * Chart Cockpit 核心 shell：lightweight-charts 5 多 pane 工作台。
 *
 * - 图表生命周期与多窗格原语装配：`use-cockpit-lifecycle.ts`
 * - 键盘缩放平移、画线/试算线拖拽与跨图十字线联动：`use-cockpit-interaction.ts`
 * - PNG/CSV 完整 PIT 身份水印导出渲染器：`cockpit-export.ts`
 */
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
		trialLevels = null,
		subPanes = EMPTY_SUBPANES,
		selectedRange = null,
		onRangeSelect,
		showRightEndLabels = false,
		markers = EMPTY_MARKERS,
		asOf = null,
		asOfIsDecisionClock = false,
		freshnessFade = false,
		timeVisible = false,
		pricePrecision,
		height = 320,
		nowMs,
		exportName,
		hideCsvExport = false,
		beforeExport,
	} = props;

	const theme = useChartTheme();
	const interaction = useCockpitInteraction(props);
	const {
		hostRef,
		chartRef,
		activeReadout,
		effectiveSeries,
		effectiveScaleMode,
		setScaleMode,
		showComparison,
		setShowComparison,
		drawingTool,
		setDrawingTool,
		pendingAnchorRef,
		drawings,
		updateDrawings,
		pinnedTime,
		updatePinnedTime,
		pinnedAnchorDelta,
		visibleRangeLabel,
		draggingTrial,
		setDraggingTrial,
		entryHandle,
		stopHandle,
		selection,
		dragSelectArmed,
		setDragSelectArmed,
		handleKeyDown,
		handleDoubleClick,
		beginSelection,
		moveSelection,
		finishSelection,
		cancelSelection,
	} = interaction;

	const [effectiveNowMs, setEffectiveNowMs] = useState(() => nowMs ?? Date.now());
	useEffect(() => {
		if (!freshnessFade || nowMs !== undefined) return;
		const timer = window.setInterval(() => setEffectiveNowMs(Date.now()), 30_000);
		return () => window.clearInterval(timer);
	}, [freshnessFade, nowMs]);

	const { paneHeightsLabel } = useCockpitLifecycle({ props, theme, effectiveNowMs, interaction });
	const { activePriceBar, dataWindowChangePct, showCandleDataWindow } = useMemo(
		() => deriveActiveCandleWindow(series, activeReadout),
		[series, activeReadout],
	);
	const stale = asOf !== null && effectiveNowMs - asOf.time * 1000 >= FRESHNESS_THRESHOLDS.stale;
	const gaps = useMemo(() => mergedGapRanges(series.map((spec) => spec.bars)), [series]);

	const handleExportPng = useCallback(() => {
		exportCockpitPng({
			chart: chartRef.current,
			hostWidth: hostRef.current?.clientWidth ?? 0,
			identity,
			asOf,
			nowMs,
			theme,
			chartId,
			exportName,
		});
	}, [chartRef, hostRef, identity, asOf, nowMs, theme, chartId, exportName]);

	const handleExportCsv = useCallback(() => {
		exportCockpitCsv({ series, identity, asOf, nowMs, chartId, exportName });
	}, [series, identity, asOf, nowMs, chartId, exportName]);

	return (
		<div className="rounded-[var(--radius-lg)] border border-[var(--color-border)] bg-[var(--color-surface-1)] px-2 py-0.5">
			{interaction.pinExpired && (
				<p role="status" className="text-sm text-(--status-warn-fg)">
					原钉住的 K 线已缺失，锚点失效。请重新选择。
				</p>
			)}
			<CockpitReadoutToolbar
				wrapReadouts={pinnedTime !== null || showRightEndLabels || showCandleDataWindow}
				chartId={chartId}
				theme={theme}
				candleDataWindow={
					showCandleDataWindow && activePriceBar && activePriceBar.close !== null ? (
						<CockpitCandleDataWindow
							inline
							chartId={chartId}
							activePriceBar={activePriceBar}
							closePrice={activePriceBar.close}
							dataWindowChangePct={dataWindowChangePct}
							timeVisible={timeVisible}
							pricePrecision={pricePrecision}
							pinnedTime={pinnedTime}
							pinnedAnchorDelta={pinnedAnchorDelta}
							onUnpin={() => updatePinnedTime(null)}
						/>
					) : undefined
				}
				pinnedTime={pinnedTime}
				onUnpin={() => updatePinnedTime(null)}
				effectiveSeries={effectiveSeries}
				overlays={overlays}
				subPanes={subPanes}
				activeReadout={activeReadout}
				activePriceBar={activePriceBar}
				asOf={asOfIsDecisionClock ? undefined : asOf}
				stale={stale}
				gaps={gaps}
				effectiveScaleMode={effectiveScaleMode}
				onSelectScaleMode={(mode) => {
					setScaleMode(mode);
					if (mode !== "percent" && showComparison) setShowComparison(false);
				}}
				hasComparisonSeries={comparisonSeries.length > 0}
				showComparison={showComparison}
				onToggleComparison={() => setShowComparison((prev) => !prev)}
				drawingTool={drawingTool}
				onSelectDrawingTool={(tool) => {
					pendingAnchorRef.current = null;
					setDrawingTool(tool);
				}}
				drawings={drawings}
				onClearDrawings={() => {
					pendingAnchorRef.current = null;
					updateDrawings([]);
					setDrawingTool("pointer");
				}}
				onRangeSelect={onRangeSelect}
				dragSelectArmed={dragSelectArmed}
				onToggleDragSelect={() => setDragSelectArmed((prev) => !prev)}
				selectedRange={selectedRange}
				onExportPng={() => void exportIfAllowed(beforeExport, handleExportPng)}
				hideCsvExport={hideCsvExport}
				onExportCsv={() => void exportIfAllowed(beforeExport, handleExportCsv)}
			/>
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
						// The window listener consumes the bubbling drag once, including outside the plot.
						if (!draggingTrial) moveSelection(event);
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
				{trialLevels?.onTrialLevelChange &&
					(["entry", "stop"] as const).map((kind) => {
						const price = trialLevels[kind];
						if (price == null || !Number.isFinite(price)) return null;
						const tick = trialLevels.tickSize ?? 0.01;
						const value = formatLevelPrice(price, trialDigits(pricePrecision?.precision, tick));
						const isEntry = kind === "entry";
						const label = isEntry ? (trialLevels.entryLabel ?? "试算入场") : "试算止损";
						return (
							<button
								key={kind}
								ref={isEntry ? entryHandle : stopHandle}
								type="button"
								aria-label={`拖拽调整${label}价 ${value}，上下键微调`}
								data-testid={`chart-trial-drag-${kind}-${chartId}`}
								onMouseDown={(e) => {
									e.stopPropagation();
									setDraggingTrial(kind, e.clientY);
								}}
								onKeyDown={(e) => {
									if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
									e.preventDefault();
									e.stopPropagation();
									trialLevels.onTrialLevelChange?.(
										kind,
										snapTrialPrice(Math.max(tick, price + (e.key === "ArrowUp" ? tick : -tick)), tick),
									);
								}}
								className={`invisible absolute z-20 flex h-[21px] cursor-ns-resize items-center gap-1 whitespace-nowrap rounded-(--radius-2) border bg-(--surface-canvas) px-1.5 font-data text-sm font-medium text-(--text-primary) before:content-['◇'] data-[edge=above]:before:content-['↑'] data-[edge=below]:before:content-['↓'] focus-visible:outline-2 focus-visible:outline-(--border-focus) ${isEntry ? "border-(--status-warn-fg)" : "border-(--status-danger-fg)"}`}
							>
								<span
									aria-hidden="true"
									data-price-anchor=""
									className="pointer-events-none absolute -left-1.5 h-px w-2 bg-current"
									style={{ top: "calc(var(--trial-anchor) - 1.5px)" }}
								/>
								{label} {value}
							</button>
						);
					})}
			</div>
			<div className="mt-0.5 flex flex-wrap items-center justify-between gap-x-2 whitespace-nowrap text-sm text-[var(--color-foreground-secondary)]">
				<details className="min-w-0 overflow-x-auto">
					<summary className="cursor-pointer">键盘与鼠标</summary>
					<p className="whitespace-normal">
						方向键平移 · +/− 缩放 · Home/End 首尾 · 点击或 Enter 钉住 · Esc 取消 ·{" "}
						{onRangeSelect ? "Shift + 拖拽框选区间" : "Shift + 拖拽缩放"} · 双击复位 · 断口表示缺失
					</p>
				</details>
				{asOfIsDecisionClock && asOf && <span className="tabular-nums">业务钟 {formatReadoutTime(asOf.time)}</span>}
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
