import { useCallback, useEffect, useMemo, useState } from "react";
import type {
	CockpitBar,
	CockpitMarker,
	CockpitOverlay,
	CockpitPriceZone,
	CockpitSubPane,
	ReferenceLineSpec,
	VolumeProfileSpec,
} from "@/components/chart/cockpit";
import { filterReferenceLinesByCutoff } from "@/components/chart/cockpit";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";

export interface UseBarReplayInput {
	readonly bars: readonly CockpitBar[];
	readonly overlays?: readonly CockpitOverlay[] | undefined;
	readonly subPanes?: readonly CockpitSubPane[] | undefined;
	readonly markers?: readonly CockpitMarker[] | undefined;
	readonly priceZones?: readonly CockpitPriceZone[] | undefined;
	readonly referenceLines?: readonly ReferenceLineSpec[] | undefined;
	readonly volumeProfile?: VolumeProfileSpec | null | undefined;
	readonly initialActive?: boolean | undefined;
	readonly initialCutoffIndex?: number | undefined;
}

export interface UseBarReplayResult {
	readonly replayActive: boolean;
	readonly cutoffIndex: number;
	readonly cutoffTime: number | null;
	readonly totalBars: number;
	readonly canStepBack: boolean;
	readonly canStepForward: boolean;
	readonly visibleBars: readonly CockpitBar[];
	readonly visibleOverlays: readonly CockpitOverlay[];
	readonly visibleSubPanes: readonly CockpitSubPane[];
	readonly visibleMarkers: readonly CockpitMarker[];
	readonly visiblePriceZones: readonly CockpitPriceZone[];
	readonly visibleReferenceLines: readonly ReferenceLineSpec[];
	readonly visibleVolumeProfile: VolumeProfileSpec | null;
	readonly startReplay: (atIndex?: number) => void;
	readonly stopReplay: () => void;
	readonly toggleReplay: () => void;
	readonly step: (delta: -1 | 1) => void;
	readonly seekToIndex: (index: number) => void;
}

function clampIndex(index: number, length: number): number {
	if (length <= 0) return 0;
	return Math.max(0, Math.min(length - 1, Math.trunc(index)));
}

/**
 * PIT-safe bar-by-bar replay controller for ChartCockpit.
 *
 * - Strictly truncates bars, overlays, sub-panes, markers, and price zones to `<= cutoffTime`
 *   so future bars, unconfirmed structures, or post-cutoff zones can never leak during replay.
 * - Takes over global `[` / `]` shortcuts via LIFO `attachGlobalShortcuts({ onStepClock })`
 *   while active, automatically restoring global QueryClock stepping upon exit or unmount.
 */
export function useBarReplay({
	bars,
	overlays = [],
	subPanes = [],
	markers = [],
	priceZones = [],
	referenceLines = [],
	volumeProfile = null,
	initialActive = false,
	initialCutoffIndex,
}: UseBarReplayInput): UseBarReplayResult {
	const totalBars = bars.length;
	const defaultIndex =
		initialCutoffIndex !== undefined ? clampIndex(initialCutoffIndex, totalBars) : Math.max(0, totalBars - 1);
	const [replayActive, setReplayActive] = useState(initialActive);
	const [rawCutoffIndex, setRawCutoffIndex] = useState(defaultIndex);

	const cutoffIndex = clampIndex(rawCutoffIndex, totalBars);
	const cutoffTime = replayActive && totalBars > 0 ? (bars[cutoffIndex]?.time ?? null) : null;

	const startReplay = useCallback(
		(atIndex?: number) => {
			if (totalBars === 0) return;
			const target =
				atIndex !== undefined
					? clampIndex(atIndex, totalBars)
					: Math.max(0, Math.min(totalBars - 1, Math.floor(totalBars * 0.6)));
			setRawCutoffIndex(target);
			setReplayActive(true);
		},
		[totalBars],
	);

	const stopReplay = useCallback(() => {
		setReplayActive(false);
	}, []);

	const toggleReplay = useCallback(() => {
		if (replayActive) {
			setReplayActive(false);
		} else {
			startReplay();
		}
	}, [replayActive, startReplay]);

	const step = useCallback(
		(delta: -1 | 1) => {
			if (totalBars === 0) return;
			setRawCutoffIndex((prev) => clampIndex(clampIndex(prev, totalBars) + delta, totalBars));
		},
		[totalBars],
	);

	const seekToIndex = useCallback(
		(index: number) => {
			if (totalBars === 0) return;
			setRawCutoffIndex(clampIndex(index, totalBars));
		},
		[totalBars],
	);

	useEffect(() => {
		if (!replayActive || totalBars === 0) return;
		return attachGlobalShortcuts({
			onStepClock: (delta) => {
				step(delta);
			},
		});
	}, [replayActive, step, totalBars]);

	const visibleBars = useMemo(() => {
		if (!replayActive || cutoffTime === null) return bars;
		return bars.filter((bar) => bar.time <= cutoffTime);
	}, [bars, cutoffTime, replayActive]);

	const visibleOverlays = useMemo(() => {
		if (!replayActive || cutoffTime === null) return overlays;
		return overlays
			.map((overlay) => ({
				...overlay,
				points: overlay.points.filter((point) => point.time <= cutoffTime),
			}))
			.filter((overlay) => overlay.points.length > 0);
	}, [cutoffTime, overlays, replayActive]);

	const visibleSubPanes = useMemo(() => {
		if (!replayActive || cutoffTime === null) return subPanes;
		return subPanes
			.map((pane) => ({
				...pane,
				series: pane.series
					.map((series) => ({
						...series,
						points: series.points.filter((point) => point.time <= cutoffTime),
					}))
					.filter((series) => series.points.length > 0),
			}))
			.filter((pane) => pane.series.length > 0);
	}, [cutoffTime, replayActive, subPanes]);

	const visibleMarkers = useMemo(() => {
		if (!replayActive || cutoffTime === null) return markers;
		return markers.filter((marker) => marker.time <= cutoffTime && (marker.confirmedTime ?? marker.time) <= cutoffTime);
	}, [cutoffTime, markers, replayActive]);

	const visiblePriceZones = useMemo(() => {
		if (!replayActive || cutoffTime === null) return priceZones;
		return priceZones
			.filter((zone) => zone.from <= cutoffTime && (zone.confirmedTime ?? zone.from) <= cutoffTime)
			.map((zone) => ({
				...zone,
				to: Math.min(zone.to, cutoffTime),
			}));
	}, [cutoffTime, priceZones, replayActive]);

	const visibleReferenceLines = useMemo(() => {
		if (!replayActive || cutoffTime === null) return referenceLines;
		return filterReferenceLinesByCutoff(referenceLines, cutoffTime);
	}, [cutoffTime, referenceLines, replayActive]);

	// Full-day tick Volume Profile is known only post-close: always suppress during active replay.
	const visibleVolumeProfile = replayActive ? null : (volumeProfile ?? null);

	return {
		replayActive,
		cutoffIndex,
		cutoffTime,
		totalBars,
		canStepBack: replayActive && cutoffIndex > 0,
		canStepForward: replayActive && cutoffIndex < totalBars - 1,
		visibleBars,
		visibleOverlays,
		visibleSubPanes,
		visibleMarkers,
		visiblePriceZones,
		visibleReferenceLines,
		visibleVolumeProfile,
		startReplay,
		stopReplay,
		toggleReplay,
		step,
		seekToIndex,
	};
}
