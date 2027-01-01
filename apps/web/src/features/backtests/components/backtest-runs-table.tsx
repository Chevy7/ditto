import { useMemo } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { StatusBadge } from "@/components/status/status-badge/status-badge";
import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { IdentityText } from "@/components/ui/identity-text";
import {
	backtestDisplayTitle,
	backtestStatusLabel,
	backtestStatusVariant,
	backtestTrackLabel,
	formatDrawdownRatePct,
	formatRunWindow,
	formatSharpe,
	formatSignedRatePct,
	formatTurnoverCost,
} from "../lib/run-display";
import { type BacktestRun, backtestReportNotice } from "../types";

export interface BacktestRunsTableProps {
	readonly rows: readonly BacktestRun[];
	readonly selectedRunId: string | null;
	readonly compareIds: readonly string[];
	readonly compareAtCapacity: boolean;
	readonly status: string;
	readonly search: string;
	readonly onSelectRun: (runId: string) => void;
	readonly onToggleCompare: (runId: string, checked: boolean) => void;
	readonly onDeleteRun: ((runId: string) => void) | undefined;
}

export function BacktestRunsTable({
	rows,
	selectedRunId,
	compareIds,
	compareAtCapacity,
	status,
	search,
	onSelectRun,
	onToggleCompare,
	onDeleteRun,
}: BacktestRunsTableProps) {
	const columns = useMemo<readonly DittoTableColumn<BacktestRun>[]>(
		() => [
			{
				id: "compare",
				header: "对比",
				alwaysVisible: true,
				widthClass: "w-10",
				render: (run) => {
					const inCompare = compareIds.includes(run.runId);
					const reportUnavailable = Boolean(run.reportAvailability && run.reportAvailability !== "ready");
					const disabledReason = reportUnavailable
						? "报告或净值序列不可用，暂不可加入对比"
						: compareAtCapacity && !inCompare
							? "对比已达 8 个 run 上限（8 色 run 色板）；取消一个后再选"
							: undefined;
					return (
						<DittoCheckbox
							ariaLabel={`加入对比 ${run.runId}`}
							checked={inCompare}
							title={disabledReason}
							disabled={(!inCompare && compareAtCapacity) || (!inCompare && reportUnavailable)}
							onClick={(e) => e.stopPropagation()}
							onCheckedChange={(checked) => onToggleCompare(run.runId, checked)}
						/>
					);
				},
			},
			{
				id: "strategy",
				header: "名称",
				alwaysVisible: true,
				sortable: true,
				accessor: (r) => `${backtestDisplayTitle(r)}@${r.strategyVersion}`,
				render: (run) => {
					const isSelected = selectedRunId === run.runId;
					const notice = backtestReportNotice(run);
					return (
						<div className="min-w-0">
							<button
								type="button"
								aria-label={`选择回测 ${run.runId}`}
								aria-pressed={isSelected}
								onClick={() => onSelectRun(run.runId)}
								className="block max-w-44 truncate text-left text-xs font-medium text-(--text-primary) hover:text-(--brand-accent)"
							>
								{backtestDisplayTitle(run)}
							</button>
							<span className="flex max-w-52 flex-wrap items-baseline gap-x-1 whitespace-normal font-data text-xs text-(--text-tertiary)">
								<span className="shrink-0 whitespace-nowrap">
									<IdentityText value={run.runId} />
								</span>
								{notice ? <span>· {notice}</span> : null}
							</span>
						</div>
					);
				},
			},
			{
				id: "version",
				header: "版本",
				alwaysVisible: true,
				widthClass: "w-16",
				sortable: true,
				accessor: (r) => r.strategyVersion,
				render: (run) => (
					<span className="font-data text-xs text-(--text-secondary)">v{run.strategyVersion || "—"}</span>
				),
			},
			{
				id: "status",
				header: "状态",
				alwaysVisible: true,
				sortable: true,
				sortKey: "status",
				render: (run) => (
					<StatusBadge label={backtestStatusLabel(run.status)} variant={backtestStatusVariant(run.status)} size="sm" />
				),
			},
			{
				id: "annualized",
				header: "年化收益",
				numeric: true,
				sortable: true,
				accessor: (r) => r.annualizedReturn ?? Number.NEGATIVE_INFINITY,
				render: (run) => (
					<span
						className={`font-data text-xs tabular-nums ${
							(run.annualizedReturn ?? 0) > 0
								? "text-(--market-up-fg)"
								: (run.annualizedReturn ?? 0) < 0
									? "text-(--market-down-fg)"
									: "text-(--text-secondary)"
						}`}
					>
						{formatSignedRatePct(run.annualizedReturn)}
					</span>
				),
			},
			{
				id: "maxDrawdown",
				header: "最大回撤",
				numeric: true,
				sortable: true,
				accessor: (r) => r.maxDrawdown ?? Number.NEGATIVE_INFINITY,
				render: (run) => (
					<span className="font-data text-xs tabular-nums text-(--market-down-fg)">
						{formatDrawdownRatePct(run.maxDrawdown)}
					</span>
				),
			},
			{
				id: "sharpe",
				header: "夏普",
				numeric: true,
				sortable: true,
				accessor: (r) => r.sharpeRatio ?? Number.NEGATIVE_INFINITY,
				render: (run) => (
					<span className="font-data text-xs tabular-nums text-(--text-primary)">{formatSharpe(run.sharpeRatio)}</span>
				),
			},
			{
				id: "window",
				header: "可比区间",
				render: (run) => (
					<div className="font-data text-xs tabular-nums text-(--text-secondary)">
						<span>{formatRunWindow(run)}</span>
						{run.status === "completed" && (
							<span className="block text-(--text-tertiary)">
								{run.benchmarkReturn === null ? "基准缺价或未配置" : `基准摘要 ${run.benchmarkReturn.toFixed(2)}%`}
							</span>
						)}
					</div>
				),
			},
			{
				id: "track",
				header: "引擎轨",
				render: (run) => <span className="font-data text-xs text-(--text-secondary)">{backtestTrackLabel(run)}</span>,
			},
			{
				id: "cost",
				header: "换手 / 成本",
				numeric: true,
				render: (run) => (
					<span className="font-data text-xs tabular-nums text-(--text-secondary)">{formatTurnoverCost(run)}</span>
				),
			},
			{
				id: "actions",
				header: "操作",
				render: (run) => {
					const st = run.status.toLowerCase();
					if (st !== "failed" && st !== "cancelled") return null;
					return (
						<Button
							type="button"
							size="xs"
							variant="destructive"
							disabled={!onDeleteRun}
							data-testid={`backtest-delete-run-${run.runId}`}
							onClick={(e) => {
								e.stopPropagation();
								onDeleteRun?.(run.runId);
							}}
						>
							删除
						</Button>
					);
				},
			},
		],
		[compareAtCapacity, compareIds, onDeleteRun, onSelectRun, onToggleCompare, selectedRunId],
	);

	return (
		<DittoTable
			tableId="backtest-runs-catalog"
			tableTestId="backtest-runs-table"
			caption="回测绩效对比记录"
			rows={rows}
			columns={columns}
			getRowKey={(r) => r.runId}
			activeRowKey={selectedRunId}
			onActiveRowChange={(r) => onSelectRun(r.runId)}
			getRowAttributes={(r) => ({
				"data-compare-selected": String(compareIds.includes(r.runId)),
			})}
			emptyMessage={status === "active" && !search.trim() ? "没有排队或运行中的回测。" : "当前筛选下没有回测运行。"}
		/>
	);
}
