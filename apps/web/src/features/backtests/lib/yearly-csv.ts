import type { BacktestReport, BacktestYearlyRow } from "../types";
import { coverageCsvComment } from "./export-context";

/** CSV 单元格转义：含逗号/引号/换行时按 RFC 4180 加引号（值内引号翻倍）。 */
function csvCell(value: string | number): string {
	const text = String(value);
	if (/[",\r\n]/u.test(text)) return `"${text.replaceAll('"', '""')}"`;
	return text;
}

/**
 * 年度表现表的同源 CSV 导出：行数据直接来自报告响应的 yearly_performance
 * 派生字段（与页面年度表同一读取结果），不重算、不排序、不补列；
 * 身份以注释行携带，便于导出物独立归因。
 */
export function toYearlyCsv(runId: string, rows: readonly BacktestYearlyRow[], report?: BacktestReport): string {
	const header = [
		"year",
		"start_nav",
		"end_nav",
		"period_return_pct",
		"max_drawdown_pct",
		"trade_count",
		"total_fees_cny",
	];
	const lines = rows.map((row) =>
		[row.year, row.startNav, row.endNav, row.periodReturnPct, row.maxDrawdownPct, row.tradeCount, row.totalFees]
			.map((cell) => csvCell(cell))
			.join(","),
	);
	return [
		`# run_id=${runId}`,
		`# source=GET /api/v1/backtests/runs/${runId}/report yearly_performance（与年度表现表同一读取结果）`,
		...(report ? [coverageCsvComment(report)] : []),
		header.join(","),
		...lines,
	].join("\r\n");
}
