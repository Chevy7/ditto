import {
	CandlestickSeries,
	ColorType,
	CrosshairMode,
	createChart,
	createSeriesMarkers,
	HistogramSeries,
	type ISeriesApi,
	type ISeriesPrimitive,
	LineSeries,
	LineStyle,
	type LogicalRange,
	type MouseEventParams,
	type SeriesType,
	type Time,
} from "lightweight-charts";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { formatLevelPrice } from "@/lib/format-market";
import { withAlpha } from "@/lib/oklch";
import { AsOfWatermark } from "./as-of-watermark";
import {
	type CockpitBar,
	directionColorToken,
	type FreshnessBucket,
	formatBarTimestamp,
	formatReadoutTime,
	lastNonNullClose,
	splitByFreshness,
	splitContiguousLineRuns,
	toCandleSeriesData,
	toHistogramSeriesData,
	toLineSeriesData,
	toVolumeSeriesData,
} from "./chart-data";
import type { ChartTheme } from "./chart-theme";
import { broadcastCrosshairTime, broadcastVisibleRange, joinRangeGroup } from "./cockpit-link";
import { formatDayLabel, readoutAtIndex } from "./cockpit-readout";
import {
	type ChartCockpitProps,
	type CockpitMarkerKind,
	EMPTY_BANDS,
	EMPTY_MARKERS,
	EMPTY_OVERLAYS,
	EMPTY_PRICE_LABELS,
	EMPTY_PRICE_ZONES,
	EMPTY_REFERENCE_LINES,
	EMPTY_SUBPANES,
	PRICE_PANE_STRETCH,
	SUB_PANE_HEIGHT,
	toLwcLineStyle,
	toLwcPriceScaleMode,
	VOLUME_PANE_STRETCH,
} from "./cockpit-types";
import { CollisionPriceLabelsOverlay, PRICE_LABEL_MARGIN_PX } from "./collision-price-labels-overlay";
import { DecisionBracketLiveBarOverlay, type LiveInFlightBarSpec } from "./decision-bracket-live-bar-overlay";
import { type ChartDrawingItem, DrawingToolsOverlay } from "./drawing-tools-overlay";
import { PaneBands } from "./pane-bands";
import { PriceZones } from "./price-zones";
import { computeIntradaySessionSeamTimes, computeLimitProximityLines, trialDigits } from "./quant-canvas-primitives";
import { type ReferenceLineSpec, ReferenceLinesOverlay } from "./reference-lines-overlay";
import { type RightEndLabelItem, RightEndLabels } from "./right-end-labels";
import type { CockpitInteractionState } from "./use-cockpit-interaction";
import { VolumeProfileOverlay } from "./volume-profile-overlay";

