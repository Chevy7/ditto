import { Link, useRouter } from "@tanstack/react-router";
import { useMemo } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { buildBacktestCompareHref } from "@/lib/recent-research";
import { useReportClock } from "../hooks/use-report-comparison";
import {
	CALIBER_AXES,
	CALIBER_AXIS_LABELS,
	type CaliberAxis,
	type CaliberFacts,
	type ComparabilityExcluded,
	commonWindowBasis,
} from "../lib/comparability";
import type { MultiRunMetricsRow } from "../lib/multi-run-mapping";
import { archivedBenchmarkLabel } from "../lib/nav-chart-mapping";
import type { BacktestReport, BacktestRun } from "../types";
import { BacktestRunCoverage } from "./backtest-run-coverage";

export function CaliberTable({
	facts,
	members,
	excluded,
	unverifiedAxes,
	reports,
}: {
	readonly facts: readonly CaliberFacts[];
	readonly members: readonly string[];
	readonly excluded: readonly ComparabilityExcluded[];
	readonly unverifiedAxes: readonly CaliberAxis[];
	readonly reports: ReadonlyMap<string, BacktestReport | undefined>;
}) {
	const conclusionByRun = useMemo(() => new Map(excluded.map((item) => [item.runId, item.reasons])), [excluded]);
	const columns = useMemo<readonly DittoTableColumn<CaliberFacts>[]>(
		() => [
			{
				id: "runId",
				header: "运行",
				alwaysVisible: true,
				render: (fact) => <span className="font-data text-(--text-primary)">{fact.runId}</span>,
			},
			...CALIBER_AXES.map<DittoTableColumn<CaliberFacts>>((axis) => ({
				id: axis,
				header: CALIBER_AXIS_LABELS[axis],
				render: (fact) => (
					<span
						className="font-data text-(--text-secondary)"
						title={fact.values[axis] === null ? "该 run 的报告未记录此轴" : (fact.values[axis] ?? undefined)}
					>
						{fact.values[axis] ?? "未记录"}
					</span>
				),
			})),
			{
				id: "conclusion",
				header: "结论",
				alwaysVisible: true,
				render: (fact) => {
					const reasons = conclusionByRun.get(fact.runId);
					return <span>{reasons ? `未并入叠加：${reasons.join("；")}` : "并入叠加"}</span>;
				},
			},
			{
				id: "windowEvidence",
				header: "窗口证据",
				render: (fact) => <BacktestRunCoverage compact report={reports.get(fact.runId)} />,
			},
		],
		[conclusionByRun, reports],
	);

	return (
		<div className="min-w-0 space-y-2">
			<DittoTable
				tableId="multi-run-caliber"
				tableTestId="multi-run-caliber"
				tableAriaLabel="比较口径核对"
				caption="比较口径核对"
				rows={facts}
				columns={columns}
				getRowKey={(fact) => fact.runId}
				getRowAttributes={(fact) => {
					const reasons = conclusionByRun.get(fact.runId);
					const comparable = members.includes(fact.runId);
					const conclusion = reasons ? `未并入叠加：${reasons.join("；")}` : "并入叠加";
					return {
						"data-run-id": fact.runId,
						"data-caliber-comparable": String(comparable),
						"data-caliber-conclusion": conclusion,
					};
				}}
				emptyMessage="暂无口径核对记录。"
			/>
			<p data-testid="multi-run-caliber-disclosure" className="text-xs text-(--text-secondary)">
				{unverifiedAxes.length > 0
					? `未核对轴（成员双方均未记录，不阻断合并但不构成核对）：${unverifiedAxes
							.map((axis) => CALIBER_AXIS_LABELS[axis])
							.join("、")}。`
					: "各口径轴均已按各 run 已发布 report 核对。"}
			</p>
		</div>
	);
}

export interface BacktestCompareMetricsTableProps {
	readonly runs: readonly BacktestRun[];
	readonly rows: readonly MultiRunMetricsRow[];
	readonly reports: ReadonlyMap<
		string,
		{ readonly report: BacktestReport | undefined; readonly pending: boolean; readonly failed: boolean }
	>;
	readonly selectedBaselineId: string | null;
	readonly selectedVariantId: string | null;
	readonly sessionComparison?: boolean;
	readonly commonStart: string;
	readonly commonEnd: string;
	readonly pinnedDate: string | null;
}

