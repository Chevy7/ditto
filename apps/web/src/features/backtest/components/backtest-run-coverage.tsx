import { useState } from "react";
import { Button } from "@/components/ui/button";
import { coverageFacts } from "../lib/export-context";
import type { BacktestReport } from "../types";

export function BacktestRunCoverage({
	report,
	compact = false,
}: {
	readonly report: BacktestReport | undefined;
	readonly compact?: boolean;
}) {
	const [date, setDate] = useState("");
	const [orderLimit, setOrderLimit] = useState(30);
	const coverage = report?.coverage;
	const decisions = report?.decisionCoverage;
	const decision = decisions?.find((row) => row.date === date) ?? decisions?.at(-1);
	const financial = decision && report?.financialCoverage?.find((row) => row.decisionDate === decision.date);
	const gaps = report?.orderGaps;
	return (
		<details className="min-w-0 py-1 text-xs" data-testid="backtest-actual-coverage">
			<summary className="cursor-pointer underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2">
				{coverage?.terminalStatus === "failed" || coverage?.terminalStatus === "cancelled"
					? "最后可信区间"
					: "实际覆盖"}
				{coverage?.actualStart && coverage.actualEnd
					? ` · ${coverage.actualStart} 至 ${coverage.actualEnd}`
					: " · 未记录"}
			</summary>
			<dl className="mt-2 space-y-1">
				{coverageFacts(report).map(([label, value]) => (
					<div key={`${label}:${value}`} className="flex flex-wrap gap-x-2">
						<dt className="text-(--color-foreground-tertiary)">{label}</dt>
						<dd className="min-w-0 break-all text-(--color-foreground)">{value}</dd>
					</div>
				))}
			</dl>
			{!compact && decision && (
				<div className="mt-3 flex flex-wrap items-baseline gap-2">
					<label className="flex items-baseline gap-2">
						调仓日
						<select
							aria-label="选择调仓日"
							value={decision.date}
							onChange={(event) => setDate(event.currentTarget.value)}
						>
							{decisions?.map((row) => (
								<option key={row.date} value={row.date}>
									{row.date}
								</option>
							))}
						</select>
					</label>
					<p>
						参与排名 {decision.rankedCount ?? "未记录"} · 入选 {decision.selectedCount ?? "未记录"}
						{" · "}目标组合 {decision.targetCount}
						{decision.requestedTopK != null && ` · Top K ${decision.requestedTopK}`}
						{decision.rankedCount != null &&
						decision.requestedTopK != null &&
						decision.rankedCount < decision.requestedTopK
							? " · 可排名样本不足"
							: ""}
					</p>
					{financial && (
						<p className="basis-full">
							名册 {financial.members} · 可参与 {financial.eligibleCandidates ?? "未记录"} · 财务共同覆盖{" "}
							{financial.usable}
							{" · "}决策信息截止 {financial.knowledgeCutoff}
						</p>
					)}
				</div>
			)}
			{!compact && gaps && gaps.length > 0 && (
				<div className="mt-3 space-y-1">
					<p>未成交订单尝试</p>
					<ul className="space-y-1 font-data">
						{gaps.slice(0, orderLimit).map((gap) => (
							<li key={`${gap.date}:${gap.orderId}:${gap.reason}`} className="break-all">
								{gap.date} · 标的 {gap.instrumentId} · 订单 {gap.orderId} · {gap.reason}
								{gap.canRetry ? " · 可重试" : ""}
							</li>
						))}
					</ul>
					{orderLimit < gaps.length && (
						<Button size="xs" type="button" variant="outline" onClick={() => setOrderLimit((limit) => limit + 30)}>
							显示更多（共 {gaps.length} 条）
						</Button>
					)}
				</div>
			)}
		</details>
	);
}
