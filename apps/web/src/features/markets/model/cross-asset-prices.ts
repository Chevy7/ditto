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

const noPrices = { relative: null, gold: null, nasdaq: null };
type Reading = { readonly value: number; readonly date: string };

/** Apply a single window to raw readings and the optional rebased comparison. */
export function readAssetPrices(
	points: readonly AssetPrice[] | undefined,
	clock: MacroQuadrantsResponse["clock"],
	years: number,
) {
	if (!points || !clock || !isValidIsoCalendarDate(clock.as_of_date)) return noPrices;
	let lastGold: Reading | null = null;
	let lastNasdaq: Reading | null = null;
	let previous = "";
	const end = clock.as_of_date;
	const shifted = dateYearsBefore(end, years);
	const start = end.endsWith("-02-29") && shifted.endsWith("-03-01") ? `${shifted.slice(0, 4)}-02-28` : shifted;
	const dates: string[] = [];
	const gold: (number | null)[] = [];
	const nasdaq: (number | null)[] = [];
	let base: { gold: number; nasdaq: number; date: string } | undefined;
	for (const { obs_date: day, gold_close: g, nasdaq_close: n } of points) {
		if (day < start || day > end || (day === end && clock.phase === "PRE_OPEN") || (!usable(g) && !usable(n))) continue;
		if (!isValidIsoCalendarDate(day) || previous >= day) return noPrices;
		previous = day;
		if (usable(g)) lastGold = { date: day, value: g };
		if (usable(n)) lastNasdaq = { date: day, value: n };
		if (!base) {
			if (!usable(g) || !usable(n)) continue;
			base = { gold: g, nasdaq: n, date: day };
		}
		dates.push(day);
		gold.push(relative(g, base.gold));
		nasdaq.push(relative(n, base.nasdaq));
	}
	const raw = { gold: lastGold, nasdaq: lastNasdaq };
	if (!base || !lastGold || !lastNasdaq) return { ...raw, relative: null };
	if (dates.length > 1 && (!gold.some((v, i) => i > 0 && v !== null) || !nasdaq.some((v, i) => i > 0 && v !== null)))
		return { ...raw, relative: null };
	const missingEnd =
		lastGold.date !== lastNasdaq.date
			? ` · ${lastGold.date < lastNasdaq.date ? "黄金" : "纳指"}截至 ${lastGold.date < lastNasdaq.date ? lastGold.date : lastNasdaq.date}`
			: "";
	const caption =
		dates.length === 1
			? `近 ${years} 年 · 单点 · 基准日 ${base.date} = 100 · 暂无趋势`
			: `近 ${years} 年 · ${base.date} 至 ${previous} · 基准日 ${base.date} = 100${missingEnd}`;
	return { ...raw, relative: { dates, gold, nasdaq, caption } };
}

export function compareAssetPrices(
	points: readonly AssetPrice[] | undefined,
	clock: MacroQuadrantsResponse["clock"],
	years: number,
) {
	return readAssetPrices(points, clock, years).relative;
}

export function formatAssetReading(reading: Reading | null, digits = 1) {
	return reading ? `${reading.value.toFixed(digits)}（${reading.date}）` : "—";
}
