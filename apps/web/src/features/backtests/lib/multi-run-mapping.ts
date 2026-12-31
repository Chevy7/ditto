import { ascending, fsum, rollups } from "d3-array";
import type { CockpitBar, CockpitLineStyle, CockpitSeriesSpec } from "@/components/chart";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type { MAX_COMPARE_RUNS } from "@/lib/recent-research";
import type {
	BacktestFeeStatement,
	BacktestNavPoint,
	BacktestReport,
	BacktestRun,
	BacktestTradeRecord,
} from "../types";
import { billedFeeDifference, comparisonFeeDelta } from "./comparison-fees";
import { formatNav, normalizedNavPoints } from "./nav-chart-mapping";
import { validNav } from "./report-evidence";
import { sideOf } from "./trade-direction";

/**
 * 多 run 净值叠加视图模型（12-03 定案 + Phase 2 升级）：
 *
 * - 色板 + 线型双编码：最多 8 条运行绑定槽位色 `--chart-run-1..8` 且按槽位锁定
 *   `solid` / `dashed` / `dotted` 循环（隐藏某条不改其他运行槽位色与线型）；
 * - 共同起点归一 100（12-03 主图）+ 归一净值点差（变体 − 基线）+ 区间百分点差（pp）；
 * - 固定日按证券并排展开，已知差异排前，区分真实 0 笔与读取失败。
 */

const RUN_COLOR_TOKENS = [
	"--chart-run-1",
	"--chart-run-2",
	"--chart-run-3",
	"--chart-run-4",
	"--chart-run-5",
	"--chart-run-6",
	"--chart-run-7",
	"--chart-run-8",
] as const satisfies readonly string[] & { length: typeof MAX_COMPARE_RUNS };

const RUN_LINE_STYLES: readonly [CockpitLineStyle, ...CockpitLineStyle[]] = ["solid", "dashed", "dotted"];

export function runColor(index: number): string {
	return `var(${RUN_COLOR_TOKENS[index % RUN_COLOR_TOKENS.length]})`;
}

export function runLineStyle(index: number): CockpitLineStyle {
	return RUN_LINE_STYLES[index % RUN_LINE_STYLES.length] ?? RUN_LINE_STYLES[0];
}

/** Stable shape marker bound strictly to run slot index so swapping/removing never mutates it. */
export function runSlotMarker(slot: number): "○" | "□" | "△" {
	return slot < 3 ? "○" : slot < 6 ? "□" : "△";
}

/** Raw-precision fee delta for comparison headers (shows small amounts like −0.078 元 verbatim). */
export function formatRawFeeDelta(value: number | null | undefined): string | null {
	if (value === null || value === undefined || !Number.isFinite(value)) return null;
	if (value === 0) return "0 元";
	const abs = Math.abs(value);
	const sign = value > 0 ? "+" : "−";
	const digits = abs < 1 ? 6 : 2;
	const formatted = Number(abs.toFixed(digits)).toString();
	return `${sign}${formatted} 元`;
}

export interface DrawdownConflictInfo {
	readonly reportedPct: number;
	readonly curvePct: number;
	readonly diffPp: number;
}

/**
 * Pure honest conflict check comparing published summary drawdown against realized curve drawdown.
 * Never derives, back-solves, or applies `Math.abs()` to force equality.
 */
export function checkDrawdownConflict(
	reportedDrawdownPct: number | null | undefined,
	curveDeepestPct: number | null | undefined,
): DrawdownConflictInfo | null {
	if (
		reportedDrawdownPct == null ||
		curveDeepestPct == null ||
		!Number.isFinite(reportedDrawdownPct) ||
		!Number.isFinite(curveDeepestPct)
	) {
		return null;
	}
	const diffPp = reportedDrawdownPct - curveDeepestPct;
	if (Math.abs(diffPp) <= 1e-6) return null;
	return { reportedPct: reportedDrawdownPct, curvePct: curveDeepestPct, diffPp };
}

export type RunNavInput = {
	readonly runId: string;
	readonly label?: string;
	readonly nav: readonly { readonly tradeDate: string; readonly nav: number }[];
	/** 色槽位与线型槽位：勾选序原始索引。隐藏过滤后仍保色保线型。 */
	readonly slot?: number;
};

function dateToUnix(iso: string): number {
	return Math.floor(Date.parse(`${iso}T00:00:00Z`) / 1000);
}

