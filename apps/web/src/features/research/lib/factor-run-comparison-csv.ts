import type { FactorEvaluationRunDetail, FactorEvaluationRunSummary } from "../api/factor-evaluation-runs";
import { RUN_CALIBER_AXES, RUN_CALIBER_AXIS_LABELS, type RunComparabilityPartition } from "./factor-run-comparability";

export type FactorRunMetricsRow = {
	readonly runId: string;
	readonly dataLimitations: string;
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
	readonly labelEnd: string;
	readonly coverage: string;
	readonly factorRunId: string;
};

/** 表格与 CSV 同一格式化函数——导出与表图同值的单一事实源。 */
export function factorRunMetricsRow(
	summary: FactorEvaluationRunSummary,
	detail: FactorEvaluationRunDetail,
): FactorRunMetricsRow {
	const ends = detail.series.gross_forward_returns?.label_end_dates;
	const sample = detail.sample;
	const decimals = (value: number): string => value.toFixed(4);
	return {
		runId: summary.runId,
		dataLimitations: summary.inputIdentity.dataLimitations.join("; "),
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
		labelEnd: ends?.length ? `${ends[0]} → ${ends.at(-1)}` : "未知",
		coverage: sample ? `${sample.labeled_count}/${sample.valid_value_count}/${sample.candidate_count}` : "未知",
		factorRunId: detail.input_identity.factor_run_id,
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
	const caliberColumns = RUN_CALIBER_AXES;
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
		"data_limitations",
		"label_end_dates",
		"labeled_finite_candidate",
		"factor_run_id",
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
			row.dataLimitations,
			row.labelEnd,
			row.coverage,
			row.factorRunId,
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

/** Export exact paired dates, returns and source identity from the saved detail. */
export function toFactorRunSeriesCsv(detail: FactorEvaluationRunDetail): string {
	const { series, sample } = detail;
	const gross = series.gross_forward_returns;
	if (!gross || !sample) return "";
	const header = [
		"trade_date",
		"label_end_date",
		"rank_ic",
		"rolling_ir",
		...gross.quantiles.map(({ quantile }) => `q_${quantile}_gross_forward_return`),
		"gross_forward_spread",
		"run_id",
		"factor_run_id",
		"factor_manifest_hash",
		"data_version_id",
		"sample_hash",
		"scope_key",
		"asset_class",
		"source",
		"source_observations",
		"knowledge_cutoff",
		"period_start",
		"period_end",
		"holding_period",
		"adjustment",
		"label_definition",
		"candidate_count",
		"valid_value_count",
		"labeled_count",
		"unmatured_count",
		"null_value_count",
		"nonfinite_value_count",
		"unaligned_count",
		"data_limitations",
	];
	const rows = series.dates.map((date, i) =>
		[
			date,
			gross.label_end_dates[i],
			series.ic[i],
			series.rolling_ir[i],
			...gross.quantiles.map(({ returns }) => returns[i]),
			gross.spread[i],
			detail.run_id,
			detail.input_identity.factor_run_id,
			detail.input_identity.factor_manifest_hash,
			detail.input_identity.data_version_id,
			sample.sample_hash,
			sample.scope_key,
			sample.asset_class,
			sample.source,
			sample.source_observations.join("|"),
			sample.knowledge_cutoff,
			detail.period_start,
			detail.period_end,
			detail.holding_period,
			detail.adj,
			detail.label_definition,
			sample.candidate_count,
			sample.valid_value_count,
			sample.labeled_count,
			sample.valid_value_count - sample.labeled_count,
			sample.null_value_count,
			sample.nonfinite_value_count,
			sample.unaligned_count,
			detail.input_identity.data_limitations.join("; "),
		]
			.map((cell) => csvCell(String(cell ?? "")))
			.join(","),
	);
	return [header.join(","), ...rows].join("\r\n");
}
