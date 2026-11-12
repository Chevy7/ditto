import type { components } from "@/api/generated/schema";
import type { FactorEvaluationRunSummary } from "../api/factor-evaluation-runs";
import {
	RUN_CALIBER_AXIS_LABELS,
	type RunCaliberAxis,
	type RunComparabilityPartition,
} from "./factor-run-comparability";

export type FactorRunMetricsRow = {
	readonly runId: string;
	readonly period: string;
	readonly holdingPeriod: number;
	readonly nQuantiles: number;
	readonly icMean: string;
	readonly icStd: string;
	readonly icir: string;
	readonly tStat: string;
	readonly pValue: string;
	readonly winRate: string;
	readonly nDates: number;
	readonly nSeriesDates: number;
};

type RunDetailDTO = components["schemas"]["FactorEvaluationRunDetailResponse"];

/** 表格与 CSV 同一格式化函数——导出与表图同值的单一事实源。 */
export function factorRunMetricsRow(summary: FactorEvaluationRunSummary, detail: RunDetailDTO): FactorRunMetricsRow {
	const decimals = (value: number): string => value.toFixed(4);
	return {
		runId: summary.runId,
		period: `${summary.periodStart} → ${summary.periodEnd}`,
		holdingPeriod: summary.holdingPeriod,
		nQuantiles: summary.nQuantiles,
		icMean: decimals(detail.ic_summary.mean),
		icStd: decimals(detail.ic_summary.std),
		icir: decimals(detail.ic_summary.icir),
		tStat: decimals(detail.ic_summary.t_stat),
		pValue: decimals(detail.ic_summary.p_value),
		winRate: decimals(detail.ic_summary.win_rate),
		nDates: summary.nDates,
		nSeriesDates: detail.series.dates.length,
	};
}

/** CSV 单元格转义：与回测导出同一规则（RFC 4180）。 */
function csvCell(value: string): string {
	if (/[",\r\n]/u.test(value)) return `"${value.replaceAll('"', '""')}"`;
	return value;
}

/**
 * 因子运行比较同源 CSV：指标列与比较表展示串一致，口径列与口径核对一致，
 * 结论列说明并入/分开解释的原因；注释行携带集合与身份结论。
 */
export function toFactorRunComparisonCsv(
	rows: readonly FactorRunMetricsRow[],
	partition: RunComparabilityPartition,
): string {
	const factByRun = new Map(partition.facts.map((fact) => [fact.runId, fact]));
	const reasonByRun = new Map(partition.excluded.map((item) => [item.runId, item.reasons]));
	const caliberColumns: readonly RunCaliberAxis[] = [
		"assetPool",
		"timeSample",
		"returnDefinition",
		"labelVersion",
		"costPolicy",
	];
	const header = [
		"run_id",
		"period",
		"holding_period",
		"n_quantiles",
		"ic_mean",
		"ic_std",
		"icir",
		"t_stat",
		"p_value",
		"win_rate",
		"factor_dates",
		"series_dates",
		...caliberColumns,
		"comparison_conclusion",
	];
	const dataRows = rows.map((row) => {
		const fact = factByRun.get(row.runId);
		const reasons = reasonByRun.get(row.runId);
		const conclusion = reasons ? `未并入比较：${reasons.join("；")}` : "并入比较（IC 叠加 + 汇总表）";
		return [
			row.runId,
			row.period,
			String(row.holdingPeriod),
			String(row.nQuantiles),
			row.icMean,
			row.icStd,
			row.icir,
			row.tStat,
			row.pValue,
			row.winRate,
			String(row.nDates),
			String(row.nSeriesDates),
			...caliberColumns.map((axis) => fact?.values[axis] ?? "未记录"),
			conclusion,
		]
			.map((cell) => csvCell(cell))
			.join(",");
	});
	return [
		`# factor_run_comparison=${rows.map((row) => row.runId).join(",")}`,
		`# caliber=${caliberColumns.map((axis) => RUN_CALIBER_AXIS_LABELS[axis]).join("/")}；同值才并入同一比较`,
		`# label_identity=${factByRun.get(rows[0]?.runId ?? "")?.values.labelVersion ?? "未记录"}`,
		"metrics=保存工件的 ICSummary（读取时不重算）；不合成跨窗口指标",
		header.join(","),
		...dataRows,
	].join("\r\n");
}
