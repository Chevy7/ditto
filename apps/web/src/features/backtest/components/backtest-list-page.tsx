import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "@/api/errors";
import {
	DittoTable,
	type DittoTableColumn,
	MacroMiniChart,
	MonthlyReturnMatrix,
	StageProgressBar,
} from "@/components/data";
import { PageActionBar } from "@/components/domain/page-action-overlay";
import { StatusBadge } from "@/components/status/status-badge/status-badge";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { CatalogLayout, Panel, PanelBody, PanelHeader, useQueryClockStore } from "@/features/shell";
import { shanghaiTodayIso } from "@/lib/format-market";
import { dateYearsBefore, isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { buildBacktestCompareHref } from "@/lib/recent-research";
import { deleteBacktestRun } from "../api/backtests";
import { type FastScreenResult, fetchClassicBacktestRecipes, runFastScreen } from "../api/dual-speed";
import { useBacktestRuns } from "../hooks";
import { comparisonLifetime, useBacktestComparison } from "../hooks/use-backtest-comparison";
import { MAX_COMPARE_RUNS } from "../lib/multi-run-mapping";
import { type BacktestRun, backtestReportNotice, isBacktestInProgress } from "../types";
import { BacktestCompareOverlay } from "./backtest-overlays";

const compareAction = [{ id: "compare", label: "回测对比" }] as const;

function statusVariant(status: string): "healthy" | "warning" | "critical" | "idle" {
	switch (status.toLowerCase()) {
		case "completed":
			return "healthy";
		case "running":
		case "pending":
			return "warning";
		case "failed":
		case "cancelled":
			return "critical";
		default:
			return "idle";
	}
}

function errorText(error: Error | null): string | null {
	if (!error) return null;
	return error instanceof ApiError
		? `${error.status} ${error.errorCode ?? "BACKTEST_RUNS_ERROR"}: ${error.message}`
		: error.message;
}

function RunSummary({ run }: { readonly run: BacktestRun }) {
	return (
		<div className="flex flex-col gap-(--section-gap)">
			<div className="flex items-start justify-between gap-3">
				<div className="min-w-0">
					<h2 className="break-all font-data text-sm font-semibold text-(--color-foreground)">{run.runId}</h2>
					<p className="mt-1 break-all text-xs text-(--color-foreground-secondary)">
						{run.strategyId} · v{run.strategyVersion || "未报告"}
					</p>
				</div>
				<StatusBadge label={run.status} variant={statusVariant(run.status)} size="sm" />
			</div>
			{backtestReportNotice(run) && <p className="text-xs">{backtestReportNotice(run)}</p>}
			<dl className="grid grid-cols-[6rem_1fr] gap-x-3 gap-y-2 border-y border-(--color-border-subtle) py-3 text-xs">
				<dt className="text-(--color-foreground-secondary)">Progress</dt>
				<dd className="font-data text-(--color-foreground) tabular-nums">{run.progressPct}%</dd>
				<dt className="text-(--color-foreground-secondary)">Current step</dt>
				<dd className="break-all font-data text-(--color-foreground-secondary)">{run.currentStep || "未报告"}</dd>
				<dt className="text-(--color-foreground-secondary)">Days</dt>
				<dd className="font-data text-(--color-foreground-secondary) tabular-nums">
					{run.completedDays} / {run.totalDays || "未报告"}
				</dd>
				<dt className="text-(--color-foreground-secondary)">Benchmark</dt>
				<dd className="font-data text-(--color-foreground-secondary) tabular-nums">
					{run.benchmarkReturn === null ? "未发布" : `${run.benchmarkReturn}%`}
				</dd>
				<dt className="text-(--color-foreground-secondary)">Started</dt>
				<dd className="font-data text-(--color-foreground-secondary)">{run.startedAt || "未报告"}</dd>
				<dt className="text-(--color-foreground-secondary)">Completed</dt>
				<dd className="font-data text-(--color-foreground-secondary)">{run.completedAt || "尚未完成"}</dd>
			</dl>
			{run.errorMessage && (
				<p className="rounded-(--radius-sm) border border-(--color-led-danger) p-3 text-xs text-(--color-led-danger)">
					{run.errorMessage}
				</p>
			)}
			<a
				href={`/research/backtests/${encodeURIComponent(run.runId)}`}
				className="rounded-(--radius-sm) bg-(--action-primary-bg) px-3 py-2 text-center text-xs font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover)"
			>
				打开回测结果
			</a>
		</div>
	);
}

export function BacktestListPage({
	createForm,
	initialStatus = "all",
}: {
	readonly createForm?: ReactNode;
	readonly initialStatus?: "all" | "active";
}) {
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const queryClient = useQueryClient();
	const effectiveAsOf =
		clockMode === "historical" && clockAsOfDate && isValidIsoCalendarDate(clockAsOfDate) ? clockAsOfDate : null;

	const query = useBacktestRuns();
	const recipesQuery = useQuery({
		queryKey: ["backtest", "classic-recipes"],
		queryFn: fetchClassicBacktestRecipes,
		staleTime: 10 * 60_000,
	});
	const runs = query.data ?? [];
	const [search, setSearch] = useState("");
	const [status, setStatus] = useState<string>(initialStatus);
	const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
	const [compareOpen, setCompareOpen] = useState(false);
	const [createOpen, setCreateOpen] = useState(false);
	const [trackMode, setTrackMode] = useState<"track1" | "track2">("track1");

	// Track 1 fast-screen form state
	const [fastExpression, setFastExpression] = useState("ts_slope(etf.close, 20) * ts_r2(etf.close, 20)");
	const [fastFamily, setFastFamily] = useState("etf-slope-r2");
	const [fastAssetClass, setFastAssetClass] = useState<"stock" | "etf">("etf");
	const [fastRebalanceFreq, setFastRebalanceFreq] = useState<"daily" | "weekly" | "monthly">("weekly");
	const [fastPriceMode, setFastPriceMode] = useState<"next_open" | "next_vwap" | "close">("next_open");
	const [fastTopK, setFastTopK] = useState(3);
	const [fastImpactY, setFastImpactY] = useState(0.25);
	const [fastMaxAdv, setFastMaxAdv] = useState(0.05);
	const [fastStartDate, setFastStartDate] = useState("2021-01-01");
	const [fastEndDate, setFastEndDate] = useState(effectiveAsOf ?? shanghaiTodayIso());
	const [fastResult, setFastResult] = useState<FastScreenResult | null>(null);
	const [fastError, setFastError] = useState<string | null>(null);
	const [deleteError, setDeleteError] = useState<string | null>(null);
	const fastAbortRef = useRef<AbortController | null>(null);

	useEffect(() => {
		if (!effectiveAsOf) return;
		if (fastEndDate > effectiveAsOf) setFastEndDate(effectiveAsOf);
		if (fastStartDate > effectiveAsOf) setFastStartDate(dateYearsBefore(effectiveAsOf, 1));
	}, [effectiveAsOf, fastEndDate, fastStartDate]);

	useEffect(() => () => fastAbortRef.current?.abort(), []);

	const fastScreenMutation = useMutation({
		mutationFn: async (override?: {
			readonly expression?: string;
			readonly strategyFamily?: string;
			readonly assetClass?: "stock" | "etf";
			readonly rebalanceFreq?: "daily" | "weekly" | "monthly";
			readonly priceMode?: "next_open" | "next_vwap" | "close";
			readonly topK?: number;
			readonly impactY?: number;
			readonly maxAdvParticipation?: number;
		}) => {
			fastAbortRef.current?.abort();
			const controller = new AbortController();
			fastAbortRef.current = controller;
			setFastError(null);
			const clampedEnd = effectiveAsOf && fastEndDate > effectiveAsOf ? effectiveAsOf : fastEndDate;
			const clampedStart =
				fastStartDate > clampedEnd
					? isValidIsoCalendarDate(clampedEnd)
						? dateYearsBefore(clampedEnd, 1)
						: clampedEnd
					: fastStartDate;
			const data = await runFastScreen(
				{
					expression: (override?.expression ?? fastExpression).trim(),
					strategyFamily: override?.strategyFamily ?? fastFamily,
					assetClass: override?.assetClass ?? fastAssetClass,
					rebalanceFreq: override?.rebalanceFreq ?? fastRebalanceFreq,
					priceMode: override?.priceMode ?? fastPriceMode,
					topK: override?.topK ?? fastTopK,
					impactY: override?.impactY ?? fastImpactY,
					maxAdvParticipation: override?.maxAdvParticipation ?? fastMaxAdv,
					startDate: clampedStart,
					endDate: clampedEnd,
					asOfDate: effectiveAsOf,
				},
				controller.signal,
			);
			return { controller, data };
		},
		onSuccess: ({ controller, data }) => {
			if (fastAbortRef.current !== controller) return;
			setFastResult(data);
		},
		onError: (err) => {
			if (err instanceof DOMException && err.name === "AbortError") return;
			setFastError(err instanceof Error ? err.message : String(err));
		},
	});

	const { runIds: compareIds, error: compareError, setIncluded } = useBacktestComparison();
	const statuses = useMemo(() => [...new Set(runs.map((run) => run.status))].sort(), [runs]);
	const filtered = useMemo(() => {
		const needle = search.trim().toLowerCase();
		return runs.filter(
			(run) =>
				(status === "all" || run.status === status || (status === "active" && isBacktestInProgress(run.status))) &&
				(!needle ||
					run.runId.toLowerCase().includes(needle) ||
					run.strategyId.toLowerCase().includes(needle) ||
					run.status.toLowerCase().includes(needle)),
		);
	}, [runs, search, status]);
	const selected = filtered.find((run) => run.runId === selectedRunId) ?? filtered[0] ?? null;
	const completedCount = runs.filter((run) => run.status === "completed").length;
	const activeCount = runs.filter((run) => isBacktestInProgress(run.status)).length;
	const compareAtCapacity = compareIds.length >= MAX_COMPARE_RUNS;

	const directCompareHref =
		compareIds.length >= 2
			? buildBacktestCompareHref({
					primaryRunId: compareIds[0]!,
					tab: "compare",
					runs: compareIds,
					baseline: compareIds[0]!,
					variant: compareIds[1]!,
				})
			: null;

	const columns = useMemo<readonly DittoTableColumn<BacktestRun>[]>(
		() => [
			{
				id: "compare",
				header: "对比",
				alwaysVisible: true,
				widthClass: "w-10",
				render: (run) => {
					const inCompare = compareIds.includes(run.runId);
					return (
						<input
							type="checkbox"
							aria-label={`加入对比 ${run.runId}`}
							checked={inCompare}
							title={
								compareAtCapacity && !inCompare ? "对比已达 8 个 run 上限（8 色 run 色板）；取消一个后再选" : undefined
							}
							disabled={!inCompare && compareAtCapacity}
							onClick={(e) => e.stopPropagation()}
							onChange={(event) => setIncluded(run.runId, event.currentTarget.checked)}
							className="h-3.5 w-3.5 accent-(--brand-accent)"
						/>
					);
				},
			},
			{
				id: "runId",
				header: "Run",
				alwaysVisible: true,
				sortable: true,
				sortKey: "runId",
				render: (run) => {
					const isSelected = selected?.runId === run.runId;
					return (
						<button
							type="button"
							aria-label={`选择回测 ${run.runId}`}
							aria-pressed={isSelected}
							onClick={() => setSelectedRunId(run.runId)}
							className="max-w-48 truncate text-left font-data font-medium text-(--color-foreground) hover:text-(--brand-accent)"
						>
							{run.runId}
						</button>
					);
				},
			},
			{
				id: "strategy",
				header: "Strategy version",
				sortable: true,
				accessor: (r) => `${r.strategyId}@${r.strategyVersion}`,
				render: (run) => (
					<span className="font-data text-(--color-foreground-secondary)">
						{run.strategyId} · v{run.strategyVersion || "—"}
						{backtestReportNotice(run) && (
							<span className="block truncate text-xs text-(--color-risk-warning-fg)">{backtestReportNotice(run)}</span>
						)}
					</span>
				),
			},
			{
				id: "status",
				header: "Status",
				sortable: true,
				sortKey: "status",
				render: (run) => <StatusBadge label={run.status} variant={statusVariant(run.status)} size="sm" />,
			},
			{
				id: "progress",
				header: "Progress",
				numeric: true,
				sortable: true,
				sortKey: "progressPct",
				render: (run) => (
					<span className="font-data tabular-nums text-(--color-foreground-secondary)">{run.progressPct}%</span>
				),
			},
			{
				id: "started",
				header: "Started",
				sortable: true,
				sortKey: "startedAt",
				render: (run) => (
					<span className="font-data text-xs tabular-nums text-(--color-foreground-secondary)">
						{run.startedAt.slice(0, 10) || "—"}
					</span>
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
							data-testid={`backtest-delete-run-${run.runId}`}
							onClick={(e) => {
								e.stopPropagation();
								setDeleteError(null);
								void deleteBacktestRun(run.runId)
									.then(() => {
										void queryClient.invalidateQueries({ queryKey: ["backtests"] });
									})
									.catch((err: unknown) => {
										setDeleteError(err instanceof Error ? err.message : "删除回测记录失败");
									});
							}}
						>
							删除
						</Button>
					);
				},
			},
		],
		[compareAtCapacity, compareIds, queryClient, selected?.runId, setIncluded],
	);

	return (
		<section aria-label="受控回测目录" className="h-full min-h-0">
			<CatalogLayout
				className="max-[899px]:grid-cols-1 max-[899px]:grid-rows-[auto_1fr] max-[899px]:[grid-template-areas:'toolbar''main']"
				toolbar={
					/* Responsive wrapping prevents 390px viewport clipping on 新建回测 / 极速初筛 */
					<div className="flex min-h-12 flex-wrap items-center gap-2 border-b border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2">
						<div className="min-w-0">
							<p className="text-sm font-medium text-(--color-foreground)">回测与对比台</p>
							<p className="hidden text-xs text-(--color-foreground-secondary) 2xl:block">
								Track 1 极速初筛 · Track 2 写实终验 · 12-03 多运行对比
							</p>
						</div>
						<label className="min-w-40 flex-1 sm:ml-auto sm:max-w-64">
							<span className="sr-only">搜索回测运行</span>
							<input
								type="search"
								aria-label="搜索回测运行"
								value={search}
								onChange={(event) => setSearch(event.currentTarget.value)}
								placeholder="run / strategy / status"
								className="h-8 w-full rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-app) px-3 text-xs focus-visible:outline-2 focus-visible:outline-(--border-focus) focus-visible:outline-offset-2"
							/>
						</label>
						<select
							aria-label="按状态筛选回测"
							value={status}
							onChange={(event) => setStatus(event.currentTarget.value)}
							className="h-8 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-app) px-2 text-xs"
						>
							<option value="all">全部状态</option>
							<option value="active">进行中</option>
							{statuses.map((value) => (
								<option key={value} value={value}>
									{value}
								</option>
							))}
						</select>
						<div className="flex flex-wrap items-center gap-1.5">
							{directCompareHref && (
								<a
									href={directCompareHref}
									data-testid="enter-compare-tab-link"
									className="inline-flex h-8 items-center rounded-(--radius-sm) border border-(--brand-accent) bg-(--color-surface-0) px-2.5 text-xs font-medium text-(--brand-accent) hover:bg-(--color-interaction-hover-subtle-bg)"
								>
									进入对比台 ({compareIds.length}) →
								</a>
							)}
							<PageActionBar ariaLabel="回测目录操作" actions={compareAction} onOpen={() => setCompareOpen(true)} />
							<Button
								size="sm"
								variant="outline"
								data-testid="open-dual-speed-launcher"
								onClick={() => {
									setTrackMode("track1");
									setCreateOpen(true);
								}}
							>
								⚡ 极速初筛
							</Button>
							{createForm ? (
								<Button
									size="sm"
									data-testid="open-create-backtest"
									onClick={() => {
										setTrackMode("track2");
										setCreateOpen(true);
									}}
								>
									新建回测
								</Button>
							) : null}
						</div>
					</div>
				}
				main={
					<div className="flex h-full min-h-0 flex-col gap-(--density-gutter) overflow-y-auto p-(--density-panel-padding)">
						{/* Cold-Start Classic Recipes strip (one-click Track 1 fast-screen) */}
						{(recipesQuery.data ?? []).length > 0 && (
							<section
								aria-label="内置经典配方"
								data-testid="backtest-classic-recipes"
								className="flex flex-wrap items-center gap-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) px-3 py-2 text-xs"
							>
								<span className="font-semibold text-(--color-foreground)">内置经典配方（⚡ Track 1）：</span>
								{(recipesQuery.data ?? []).map((recipe) => (
									<button
										key={recipe.recipeId}
										type="button"
										data-testid={`backtest-recipe-${recipe.recipeId}`}
										onClick={() => {
											setFastExpression(recipe.expression);
											setFastFamily(recipe.recipeId);
											setFastAssetClass(recipe.assetClass);
											setFastRebalanceFreq(recipe.rebalanceFreq);
											setFastPriceMode(recipe.priceMode);
											setFastTopK(recipe.topK);
											setFastImpactY(recipe.impactY);
											setFastMaxAdv(recipe.maxAdvParticipation);
											fastScreenMutation.mutate({
												expression: recipe.expression,
												strategyFamily: recipe.recipeId,
												assetClass: recipe.assetClass,
												rebalanceFreq: recipe.rebalanceFreq,
												priceMode: recipe.priceMode,
												topK: recipe.topK,
												impactY: recipe.impactY,
												maxAdvParticipation: recipe.maxAdvParticipation,
											});
										}}
										title={recipe.description}
										className="rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-0) px-2 py-0.5 text-xs text-(--color-foreground) hover:border-(--brand-accent) hover:text-(--brand-accent)"
									>
										{recipe.title}
									</button>
								))}
							</section>
						)}

						{fastScreenMutation.isPending && (
							<StageProgressBar
								title="⚡ Track 1 向量化极速初筛运行中"
								currentStage="simulating_days"
								progressPct={60}
								cancellable
								onCancel={() => fastAbortRef.current?.abort()}
								testId="track1-progress-bar"
							/>
						)}

						{fastError && (
							<p
								role="alert"
								className="rounded-(--radius-sm) border border-(--color-risk-critical-fg) p-2.5 text-xs text-(--color-risk-critical-fg)"
							>
								Track 1 初筛失败：{fastError}
							</p>
						)}

						{deleteError && (
							<p
								role="alert"
								data-testid="backtest-delete-error"
								className="rounded-(--radius-sm) border border-(--color-risk-critical-fg) p-2.5 text-xs text-(--color-risk-critical-fg)"
							>
								删除回测失败：{deleteError}
							</p>
						)}

						{fastResult && (
							<section
								aria-label="Track 1 极速初筛结果"
								data-testid="track1-fast-screen-result"
								className="space-y-3 rounded-(--radius-md) border border-(--brand-accent) bg-(--color-surface-1) p-3 text-xs"
							>
								<div className="flex flex-wrap items-center justify-between gap-2">
									<div className="flex flex-wrap items-center gap-3">
										<h3 className="font-semibold text-(--color-foreground)">
											⚡ Track 1 初筛结果 · {fastResult.strategyFamily}
										</h3>
										<span className="font-data text-(--color-foreground-secondary) tabular-nums">
											耗时 {(fastResult.elapsedMs / 1000).toFixed(2)}s · 累计试验 {fastResult.trialCount} 次 · DSR{" "}
											{(fastResult.dsr.deflatedSharpeProb * 100).toFixed(1)}%
										</span>
									</div>
									<Button type="button" size="xs" variant="outline" onClick={() => setFastResult(null)}>
										关闭初筛预览
									</Button>
								</div>
								<dl className="grid grid-cols-2 gap-2 font-data tabular-nums sm:grid-cols-3 lg:grid-cols-6">
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="text-(--color-foreground-secondary)">年化收益</dt>
										<dd className="mt-0.5 text-sm font-semibold">{fastResult.annualReturnPct.toFixed(2)}%</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="text-(--color-foreground-secondary)">Sharpe</dt>
										<dd className="mt-0.5 text-sm font-semibold">{fastResult.sharpe.toFixed(2)}</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="text-(--color-foreground-secondary)">最大回撤</dt>
										<dd className="mt-0.5 text-sm font-semibold">{fastResult.maxDrawdownPct.toFixed(2)}%</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="text-(--color-foreground-secondary)">Calmar</dt>
										<dd className="mt-0.5 text-sm font-semibold">{fastResult.calmar.toFixed(2)}</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="text-(--color-foreground-secondary)">费滑拖累</dt>
										<dd className="mt-0.5 text-sm font-semibold">{fastResult.costDragPct.toFixed(2)}%</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="text-(--color-foreground-secondary)">ADV截断/拒单</dt>
										<dd className="mt-0.5 text-sm font-semibold">
											{fastResult.advCappedOrders} / {fastResult.blockedOrders}
										</dd>
									</div>
								</dl>
								{fastResult.navSeries.length > 0 && (
									<MacroMiniChart
										title={`Track 1 净值曲线 (${fastResult.strategyFamily})`}
										ariaLabel="Track 1 极速初筛净值曲线"
										dates={fastResult.navSeries.map((p) => p.tradeDate)}
										height={160}
										series={[
											{
												id: "fast-nav",
												label: fastResult.strategyFamily,
												values: fastResult.navSeries.map((p) => p.nav),
												color: "var(--chart-run-1)",
												lineStyle: "solid",
											},
										]}
									/>
								)}
								{fastResult.tearsheet.monthlyReturns.length > 0 && (
									<MonthlyReturnMatrix rows={fastResult.tearsheet.monthlyReturns} testId="track1-monthly-returns" />
								)}
							</section>
						)}

						<Panel className="min-h-0 flex-1">
							<PanelHeader
								title="Backtest Runs"
								count={filtered.length}
								actions={
									<span
										className="font-data text-xs text-(--color-foreground-secondary)"
										data-testid="compare-selection-count"
									>
										{compareIds.length}/{MAX_COMPARE_RUNS} 对比 · {completedCount} 已完成 · {activeCount} 进行中
									</span>
								}
							/>
							<PanelBody className="space-y-2 p-3">
								<p className="text-xs text-(--color-foreground-secondary)">{comparisonLifetime}</p>
								{compareError && (
									<p role="alert" className="text-xs text-(--color-led-danger)">
										{compareError}
									</p>
								)}
								{query.error ? (
									<div className="flex flex-col items-start gap-2 p-2 text-xs text-(--color-led-danger)">
										<p role="alert">{errorText(query.error)}</p>
										<Button size="sm" variant="outline" onClick={() => void query.refetch()}>
											重试回测目录
										</Button>
									</div>
								) : query.isLoading && runs.length === 0 ? (
									<p className="p-2 text-xs text-(--color-foreground-secondary)">正在加载回测运行…</p>
								) : (
									<DittoTable
										tableId="backtest-runs-catalog"
										tableTestId="backtest-runs-table"
										caption="回测运行目录"
										rows={filtered}
										columns={columns}
										getRowKey={(r) => r.runId}
										activeRowKey={selected?.runId ?? null}
										onActiveRowChange={(r) => setSelectedRunId(r.runId)}
										getRowAttributes={(r) => ({
											"data-compare-selected": String(compareIds.includes(r.runId)),
										})}
										emptyMessage={
											status === "active" && !search.trim() ? "没有排队或运行中的回测。" : "当前筛选下没有回测运行。"
										}
									/>
								)}
							</PanelBody>
						</Panel>
					</div>
				}
				detail={
					<aside
						aria-label="回测运行详情"
						className="h-full border-l border-(--color-border-subtle) bg-(--color-surface-1) max-[899px]:hidden"
					>
						<div className="flex h-10 items-center justify-between border-b border-(--color-border-subtle) px-4">
							<p className="text-xs font-medium text-(--color-foreground)">Run Detail</p>
						</div>
						<div className="h-[calc(100%-2.5rem)] overflow-y-auto p-(--density-panel-padding)">
							{selected ? (
								<RunSummary run={selected} />
							) : (
								<p className="text-xs text-(--color-foreground-secondary)">选择运行以查看精确状态。</p>
							)}
						</div>
					</aside>
				}
			/>
			<BacktestCompareOverlay open={compareOpen} onClose={() => setCompareOpen(false)} />
			<Sheet open={createOpen} onOpenChange={setCreateOpen}>
				<SheetContent className="w-full max-w-xl overflow-y-auto p-5">
					<SheetHeader>
						<SheetTitle>双速回测发射台</SheetTitle>
						<SheetDescription>
							切换 Track 1 向量化极速初筛（&lt;3s）或 Track 2 写实事件终验（平方根冲击 + ADV 上限）。
						</SheetDescription>
					</SheetHeader>

					<div
						role="tablist"
						aria-label="双速回测轨道切换"
						className="mt-3 flex gap-2 border-b border-(--color-border-subtle) pb-2"
					>
						<Button
							type="button"
							role="tab"
							aria-selected={trackMode === "track1"}
							size="xs"
							variant={trackMode === "track1" ? "default" : "outline"}
							data-testid="launcher-tab-track1"
							onClick={() => setTrackMode("track1")}
						>
							⚡ Track 1 极速初筛
						</Button>
						{createForm && (
							<Button
								type="button"
								role="tab"
								aria-selected={trackMode === "track2"}
								size="xs"
								variant={trackMode === "track2" ? "default" : "outline"}
								data-testid="launcher-tab-track2"
								onClick={() => setTrackMode("track2")}
							>
								🎯 Track 2 写实终验
							</Button>
						)}
					</div>

					{trackMode === "track1" ? (
						<form
							className="mt-4 space-y-3 text-xs"
							onSubmit={(e) => {
								e.preventDefault();
								fastScreenMutation.mutate(undefined, { onSuccess: () => setCreateOpen(false) });
							}}
						>
							<label className="block space-y-1">
								<span className="text-(--color-foreground-secondary)">信号表达式</span>
								<textarea
									rows={2}
									value={fastExpression}
									onChange={(e) => setFastExpression(e.target.value)}
									className="w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) p-2 font-mono text-xs"
								/>
							</label>
							<div className="grid grid-cols-2 gap-2">
								<label className="space-y-1">
									<span className="text-(--color-foreground-secondary)">起始日</span>
									<input
										type="date"
										value={fastStartDate}
										onChange={(e) => setFastStartDate(e.target.value)}
										className="h-8 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data"
									/>
								</label>
								<label className="space-y-1">
									<span className="text-(--color-foreground-secondary)">截止日</span>
									<input
										type="date"
										value={fastEndDate}
										max={effectiveAsOf ?? undefined}
										onChange={(e) => setFastEndDate(e.target.value)}
										className="h-8 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data"
									/>
								</label>
								<label className="space-y-1">
									<span className="text-(--color-foreground-secondary)">执行价模式</span>
									<select
										value={fastPriceMode}
										onChange={(e) => setFastPriceMode(e.target.value as "next_open" | "next_vwap" | "close")}
										className="h-8 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2"
									>
										<option value="next_open">次日开盘 (next_open)</option>
										<option value="next_vwap">次日均价 (next_vwap)</option>
										<option value="close">当日收盘 (close)</option>
									</select>
								</label>
								<label className="space-y-1">
									<span className="text-(--color-foreground-secondary)">调仓 / 资产</span>
									<div className="flex gap-1">
										<select
											value={fastAssetClass}
											onChange={(e) => setFastAssetClass(e.target.value as "stock" | "etf")}
											className="h-8 flex-1 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2"
										>
											<option value="etf">ETF</option>
											<option value="stock">A 股</option>
										</select>
										<select
											value={fastRebalanceFreq}
											onChange={(e) => setFastRebalanceFreq(e.target.value as "daily" | "weekly" | "monthly")}
											className="h-8 flex-1 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2"
										>
											<option value="daily">日频</option>
											<option value="weekly">周频</option>
											<option value="monthly">月频</option>
										</select>
									</div>
								</label>
								<label className="space-y-1">
									<span className="text-(--color-foreground-secondary)">平方根冲击系数 Y</span>
									<input
										type="number"
										step="0.05"
										min="0"
										value={fastImpactY}
										onChange={(e) => setFastImpactY(Number(e.target.value) || 0)}
										className="h-8 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data tabular-nums"
									/>
								</label>
								<label className="space-y-1">
									<span className="text-(--color-foreground-secondary)">单日最大 ADV 参与率</span>
									<input
										type="number"
										step="0.01"
										min="0"
										max="1"
										value={fastMaxAdv}
										onChange={(e) => setFastMaxAdv(Number(e.target.value) || 0)}
										className="h-8 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data tabular-nums"
									/>
								</label>
							</div>
							{fastError && (
								<p
									role="alert"
									className="rounded-(--radius-sm) border border-(--color-risk-critical-fg) p-2 text-xs text-(--color-risk-critical-fg)"
								>
									Track 1 初筛失败：{fastError}
								</p>
							)}
							<div className="flex items-center gap-2 pt-2">
								<Button type="submit" size="sm" disabled={fastScreenMutation.isPending} data-testid="track1-submit-btn">
									{fastScreenMutation.isPending ? "向量化求解中…" : "运行 Track 1 极速初筛"}
								</Button>
								{fastScreenMutation.isPending && (
									<Button type="button" size="sm" variant="outline" onClick={() => fastAbortRef.current?.abort()}>
										立即取消
									</Button>
								)}
							</div>
						</form>
					) : createOpen ? (
						createForm
					) : null}
				</SheetContent>
			</Sheet>
		</section>
	);
}
