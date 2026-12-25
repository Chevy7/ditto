import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type { BacktestNavPoint, BacktestReport, BacktestRun } from "../types";

/**
 * 普通回测比较前的口径核对（资产池、币种、时间样本、收益定义、费用、引擎版本）。
 *
 * 全部事实直接来自各 run 已发布 report 的既读结果，不另发请求、不在前端
 * 重算金融规则：
 * - 资产池 = usage_context.input_instrument_ids（引擎清单的实际输入集合，
 *   升序去重；空集合视为未记录）；
 * - 币种 = 逐笔费用账单或分红账单声明的币种；
 * - 时间样本 = 报告期间（start → end）；
 * - 收益定义 = 用途/历史可得性（usage_context 本身已记录时；契约允许
 *   「已记录但 input ids 为空」，故此轴的已记录判定与资产池独立）；
 * - 费用口径 = 费用账单 policy；
 * - 引擎版本 = 产出报告的回测引擎版本（0.1.0 按执行日收盘定量，自 0.2.0 起
 *   按提交前可见的参考价定量，自 0.3.0 起同批次卖出款项可用于买单，
 *   净值不可直接叠加）。
 *
 * 合并规则：只有已发布 report 且各轴「同记录同值」的 run 才并入同一叠加；
 * 双方都未记录的轴不阻断合并，但作为未核对轴披露；任一侧记录而另一侧
 * 未记录、或双方记录不同，即为不兼容，分开解释。不改起点、不制造排名。
 */

export const CALIBER_AXES = [
	"assetPool",
	"currency",
	"period",
	"returnDefinition",
	"feePolicy",
	"engineVersion",
] as const;

export type CaliberAxis = (typeof CALIBER_AXES)[number];

export const CALIBER_AXIS_LABELS: Readonly<Record<CaliberAxis, string>> = {
	assetPool: "资产池",
	currency: "币种",
	period: "时间样本",
	returnDefinition: "收益定义",
	feePolicy: "费用口径",
	engineVersion: "引擎版本",
};

/** report 读取结果：已发布 / 未发布（404）/ 读取中 / 读取失败。 */
export type ReportReadOutcome =
	| { readonly state: "published"; readonly report: BacktestReport }
	| { readonly state: "unpublished" }
	| { readonly state: "pending" }
	| { readonly state: "failed" };

export type CaliberFacts = {
	readonly runId: string;
	/** 轴值统一为可展示字符串；null = 该轴未记录。 */
	readonly values: Readonly<Record<CaliberAxis, string | null>>;
};

export function caliberFacts(run: BacktestRun, outcome: ReportReadOutcome): CaliberFacts {
	const report = outcome.state === "published" ? outcome.report : undefined;
	// null = 报告未记录 usage context；「已记录」与「ids 为空」是两回事
	// （契约允许 usage_context 已记录而 input_instrument_ids 为空列表）
	const usage = report?.usageContext ?? null;
	const inputIds = [...new Set(usage?.inputInstrumentIds ?? [])]
		.filter((id) => Number.isSafeInteger(id) && id > 0)
		.sort((left, right) => left - right);
	const first = report?.coverage ? report.coverage.actualStart : report?.periodStart;
	const last = report?.coverage ? report.coverage.actualEnd : report?.periodEnd;
	const period = first && last ? `${first} → ${last}` : null;
	return {
		runId: run.runId,
		values: {
			assetPool: inputIds.length > 0 ? inputIds.join(",") : null,
			currency: report?.feeStatement?.currency ?? report?.dividendStatement?.currency ?? null,
			period,
			returnDefinition: usage !== null ? `${usage.intendedUse} · ${usage.historicalAvailability}` : null,
			feePolicy: report?.feeStatement?.policy ?? null,
			engineVersion: report?.engineVersion ?? null,
		},
	};
}

export type ComparabilityExcluded = {
	readonly runId: string;
	readonly reasons: readonly string[];
};

export interface CommonWindowComparison {
	readonly start: string;
	readonly end: string;
	readonly sessions: number;
	readonly rows: readonly { readonly runId: string; readonly returnLabel: string; readonly openingNav: number }[];
}

export const commonWindowBasis =
	"按所选首末交易日收盘净值计算绝对收益。期初沿用各运行原有现金与持仓，资产池、成本、数据版本及基准见原报告。";

