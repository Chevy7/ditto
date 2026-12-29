import { ApiError, diagnosticRequestId } from "@/api/errors";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type { BacktestBenchmark, BacktestNavPoint } from "../types";

// A comparison NAV read requires a published report. An empty series is a successful [].
export function isMissingReport(error: unknown) {
	return error instanceof ApiError && error.status === 404;
}

export function requiredReportReason(error: unknown): string {
	if (!error || isMissingReport(error)) return "报告缺失";
	const requestId = diagnosticRequestId(error);
	return requestId ? `报告读取失败（请求号 ${requestId}）` : "报告读取失败";
}

interface ReportBasis {
	readonly initialCash: number;
	readonly finalNav: number;
	readonly currency: string | null;
	readonly reportedDrawdownPct: number | null;
	readonly plannedSessions: readonly string[] | null;
	readonly periodStart: string | undefined;
	readonly periodEnd: string | undefined;
}

export function validObservations<T>(
	rows: readonly T[],
	day: (p: T) => string,
	level: (p: T, i: number) => number | undefined,
): boolean {
	let previous = "";
	for (const [i, row] of rows.entries()) {
		const date = day(row),
			value = level(row, i);
		if (!isValidIsoCalendarDate(date) || date <= previous || value == null || !Number.isFinite(value) || value <= 0)
			return false;
		previous = date;
	}
	return true;
}

export function validNav(rows: readonly BacktestNavPoint[]): boolean {
	return validObservations(
		rows,
		(p) => p.tradeDate,
		(p) => p.nav,
	);
}

export function validBenchmark(curve: Pick<BacktestBenchmark, "dates" | "navs">): boolean {
	return (
		curve.dates.length === curve.navs.length &&
		validObservations(
			curve.dates,
			(d) => d,
			(_, i) => curve.navs[i],
		)
	);
}

type ReportStatus = "matched" | "partial" | "different" | "invalid" | "conflict" | "unverified";
interface DrawdownEvidence {
	readonly status: ReportStatus;
	readonly peakDay: string | null;
	readonly troughDay: string | null;
	readonly initialPeak: number | undefined;
	readonly deepestPct: number | null;
}

export const drawdownMessages: Record<ReportStatus, string> = {
	matched: "按初始资金逐日复算，与摘要相符",
	partial: "日期未覆盖报告窗口，仅列可见序列",
	different: "末值或净值单位不一致，仅从首个收盘点复算",
	invalid: "缺有效序列，日期须递增且净值须为正",
	conflict: "复算与摘要不符，需核对报告版本与费用",
	unverified: "起点、币种、交易日历或摘要缺证，暂不可核对",
};

export function reportPath(rows: readonly BacktestNavPoint[], basis?: ReportBasis): DrawdownEvidence {
	const first = rows[0],
		last = rows.at(-1);
	if (!first || !last || !validNav(rows))
		return { status: "invalid", peakDay: null, troughDay: null, initialPeak: undefined, deepestPct: null };
	const sameScale = basis != null && Number.isFinite(basis.finalNav) && Math.abs(last.nav - basis.finalNav) < 0.005;
	const sessions = basis?.plannedSessions;
	const full =
		first.tradeDate === basis?.periodStart &&
		last.tradeDate === basis.periodEnd &&
		(!sessions?.length || (sessions.length === rows.length && sessions.every((day, i) => day === rows[i]?.tradeDate)));
	const initial =
		full && sameScale && Number.isFinite(basis.initialCash) && basis.initialCash > 0 ? basis.initialCash : undefined;
	let peak = initial ?? first.nav;
	let high = initial === undefined ? first.tradeDate : "初始资金";
	let peakDay: string | null = null,
		troughDay: string | null = null;
	let deepestPct = 0;
	for (const point of rows) {
		if (point.nav > peak) {
			peak = point.nav;
			high = point.tradeDate;
		}
		const move = 100 * ((point.nav - peak) / peak);
		if (move < deepestPct) {
			peakDay = high;
			troughDay = point.tradeDate;
			deepestPct = move;
		}
	}
	const reported = basis?.reportedDrawdownPct;
	let status: ReportStatus = "unverified";
	if (basis && !sameScale) status = "different";
	else if (basis && !full) status = "partial";
	else if (
		initial !== undefined &&
		basis?.currency &&
		sessions?.length &&
		reported != null &&
		Number.isFinite(reported)
	) {
		status = Math.abs(deepestPct - reported) < 1e-8 ? "matched" : "conflict";
	}
	return {
		status,
		peakDay,
		troughDay,
		deepestPct,
		initialPeak: initial === undefined ? undefined : initial / first.nav,
	};
}

export function benchmarkPath(
	rows: readonly BacktestNavPoint[],
	curve?: Pick<BacktestBenchmark, "dates" | "navs" | "benchmarkReturn">,
	plannedSessions?: readonly string[] | null,
): {
	status: "missing" | "invalid" | "partial" | "conflict" | "matched" | "series_only";
	periodPct: number | null;
} {
	if (!curve || (!curve.dates.length && !curve.navs.length)) return { status: "missing", periodPct: null };
	if (!validBenchmark(curve) || !validNav(rows)) return { status: "invalid", periodPct: null };
	const start = curve.navs[0],
		end = curve.navs.at(-1);
	if (
		rows.length < 2 ||
		start == null ||
		end == null ||
		(plannedSessions != null &&
			(plannedSessions.length !== rows.length || !plannedSessions.every((day, i) => day === rows[i]?.tradeDate))) ||
		curve.dates.length !== rows.length ||
		!curve.dates.every((d, i) => rows[i]?.tradeDate === d)
	)
		return { status: "partial", periodPct: null };
	const periodPct = (end / start - 1) * 100;
	if (!Number.isFinite(periodPct)) return { status: "invalid", periodPct: null };
	if (curve.benchmarkReturn == null) return { status: "series_only", periodPct };
	// The transport stores period percent rounded to four decimals.
	return { status: Math.abs(periodPct - curve.benchmarkReturn) <= 0.00005 ? "matched" : "conflict", periodPct };
}
