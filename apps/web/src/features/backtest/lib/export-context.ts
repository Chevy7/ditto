import { type BacktestReport, legacyBacktestUsage } from "../types";
import { archivedBenchmarkLabel } from "./nav-chart-mapping";

export function coverageFacts(report: BacktestReport | undefined): readonly (readonly [string, string])[] {
	const coverage = report?.coverage;
	if (!coverage) return [["实际覆盖", "未记录"]];
	const window = (start: string | null, end: string | null) => (start && end ? `${start} 至 ${end}` : "未记录");
	return [
		[
			"结果",
			coverage.terminalStatus === "failed" || coverage.terminalStatus === "cancelled" ? "最后可信区间" : "已保存报告",
		],
		["原请求", window(coverage.requestedStart, coverage.requestedEnd)],
		["批准区间", window(coverage.effectiveStart, coverage.effectiveEnd)],
		["实际区间", window(coverage.actualStart, coverage.actualEnd)],
		["交易日 完成／计划", `${coverage.completedDays ?? "未记录"}／${coverage.plannedDays ?? "未记录"}`],
		["调仓目标 实际／计划", `${coverage.effectiveDecisions ?? "未记录"}／${coverage.plannedDecisions ?? "未记录"}`],
		[
			"预热",
			coverage.warmupSessions == null
				? "未记录"
				: `${coverage.warmupSessions} 个交易日${coverage.warmupStart ? `，自 ${coverage.warmupStart}` : ""}`,
		],
		["最后可信净值", coverage.lastTrustedNav == null ? "未记录" : String(coverage.lastTrustedNav)],
		["数据版本", coverage.dataVersion ?? "未记录"],
		["版本信息截止", coverage.cutoff ?? "未记录"],
		["基准", archivedBenchmarkLabel(report) ?? "未记录"],
		...(report?.benchmarkGap
			? [["基准缺口", `${report.benchmarkGap.missingDates.join("、")}。保留绝对结果，相对指标不可得。`] as const]
			: []),
		...(coverage.discardedSessions?.length ? [["确认舍弃开市日", coverage.discardedSessions.join("、")] as const] : []),
		...(report?.skippedSessions?.length ? [["执行跳过", report.skippedSessions.join("、")] as const] : []),
		["无成交尝试", report?.orderGaps == null ? "未记录" : String(report.orderGaps.length)],
		...(coverage.stopReason ? [["停止原因", coverage.stopReason] as const] : []),
		...coverage.limitations.map((limitation) => ["限制", limitation] as const),
	];
}

export function coverageCsvComment(report: BacktestReport): string {
	return `# coverage=${JSON.stringify(coverageFacts(report))}`;
}

/** Shared by single-run and comparison CSV/PNG source footers. */
export function backtestExportContext(runId: string, strategy: string, report: BacktestReport | undefined): string {
	const scope = report?.usageContext ?? legacyBacktestUsage;
	const identities = report?.strategyPromotion?.["data_catalog_identities"];
	const sources = Array.isArray(identities)
		? [
				...new Set(
					identities.flatMap((item: unknown) => {
						if (typeof item === "string") return [item];
						if (
							item &&
							typeof item === "object" &&
							"source_snapshot_id" in item &&
							typeof item.source_snapshot_id === "string" &&
							item.source_snapshot_id
						)
							return [item.source_snapshot_id];
						return [];
					}),
				),
			]
		: [];
	return [
		runId,
		strategy,
		scope.intendedUse === "research_protocol" ? "严格研究流程产物（资格另验）" : "受限历史研究",
		"严格历史可得性未认证；完成状态不授予策略晋级、信号启用或 Paper 授权",
		`报告区间 ${report?.periodStart || "未记录"} → ${report?.periodEnd || "未记录"}`,
		scope.samplePool === "recorded_input_union"
			? `运行期间的输入标的并集共 ${scope.inputInstrumentIds.length} 个`
			: "样本池语义未记录",
		...scope.limitations,
		...coverageFacts(report).map(([label, value]) => `${label} ${value}`),
		`来源快照 ${sources.join(" | ") || "未记录"}`,
		"完整标的清单、逐标的来源与时间守卫见同一 run 的 JSON 报告",
	].join(" · ");
}