export function formatBase100(value: number): string {
	return value.toFixed(2);
}

function signedReading(value: number, digits: number, unit: string): string {
	const magnitude = Math.abs(value).toFixed(digits);
	if (value !== 0 && Number(magnitude) === 0) {
		return `${value > 0 ? "增加" : "减少"}不足 ${(10 ** -digits).toFixed(digits)}${unit}`;
	}
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	return `${sign}${magnitude}${unit}`;
}

export function formatNavPointDiff(value: number): string {
	return signedReading(value, 2, " 点");
}

export function formatSignedPp(value: number, digits = 4): string {
	return signedReading(value, digits, " pp");
}

export function formatSignedPct4(value: number): string {
	return signedReading(value, 4, "%");
}

/**
 * 可见 run → Cockpit 序列（支持 1.0 归一与 12-03 共同起点归一 100，锁定槽位色与实/虚/点线型）。
 */
export function multiRunSeries(
	runs: readonly RunNavInput[],
	options?: { readonly base100?: boolean; readonly rebaseDate?: string | null },
): CockpitSeriesSpec[] {
	const useBase100 = options?.base100 === true;
	const explicitRebaseDate = options?.rebaseDate ?? null;

	// When base100 is enabled without an explicit rebaseDate across >=2 runs, anchor all runs to their
	// earliest common valid trading date so main curves and the lower spread sub-pane share one baseline.
	let effectiveRebaseDate = explicitRebaseDate;
	if (useBase100 && !effectiveRebaseDate && runs.length >= 2) {
		const validDateSets = runs
			.map((run) => new Set(run.nav.filter((pt) => Number.isFinite(pt.nav) && pt.nav > 0).map((pt) => pt.tradeDate)))
			.filter((set) => set.size > 0);
		const [firstSet, ...restSets] = validDateSets;
		if (firstSet && restSets.length >= 1) {
			const common = [...firstSet].filter((d) => restSets.every((s) => s.has(d))).sort();
			if (common[0] !== undefined) {
				effectiveRebaseDate = common[0];
			}
		}
	}

	const normalized = runs.map((run) => {
		if (!useBase100) return normalizedNavPoints(run.nav);
		if (!validNav(run.nav)) return [];
		const valid = run.nav;
		const firstValid = valid[0];
		if (!firstValid) return [];
		const anchor = effectiveRebaseDate ? valid.find((pt) => pt.tradeDate === effectiveRebaseDate) : firstValid;
		if (!anchor) return [];
		return valid.map<CockpitBar>((pt) => ({
			time: dateToUnix(pt.tradeDate),
			close: (pt.nav * 100) / anchor.nav,
			volume: null,
		}));
	});

	const unionTimes = [...new Set(normalized.flat().map((bar) => bar.time))].sort((left, right) => left - right);
	const aligned = normalized.map((bars) => {
		const firstBar = bars[0];
		const lastBar = bars.at(-1);
		if (!firstBar || !lastBar) return bars;
		const byTime = new Map(bars.map((bar) => [bar.time, bar]));
		const first = firstBar.time;
		const last = lastBar.time;
		return unionTimes
			.filter((time) => time >= first && time <= last)
			.map((time) => byTime.get(time) ?? { time, close: null, volume: null });
	});

	return runs.map((run, index) => {
		const slot = run.slot ?? index;
		return {
			id: run.runId,
			label: run.label ?? run.runId,
			bars: aligned[index] ?? [],
			color: runColor(slot),
			lineStyle: runLineStyle(slot),
			format: useBase100 ? formatBase100 : formatNav,
		};
	});
}

// Independently rebased NAVs may differ by a few floating-point steps. Auto-scaling would magnify that noise.
function navPointSpread(variant: number, baseline: number): number {
	const spread = variant - baseline;
	const tolerance = 4 * Number.EPSILON * Math.max(Math.abs(variant), Math.abs(baseline));
	return Math.abs(spread) <= tolerance ? 0 : spread;
}