export function useCockpitLifecycle(params: {
	readonly props: ChartCockpitProps;
	readonly theme: ChartTheme;
	readonly effectiveNowMs: number;
	readonly interaction: CockpitInteractionState;
}): { readonly paneHeightsLabel: string } {
	const { props, theme, effectiveNowMs, interaction } = params;
	const {
		chartId,
		rangeId,
		series,
		showVolumePane = false,
		overlays = EMPTY_OVERLAYS,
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
		selectedRange = null,
		showRightEndLabels = false,
		markers = EMPTY_MARKERS,
		initialFocusTime = null,
		asOf = null,
		freshnessFade = false,
		timeVisible = false,
		pricePrecision,
	} = props;
	const {
		hostRef,
		chartRef,
		primarySeriesRef,
		propsRef,
		readoutIndexRef,
		effectiveSeries,
		seriesDatasetKey,
		effectiveScaleMode,
		setDrawingTool,
		drawingToolRef,
		pendingAnchorRef,
		drawings,
		updateDrawingsRef,
		pinnedTime,
		pinnedTimeRef,
		updatePinnedTimeRef,
		setHoverTime,
		applyingLinkedRangeRef,
		applyingLinkedCrosshairRef,
		applyLinkedCrosshair,
		setVisibleRangeLabel,
		projectTrialHandles,
	} = interaction;

	const themeRef = useRef(theme);
	themeRef.current = theme;
	const watermarkRef = useRef<AsOfWatermark | null>(null);
	const pinnedWatermarkRef = useRef<AsOfWatermark | null>(null);
	const bandsRef = useRef<PaneBands | null>(null);
	const selectionBandRef = useRef<PaneBands | null>(null);
	const priceZonesRef = useRef<PriceZones | null>(null);
	const rightEndLabelsRef = useRef<RightEndLabels | null>(null);
	const contentSeriesRef = useRef<ISeriesApi<SeriesType, Time>[]>([]);
	const lastVisibleRangeRef = useRef<LogicalRange | null>(null);
	// Until the first frame, restore either the saved window or the initial fit.
	const restoringRangeRef = useRef<ChartCockpitProps["initialView"] | "fit">(undefined);
	const prevDatasetKeyRef = useRef<string | null>(null);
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
	}, [chartRef]);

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
			...(hasLeftPriceScale ? { leftPriceScale: { borderColor: initialTheme.axisLine, visible: true } } : {}),
			rightPriceScale: { borderColor: initialTheme.axisLine },
			...(timeVisible
				? {
						localization: {
							timeFormatter: (time: Time) => (typeof time === "number" ? formatBarTimestamp(time, true) : String(time)),
						},
					}
				: {}),
			handleScroll: {
				// Prevent bare vertical wheel scrolling over the canvas from hijacking page scroll (local-240 R03).
				mouseWheel: false,
				pressedMouseMove: true,
				horzTouchDrag: true,
				vertTouchDrag: false,
			},
			handleScale: {
				mouseWheel: false,
				pinch: true,
				axisPressedMouseMove: true,
				axisDoubleClickReset: true,
			},
			timeScale: {
				// Plan labels can resize the price axis even when the chart host keeps its width.
				lockVisibleTimeRangeOnResize: decisionMargin || !!propsRef.current.initialView,
				borderColor: initialTheme.axisLine,
				// Align the first date inside the plot for end-labelled research series.
				fixLeftEdge: showRightEndLabels && !decisionMargin && !timeVisible,
				timeVisible,
				secondsVisible: false,
				...(decisionMargin && !timeVisible
					? { rightOffsetPixels: PRICE_LABEL_MARGIN_PX }
					: { rightOffset: decisionMargin ? 20 : showRightEndLabels ? 18 : 4 }),
				...(timeVisible
					? {
							tickMarkFormatter: (time: Time) =>
								typeof time === "number" ? formatBarTimestamp(time, true) : String(time),
						}
					: {}),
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
		chart.subscribeClick((param: MouseEventParams<Time>) => {
			const seconds = typeof param.time === "number" ? param.time : null;
			if (!param.point) return;
			const activeTool = drawingToolRef.current;
			if (activeTool !== "pointer") {
				// The main price scale also spans the empty space before the first candle.
				if (param.paneIndex !== undefined && param.paneIndex !== 0) return;
				const primary = primarySeriesRef.current;
				const coordToPrice =
					primary && typeof primary.coordinateToPrice === "function" ? primary.coordinateToPrice(param.point.y) : null;
				const fallbackPrice =
					seconds === null ? null : (readoutAtIndex(readoutIndexRef.current, seconds)?.values[0] ?? null);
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
					if (seconds === null) return;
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
			if (seconds === null) return;
			const hit = propsRef.current.markers?.find((marker) => marker.time === seconds);
			if (hit) {
				propsRef.current.onMarkerClick?.(hit);
				return;
			}
			updatePinnedTimeRef.current(pinnedTimeRef.current === seconds ? null : seconds);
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

		const onModifierWheel = (event: WheelEvent) => {
			if (!event.ctrlKey && !event.metaKey && !event.altKey) return;
			const ts = chart.timeScale();
			const range = ts.getVisibleLogicalRange();
			if (!range) return;
			event.preventDefault();
			const span = range.to - range.from;
			if (!Number.isFinite(span) || span <= 0) return;
			const factor = event.deltaY > 0 ? 1.15 : 0.87;
			const nextSpan = Math.max(5, Math.min(2000, span * factor));
			const center = (range.from + range.to) / 2;
			ts.setVisibleLogicalRange({ from: center - nextSpan / 2, to: center + nextSpan / 2 });
		};
		host.addEventListener("wheel", onModifierWheel, { passive: false });

		return () => {
			host.removeEventListener("wheel", onModifierWheel);
			const range =
				restoringRangeRef.current === "fit"
					? lastVisibleRangeRef.current
					: (restoringRangeRef.current?.range ?? lastVisibleRangeRef.current);
			restoringRangeRef.current = undefined;
			if (range && prevDatasetKeyRef.current) {
				propsRef.current.onViewClose?.({
					seriesDatasetKey: prevDatasetKeyRef.current,
					range,
					pinnedTime: pinnedTimeRef.current,
				});
			}
			lastVisibleRangeRef.current = null;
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
		applyingLinkedCrosshairRef,
		applyingLinkedRangeRef,
		chartRef,
		drawingToolRef,
		hostRef,
		pendingAnchorRef,
		pinnedTimeRef,
		primarySeriesRef,
		propsRef,
		readoutIndexRef,
		setDrawingTool,
		setHoverTime,
		setVisibleRangeLabel,
		updateDrawingsRef,
		updatePinnedTimeRef,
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
			handleScroll: {
				// Prevent bare vertical wheel scrolling over the canvas from hijacking page scroll (local-240 R03).
				mouseWheel: false,
				pressedMouseMove: true,
				horzTouchDrag: true,
				vertTouchDrag: false,
			},
			handleScale: {
				mouseWheel: false,
				pinch: true,
				axisPressedMouseMove: true,
				axisDoubleClickReset: true,
			},
			timeScale: { borderColor: theme.axisLine },
		});
		if (typeof chart.priceScale === "function") {
			chart.priceScale("right").applyOptions({ mode: toLwcPriceScaleMode(effectiveScaleMode) });
		}
	}, [chartRef, theme, effectiveScaleMode, hasLeftPriceScale]);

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
				label: `◇ ${trialLevels.entryLabel ?? "试算入场"} ${formatLevelPrice(trialLevels.entry, trialDigits(pricePrecision?.precision, trialLevels.tickSize))}`,
				color: "var(--status-warn-fg)",
				lineStyle: "dashed",
			});
		}
		if (trialLevels?.stop != null && Number.isFinite(trialLevels.stop)) {
			trialLines.push({
				id: "trial-stop-drag",
				price: trialLevels.stop,
				label: `◇ 试算止损 ${formatLevelPrice(trialLevels.stop, trialDigits(pricePrecision?.precision, trialLevels.tickSize))}`,
				color: "var(--status-danger-fg)",
				lineStyle: "dashed",
			});
		}
		if (limitLines.length === 0 && trialLines.length === 0) return referenceLines;
		return [...referenceLines, ...limitLines, ...trialLines];
	}, [
		limitBand,
		referenceLines,
		series,
		trialLevels?.entry,
		trialLevels?.entryLabel,
		trialLevels?.stop,
		trialLevels?.tickSize,
		pricePrecision?.precision,
	]);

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

	const attachDecisionPrimitives = useCallback(() => {
		const primaryForPrimitives = primarySeriesRef.current;
		detachSeriesPrimitives();
		const chart = chartRef.current;
		// A decision chart reserves its margin at creation. Reapplying it on each edit pans the user's view.
		if (chart && !decisionMargin) {
			chart.timeScale().applyOptions?.({ rightOffset: showRightEndLabels || priceLabels.length > 0 ? 18 : 4 });
		}
		if (!primaryForPrimitives || typeof primaryForPrimitives.attachPrimitive !== "function") return;
		const nextPrimitives: ISeriesPrimitive<Time>[] = [];
		if (effectiveReferenceLines.length > 0) {
			const refOverlay = new ReferenceLinesOverlay({
				...(effectiveReferenceLines.some((l) => l.id === "trial-entry-drag" || l.id === "trial-stop-drag")
					? { onProject: projectTrialHandles }
					: {}),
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
				avoidCandles: decisionMargin && !timeVisible && series[0]?.kind === "candle",
				bracketLabel: offsetBracket?.label,
				labels: priceLabels.map((item) => ({ ...item, color: theme.resolve(item.color) })),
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
		chartRef,
		decisionMargin,
		timeVisible,
		detachSeriesPrimitives,
		drawings,
		effectiveReferenceLines,
		projectTrialHandles,
		offsetBracket,
		priceLabels,
		primarySeriesRef,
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
		const initialView = propsRef.current.initialView;
		// The library applies setVisibleLogicalRange on its next frame. A second
		// series update before then would read and restore the provisional window.
		if (!isSameDataset) {
			lastVisibleRangeRef.current = null;
			restoringRangeRef.current = initialView?.seriesDatasetKey === seriesDatasetKey ? initialView : "fit";
		}
		const preservedRange =
			restoringRangeRef.current === "fit"
				? null
				: (restoringRangeRef.current?.range ??
					(isSameDataset ? (chart.timeScale().getVisibleLogicalRange() ?? lastVisibleRangeRef.current) : null));
		prevDatasetKeyRef.current = seriesDatasetKey;

		detachSeriesPrimitives();
		for (const existing of contentSeriesRef.current) {
			chart.removeSeries(existing);
		}
		contentSeriesRef.current = [];

		// Relative scales use each series' own first value. The benchmark
		// must never own the security's reference lines or pointer conversion.
		let primary: ISeriesApi<SeriesType, Time> | null = null;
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
						...(pricePrecision
							? {
									priceFormat: {
										type: "price" as const,
										precision: pricePrecision.precision,
										minMove: pricePrecision.minMove,
									},
								}
							: {}),
					},
					0,
				);
				candle.setData(toCandleSeriesData(spec.bars));
				contentSeriesRef.current.push(candle);
				primary ??= candle;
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
				if (!primary) primary = line;
			}
		}
		primarySeriesRef.current = primary;
		attachDecisionPrimitivesRef.current();
		skipNextPrimitiveAttachRef.current = true;
		chart.panes()[0]?.setStretchFactor(PRICE_PANE_STRETCH);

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

		const mergedBands = sessionSeamBands.length > 0 ? [...bands, ...sessionSeamBands] : bands;
		bandsRef.current?.updateOptions({
			ranges: mergedBands.map((band) => ({
				from: band.from,
				to: band.to,
				fill: withAlpha(theme.resolve(band.color), band.id.startsWith("session-seam-") ? 0.22 : 0.12),
			})),
		});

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
					valueText: spec.format ? spec.format(last.close) : last.close.toFixed(pricePrecision?.precision ?? 2),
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

		if (primarySeriesRef.current) {
			createSeriesMarkers(
				primarySeriesRef.current,
				[...markers]
					.sort((a, b) => a.time - b.time)
					.map((marker) => {
						const kind: CockpitMarkerKind = marker.kind ?? marker.direction ?? "buy";
						if (kind === "signal") {
							return {
								time: marker.time as Time,
								position: marker.direction === "sell" ? ("belowBar" as const) : ("aboveBar" as const),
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
				const bars = series[0]?.bars ?? [];
				const index = bars.findIndex((bar) => bar.time === initialFocusTime);
				if (index >= 0) {
					const span = Math.min(60, Math.max(bars.length, 1));
					timeScale.setVisibleLogicalRange({ from: index - span / 2, to: index + span / 2 });
				} else {
					timeScale.fitContent();
				}
			} else {
				timeScale.fitContent();
			}
		}
		const frame = window.requestAnimationFrame(() => {
			restoringRangeRef.current = undefined;
			publishPaneHeights();
		});
		return () => window.cancelAnimationFrame(frame);
	}, [
		asOf,
		bands,
		chartRef,
		detachSeriesPrimitives,
		effectiveNowMs,
		effectiveSeries,
		freshnessFade,
		initialFocusTime,
		markers,
		overlays,
		pricePrecision,
		priceZones,
		primarySeriesRef,
		publishPaneHeights,
		propsRef,
		series,
		seriesDatasetKey,
		sessionSeamBands,
		showRightEndLabels,
		showVolumePane,
		subPanes,
		theme,
	]);

	useEffect(() => {
		if (skipNextPrimitiveAttachRef.current) {
			skipNextPrimitiveAttachRef.current = false;
			return;
		}
		attachDecisionPrimitives();
	}, [attachDecisionPrimitives]);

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

	return { paneHeightsLabel };
}