export function BacktestCompareMetricsTable({
	runs,
	rows,
	reports,
	selectedBaselineId,
	selectedVariantId,
	sessionComparison,
	commonStart,
	commonEnd,
	pinnedDate,
}: BacktestCompareMetricsTableProps) {
	const clock = useReportClock();
	const router = useRouter({ warn: false });
	const metricsColumns = useMemo<readonly DittoTableColumn<MultiRunMetricsRow>[]>(
		() => [
			{
				id: "runId",
				header: "运行",
				alwaysVisible: true,
				sortable: true,
				sortKey: "runId",
				render: (r) => {
					const ids = clock ? [] : runs.map((item) => item.runId);
					const search = {
						tab: "overview" as const,
						...(!clock && {
							...(sessionComparison && { comparison: "session" as const }),
							...(selectedBaselineId && { baseline: selectedBaselineId }),
							...(selectedVariantId && { variant: selectedVariantId }),
							...(isValidIsoCalendarDate(commonStart) && { from: commonStart }),
							...(isValidIsoCalendarDate(commonEnd) && { to: commonEnd }),
							...(pinnedDate && isValidIsoCalendarDate(pinnedDate) && { pinnedDate }),
						}),
					};
					const className =
						"font-data text-(--text-primary) underline-offset-2 hover:text-(--brand-accent) hover:underline";
					return router ? (
						<Link
							to="/research/backtests/$id"
							params={{ id: r.runId }}
							search={ids.length ? { ...search, runs: ids.join(",") } : search}
							className={className}
						>
							{r.runId}
						</Link>
					) : (
						<a href={buildBacktestCompareHref({ ...search, primaryRunId: r.runId, runs: ids })} className={className}>
							{r.runId}
						</a>
					);
				},
			},
			{
				id: "period",
				header: "回测区间",
				render: (r) => <span className="font-data text-(--text-secondary)">{r.period}</span>,
			},
			{
				id: "benchmark",
				header: "对照基准",
				render: (r) => (
					<span className="text-(--text-secondary)">
						{archivedBenchmarkLabel(reports.get(r.runId)?.report) ?? "未记录"}
					</span>
				),
			},
			{
				id: "initialCash",
				header: "初始资金",
				numeric: true,
				render: (r) => <span className="font-data tabular-nums text-(--text-secondary)">{r.initialCash}</span>,
			},
			{
				id: "finalNav",
				header: "期末净值",
				numeric: true,
				render: (r) => <span className="font-data tabular-nums text-(--text-secondary)">{r.finalNav}</span>,
			},
			{
				id: "annualizedReturn",
				header: "年化收益",
				numeric: true,
				alwaysVisible: true,
				render: (r) => <span className="font-data tabular-nums text-(--text-primary)">{r.annualizedReturn}</span>,
			},
			{
				id: "maxDrawdown",
				header: "最大回撤",
				numeric: true,
				render: (r) => <span className="font-data tabular-nums text-(--text-secondary)">{r.maxDrawdown}</span>,
			},
			{
				id: "sharpe",
				header: "夏普比率",
				numeric: true,
				render: (r) => <span className="font-data tabular-nums text-(--text-secondary)">{r.sharpe}</span>,
			},
		],
		[
			clock,
			commonEnd,
			commonStart,
			selectedBaselineId,
			selectedVariantId,
			pinnedDate,
			reports,
			runs,
			router,
			sessionComparison,
		],
	);

	return (
		<DittoTable
			tableId="multi-run-metrics"
			tableTestId="multi-run-metrics"
			caption="多运行关键绩效指标对比"
			rows={rows}
			columns={metricsColumns}
			getRowKey={(row) => row.runId}
			getRowAttributes={(row) => ({
				"data-run-id": row.runId,
				"data-report-published": String(row.reportPublished),
			})}
			emptyMessage="暂无可展示指标。"
		/>
	);
}

export interface BacktestCompareCommonWindowProps {
	readonly commonStart: string;
	readonly commonEnd: string;
	readonly onCommonStartChange: (value: string) => void;
	readonly onCommonEndChange: (value: string) => void;
	readonly commonRequested: boolean;
	readonly exportPending: boolean;
	readonly commonWindow: {
		readonly start: string;
		readonly end: string;
		readonly sessions: number;
		readonly rows: readonly { readonly runId: string; readonly returnLabel: string; readonly openingNav: number }[];
	} | null;
	readonly commonWindowUnavailable: string | null;
}

export function BacktestCompareCommonWindow({
	commonStart,
	commonEnd,
	onCommonStartChange,
	onCommonEndChange,
	commonRequested,
	exportPending,
	commonWindow,
	commonWindowUnavailable,
}: BacktestCompareCommonWindowProps) {
	return (
		<section aria-label="共同区间收益" className="space-y-2 border-t border-(--border-subtle) pt-2 text-xs">
			<div className="flex flex-wrap items-center gap-3">
				<h3 className="font-medium text-(--text-primary)">共同区间收益</h3>
				<div className="flex items-center gap-1.5">
					<span className="text-(--text-secondary)">开始</span>
					<DittoDateInput ariaLabel="开始" value={commonStart} onChange={onCommonStartChange} />
				</div>
				<div className="flex items-center gap-1.5">
					<span className="text-(--text-secondary)">结束</span>
					<DittoDateInput ariaLabel="结束" value={commonEnd} onChange={onCommonEndChange} />
				</div>
			</div>
			<p className="text-(--text-secondary)">{commonWindowBasis}</p>
			{commonWindow ? (
				<div aria-live="polite">
					<p>
						{commonWindow.start} 至 {commonWindow.end} · {commonWindow.sessions} 个交易日
					</p>
					<ul className="flex flex-wrap gap-x-4 gap-y-1 font-data">
						{commonWindow.rows.map((row) => (
							<li key={row.runId}>
								{row.runId} · {row.returnLabel} · 期初净值 {row.openingNav}
							</li>
						))}
					</ul>
				</div>
			) : commonRequested ? (
				<p role="status">{exportPending ? "正在核对共同区间" : commonWindowUnavailable}</p>
			) : null}
		</section>
	);
}
