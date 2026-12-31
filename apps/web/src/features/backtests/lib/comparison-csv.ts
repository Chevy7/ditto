import type { BacktestReport } from "../types";
import {
	CALIBER_AXIS_LABELS,
	type CommonWindowComparison,
	type ComparabilityPartition,
	commonWindowBasis,
} from "./comparability";
import { type ComparisonReadings, divergenceRecord } from "./divergence-readings";
import { coverageFacts } from "./export-context";
import type { MultiRunMetricsRow } from "./multi-run-mapping";

/** CSV 单元格转义：与成交导出同一规则（RFC 4180）。 */
function csvCell(value: string): string {
	if (/[",\r\n]/u.test(value)) return `"${value.replaceAll('"', '""')}"`;
	return value;
}

/**
 * 对比视图同源 CSV：指标列与差异表展示串一致，口径列与口径核对表一致，
 * 结论列说明并入/分开解释的原因；身份注释行携带集合与未核对轴披露。
 */
export function toComparisonCsv(
	rows: readonly MultiRunMetricsRow[],
	partition: ComparabilityPartition,
	evidence?: {
		readonly comparison?: ComparisonReadings | null;
		readonly pinnedDate?: string | null;
		readonly reports: ReadonlyMap<string, BacktestReport | undefined>;
		readonly commonWindow: CommonWindowComparison | null;
		readonly commonWindowUnavailable: string | null;
	},
): string {
	const factByRun = new Map(partition.facts.map((fact) => [fact.runId, fact]));
	const reasonByRun = new Map(partition.excluded.map((item) => [item.runId, item.reasons]));
	const unverified =
		partition.unverifiedAxes.length > 0
			? `# unverified_axes=${partition.unverifiedAxes.map((axis) => CALIBER_AXIS_LABELS[axis]).join("、")}（成员双方均未记录，未核对）`
			: "# unverified_axes=无";
	const header = [
		"run_id",
		"strategy_id",
		"period",
		"initial_cash",
		"final_nav",
		"annualized_return",
		"max_drawdown",
		"sharpe",
		"report_published",
		"asset_pool",
		"currency",
		"time_sample",
		"return_definition",
		"fee_policy",
		"engine_version",
		"comparison_conclusion",
		...(evidence
			? [
					"actual_coverage",
					"shared_window_return",
					"shared_window_opening_nav",
					"strategy_version",
					"strategy_name",
					"report_total_fees",
				]
			: []),
	];
	const common = evidence?.commonWindow;
	const dataRows = rows.map((row) => {
		const fact = factByRun.get(row.runId);
		const report = evidence?.reports.get(row.runId);
		const reasons = reasonByRun.get(row.runId);
		const conclusion = reasons ? `未并入叠加：${reasons.join("；")}` : "并入叠加";
		const windowRow = common?.rows.find((item) => item.runId === row.runId);
		return [
			row.runId,
			row.strategyId,
			row.period,
			row.initialCash,
			row.finalNav,
			row.annualizedReturn,
			row.maxDrawdown,
			row.sharpe,
			String(row.reportPublished),
			fact?.values.assetPool ?? "未记录",
			fact?.values.currency ?? "未记录",
			fact?.values.period ?? "未记录",
			fact?.values.returnDefinition ?? "未记录",
			fact?.values.feePolicy ?? "未记录",
			fact?.values.engineVersion ?? "未记录",
			conclusion,
			...(evidence
				? [
						coverageFacts(report)
							.map(([label, value]) => `${label} ${value}`)
							.join(" · "),
						windowRow?.returnLabel ?? "",
						windowRow ? String(windowRow.openingNav) : "",
						row.strategyVersion ?? "",
						row.strategyName ?? "",
						String(report?.alphaStats?.totalFees ?? ""),
					]
				: []),
		]
			.map((cell) => csvCell(cell))
			.join(",");
	});
	return [
		`# comparison=${rows.map((row) => row.runId).join(",")}`,
		"# caliber=资产池/币种/时间样本/收益定义/费用/引擎版本；同记录同值才并入同一叠加",
		unverified,
		...(common
			? [`# shared_window=${common.start} 至 ${common.end} · ${common.sessions} 个交易日 · ${commonWindowBasis}`]
			: []),
		...(evidence && !common && !evidence.commonWindowUnavailable
			? ["# shared_window=未指定完整的共同起止日，区间收益留空"]
			: []),
		...(evidence?.commonWindowUnavailable ? [`# shared_window_unavailable=${evidence.commonWindowUnavailable}`] : []),
		...(evidence?.comparison ? [`# ${divergenceRecord(evidence.comparison)}`] : []),
		...(evidence?.pinnedDate ? [`# pinned_date=${evidence.pinnedDate}`] : []),
		header.join(","),
		...dataRows,
	].join("\r\n");
}