/** 计算下窗「变体 − 基线」归一净值点差序列（两者都归一到共同起点 100）。 */
export function variantMinusBaselinePointSeries(
	baselineNav: readonly { readonly tradeDate: string; readonly nav: number }[],
	variantNav: readonly { readonly tradeDate: string; readonly nav: number }[],
	rebaseDate?: string | null,
): CockpitBar[] {
	if (!validNav(baselineNav) || !validNav(variantNav)) return [];
	const baseMap = new Map(baselineNav.map((p) => [p.tradeDate, p.nav]));
	const varMap = new Map(variantNav.map((p) => [p.tradeDate, p.nav]));
	const commonDates = [...baseMap.keys()].filter((d) => varMap.has(d));
	const first = commonDates[0],
		last = commonDates.at(-1);
	if (!first || !last || first === last) return [];
	const inside = (p: { tradeDate: string }) => p.tradeDate >= first && p.tradeDate <= last;
	if (
		baselineNav.filter(inside).length !== commonDates.length ||
		variantNav.filter(inside).length !== commonDates.length
	)
		return [];
	const anchorDate = rebaseDate || first;
	const base0 = baseMap.get(anchorDate);
	const var0 = varMap.get(anchorDate);
	if (!base0 || !var0) return [];
	return commonDates.flatMap((d) => {
		const baseVal = baseMap.get(d);
		const varVal = varMap.get(d);
		if (baseVal === undefined || varVal === undefined) return [];
		const b100 = (baseVal / base0) * 100;
		const v100 = (varVal / var0) * 100;
		return [{ time: dateToUnix(d), close: navPointSpread(v100, b100), volume: null }];
	});
}

export interface IntervalComparisonResult {
	readonly fromDate: string;
	readonly toDate: string;
	readonly baselineReturnPct: number | null;
	readonly variantReturnPct: number | null;
	/** 变体 − 基线，单位为百分点（pp） */
	readonly diffPp: number | null;
	/** 共同起点归一 100 后的末日净值点差（归一净值点） */
	readonly navPointDiff: number | null;
	readonly missingReason: string | null;
}

/**
 * 计算显式选区 [fromDate, toDate] 上的基线收益、变体收益与「变体 − 基线」百分点差（pp）。
 * 缺失端点时诚实返回 null 与缺口说明，绝不填零。
 */
export function computeIntervalComparison(
	baselineNav: readonly { readonly tradeDate: string; readonly nav: number }[],
	variantNav: readonly { readonly tradeDate: string; readonly nav: number }[],
	fromDate: string,
	toDate: string,
): IntervalComparisonResult {
	if (!fromDate || !toDate || fromDate > toDate) {
		return {
			fromDate,
			toDate,
			baselineReturnPct: null,
			variantReturnPct: null,
			diffPp: null,
			navPointDiff: null,
			missingReason: "请选择有效的起止日期区间",
		};
	}
	const baseSlice = validNav(baselineNav)
		? baselineNav.filter((p) => p.tradeDate >= fromDate && p.tradeDate <= toDate)
		: [];
	const varSlice = validNav(variantNav)
		? variantNav.filter((p) => p.tradeDate >= fromDate && p.tradeDate <= toDate)
		: [];
	const baseStart = baseSlice[0];
	const baseEnd = baseSlice.at(-1);
	const varStart = varSlice[0];
	const varEnd = varSlice.at(-1);

	const missingParts: string[] = [];
	if (!baseStart || !baseEnd || baseSlice.length < 2) missingParts.push("基线在所选区间内缺端点");
	if (!varStart || !varEnd || varSlice.length < 2) missingParts.push("变体在所选区间内缺端点");

	const alignedEndpoints =
		baseStart !== undefined &&
		baseEnd !== undefined &&
		varStart !== undefined &&
		varEnd !== undefined &&
		baseSlice.length >= 2 &&
		varSlice.length >= 2 &&
		baseStart.tradeDate === varStart.tradeDate &&
		baseEnd.tradeDate === varEnd.tradeDate &&
		baseStart.tradeDate === fromDate &&
		baseEnd.tradeDate === toDate &&
		baseSlice.length === varSlice.length &&
		baseSlice.every((p, i) => p.tradeDate === varSlice[i]?.tradeDate);

	if (
		baseStart &&
		baseEnd &&
		varStart &&
		varEnd &&
		baseSlice.length >= 2 &&
		varSlice.length >= 2 &&
		!alignedEndpoints
	) {
		missingParts.push(
			`区间端点或内部交易日未对齐（基线 ${baseStart.tradeDate}→${baseEnd.tradeDate} vs 变体 ${varStart.tradeDate}→${varEnd.tradeDate}）`,
		);
	}

	const baselineReturnPct =
		baseStart && baseEnd && baseSlice.length >= 2 ? ((baseEnd.nav - baseStart.nav) / baseStart.nav) * 100 : null;
	const variantReturnPct =
		varStart && varEnd && varSlice.length >= 2 ? ((varEnd.nav - varStart.nav) / varStart.nav) * 100 : null;

	// Rebase exactly as the chart does. Only a matched pair can suppress numerical noise.
	const navPointDiff = alignedEndpoints
		? navPointSpread((varEnd.nav / varStart.nav) * 100, (baseEnd.nav / baseStart.nav) * 100)
		: null;
	const diffPp =
		navPointDiff === null || baselineReturnPct === null || variantReturnPct === null
			? null
			: navPointDiff === 0
				? 0
				: variantReturnPct - baselineReturnPct;

	return {
		fromDate,
		toDate,
		baselineReturnPct,
		variantReturnPct,
		diffPp,
		navPointDiff,
		missingReason: missingParts.length > 0 ? missingParts.join("；") : null,
	};
}

