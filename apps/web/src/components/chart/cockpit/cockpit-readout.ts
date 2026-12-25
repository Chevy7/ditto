import { type CockpitBar, lastNonNullClose } from "./chart-data";
import type { CockpitOverlay, CockpitSeriesSpec, CockpitSubPane } from "./cockpit-types";

export type Readout = {
	readonly time: number;
	readonly values: readonly (number | null)[];
	readonly overlayValues: readonly (number | null)[];
	readonly subValues: readonly (number | null)[];
	readonly volume: number | null;
};

/** time → close/volume 查找索引：数据变更时构建一次，crosshair mousemove 上 O(1) 读数。 */
export type ReadoutIndex = {
	readonly seriesValues: readonly ReadonlyMap<number, number | null>[];
	readonly overlayValues: readonly ReadonlyMap<number, number | null>[];
	readonly subPaneValues: readonly ReadonlyMap<number, number | null>[];
	readonly volume: ReadonlyMap<number, number | null>;
	readonly sortedTimes: readonly number[];
};

export function formatCompactMoney(value: number): string {
	const abs = Math.abs(value);
	const sign = value < 0 ? "−" : "";
	if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)}亿`;
	if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(1)}万`;
	return `${sign}${abs.toFixed(0)}`;
}

export function formatSignedFlow(value: number): string {
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	const abs = Math.abs(value);
	if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)}亿`;
	if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(1)}万`;
	return `${sign}${abs.toFixed(0)}`;
}

export function formatDayLabel(unixSeconds: number): string {
	if (!Number.isFinite(unixSeconds)) return "";
	return new Date(unixSeconds * 1000).toISOString().slice(0, 10);
}

export function buildCloseIndex(bars: readonly CockpitBar[]): ReadonlyMap<number, number | null> {
	const index = new Map<number, number | null>();
	for (const bar of bars) {
		if (!index.has(bar.time)) index.set(bar.time, bar.close);
	}
	return index;
}

export function buildVolumeIndex(bars: readonly CockpitBar[]): ReadonlyMap<number, number | null> {
	const index = new Map<number, number | null>();
	for (const bar of bars) {
		if (!index.has(bar.time)) index.set(bar.time, bar.volume);
	}
	return index;
}

export function buildReadoutIndex(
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

export function readoutAtIndex(index: ReadoutIndex, time: number): Readout | null {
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

export function lastReadoutTime(
	series: readonly CockpitSeriesSpec[],
	subPanes: readonly CockpitSubPane[],
): number | null {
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

export function deriveActiveCandleWindow(
	series: readonly CockpitSeriesSpec[],
	activeReadout: Readout | null,
): {
	readonly activePriceBar: CockpitBar | undefined;
	readonly dataWindowChangePct: number | null;
	readonly showCandleDataWindow: boolean;
} {
	const primaryBars = series[0]?.bars ?? [];
	const activeBarIndex = activeReadout ? primaryBars.findIndex((bar) => bar.time === activeReadout.time) : -1;
	const activePriceBar = activeBarIndex >= 0 ? primaryBars[activeBarIndex] : undefined;
	let previousPriceBar: CockpitBar | null = null;
	if (activeBarIndex > 0) {
		for (let idx = activeBarIndex - 1; idx >= 0; idx -= 1) {
			const candidate = primaryBars[idx];
			if (candidate && candidate.close !== null) {
				previousPriceBar = candidate;
				break;
			}
		}
	}
	const dataWindowChangePct =
		activePriceBar && activePriceBar.close !== null && previousPriceBar?.close
			? ((activePriceBar.close - previousPriceBar.close) / previousPriceBar.close) * 100
			: null;
	const showCandleDataWindow =
		activePriceBar !== undefined &&
		activePriceBar.close !== null &&
		(series[0]?.kind === "candle" || activePriceBar.open !== undefined);
	return { activePriceBar, dataWindowChangePct, showCandleDataWindow };
}
