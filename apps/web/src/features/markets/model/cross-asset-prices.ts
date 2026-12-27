import { dateYearsBefore, isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type { MacroQuadrantsResponse } from "../api/markets";

type AssetPrice = Pick<
	NonNullable<MacroQuadrantsResponse["q3_fed_liquidity"]["points"]>[number],
	"obs_date" | "gold_close" | "nasdaq_close"
>;

function usable(value: number | null | undefined): value is number {
	return typeof value === "number" && Number.isFinite(value) && value > 0;
}

function relative(price: number | null | undefined, base: number) {
	if (!usable(price)) return null;
	const value = (price / base) * 100;
	return Number.isFinite(value) ? value : null;
}

/** Use the same calendar window as the daily market query, then one joint price observation. */
export function compareAssetPrices(
	points: readonly AssetPrice[] | undefined,
	clock: MacroQuadrantsResponse["clock"],
	years: number,
) {
	if (!points || !clock || !isValidIsoCalendarDate(clock.as_of_date)) return null;
	const end = clock.as_of_date;
	const shifted = dateYearsBefore(end, years);
	const start = end.endsWith("-02-29") && shifted.endsWith("-03-01") ? `${shifted.slice(0, 4)}-02-28` : shifted;
	const dates: string[] = [];
	const gold: (number | null)[] = [];
	const nasdaq: (number | null)[] = [];
	let base: { gold: number; nasdaq: number; date: string } | undefined;
	for (const { obs_date: day, gold_close: g, nasdaq_close: n } of points) {
		if (day < start || day > end || (day === end && clock.phase === "PRE_OPEN") || (!usable(g) && !usable(n))) continue;
		if (!isValidIsoCalendarDate(day) || (dates.at(-1) ?? "") >= day) return null;
		if (!base) {
			if (!usable(g) || !usable(n)) continue;
			base = { gold: g, nasdaq: n, date: day };
		}
		dates.push(day);
		gold.push(relative(g, base.gold));
		nasdaq.push(relative(n, base.nasdaq));
	}
	if (!base) return null;
	if (dates.length > 1 && (!gold.some((v, i) => i > 0 && v !== null) || !nasdaq.some((v, i) => i > 0 && v !== null)))
		return null;
	return {
		dates,
		gold,
		nasdaq,
		caption:
			dates.length === 1
				? `近 ${years} 年 · 单点 · 基准日 ${base.date} = 100 · 暂无趋势`
				: `近 ${years} 年 · ${base.date} 至 ${dates.at(-1)} · 基准日 ${base.date} = 100`,
	};
}
