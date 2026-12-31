import type { IChartApi, ISeriesApi, SeriesType, Time } from "lightweight-charts";
import { type MutableRefObject, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { nativePopoverOwnsEscape } from "@/lib/keyboard-registry";
import { lastNonNullClose } from "./chart-data";
import { buildReadoutIndex, lastReadoutTime, type Readout, type ReadoutIndex, readoutAtIndex } from "./cockpit-readout";
import {
	type ChartCockpitProps,
	type ChartDrawingTool,
	type ChartScaleMode,
	EMPTY_COMPARISON_SERIES,
	EMPTY_OVERLAYS,
	EMPTY_SUBPANES,
} from "./cockpit-types";
import type { ChartDrawingItem } from "./drawing-tools-overlay";
import {
	computePinnedAnchorDelta,
	readPersistedDrawings,
	snapTrialPrice,
	writePersistedDrawings,
} from "./quant-canvas-primitives";

type PinnedAnchorDelta = ReturnType<typeof computePinnedAnchorDelta>;

export type CockpitInteractionState = {
	readonly hostRef: MutableRefObject<HTMLDivElement | null>;
	readonly chartRef: MutableRefObject<IChartApi | null>;
	readonly primarySeriesRef: MutableRefObject<ISeriesApi<SeriesType, Time> | null>;
	readonly propsRef: MutableRefObject<ChartCockpitProps>;
	readonly readoutIndex: ReadoutIndex;
	readonly readoutIndexRef: MutableRefObject<ReadoutIndex>;
	readonly activeReadout: Readout | null;
	readonly effectiveSeries: ChartCockpitProps["series"];
	readonly seriesDatasetKey: string;
	readonly effectiveScaleMode: ChartScaleMode;
	readonly setScaleMode: (mode: ChartScaleMode) => void;
	readonly showComparison: boolean;
	readonly setShowComparison: (next: boolean | ((prev: boolean) => boolean)) => void;
	readonly drawingTool: ChartDrawingTool;
	readonly setDrawingTool: (tool: ChartDrawingTool) => void;
	readonly drawingToolRef: MutableRefObject<ChartDrawingTool>;
	readonly pendingAnchorRef: MutableRefObject<{ readonly time: number; readonly price: number } | null>;
	readonly drawings: readonly ChartDrawingItem[];
	readonly updateDrawings: (
		updater: readonly ChartDrawingItem[] | ((prev: readonly ChartDrawingItem[]) => readonly ChartDrawingItem[]),
	) => void;
	readonly updateDrawingsRef: MutableRefObject<
		(
			updater: readonly ChartDrawingItem[] | ((prev: readonly ChartDrawingItem[]) => readonly ChartDrawingItem[]),
		) => void
	>;
	readonly pinnedTime: number | null;
	readonly pinExpired: boolean;
	readonly pinnedTimeRef: MutableRefObject<number | null>;
	readonly updatePinnedTime: (next: number | null) => void;
	readonly updatePinnedTimeRef: MutableRefObject<(next: number | null) => void>;
	readonly pinnedAnchorDelta: PinnedAnchorDelta;
	readonly hoverTime: number | null;
	readonly setHoverTime: (next: number | null) => void;
	readonly applyingLinkedRangeRef: MutableRefObject<boolean>;
	readonly applyingLinkedCrosshairRef: MutableRefObject<boolean>;
	readonly applyLinkedCrosshair: (time: Time | null) => void;
	readonly visibleRangeLabel: string;
	readonly setVisibleRangeLabel: (label: string) => void;
	readonly draggingTrial: "entry" | "stop" | null;
	readonly setDraggingTrial: (kind: "entry" | "stop" | null, clientY?: number) => void;
	readonly entryHandle: MutableRefObject<HTMLButtonElement | null>;
	readonly stopHandle: MutableRefObject<HTMLButtonElement | null>;
	readonly projectTrialHandles: (centres: ReadonlyMap<string, number>) => void;
	readonly selection: { readonly from: number; readonly to: number } | null;
	readonly dragSelectArmed: boolean;
	readonly setDragSelectArmed: (updater: boolean | ((prev: boolean) => boolean)) => void;
	readonly handleKeyDown: (event: React.KeyboardEvent<HTMLDivElement>) => void;
	readonly handleDoubleClick: () => void;
	readonly beginSelection: (event: React.MouseEvent<HTMLDivElement>) => void;
	readonly moveSelection: (event: React.MouseEvent<HTMLDivElement>) => void;
	readonly finishSelection: () => void;
	readonly cancelSelection: () => void;
};

function placeTrialHandle(
	button: HTMLButtonElement | null,
	center: number | undefined,
	paneHeight: number,
	otherTop?: number,
): number | undefined {
	if (!button) return;
	if (center === undefined || paneHeight < 21) {
		button.style.visibility = "hidden";
		return;
	}
	const top = Math.max(0, Math.min(paneHeight - 21, center - 10.5));
	// Label lanes may change; the price anchor never yields to another label.
	const crowded = otherTop !== undefined && Math.abs(otherTop - top) < 23;
	const edge = center < 0 ? "above" : center >= paneHeight ? "below" : "inside";
	if (button.dataset["anchorY"] !== String(center)) button.dataset["anchorY"] = String(center);
	if (button.dataset["edge"] !== edge) button.dataset["edge"] = edge;
	const anchor = `${edge === "inside" ? center - top : 10.5}px`;
	if (button.style.getPropertyValue("--trial-anchor") !== anchor) button.style.setProperty("--trial-anchor", anchor);
	const x = crowded ? "160px" : "8px";
	if (button.style.left !== x) button.style.left = x;
	if (button.style.top !== `${top}px`) button.style.top = `${top}px`;
	if (button.style.visibility !== "visible") button.style.visibility = "visible";
	return top;
}

export function useCockpitInteraction(props: ChartCockpitProps): CockpitInteractionState {
	const {
		chartId,
		series,
		overlays = EMPTY_OVERLAYS,
		comparisonSeries = EMPTY_COMPARISON_SERIES,
		comparisonActive,
		onComparisonActiveChange,
		drawingPersistenceKey = null,
		subPanes = EMPTY_SUBPANES,
		pinnedTime: controlledPinnedTime,
		onRangeSelect,
		timeVisible = false,
	} = props;

	const hostRef = useRef<HTMLDivElement | null>(null);
	const chartRef = useRef<IChartApi | null>(null);
	const primarySeriesRef = useRef<ISeriesApi<SeriesType, Time> | null>(null);
	const propsRef = useRef(props);
	propsRef.current = props;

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
	const drawingToolRef = useRef<ChartDrawingTool>("pointer");
	drawingToolRef.current = drawingTool;
	const pendingAnchorRef = useRef<{ readonly time: number; readonly price: number } | null>(null);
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

	const isControlledPinned = controlledPinnedTime !== undefined;
	const [hoverTime, setHoverTime] = useState<number | null>(null);
	const [uncontrolledPinnedTime, setUncontrolledPinnedTime] = useState<number | null>(
		() => props.initialView?.pinnedTime ?? null,
	);
	const [pinExpired, setPinExpired] = useState(false);
	const needsPrimary = props.initialView !== undefined || props.onViewClose !== undefined;
	const canPin = useCallback(
		(time: number) => {
			// A live quote is preview-only. Multi-run charts may have no first-series point at all.
			const primary = series[0]?.bars.find((bar) => bar.time === time);
			return primary?.isComplete !== false && (!needsPrimary || Number.isFinite(primary?.close));
		},
		[needsPrimary, series],
	);
	// Validate only on a new primary series or pin, never on crosshair movement.
	const requestedPin = isControlledPinned ? controlledPinnedTime : uncontrolledPinnedTime;
	const missingPrimary = useMemo(() => requestedPin !== null && !canPin(requestedPin), [canPin, requestedPin]);
	const pinnedTime = missingPrimary ? null : requestedPin;
	const updatePinnedTime = useCallback(
		(next: number | null) => {
			if (next !== null && !canPin(next)) return;
			setPinExpired(false);
			if (!isControlledPinned) setUncontrolledPinnedTime(next);
			propsRef.current.onPinTimeChange?.(next);
		},
		[isControlledPinned, canPin],
	);
	const updatePinnedTimeRef = useRef(updatePinnedTime);
	updatePinnedTimeRef.current = updatePinnedTime;
	const pinnedTimeRef = useRef<number | null>(null);
	pinnedTimeRef.current = pinnedTime;

	useEffect(() => {
		if (isControlledPinned) return;
		if (missingPrimary) {
			setUncontrolledPinnedTime(null);
			setPinExpired(true);
			return;
		}
		if (needsPrimary || pinnedTime === null) return;
		const hasAnyBars = series.some((spec) => spec.bars.length > 0);
		if (!hasAnyBars) return;
		const existsInSeries = series.some((spec) => spec.bars.some((bar) => bar.time === pinnedTime));
		if (!existsInSeries) updatePinnedTime(null);
	}, [isControlledPinned, missingPrimary, needsPrimary, pinnedTime, series, updatePinnedTime]);

	const prevChartIdRef = useRef(chartId);
	useEffect(() => {
		if (prevChartIdRef.current !== chartId) {
			prevChartIdRef.current = chartId;
			if (!drawingPersistenceKey) setDrawingsState({ key: undefined, items: [] });
			setDrawingTool("pointer");
			pendingAnchorRef.current = null;
			if (!isControlledPinned && pinnedTime !== null) updatePinnedTime(null);
		}
	}, [chartId, drawingPersistenceKey, isControlledPinned, pinnedTime, updatePinnedTime]);

	const effectiveReadoutTime = hoverTime ?? pinnedTime;
	const activeReadout =
		effectiveReadoutTime === null ? initialReadout : readoutAtIndex(readoutIndex, effectiveReadoutTime);

	const pinnedAnchorDelta = useMemo(() => {
		if (pinnedTime === null) return null;
		// Without a cursor the legend describes the pin, so never imply a provisional return is final.
		const targetTime =
			hoverTime ??
			series[0]?.bars.findLast((bar) => bar.isComplete !== false && Number.isFinite(bar.close))?.time ??
			null;
		return computePinnedAnchorDelta({
			pinnedTime,
			targetTime,
			primarySeries: series[0],
			comparisonSeries: showComparison ? comparisonSeries[0] : undefined,
			timeVisible,
		});
	}, [comparisonSeries, hoverTime, pinnedTime, series, showComparison, timeVisible]);

	const applyingLinkedRangeRef = useRef(false);
	const applyingLinkedCrosshairRef = useRef(false);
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

	const [visibleRangeLabel, setVisibleRangeLabel] = useState("");
	const [draggingTrial, setTrial] = useState<"entry" | "stop" | null>(null);
	const pointerOrigin = useRef({ pointer: 0, ordinate: 0, moved: false });
	const setDraggingTrial = (kind: "entry" | "stop" | null, clientY = 0) => {
		if (kind) {
			const price = propsRef.current.trialLevels?.[kind];
			const ordinate = price != null ? primarySeriesRef.current?.priceToCoordinate(price) : null;
			if (ordinate == null || !Number.isFinite(ordinate)) return;
			pointerOrigin.current = { pointer: clientY, ordinate, moved: false };
		}
		setTrial(kind);
	};
	const entryHandle = useRef<HTMLButtonElement | null>(null);
	const stopHandle = useRef<HTMLButtonElement | null>(null);
	// Position in the chart's layout pass. React state would lag a painted frame on resize.
	const projectTrialHandles = useCallback((centres: ReadonlyMap<string, number>) => {
		const paneHeight = chartRef.current?.panes()[0]?.getHeight() ?? 0;
		const entryTop = placeTrialHandle(entryHandle.current, centres.get("trial-entry-drag"), paneHeight);
		placeTrialHandle(stopHandle.current, centres.get("trial-stop-drag"), paneHeight, entryTop);
	}, []);

	const applyTrialDragAtClientY = useCallback((kind: "entry" | "stop", clientY: number) => {
		const host = hostRef.current;
		const primary = primarySeriesRef.current;
		const cb = propsRef.current.trialLevels?.onTrialLevelChange;
		if (!host || !primary || !cb || typeof primary.coordinateToPrice !== "function") return;
		const origin = pointerOrigin.current;
		const delta = clientY - origin.pointer;
		if (!delta && !origin.moved) return;
		origin.moved = true;
		const rawPrice = primary.coordinateToPrice(origin.ordinate + delta);
		if (rawPrice !== null && Number.isFinite(rawPrice) && rawPrice > 0) {
			cb(kind, snapTrialPrice(rawPrice, propsRef.current.trialLevels?.tickSize ?? 0.01));
		}
	}, []);

	useEffect(() => {
		if (!draggingTrial) return;
		const onWindowMouseMove = (event: MouseEvent) => {
			applyTrialDragAtClientY(draggingTrial, event.clientY);
		};
		const onWindowMouseUp = () => setTrial(null);
		window.addEventListener("mousemove", onWindowMouseMove);
		window.addEventListener("mouseup", onWindowMouseUp);
		return () => {
			window.removeEventListener("mousemove", onWindowMouseMove);
			window.removeEventListener("mouseup", onWindowMouseUp);
		};
	}, [applyTrialDragAtClientY, draggingTrial]);

	const handleKeyDown = useCallback(
		(event: React.KeyboardEvent<HTMLDivElement>) => {
			if (event.nativeEvent?.isComposing || event.nativeEvent?.keyCode === 229 || event.defaultPrevented) return;
			if (event.key === "Enter") {
				const candidate = hoverTime ?? activeReadout?.time ?? null;
				if (candidate !== null) {
					updatePinnedTime(pinnedTime === candidate ? null : candidate);
					event.preventDefault();
				}
				return;
			}
			if (event.key === "Escape" && pinnedTime !== null) {
				if (event.repeat || nativePopoverOwnsEscape()) return;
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

	const [selection, setSelection] = useState<{ readonly from: number; readonly to: number } | null>(null);
	const [dragSelectArmed, setDragSelectArmed] = useState(false);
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

	return {
		hostRef,
		chartRef,
		primarySeriesRef,
		propsRef,
		readoutIndex,
		readoutIndexRef,
		activeReadout,
		effectiveSeries,
		seriesDatasetKey,
		effectiveScaleMode,
		setScaleMode,
		showComparison,
		setShowComparison,
		drawingTool,
		setDrawingTool,
		drawingToolRef,
		pendingAnchorRef,
		drawings,
		updateDrawings,
		updateDrawingsRef,
		pinnedTime,
		pinExpired,
		pinnedTimeRef,
		updatePinnedTime,
		updatePinnedTimeRef,
		pinnedAnchorDelta,
		hoverTime,
		setHoverTime,
		applyingLinkedRangeRef,
		applyingLinkedCrosshairRef,
		applyLinkedCrosshair,
		visibleRangeLabel,
		setVisibleRangeLabel,
		draggingTrial,
		setDraggingTrial,
		entryHandle,
		stopHandle,
		projectTrialHandles,
		selection,
		dragSelectArmed,
		setDragSelectArmed,
		handleKeyDown,
		handleDoubleClick,
		beginSelection,
		moveSelection,
		finishSelection,
		cancelSelection,
	};
}
