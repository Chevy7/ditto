import { useMemo } from "react";
import { Metric } from "@/components/data/metric";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { describeApiError } from "@/lib/api-error-text";
import { useBacktestNav, useBacktestReport } from "../hooks";
import { checkDrawdownConflict } from "../lib/multi-run-mapping";
import { reportPath } from "../lib/report-evidence";

const LOADING_METRIC_IDS = [
	"sharpe",
	"max-drawdown",
	"win-rate",
	"annual-return",
	"profit-loss-ratio",
	"turnover",
] as const;

interface BacktestKpiStripProps {
	readonly jobId: string;
}

export function BacktestKpiStrip({ jobId }: BacktestKpiStripProps) {
	const query = useBacktestReport(jobId);
	const navQuery = useBacktestNav(jobId);

	const drawdownConflict = useMemo(() => {
		const report = query.data;
		const rows = navQuery.data ?? [];
		const reported = report?.alphaStats?.maxDrawdown ?? null;
		if (!report || rows.length === 0 || reported == null) return null;
		const basis = reportPath(rows, {
			initialCash: report.initialCash,
			finalNav: report.finalNav,
			reportedDrawdownPct: reported,
			currency: report.feeStatement?.currency ?? report.dividendStatement?.currency ?? null,
			plannedSessions: report.coverage?.plannedSessions ?? null,
			periodStart: report.periodStart,
			periodEnd: report.periodEnd,
		});
		if (basis.status !== "conflict" && basis.status !== "matched") return null;
		return basis.status === "conflict" ? checkDrawdownConflict(reported, basis.deepestPct) : null;
	}, [navQuery.data, query.data]);

	if (query.isLoading) {
		return (
			<div className="flex h-14 gap-3 px-4 py-2.5">
				{LOADING_METRIC_IDS.map((metricId) => (
					<LoadingSkeleton key={metricId} variant="metric" className="flex-1" />
				))}
			</div>
		);
	}
	const alpha = query.data?.alphaStats;
	const trades = query.data?.tradeStats;

	if (query.error || !alpha) {
		const message = query.error ? describeApiError(query.error) : "绩效统计尚未发布";
		return (
			<div className="flex h-14 items-center gap-3 border-b border-(--color-border-subtle) px-4">
				<div>
					<p className="text-xs font-medium text-(--color-foreground-secondary)">绩效证据 · 未评估</p>
					<p role={query.error ? "alert" : undefined} className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
						{message}
					</p>
				</div>
				<Button size="sm" variant="outline" className="ml-auto" onClick={() => void query.refetch()}>
					重试绩效报告
				</Button>
			</div>
		);
	}

	const formatPctRaw = (v: number) => `${v >= 0 ? "" : "−"}${Math.abs(v).toFixed(2)}%`;

	return (
		<div className="flex min-h-14 min-w-max items-center gap-5 overflow-x-auto border-b border-(--color-border-subtle) px-4 py-1.5">
			<Metric variant="strip" label="Sharpe" value={alpha.sharpeRatio.toFixed(2)} />
			{/* 引擎 alpha_stats 的收益/回撤字段为百分数单位（18.2 = 18.2%），展示不再二次 ×100。 */}
			<div className="flex items-center gap-2">
				<Metric variant="strip" label="报告最大回撤" value={`${alpha.maxDrawdown.toFixed(2)}%`} />
				{drawdownConflict && (
					<span
						data-testid="kpi-drawdown-conflict"
						role="status"
						className="rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-1.5 py-0.5 font-data text-xs text-(--status-warn-fg) tabular-nums"
					>
						回撤口径冲突：摘要 {formatPctRaw(drawdownConflict.reportedPct)} ≠ 曲线{" "}
						{formatPctRaw(drawdownConflict.curvePct)}
					</span>
				)}
			</div>
			<Metric variant="strip" label="年化收益" value={`${alpha.annualizedReturn.toFixed(1)}%`} />
			<Metric variant="strip" label="Sortino" value={alpha.sortinoRatio.toFixed(2)} />
			<Metric variant="strip" label="总换手" value={`${alpha.totalTurnover.toFixed(1)}x`} />
			<Metric variant="strip" label="胜率" value={trades ? `${trades.winRate.toFixed(1)}%` : "未评估"} />
		</div>
	);
}