export function commonWindowReturns(
	runs: readonly {
		readonly runId: string;
		readonly nav: readonly BacktestNavPoint[];
		readonly actualStart: string | null;
		readonly actualEnd: string | null;
		readonly plannedSessions: readonly string[] | null;
		readonly skippedSessions?: readonly string[] | null;
	}[],
	start: string,
	end: string,
): CommonWindowComparison | null {
	if (runs.length < 2 || !isValidIsoCalendarDate(start) || !isValidIsoCalendarDate(end) || start >= end) return null;
	let sessions: readonly string[] | undefined;
	const rows: CommonWindowComparison["rows"][number][] = [];
	for (const run of runs) {
		if (
			!run.actualStart ||
			!run.actualEnd ||
			!run.plannedSessions ||
			start < run.actualStart ||
			end > run.actualEnd ||
			run.skippedSessions?.some((day) => day >= start && day <= end)
		)
			return null;
		const points = run.nav.filter((point) => point.tradeDate >= start && point.tradeDate <= end);
		const first = points[0];
		const last = points.at(-1);
		if (
			!first ||
			!last ||
			first.tradeDate !== start ||
			last.tradeDate !== end ||
			points.some(
				(point, index) =>
					!isValidIsoCalendarDate(point.tradeDate) ||
					!Number.isFinite(point.nav) ||
					point.nav <= 0 ||
					(index > 0 && point.tradeDate <= (points[index - 1]?.tradeDate ?? "")),
			)
		)
			return null;
		const dates = points.map((point) => point.tradeDate);
		const planned = run.plannedSessions.filter((day) => day >= start && day <= end);
		if (planned.length !== dates.length || dates.some((day, index) => day !== planned[index])) return null;
		if (sessions && (sessions.length !== dates.length || dates.some((day, index) => day !== sessions?.[index])))
			return null;
		sessions = dates;
		const pct = (last.nav / first.nav - 1) * 100;
		if (!Number.isFinite(pct)) return null;
		rows.push({ runId: run.runId, returnLabel: `${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%`, openingNav: first.nav });
	}
	return sessions ? { start, end, sessions: sessions.length, rows } : null;
}

export type ComparabilityPartition = {
	/** 锚点：首个已发布 report 的 run（按选择顺序）。 */
	readonly anchorRunId: string | null;
	/** 与锚点各轴兼容、并入同一叠加的 run id（含锚点）。 */
	readonly members: readonly string[];
	/** 不并入叠加的 run 及逐轴原因。 */
	readonly excluded: readonly ComparabilityExcluded[];
	/** 成员间双方都未记录的轴：合并成立但未核对，需要披露。 */
	readonly unverifiedAxes: readonly CaliberAxis[];
	/** 逐 run 口径事实（表格展示与导出同源）。 */
	readonly facts: readonly CaliberFacts[];
};

/** 非 published 状态的口径结论：发布前/读取失败都无法核对，读取中不下结论。 */
function describeUnpublishedOutcome(outcome: ReportReadOutcome): string {
	if (outcome.state === "unpublished") return "report 未发布，口径无法核对";
	if (outcome.state === "pending") return "report 读取中，口径尚未可知";
	return "report 读取失败，口径无法核对";
}

export function partitionByComparability(
	entries: readonly { readonly run: BacktestRun; readonly reportOutcome: ReportReadOutcome }[],
): ComparabilityPartition {
	const facts = entries.map((entry) => caliberFacts(entry.run, entry.reportOutcome));
	const anchorIndex = entries.findIndex((entry) => entry.reportOutcome.state === "published");
	const members: string[] = [];
	const excluded: ComparabilityExcluded[] = [];
	const unverifiedAxes: CaliberAxis[] = [];

	const anchor = anchorIndex >= 0 ? facts[anchorIndex] : undefined;
	const anchorEntry = anchorIndex >= 0 ? entries[anchorIndex] : undefined;
	if (anchor && anchorEntry) {
		members.push(anchor.runId);
		// 锚点之前的 run 必然未发布（锚点是首个已发布者）
		for (let index = 0; index < anchorIndex; index += 1) {
			const f = facts[index];
			const e = entries[index];
			if (!f || !e) continue;
			excluded.push({
				runId: f.runId,
				reasons: [describeUnpublishedOutcome(e.reportOutcome)],
			});
		}
		for (let index = anchorIndex + 1; index < entries.length; index += 1) {
			const fact = facts[index];
			const entry = entries[index];
			if (!fact || !entry) continue;
			if (entry.reportOutcome.state !== "published") {
				excluded.push({
					runId: fact.runId,
					reasons: [describeUnpublishedOutcome(entry.reportOutcome)],
				});
				continue;
			}
			const reasons: string[] = [];
			for (const axis of CALIBER_AXES) {
				const anchorValue = anchor.values[axis];
				const value = fact.values[axis];
				if (anchorValue === value) {
					if (anchorValue === null && !unverifiedAxes.includes(axis)) unverifiedAxes.push(axis);
					continue;
				}
				reasons.push(`${CALIBER_AXIS_LABELS[axis]}不同：${anchorValue ?? "未记录"} ≠ ${value ?? "未记录"}`);
			}
			if (reasons.length > 0) {
				excluded.push({ runId: fact.runId, reasons });
			} else {
				members.push(fact.runId);
			}
		}
	} else {
		for (let index = 0; index < entries.length; index += 1) {
			const f = facts[index];
			const e = entries[index];
			if (!f || !e) continue;
			excluded.push({
				runId: f.runId,
				reasons: [describeUnpublishedOutcome(e.reportOutcome)],
			});
		}
	}

	return {
		anchorRunId: anchorEntry ? anchorEntry.run.runId : null,
		members,
		excluded,
		unverifiedAxes,
		facts,
	};
}
