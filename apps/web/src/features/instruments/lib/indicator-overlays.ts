import type { CockpitBar, CockpitMarker, CockpitOverlay, CockpitPriceZone, CockpitSubPane } from "@/components/chart";
import type { IndicatorSeriesResponse } from "../api/indicator-overlays";
import { tradeDateToUnix } from "./chart-mapping";

/**
 * 指标叠加视图模型：序列 API 的列式响应 → Cockpit overlay/subPane，
 * 以及 PIT 安全的 PA/ICT/威科夫/聪明钱图层（Swing H/L、3-K 线 FVG、前序相对量、主力净流）。
 */

export type IndicatorToggles = {
	readonly ma: boolean;
	readonly donchian: boolean;
	readonly macd: boolean;
	readonly rsi: boolean;
	readonly atr: boolean;
	readonly nav: boolean;
	readonly swing: boolean;
	readonly fvg: boolean;
	readonly rvol: boolean;
	readonly smartMoney: boolean;
};

export const DEFAULT_INDICATOR_TOGGLES: IndicatorToggles = {
	ma: false,
	donchian: false,
	macd: false,
	rsi: false,
	atr: false,
	nav: false,
	swing: false,
	fvg: false,
	rvol: false,
	smartMoney: false,
};

const STORAGE_KEY = "ditto.instrument-chart-indicators.v1";

export function readIndicatorToggles(): IndicatorToggles {
	if (typeof localStorage === "undefined") return DEFAULT_INDICATOR_TOGGLES;
	try {
		const raw = localStorage.getItem(STORAGE_KEY);
		if (!raw) return DEFAULT_INDICATOR_TOGGLES;
		const parsed = JSON.parse(raw) as Partial<IndicatorToggles>;
		return { ...DEFAULT_INDICATOR_TOGGLES, ...parsed };
	} catch {
		return DEFAULT_INDICATOR_TOGGLES;
	}
}

export function writeIndicatorToggles(toggles: IndicatorToggles): void {
	if (typeof localStorage === "undefined") return;
	localStorage.setItem(STORAGE_KEY, JSON.stringify(toggles));
}

function seriesToBars(tradeDates: readonly string[], values: readonly (number | null)[]): CockpitBar[] {
	return tradeDates.map((tradeDate, index) => ({
		time: tradeDateToUnix(tradeDate),
		close: values[index] ?? null,
		volume: null,
	}));
}

function column(response: IndicatorSeriesResponse, name: string): CockpitBar[] {
	const found = response.series.find((item) => item.name === name);
	return found ? seriesToBars(response.trade_dates, found.values) : [];
}

/** 主图叠加线：MA(5/20/60) + Donchian 上下轨（label 供图例身份）。 */
export function indicatorOverlays(response: IndicatorSeriesResponse, toggles: IndicatorToggles): CockpitOverlay[] {
	const overlays: CockpitOverlay[] = [];
	if (toggles.ma) {
		overlays.push({
			id: "ma_5",
			label: "MA5",
			points: column(response, "ma_5"),
			color: "var(--chart-run-1)",
			lineWidth: 1,
		});
		overlays.push({
			id: "ma_20",
			label: "MA20",
			points: column(response, "ma_20"),
			color: "var(--chart-run-2)",
			lineWidth: 1,
		});
		overlays.push({
			id: "ma_60",
			label: "MA60",
			points: column(response, "ma_60"),
			color: "var(--chart-run-3)",
			lineWidth: 1,
		});
	}
	if (toggles.donchian) {
		overlays.push({
			id: "donchian_high",
			label: "DON(20) 上轨",
			points: column(response, "donchian_high"),
			color: "var(--chart-run-6)",
			lineWidth: 1,
		});
		overlays.push({
			id: "donchian_low",
			label: "DON(20) 下轨",
			points: column(response, "donchian_low"),
			color: "var(--chart-run-6)",
			lineWidth: 1,
		});
	}
	return overlays.filter((overlay) => overlay.points.length > 0);
}

/** 指标副图：MACD（柱+双线）/ RSI / ATR。 */
export function indicatorSubPanes(response: IndicatorSeriesResponse, toggles: IndicatorToggles): CockpitSubPane[] {
	const panes: CockpitSubPane[] = [];
	if (toggles.macd) {
		const macdSeries = (
			[
				{
					id: "macd_histogram",
					points: column(response, "macd_histogram"),
					color: "var(--chart-series-neutral)",
					kind: "histogram",
				},
				{ id: "macd", points: column(response, "macd"), color: "var(--chart-run-1)" },
				{ id: "macd_signal", points: column(response, "macd_signal"), color: "var(--chart-run-6)" },
			] as const
		).filter((series) => series.points.length > 0);
		panes.push({ id: "macd", label: "MACD(12,26,9)", series: macdSeries });
	}
	if (toggles.rsi) {
		panes.push({
			id: "rsi",
			label: "RSI(14)",
			series: [{ id: "rsi", points: column(response, "rsi"), color: "var(--chart-run-4)" }].filter(
				(series) => series.points.length > 0,
			),
		});
	}
	if (toggles.atr) {
		panes.push({
			id: "atr",
			label: "ATR(14)",
			series: [{ id: "atr", points: column(response, "atr"), color: "var(--chart-run-7)" }].filter(
				(series) => series.points.length > 0,
			),
		});
	}
	return panes.filter((pane) => pane.series.length > 0);
}

/**
 * PIT-safe Swing High / Swing Low structural markers.
 * A pivot at index `i` is only confirmed once `i + lookback` closes (`confirmedTime`),
 * so Bar Replay strictly hides unconfirmed pivots before `confirmedTime`.
 */