export interface PinnedDaySideSummary {
	readonly count: number;
	readonly directions: readonly { readonly code: string; readonly count: number; readonly quantity: number }[];
	readonly directionLabel: string;
	readonly quantity: number;
	readonly avgFillPrice: number | null;
	readonly billedFee: number;
	readonly commission: number;
	readonly stampDuty: number;
	readonly transferFee: number;
	readonly slippage: number;
	readonly trades: readonly BacktestTradeRecord[];
}

export interface PinnedDaySecurityDiffRow {
	readonly key: string;
	readonly instrumentId: number;
	readonly symbol: string;
	readonly hasDifference: boolean;
	readonly diffSummary: string;
	readonly baseline: PinnedDaySideSummary;
	readonly variant: PinnedDaySideSummary;
	/** 变体 − 基线 实际入账费用差（元，含佣金/印花税/过户费，滑点另计） */
	readonly feeDiff: number;
	/** 变体 − 基线 成交笔数差 */
	readonly countDiff: number;
}

// A saved bill proves zero fills only on a day that the report actually observed.
export function observedDates(nav: readonly BacktestNavPoint[] | undefined, report: BacktestReport | undefined) {
	if (!report || !nav || !validNav(nav)) return [];
	const { coverage } = report;
	const start = coverage ? coverage.actualStart : report.periodStart;
	const end = coverage ? coverage.actualEnd : report.periodEnd;
	if (!start || !end || !isValidIsoCalendarDate(start) || !isValidIsoCalendarDate(end)) return [];
	const planned = coverage?.plannedSessions ? new Set(coverage.plannedSessions) : null;
	const excluded = new Set([...(coverage?.discardedSessions ?? []), ...(report.skippedSessions ?? [])]);
	return nav
		.map((point) => point.tradeDate)
		.filter((day) => day >= start && day <= end && (!planned || planned.has(day)) && !excluded.has(day));
}

/** 缺账单时接口可能回退到已平仓记录，空列表不能证明当日零成交。 */
export function hasPinnedFeeEvidence(
	trades: readonly BacktestTradeRecord[],
	statement: BacktestFeeStatement | null,
): boolean {
	if (statement !== null) return true;
	return (
		trades.length > 0 &&
		trades.every(
			(trade) =>
				Number.isFinite(trade.commission) &&
				Number.isFinite(trade.stampDuty) &&
				Number.isFinite(trade.transferFee) &&
				Number.isFinite(trade.totalFee),
		)
	);
}

