import type { BarPeriod, CockpitBar } from "@/components/chart";
import { INTRADAY_PERIOD_OPTIONS } from "@/lib/intraday-chart-mapping";
import type { InstrumentBar } from "../api/instrument-workspace";

/**
 * 标的页图表映射：API Bar DTO → Chart Cockpit view model。
 * 纯函数，只承诺外部行为（时间口径、Primary Answer 数字纪律、陈旧判定）。
 */

/** `YYYY-MM-DD` → Unix 秒（UTC，与导出/读数统一口径）。 */
export function tradeDateToUnix(tradeDate: string): number {
	return Date.parse(`${tradeDate}T00:00:00Z`) / 1000;
}

/** Unix 秒 → `YYYY-MM-DD`（UTC 日期）。 */
export function formatTradeDate(unixSeconds: number): string {
	return new Date(unixSeconds * 1000).toISOString().slice(0, 10);
}

export function toCockpitBars(bars: readonly InstrumentBar[]): CockpitBar[] {
	const sorted = [...bars].sort((left, right) => left.trade_date.localeCompare(right.trade_date));
	return sorted.map((bar, index) => {
		const windowStart = Math.max(0, index - 20);
		const priorVolumes = sorted
			.slice(windowStart, index)
			.map((item) => item.volume)
			.filter((vol): vol is number => typeof vol === "number" && vol > 0);
		const meanVolume =
			priorVolumes.length >= 2 ? priorVolumes.reduce((sum, vol) => sum + vol, 0) / priorVolumes.length : null;
		const relativeVolume =
			meanVolume && typeof bar.volume === "number" && bar.volume >= 0 ? bar.volume / meanVolume : null;

		return {
			time: tradeDateToUnix(bar.trade_date),
			open: bar.open,
			high: bar.high,
			low: bar.low,
			close: bar.close,
			volume: bar.volume,
			amount: bar.amount ?? null,
			relativeVolume,
			sourceSnapshotIds: bar.source_snapshot_ids,
			firstTradeDate: bar.first_trade_date,
			lastTradeDate: bar.last_trade_date,
			availableAt: bar.available_at,
			publishedAt: bar.published_at,
			partial: bar.partial,
		};
	});
}

export type ChartPrimaryAnswer = {
	readonly tradeDate: string;
	readonly close: number;
	readonly previousClose: number | null;
	readonly change: number | null;
	readonly changePercent: number | null;
	readonly windowLow: number;
	readonly windowHigh: number;
	readonly direction: "up" | "down" | "flat";
};

/** 由（升序）bars 推导 Primary Answer 关键数字：最新收盘、对前收盘涨跌、区间高低。 */
export function primaryAnswerFromBars(bars: readonly CockpitBar[]): ChartPrimaryAnswer | null {
	const last = lastBar(bars);
	if (!last || last.close === null) return null;
	const previous = lastBar(bars.slice(0, -1));
	const lows = bars.filter((bar) => bar.close !== null).map((bar) => bar.low ?? bar.close ?? Number.NaN);
	const highs = bars.filter((bar) => bar.close !== null).map((bar) => bar.high ?? bar.close ?? Number.NaN);
	const change = previous?.close != null ? last.close - previous.close : null;
	const changePercent = change !== null && previous?.close ? (change / previous.close) * 100 : null;
	return {
		tradeDate: new Date(last.time * 1000).toISOString().slice(0, 10),
		close: last.close,
		previousClose: previous?.close ?? null,
		change,
		changePercent,
		windowLow: Math.min(...lows),
		windowHigh: Math.max(...highs),
		direction: change === null || change === 0 ? "flat" : change > 0 ? "up" : "down",
	};
}

function lastBar(bars: readonly CockpitBar[]): CockpitBar | null {
	return bars.length > 0 ? (bars[bars.length - 1] ?? null) : null;
}

/** 展示周期标签（V15 五档：周 | 日 | 60m | 15m | 5m）。 */
export const BAR_PERIOD_OPTIONS: ReadonlyArray<{ readonly value: BarPeriod; readonly label: string }> =
	INTRADAY_PERIOD_OPTIONS;