export function computePitSwingMarkers(bars: readonly CockpitBar[], lookback = 2, digits = 2): CockpitMarker[] {
	const valid = bars.filter(
		(b): b is CockpitBar & { readonly high: number; readonly low: number } =>
			typeof b.high === "number" && typeof b.low === "number" && b.close !== null,
	);
	if (valid.length < lookback * 2 + 1) return [];

	const markers: CockpitMarker[] = [];
	for (let i = lookback; i < valid.length - lookback; i++) {
		const center = valid[i];
		const confirmedBar = valid[i + lookback];
		if (!center || !confirmedBar) continue;
		let isHigh = true;
		let isLow = true;
		for (let offset = -lookback; offset <= lookback; offset++) {
			if (offset === 0) continue;
			const neighbor = valid[i + offset];
			if (!neighbor) continue;
			if (neighbor.high >= center.high) isHigh = false;
			if (neighbor.low <= center.low) isLow = false;
		}
		if (isHigh) {
			markers.push({
				id: `swing-high-${center.time}`,
				time: center.time,
				confirmedTime: confirmedBar.time,
				kind: "swing_high",
				label: `SH ${center.high.toFixed(digits)}`,
			});
		}
		if (isLow) {
			markers.push({
				id: `swing-low-${center.time}`,
				time: center.time,
				confirmedTime: confirmedBar.time,
				kind: "swing_low",
				label: `SL ${center.low.toFixed(digits)}`,
			});
		}
	}
	return markers;
}

/**
 * PIT-safe 3-candle ICT Fair Value Gap zones (`CockpitPriceZone[]`).
 * Strictly confirmed after candle `i` (the 3rd candle) closes (`confirmedTime = bar[i].time`).
 */
export function computePitIctFvgZones(bars: readonly CockpitBar[]): CockpitPriceZone[] {
	const valid = bars.filter(
		(b): b is CockpitBar & { readonly high: number; readonly low: number } =>
			typeof b.high === "number" && typeof b.low === "number" && b.close !== null,
	);
	const lastValidBar = valid.at(-1);
	if (valid.length < 3 || !lastValidBar) return [];
	const lastTime = lastValidBar.time;
	const zones: CockpitPriceZone[] = [];

	for (let i = 2; i < valid.length; i++) {
		const c0 = valid[i - 2];
		const c2 = valid[i];
		if (!c0 || !c2) continue;
		if (c0.high < c2.low) {
			zones.push({
				id: `fvg-bull-${c0.time}-${c2.time}`,
				from: c0.time,
				to: lastTime,
				confirmedTime: c2.time,
				lowPrice: c0.high,
				highPrice: c2.low,
				color: "var(--market-up-fg)",
				label: "ICT Bull FVG",
			});
		} else if (c0.low > c2.high) {
			zones.push({
				id: `fvg-bear-${c0.time}-${c2.time}`,
				from: c0.time,
				to: lastTime,
				confirmedTime: c2.time,
				lowPrice: c2.high,
				highPrice: c0.low,
				color: "var(--market-down-fg)",
				label: "ICT Bear FVG",
			});
		}
	}
	return zones;
}

/**
 * PIT-safe Relative Volume (RVOL) sub-pane: strictly divides current volume by the mean of
 * the strictly preceding `window` sessions (never including the current bar).
 */
export function computePitRelativeVolumePane(bars: readonly CockpitBar[], window = 20): CockpitSubPane | null {
	const points: CockpitBar[] = [];
	const priorVolumes: number[] = [];

	for (const bar of bars) {
		const vol = bar.volume;
		if (vol === null || vol === undefined || !Number.isFinite(vol) || vol < 0) {
			points.push({ time: bar.time, close: null, volume: null });
			continue;
		}
		if (priorVolumes.length === 0) {
			points.push({ time: bar.time, close: null, volume: null });
		} else {
			const slice = priorVolumes.slice(-window);
			const avg = slice.reduce((sum, v) => sum + v, 0) / slice.length;
			points.push({ time: bar.time, close: avg > 0 ? vol / avg : null, volume: null });
		}
		priorVolumes.push(vol);
	}

	const hasAny = points.some((p) => p.close !== null);
	if (!hasAny) return null;
	return {
		id: "rvol",
		label: `相对成交量 RVOL(${window})`,
		series: [
			{
				id: "rvol",
				label: "RVOL",
				kind: "histogram",
				color: "var(--chart-run-1)",
				points,
				format: (v) => `${v.toFixed(2)}x`,
			},
		],
	};
}

/**
 * Smart-Money / Main Capital Net Flow (or ETF Share Flow) sub-pane mapper.
 */
export function buildSmartMoneySubPane(
	rows: readonly { readonly trade_date: string; readonly net_mf_amount?: number | null | undefined }[],
	label = "主力资金净流",
): CockpitSubPane | null {
	const points: CockpitBar[] = rows
		.filter(
			(row): row is { readonly trade_date: string; readonly net_mf_amount: number } =>
				typeof row.net_mf_amount === "number",
		)
		.map((row) => ({
			time: tradeDateToUnix(row.trade_date),
			close: row.net_mf_amount,
			volume: null,
		}))
		.sort((a, b) => a.time - b.time);
	if (points.length === 0) return null;
	return {
		id: "smart-money",
		label,
		series: [
			{
				id: "smart_money_net_flow",
				label,
				kind: "histogram",
				color: "var(--chart-run-3)",
				points,
				format: (v) => `${v >= 0 ? "+" : ""}${v.toFixed(0)}`,
			},
		],
	};
}