function summarizeSide(
	trades: readonly BacktestTradeRecord[],
	fills: BacktestFeeStatement["fills"] | undefined,
): PinnedDaySideSummary {
	// Preserve sub-cent amounts without treating a change of fill order as a fee difference.
	const entries: readonly (BacktestTradeRecord | BacktestFeeStatement["fills"][number])[] = fills?.length
		? fills
		: trades;
	const commission = fsum(entries, (entry) => entry.commission ?? 0);
	const stampDuty = fsum(entries, (entry) => entry.stampDuty ?? 0);
	const transferFee = fsum(entries, (entry) => entry.transferFee ?? 0);
	const billedFee = fsum(
		entries,
		(entry) => entry.totalFee ?? fsum([entry.commission, entry.stampDuty, entry.transferFee]),
	);
	const slippage = fsum(trades, (trade) => trade.slippage ?? 0);
	// A page reorder must not manufacture a difference or hide a change to the net position.
	const directions = rollups(
		entries,
		(group) => ({ count: group.length, quantity: fsum(group, (entry) => entry.quantity) }),
		(entry) => entry.direction,
	)
		.map(([code, totals]) => ({ code, ...totals }))
		.sort((left, right) => ascending(left.code, right.code));
	const quantity = entries.reduce((acc, entry) => acc + entry.quantity, 0);
	const fillQty = fills?.length ? fsum(fills, (f) => f.quantity) : 0;
	const avgFillPrice = fills?.length && fillQty > 0 ? fsum(fills, (f) => f.price * f.quantity) / fillQty : null;
	return {
		count: entries.length,
		directions,
		directionLabel:
			directions
				.map(({ code, count, quantity }) => {
					const name = sideOf(code).label;
					return directions.length === 1 ? name : `${name} ${count} 笔 ${quantity} 股`;
				})
				.join("/") || "—",
		quantity,
		avgFillPrice,
		billedFee,
		commission,
		stampDuty,
		transferFee,
		slippage,
		trades,
	};
}

/**
 * 固定日按证券并排汇总基线与变体逐笔成交与实际入账费用，差异优先排序。
 */
export function buildPinnedDaySecurityComparison(params: {
	readonly pinnedDate: string;
	readonly baselineTrades: readonly BacktestTradeRecord[];
	readonly variantTrades: readonly BacktestTradeRecord[];
	readonly baselineFeeStatement?: BacktestFeeStatement | null;
	readonly variantFeeStatement?: BacktestFeeStatement | null;
}): readonly PinnedDaySecurityDiffRow[] {
	const { pinnedDate, baselineTrades, variantTrades, baselineFeeStatement, variantFeeStatement } = params;
	const baseFillsOnDay = (baselineFeeStatement?.fills ?? []).filter((f) => f.tradeDate === pinnedDate);
	const varFillsOnDay = (variantFeeStatement?.fills ?? []).filter((f) => f.tradeDate === pinnedDate);

	const ids = new Set<number>();
	const symbolById = new Map<number, string>();
	for (const t of [...baselineTrades, ...variantTrades]) {
		ids.add(t.instrumentId);
		if (t.symbol) symbolById.set(t.instrumentId, t.symbol);
	}
	for (const f of [...baseFillsOnDay, ...varFillsOnDay]) {
		ids.add(f.instrumentId);
		if (f.symbol) symbolById.set(f.instrumentId, f.symbol);
	}

	const rows: PinnedDaySecurityDiffRow[] = [...ids].map((instrumentId) => {
		const bTrades = baselineTrades.filter((t) => t.instrumentId === instrumentId);
		const vTrades = variantTrades.filter((t) => t.instrumentId === instrumentId);
		const bFills = baseFillsOnDay.filter((f) => f.instrumentId === instrumentId);
		const vFills = varFillsOnDay.filter((f) => f.instrumentId === instrumentId);
		const baseline = summarizeSide(bTrades, bFills);
		const variant = summarizeSide(vTrades, vFills);
		const feeDiff = billedFeeDifference(variant.billedFee, baseline.billedFee);
		const countDiff = variant.count - baseline.count;
		const qtyDiff = variant.quantity - baseline.quantity;
		const priceDiff =
			baseline.avgFillPrice !== null &&
			variant.avgFillPrice !== null &&
			Math.abs(variant.avgFillPrice - baseline.avgFillPrice) > 1e-6;
		const dirDiff =
			variant.directions.length !== baseline.directions.length ||
			baseline.directions.some((side, index) => {
				const other = variant.directions[index];
				return (
					side.code !== other?.code ||
					(baseline.directions.length > 1 && (side.count !== other.count || side.quantity !== other.quantity))
				);
			});
		const hasDifference = countDiff !== 0 || qtyDiff !== 0 || priceDiff || dirDiff || feeDiff !== 0;

		const reasons: string[] = [];
		if (countDiff !== 0) reasons.push(`笔数 ${countDiff > 0 ? "+" : "−"}${Math.abs(countDiff)}`);
		if (dirDiff) {
			const showSource = baseline.directionLabel === variant.directionLabel;
			const label = (side: PinnedDaySideSummary) =>
				showSource
					? `${side.directionLabel}（${side.directions.map((entry) => entry.code).join("/")}）`
					: side.directionLabel;
			reasons.push(`方向 ${label(baseline)}→${label(variant)}`);
		}
		if (qtyDiff !== 0) reasons.push(`股数 ${qtyDiff > 0 ? "+" : "−"}${Math.abs(qtyDiff)}`);
		if (priceDiff && baseline.avgFillPrice !== null && variant.avgFillPrice !== null) {
			reasons.push(
				`均价 ¥${baseline.avgFillPrice.toFixed(2)}→¥${variant.avgFillPrice.toFixed(2)}${qtyDiff === 0 && baseline.quantity > 0 ? `（${baseline.quantity} 股）` : ""}`,
			);
		}
		if (feeDiff !== 0) {
			reasons.push(`费用 ${comparisonFeeDelta(feeDiff, "元")}`);
		}

		return {
			key: String(instrumentId),
			instrumentId,
			symbol: symbolById.get(instrumentId) ?? `#${instrumentId}`,
			hasDifference,
			diffSummary: hasDifference ? reasons.join(" · ") : "两侧一致",
			baseline,
			variant,
			feeDiff,
			countDiff,
		};
	});

	return rows.sort((a, b) => {
		if (a.hasDifference !== b.hasDifference) return a.hasDifference ? -1 : 1;
		const feeAbsDiff = Math.abs(b.feeDiff) - Math.abs(a.feeDiff);
		if (Math.abs(feeAbsDiff) > 1e-6) return feeAbsDiff;
		return a.symbol.localeCompare(b.symbol);
	});
}

