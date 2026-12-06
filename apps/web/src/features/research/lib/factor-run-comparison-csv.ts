import type { FactorEvaluationRunDetail } from "../api/factor-evaluation-runs";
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
	readonly icDays: number;
	readonly labelEnd: string;
	readonly coverage: string;
	readonly factorRunId: string;
};

/** 表格与 CSV 同一格式化函数——导出与表图同值的单一事实源。 */
export function factorRunMetricsRow(detail: FactorEvaluationRunDetail): FactorRunMetricsRow {
	const ends = detail.series.grossForwardReturns?.labelEndDates;
	const { sample, icSummary } = detail;
	const icDays = icSummary.validDays ?? detail.series.ic.filter((value) => value !== null).length;
	const decimals = (value: number | null, available: boolean): string =>
		available && value !== null ? value.toFixed(4) : "—";
	const hasIc = !sample || icDays > 0;
	const hasVariation = !sample || (icDays > 1 && (icSummary.std ?? 0) > 0);
	const hasInference = hasVariation && (!sample || detail.holdingPeriod === 1 || sample.unpricedLabelCount != null);
	return {
		runId: detail.runId,
		dataLimitations: detail.inputIdentity.dataLimitations.join("; "),
		period: `${detail.periodStart} → ${detail.periodEnd}`,
		holdingPeriod: detail.holdingPeriod,
		nQuantiles: detail.nQuantiles,
		icMean: decimals(icSummary.mean, hasIc),
		icStd: decimals(icSummary.std, !sample || icDays > 1),
		icir: decimals(icSummary.icir, hasVariation),
		tStat: decimals(icSummary.tStat, hasInference),
		pValue: decimals(icSummary.pValue, hasInference),
		winRate: decimals(icSummary.winRate, hasIc),
		nDates: detail.nDates,
		nSeriesDates: detail.series.dates.length,
		icDays,
		labelEnd: ends?.length ? `${ends[0]} → ${ends.at(-1)}` : "未知",
		coverage: sample ? `${sample.labeledCount}/${sample.validValueCount}/${sample.candidateCount}` : "未知",
		factorRunId: detail.inputIdentity.factorRunId,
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
		"valid_rank_ic_dates",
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
			String(row.icDays),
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
	const gross = series.grossForwardReturns;
	if (!gross || !sample) return "";
	const countedGroups = gross.quantiles.filter(({ sampleCounts }) => sampleCounts != null);
	const assignedGroups = gross.quantiles.filter(({ expectedCounts }) => expectedCounts != null);
	const coverageColumns = [
		"daily_eligible_count",
		"daily_candidate_count",
		"daily_valid_value_count",
		"daily_labeled_count",
		"daily_immature_label_count",
		"daily_nontradable_label_count",
		"daily_unpriced_label_count",
		"rank_ic_unavailable_reason",
	];
	const header = [
		"trade_date",
		"label_end_date",
		"rank_ic",
		"rolling_ir",
		...gross.quantiles.map(({ quantile }) => `q_${quantile}_gross_forward_return`),
		"gross_forward_spread",
		...countedGroups.map(({ quantile }) => `q_${quantile}_sample_count`),
		...assignedGroups.map(({ quantile }) => `q_${quantile}_expected_count`),
		"run_id",
		"factor_run_id",
		"factor_manifest_hash",
		"data_version_id",
		"corrects_run_id",
		"sample_hash",
		"scope_key",
		"asset_class",
		"source",
		"knowledge_cutoff",
		"period_start",
		"period_end",
		"holding_period",
		"adjustment",
		"label_definition",
		"candidate_count",
		"eligible_count",
		"missing_row_count",
		"valid_value_count",
		"labeled_count",
		"unmatured_count",
		"unpriced_label_count",
		"null_value_count",
		"nonfinite_value_count",
		"unaligned_count",
		"data_limitations",
		"record_type",
		"source_observation",
		"excluded_instrument_id",
		"label_exclusion_reason",
		...coverageColumns,
	];
	const rows = series.dates.map((date, i) =>
		[
			date,
			gross.labelEndDates[i],
			series.ic[i],
			series.rollingIr[i],
			...gross.quantiles.map(({ returns }) => returns[i]),
			gross.spread[i],
			...countedGroups.map(({ sampleCounts }) => sampleCounts?.[i]),
			...assignedGroups.map(({ expectedCounts }) => expectedCounts?.[i]),
			detail.runId,
			detail.inputIdentity.factorRunId,
			detail.inputIdentity.factorManifestHash,
			detail.inputIdentity.dataVersionId,
			detail.correctsRunId,
			sample.sampleHash,
			sample.scopeKey,
			detail.assetClass,
			sample.source,
			sample.knowledgeCutoff,
			detail.periodStart,
			detail.periodEnd,
			detail.holdingPeriod,
			detail.adj,
			detail.labelDefinition,
			sample.candidateCount,
			sample.eligibleCount,
			sample.missingRowCount,
			sample.validValueCount,
			sample.labeledCount,
			sample.immatureLabelCount ?? sample.validValueCount - sample.labeledCount,
			sample.unpricedLabelCount,
			sample.nullValueCount,
			sample.nonfiniteValueCount,
			sample.unalignedCount,
			detail.inputIdentity.dataLimitations.join("; "),
			"observation",
			"",
			"",
			"",
			...coverageColumns.map(() => ""),
		]
			.map((cell) => csvCell(String(cell ?? "")))
			.join(","),
	);
	// The same sample identity connects daily rows to the source manifest.
	const sourceRows = sample.sourceObservations.map((source) => {
		const fields: Record<string, string> = {
			sample_hash: sample.sampleHash,
			record_type: "source_observation",
			source_observation: source,
		};
		return header.map((column) => csvCell(fields[column] ?? "")).join(",");
	});
	const excludedRows =
		gross.labelExclusions?.flatMap((group) =>
			group.instrumentIds.map((instrumentId) => {
				const fields: Record<string, string> = {
					trade_date: group.tradeDate,
					label_end_date: group.exitDate ?? "",
					run_id: detail.runId,
					sample_hash: sample.sampleHash,
					record_type: "label_exclusion",
					excluded_instrument_id: String(instrumentId),
					label_exclusion_reason: group.reason,
				};
				return header.map((column) => csvCell(fields[column] ?? "")).join(",");
			}),
		) ?? [];
	const positionByDate = new Map(series.dates.map((day, index) => [day, index]));
	const coverageRows =
		detail.dailyCoverage?.map((day) => {
			const seriesIndex = positionByDate.get(day.tradeDate);
			let reason = "";
			if (seriesIndex == null) {
				reason = day.immatureLabelCount > 0 ? "label_immature" : "no_decision_cross_section";
			} else if (series.ic[seriesIndex] == null) {
				reason = day.labeledCount < 3 ? "insufficient_labeled_samples" : "rank_variance_unavailable";
			}
			const fields: Record<string, string> = {
				trade_date: day.tradeDate,
				label_end_date: seriesIndex == null ? "" : (gross.labelEndDates[seriesIndex] ?? ""),
				run_id: detail.runId,
				sample_hash: sample.sampleHash,
				record_type: "daily_coverage",
				daily_eligible_count: String(day.eligibleCount),
				daily_candidate_count: String(day.candidateCount),
				daily_valid_value_count: String(day.validValueCount),
				daily_labeled_count: String(day.labeledCount),
				daily_immature_label_count: String(day.immatureLabelCount),
				daily_nontradable_label_count: String(day.nontradableLabelCount),
				daily_unpriced_label_count: String(day.unpricedLabelCount),
				rank_ic_unavailable_reason: reason,
			};
			return header.map((column) => csvCell(fields[column] ?? "")).join(",");
		}) ?? [];
	return [header.join(","), ...rows, ...coverageRows, ...sourceRows, ...excludedRows].join("\r\n");
}