export type MultiRunMetricsRow = {
	readonly runId: string;
	readonly strategyId: string;
	readonly strategyVersion?: string;
	readonly strategyName?: string | null | undefined;
	readonly period: string;
	readonly initialCash: string;
	readonly finalNav: string;
	readonly annualizedReturn: string;
	readonly maxDrawdown: string;
	readonly sharpe: string;
	readonly reportPublished: boolean;
};

/** 单 run 的 report 查询状态：未定（加载/失败）期间不得标注「未发布」。 */
export type ReportReadState = {
	readonly report: BacktestReport | undefined;
	/** 查询仍在进行——指标尚未可知。 */
	readonly pending: boolean;
	/** 404 之外的失败——与页面 fetch-error alert 同源。 */
	readonly failed: boolean;
};

const money = (value: number): string => new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 }).format(value);

/** 引擎 alpha_stats 为百分数单位（#212 已对齐），此处不再 ×100。 */
const percent = (value: number): string => `${value.toFixed(2)}%`;

function metricsRow(run: BacktestRun, read: ReportReadState): MultiRunMetricsRow {
	if (!read.report || read.failed) {
		const annualized = read.pending ? "读取中…" : read.failed ? "读取失败" : "未发布";
		return {
			runId: run.runId,
			strategyId: run.strategyId,
			strategyVersion: run.strategyVersion,
			strategyName: run.strategyName,
			period: "—",
			initialCash: "—",
			finalNav: "—",
			annualizedReturn: annualized,
			maxDrawdown: "—",
			sharpe: "—",
			reportPublished: false,
		};
	}
	const alpha = read.report.alphaStats;
	return {
		runId: run.runId,
		strategyId: run.strategyId,
		strategyVersion: run.strategyVersion,
		strategyName: run.strategyName,
		period:
			read.report.periodStart && read.report.periodEnd ? `${read.report.periodStart} → ${read.report.periodEnd}` : "—",
		initialCash: money(read.report.initialCash),
		finalNav: money(read.report.finalNav),
		annualizedReturn: alpha ? percent(alpha.annualizedReturn) : "—",
		maxDrawdown: alpha ? percent(alpha.maxDrawdown) : "—",
		sharpe: alpha ? alpha.sharpeRatio.toFixed(2) : "—",
		reportPublished: true,
	};
}

/** 指标差异表行：按传入 run 顺序（= 色板顺序），report 未定/失败/未发布逐格诚实标注。 */
export function metricsRows(
	runs: readonly BacktestRun[],
	reports: ReadonlyMap<string, ReportReadState>,
): MultiRunMetricsRow[] {
	return runs.map((run) =>
		metricsRow(run, reports.get(run.runId) ?? { report: undefined, pending: false, failed: false }),
	);
}
