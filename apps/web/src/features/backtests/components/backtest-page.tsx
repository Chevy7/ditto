import { useMutation, useQueries, useQueryClient } from "@tanstack/react-query";
import { defaultParseSearch, Link, useParams, useRouter } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import { StageProgressBar } from "@/components/data";
import { PageActionBar } from "@/components/domain/page-action-overlay";
import { StatusBadge } from "@/components/status/status-badge/status-badge";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { PrivateResearchNotesPanel } from "@/entities/query-clock";
import { ObjectHubLayout, ShellHeaderExtension, useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import {
	type BacktestDetailTab,
	type BacktestRouteSearch,
	isBacktestDetailTab,
	markIndependentCompareTab,
	parseBacktestRouteSearch,
} from "@/lib/recent-research";
import { cancelBacktestRun, fetchBacktestReport, fetchBacktestRequest } from "../api/backtests";
import { backtestKeys, useBacktestReport, useBacktestRun } from "../hooks";
import { useReportClock, useReportComparison } from "../hooks/use-report-comparison";
import { archivedBenchmarkLabel } from "../lib/nav-chart-mapping";
import {
	backtestDisplayTitle,
	backtestStatusLabel,
	backtestStatusVariant,
	formatRunTime,
	runOutcome,
	runProgress,
} from "../lib/run-display";
import { backtestRunDetailQueryOptions } from "../queries/backtest-queries";

import { type BacktestRun, type BacktestTradeRecord, isBacktestInProgress, legacyBacktestUsage } from "../types";
import { BacktestAuditView } from "./backtest-audit-view";
import { BacktestCorporateActions } from "./backtest-corporate-actions";
import { BacktestDividends } from "./backtest-dividends";
import { BacktestFeeStatementView } from "./backtest-fee-statement";
import { BacktestJudgmentSection } from "./backtest-judgment-section";
import { BacktestKpiStrip } from "./backtest-kpi-strip";
import type { BacktestCompareContextState } from "./backtest-multi-run-compare";
import { type BacktestOverlayId, BacktestOverlays, backtestActions } from "./backtest-overlays";
import { BacktestOverview } from "./backtest-overview";
import { BacktestRequestPanel } from "./backtest-request-panel";
import { BacktestReturnsView } from "./backtest-returns-view";
import { BacktestRunCoverage } from "./backtest-run-coverage";
import { BacktestTrades } from "./backtest-trades";
import { BacktestUsage } from "./backtest-usage";
import { BacktestYearlyTable } from "./backtest-yearly-table";

const LazyBacktestMultiRunCompare = lazy(() =>
	import("./backtest-multi-run-compare").then((module) => ({ default: module.BacktestMultiRunCompare })),
);
const LazyBacktestParameterSweep = lazy(() =>
	import("./backtest-parameter-sweep").then((module) => ({ default: module.BacktestParameterSweep })),
);
const LazyBacktestRobustnessPanel = lazy(() =>
	import("./backtest-robustness-panel").then((module) => ({ default: module.BacktestRobustnessPanel })),
);

export interface BacktestPageProps {
	readonly routeSearch?: BacktestRouteSearch;
	readonly onTabChange?: (tab: BacktestDetailTab) => void;
	readonly onOpenTradeQuickChart?: (trade: BacktestTradeRecord) => void;
}

function CatalogLink({ active = false }: { readonly active?: boolean }) {
	const router = useRouter({ warn: false });
	const label = active ? "进行中的回测" : "回测目录";
	const className = "shrink-0 font-medium text-(--brand-accent) underline";
	return router ? (
		<Link to="/research/backtests" search={active ? { status: "active" } : {}} className={className}>
			{label}
		</Link>
	) : (
		<a href={active ? "/research/backtests?status=active" : "/research/backtests"} className={className}>
			{label}
		</a>
	);
}

function WorkbenchPanel({
	children,
	description,
	title,
}: {
	readonly children: ReactNode;
	readonly description: string;
	readonly title: string;
}) {
	return (
		<section className="mx-auto flex w-full max-w-[1560px] flex-col gap-(--density-gutter) p-(--density-panel-padding)">
			<header className="flex flex-wrap items-baseline justify-between gap-2 border-b border-(--color-border-subtle) pb-1.5">
				<h2 className="text-sm font-semibold text-(--color-foreground)">{title}</h2>
				<p className="text-xs text-(--color-foreground-secondary)">{description}</p>
			</header>
			{children}
		</section>
	);
}

function rebalanceLabel(frequency: string): string {
	switch (frequency) {
		case "daily":
			return "日频";
		case "weekly":
			return "周频";
		case "monthly":
			return "月频";
		default:
			return frequency;
	}
}

function RunIdentity({ runId }: { readonly runId: string }) {
	const [status, setStatus] = useState<"idle" | "copying" | "copied" | "failed">("idle");

	async function copy() {
		setStatus("copying");
		try {
			await navigator.clipboard.writeText(runId);
			setStatus("copied");
		} catch {
			setStatus("failed");
		}
	}

	return (
		<div className="rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-3 py-2">
			<div className="flex items-center justify-between gap-2">
				{status === "failed" ? (
					<input
						aria-label="完整运行 ID"
						readOnly
						value={runId}
						onFocus={(event) => event.currentTarget.select()}
						className="min-w-0 flex-1 font-mono text-(--color-foreground)"
					/>
				) : (
					<code className="select-all break-all font-mono text-(--color-foreground)">{runId}</code>
				)}
				<Button type="button" size="xs" variant="outline" disabled={status === "copying"} onClick={copy}>
					复制 ID
				</Button>
			</div>
			<span role="status">
				{status === "copied" && "已复制"}
				{status === "failed" && "复制失败，请选中完整 ID 后手动复制"}
			</span>
		</div>
	);
}

export function BacktestPage(props: BacktestPageProps = {}) {
	const clock = useReportClock();
	return <ReportWorkspace key={clock ?? "live"} {...props} clock={clock} />;
}
function ReportWorkspace({
	routeSearch: propRouteSearch,
	onTabChange,
	onOpenTradeQuickChart,
	clock,
}: BacktestPageProps & { clock: string | null }) {
	const { id } = useParams({ strict: false }) as { id?: string };
	const urlSearch = useMemo<BacktestRouteSearch>(() => {
		if (propRouteSearch) return propRouteSearch;
		if (typeof window === "undefined" || !window.location.search) return {};
		return parseBacktestRouteSearch(defaultParseSearch(window.location.search));
	}, [propRouteSearch]);
	// A standalone cursor describes a report. A live comparison URL belongs to the live workspace.
	const routeSearch: BacktestRouteSearch =
		clock &&
		(urlSearch.comparison || urlSearch.runs || urlSearch.invalidRuns || urlSearch.baseline || urlSearch.variant)
			? { tab: urlSearch.tab ?? "overview" }
			: urlSearch;
	const queryClient = useQueryClient();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const isHistoricalMode = clockMode === "historical";
	const [notesOpen, setNotesOpen] = useState(false);
	const runId = id ?? "";
	const runQuery = useBacktestRun(runId, "follow");
	const isIndependentTab = routeSearch.compareTab === "1";
	// Mark session isolation synchronously before child effects mount so ?compareTab=1 never overwrites primary Today snapshot.
	if (isIndependentTab) {
		markIndependentCompareTab(true);
	}
	const hasReport =
		runQuery.data?.reportState === "available" ||
		runQuery.data?.reportState === "no_trades" ||
		(runQuery.data?.status === "completed" && runQuery.data.reportState !== "missing");
	const reportQuery = useBacktestReport(hasReport ? runId : "");
	const {
		runIds: sessionCompareIds,
		pair,
		pinnedDate: sessionDate,
		interval,
		selectPair,
		error: compareError,
		setIncluded,
	} = useReportComparison();

	const urlCompareIds = useMemo(() => {
		const raw = routeSearch.runs;
		if (!raw) return [];
		return raw
			.split(",")
			.map((s) => s.trim())
			.filter(Boolean);
	}, [routeSearch.runs]);

	// Catalog URLs can outlive a removal or change of direction in this tab.
	const sessionComparison =
		!isIndependentTab &&
		!routeSearch.invalidRuns &&
		!routeSearch.judgmentId &&
		!routeSearch.evidenceId &&
		(routeSearch.comparison === "session" || (!routeSearch.runs && !routeSearch.baseline && !routeSearch.variant));
	const catalogComparison = sessionComparison && routeSearch.comparison === "session";
	const activeCompareIds = useMemo(() => {
		if (!sessionComparison) return urlCompareIds;
		if (sessionCompareIds.length || catalogComparison) return sessionCompareIds;
		return runId ? [runId] : [];
	}, [catalogComparison, runId, sessionCompareIds, sessionComparison, urlCompareIds]);

	const baselineId = (sessionComparison ? pair?.[0] : routeSearch.baseline) ?? null;
	const variantId = (sessionComparison ? pair?.[1] : routeSearch.variant) ?? null;
	const comparisonDate = sessionComparison ? sessionDate : (routeSearch.pinnedDate ?? null);
	const comparisonInterval = sessionComparison ? interval : routeSearch;
	const [compareNotice, setCompareNotice] = useState("");
	const [localTab, setLocalTab] = useState<BacktestDetailTab>(() => routeSearch.tab ?? "overview");
	const tab = onTabChange ? (routeSearch.tab ?? "overview") : localTab;
	const setTab = onTabChange ?? setLocalTab;
	function openTab(value: string) {
		if (isBacktestDetailTab(value)) setTab(value);
	}
	const [activeOverlay, setActiveOverlay] = useState<BacktestOverlayId | null>(null);
	const [caliberOpen, setCaliberOpen] = useState(false);
	const [compareCtx, setCompareCtx] = useState<BacktestCompareContextState>({
		selectionBlocked: true,
		baselineRunId: baselineId,
		variantRunId: variantId,
		fromDate: comparisonInterval?.from ?? "",
		toDate: comparisonInterval?.to ?? "",
		pinnedDate: comparisonDate,
	});
	// A standalone report can have its own cursor. A stale catalog link cannot
	// attach the current pair's cursor to a report outside that pair.
	const reportCursor = routeSearch.comparison ? (pair?.includes(runId) ? sessionDate : null) : routeSearch.pinnedDate;
	const cursorDate = sessionComparison ? (tab === "compare" ? sessionDate : reportCursor) : compareCtx.pinnedDate;

	// Keep active tab synced when navigating via Today 一键续研 or Judgment reopen
	useEffect(() => {
		if (!onTabChange && routeSearch.tab) setLocalTab(routeSearch.tab);
	}, [routeSearch.tab, onTabChange]);

	const compareRunQueries = useQueries({
		queries: activeCompareIds.map((targetId) =>
			backtestRunDetailQueryOptions(targetId, { enabled: tab === "compare" && targetId !== runId }),
		),
	});
	const compareRuns = compareRunQueries.flatMap((q): BacktestRun[] => (q.data && !q.isError ? [q.data] : []));
	const failedCompareRunIds = activeCompareIds.filter((_, idx) => compareRunQueries[idx]?.isError);

	const exportMutation = useMutation({ mutationFn: exportReport });
	const cancelMutation = useMutation({
		mutationFn: cancelBacktestRun,
		retry: false,
		onSettled: async (_result, _error, target) => {
			// A lost receipt or 409 may mean publication won. Replace any old
			// in-flight read before inspecting the durable winner.
			const exact = { queryKey: backtestKeys.run(target), exact: true };
			await queryClient.cancelQueries(exact);
			await Promise.all([
				queryClient.invalidateQueries(exact),
				queryClient.invalidateQueries({ queryKey: backtestKeys.runs() }),
			]);
		},
	});
	const cancelledHere = cancelMutation.variables === runId;
	const cancellationUnknown = cancelledHere && cancelMutation.isError;

	if (runQuery.isLoading) {
		return (
			<section
				aria-label="回测结果工作台"
				className="h-full min-h-0 p-(--density-panel-padding) text-sm text-(--color-foreground-secondary)"
			>
				正在加载回测运行…
			</section>
		);
	}

	if (runQuery.error || !runQuery.data) {
		const error = runQuery.error;
		const message = error ? describeApiError(error) : "回测运行不存在";
		const last = runQuery.data;
		const lastProgress = last ? runProgress(last) : null;
		return (
			<section
				aria-label="回测结果工作台"
				className="flex h-full min-h-0 items-center justify-center p-(--density-panel-padding)"
			>
				<div className="flex w-full max-w-xl flex-col gap-2 rounded-(--radius-md) border border-(--color-led-danger) bg-(--color-surface-1) p-4 text-sm">
					<h1 className="ditto-page-title font-semibold text-(--color-foreground)">回测结果</h1>
					<p role="alert" className="text-(--color-led-danger)">
						{message}
					</p>
					<p className="text-xs text-(--color-foreground-secondary)">
						{last ? (
							<>
								上次确认 {formatRunTime(new Date(runQuery.dataUpdatedAt).toISOString())} · {last.runId} ·{" "}
								{lastProgress ? `${lastProgress.stage} · ${lastProgress.detail}` : runOutcome(last)}
							</>
						) : (
							"运行身份未确认前，不展示绩效、净值、成交或审计数据。"
						)}
					</p>
					{cancellationUnknown && <p role="status">取消结果待核实，请先重查原运行。</p>}
					{lastProgress && <p className="text-xs">进度读取中断，任务可能仍在后台执行。</p>}
					<Button size="sm" variant="outline" className="self-start" onClick={() => void runQuery.refetch()}>
						重试回测运行
					</Button>
				</div>
			</section>
		);
	}

	const run = runQuery.data;
	const displayTitle = backtestDisplayTitle(run);
	const report = reportQuery.data;
	const inProgress = isBacktestInProgress(run.status);
	const progress = runProgress(run);
	const reportNotice = run.status === "completed" ? runOutcome(run) : null;

	async function exportReport(): Promise<void> {
		const [request, savedReport] = await Promise.all([
			fetchBacktestRequest(run.runId),
			hasReport ? fetchBacktestReport(run.runId) : Promise.resolve(null),
		]);
		if (savedReport && savedReport.runId !== run.runId) {
			throw new Error("报告运行身份不一致；请重试导出。");
		}
		const payload = JSON.stringify(
			{ report: savedReport, request, run, usageContext: savedReport?.usageContext ?? legacyBacktestUsage },
			null,
			2,
		);
		const url = URL.createObjectURL(new Blob([payload], { type: "application/json" }));
		const link = document.createElement("a");
		link.href = url;
		link.download = `${run.runId}-report.json`;
		link.click();
		URL.revokeObjectURL(url);
		setActiveOverlay(null);
	}

	const delistingCount = report?.delistingValuation?.holdings.length ?? 0;
	const benchmarkLabel = archivedBenchmarkLabel(report);
	const noteDate = isHistoricalMode ? clockAsOfDate : (report?.periodEnd ?? run.endDate);
	const inlineNotes = isHistoricalMode && tab === "overview";
	const notes = noteDate && (
		<PrivateResearchNotesPanel
			key={`${run.runId}:${clockMode}:${noteDate}`}
			snapshotAsOfDate={noteDate}
			subjectType="backtest_run"
			subjectId={run.runId}
			isHistoricalMode={isHistoricalMode}
			title={`回测私人研究手记（绑定快照日） · ${run.runId}`}
		/>
	);

	return (
		<section aria-label="回测结果工作台" className="flex h-full min-h-0 flex-col">
			<ShellHeaderExtension>
				<div className="ml-auto flex min-w-0 items-center gap-2 overflow-hidden">
					<PageActionBar
						ariaLabel="回测结果操作"
						actions={backtestActions
							.filter((action) => sessionComparison || action.id !== "compare-toggle")
							.map((action) =>
								action.id === "compare-toggle"
									? { ...action, label: sessionCompareIds.includes(run.runId) ? "移出对比" : "加入对比" }
									: action,
							)}
						onOpen={(action) => {
							if (action === "compare-toggle") {
								const included = !sessionCompareIds.includes(run.runId);
								const saved = setIncluded(run.runId, included);
								setCompareNotice(saved ? `${included ? "已加入对比" : "已移出对比"} · ${run.runId}` : "");
							} else if (action === "compare") {
								setTab("compare");
							} else {
								setCompareNotice("");
								exportMutation.reset();
								setActiveOverlay(action);
							}
						}}
					/>
				</div>
			</ShellHeaderExtension>

			<Tabs value={tab} onValueChange={openTab} className="min-h-0 flex-1 gap-0">
				<ObjectHubLayout
					className="grid-rows-[auto_40px_minmax(0,1fr)_32px]"
					meta={
						<div data-testid="backtest-detail-meta" data-info-level="l1" data-info-unit="backtest-meta">
							{/* Single-line caliber summary bar reclaiming >=75% above-the-fold height for main chart */}
							<div
								data-testid="backtest-detail-identity"
								className="flex flex-wrap items-center gap-x-2.5 gap-y-1 border-b border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-1.5 text-xs"
							>
								<h1
									className="min-w-0 break-all font-heading ditto-page-title font-semibold text-(--color-foreground)"
									title={run.strategyId}
								>
									{displayTitle}{" "}
									<span className="font-data font-normal text-(--color-foreground-secondary)">
										修订 {run.strategyVersion || "—"}
									</span>
									{displayTitle !== run.strategyId && <span className="sr-only"> · {run.strategyId}</span>}
								</h1>
								<StatusBadge
									label={backtestStatusLabel(run.status)}
									variant={backtestStatusVariant(run.status)}
									size="sm"
								/>
								<span className="font-data text-(--color-foreground-secondary) tabular-nums">
									{report?.periodStart
										? `${report.periodStart} → ${report.periodEnd}`
										: run.startDate && run.endDate
											? `${run.startDate} → ${run.endDate}`
											: ""}
								</span>
								{report?.rebalanceFreq && (
									<span className="font-data text-(--color-foreground-secondary)">
										调仓 {rebalanceLabel(report.rebalanceFreq)}
									</span>
								)}
								{benchmarkLabel && (
									<span className="font-data text-(--color-foreground-secondary)">基准 {benchmarkLabel}</span>
								)}
								{report?.engineVersion && (
									<span className="font-data text-(--color-foreground-secondary)">引擎 {report.engineVersion}</span>
								)}
								{report?.alphaStats && (
									<span className="font-data text-(--color-foreground-secondary) tabular-nums">
										费用 {report.alphaStats.totalFees.toFixed(0)} 元
										{report.alphaStats.totalSlippage != null
											? ` · 滑点 ${report.alphaStats.totalSlippage.toFixed(0)} 元`
											: ""}
									</span>
								)}
								{delistingCount > 0 && (
									<span className="rounded-(--radius-xs) border border-(--color-risk-warning) px-1.5 py-0.5 text-xs text-(--color-risk-warning-fg)">
										含 {delistingCount} 只退市估值敏感标的
									</span>
								)}
								{!progress && (
									<span className="font-data tabular-nums">
										{run.status === "completed" ? "完成时间" : "结束时间"} {formatRunTime(run.completedAt)}
									</span>
								)}
								{reportNotice && <span>{reportNotice}</span>}
								{run.parentRunId && <span className="break-all font-data">来源运行 {run.parentRunId}</span>}
								{!inProgress &&
									(run.reportState === "missing" ||
										run.status !== "completed" ||
										(run.reportAvailability && run.reportAvailability !== "ready")) && (
										<Button size="xs" variant="outline" onClick={() => setCaliberOpen(true)}>
											核对原请求与重跑条件
										</Button>
									)}
								<span className="sr-only">{run.runId}</span>

								<div className="ml-auto flex items-center gap-1.5">
									{tab !== "compare" && activeCompareIds.length >= 2 && (
										<Button
											type="button"
											size="xs"
											variant="outline"
											data-testid="backtest-return-to-compare"
											onClick={() => setTab("compare")}
										>
											← 返回多运行对比
										</Button>
									)}
									{sessionComparison && compareError && (
										<span role="alert" className="text-(--color-risk-critical-fg)">
											{compareError}
										</span>
									)}
									{sessionComparison && compareNotice && (
										<span role="status" className="text-(--brand-accent)">
											{compareNotice}
										</span>
									)}
									<Button
										type="button"
										size="xs"
										variant="outline"
										data-testid="backtest-caliber-popover-trigger"
										onClick={() => setCaliberOpen(true)}
									>
										口径明细与 ID
									</Button>
								</div>
							</div>

							{/* Stage N3C: Layered Snapshot / Last Sample / Cursor Reading Date Strip (US 26) */}
							<div
								data-testid="backtest-temporal-layers-strip"
								className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-(--border-subtle) bg-(--surface-canvas) px-3 py-1 font-data text-xs text-(--text-secondary) tabular-nums"
							>
								<span>
									快照日：
									<strong className="text-(--text-primary)">
										{isHistoricalMode && clockAsOfDate ? clockAsOfDate : "今日实时"}
									</strong>
								</span>
								<span>
									末样本日{" "}
									<strong className="text-(--text-primary)">
										{report?.coverage?.actualEnd ?? report?.periodEnd ?? "未发布"}
									</strong>
								</span>
								<span>
									游标读数日：
									<strong className="text-(--text-primary)">{cursorDate ?? "未固定"}</strong>
								</span>
								{isHistoricalMode && (
									<span
										data-testid="independent-backtest-report"
										className="font-sans font-medium text-(--status-warn-fg)"
									>
										独立报告 · 不属于 {clockAsOfDate} 当时可知信息 · 比较仅限本快照
									</span>
								)}
								{!inlineNotes && (
									<button
										type="button"
										data-testid="backtest-private-notes-toggle"
										disabled={!noteDate}
										aria-haspopup="dialog"
										onClick={() => setNotesOpen(true)}
										className="ml-auto font-sans text-xs text-(--brand-accent) hover:underline"
									>
										{noteDate ? "私人研究手记" : "手记日期待核"}
									</button>
								)}
							</div>

							{progress ? (
								<div className="p-2">
									<StageProgressBar
										title={`正在执行写实回测 (${run.runId})`}
										currentStage={run.currentStep || progress.stage}
										progressPct={progress.percent}
										detailText={`${progress.stage} · ${progress.detail}`}
										cancellable={run.currentStep !== "publishing_report"}
										cancelling={cancelledHere && cancelMutation.isPending}
										onCancel={() => cancelMutation.mutate(runId)}
										testId="backtest-live-progress"
									/>
									{cancelledHere && !cancelMutation.isIdle && (
										<p role="status" className="text-xs">
											{cancelMutation.isPending
												? "已请求取消，正在核对原运行…"
												: cancellationUnknown
													? "取消结果待核实，当前运行仍未结束。"
													: "已收到取消回执，正在核对最终状态。"}
										</p>
									)}
								</div>
							) : hasReport && run.status === "completed" ? (
								<BacktestKpiStrip jobId={runId} />
							) : (
								<div className="flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 text-xs text-(--color-foreground-secondary)">
									<span>
										{run.errorMessage ||
											(run.reportState === "missing"
												? `${runOutcome(run)} · 查看原请求与冻结来源`
												: `${runOutcome(run)} · 查看原请求与冻结版本`)}
									</span>
									<CatalogLink active />
								</div>
							)}
						</div>
					}
					tabs={
						<nav
							aria-label="回测结果导航"
							data-testid="backtest-detail-tabs"
							data-info-level="l1"
							data-info-unit="backtest-tabs"
							className="h-10 border-b border-(--color-border-subtle) bg-(--color-surface-strip) px-3"
						>
							<TabsList variant="line" className="h-full" aria-label="回测结果视图">
								<TabsTrigger value="overview">净值</TabsTrigger>
								<TabsTrigger value="report">收益报告</TabsTrigger>
								<TabsTrigger value="trades">成交</TabsTrigger>
								<TabsTrigger value="compare" data-testid="backtest-tab-compare">
									多运行对比 ({activeCompareIds.length})
								</TabsTrigger>
								<TabsTrigger value="sweep" data-testid="backtest-tab-sweep">
									2D 参数热图
								</TabsTrigger>
								<TabsTrigger value="robustness" data-testid="backtest-tab-robustness">
									稳健性压测 3 件套
								</TabsTrigger>
								<TabsTrigger value="audit">审计证据</TabsTrigger>
							</TabsList>
						</nav>
					}
					main={
						<>
							<TabsContent value="overview" className="m-0 h-full min-h-0 overflow-y-auto">
								<WorkbenchPanel
									title="净值与 Tearsheet"
									description="策略与基准独立加载；主图优先展示归一净值、水下回撤与防过拟合风险灯。"
								>
									<div data-info-level="l1" data-info-unit="backtest-overview" className="space-y-3">
										{hasReport ? (
											<>
												{report && <BacktestRunCoverage report={report} />}
												<BacktestOverview jobId={runId} />
											</>
										) : (
											<p className="text-xs text-(--color-foreground-secondary)">
												{run.reportState === "missing"
													? `${runOutcome(run)}，暂无法核对净值。`
													: "本次运行尚无完成的净值报告。"}
											</p>
										)}
										<BacktestRequestPanel key={`overview-${run.runId}`} run={run} />
										{inlineNotes && notes}
									</div>
								</WorkbenchPanel>
							</TabsContent>
							<TabsContent value="report" className="m-0 h-full min-h-0 overflow-y-auto">
								<WorkbenchPanel
									title={run.status === "completed" ? "收益与统计" : "可信区间收益与统计"}
									description="仅展示已发布 report 的元数据、Alpha 与成交汇总；年度行为服务端按日历年度派生。"
								>
									<div data-info-level="l1" data-info-unit="backtest-returns" className="flex flex-col gap-3">
										{report && <BacktestRunCoverage report={report} />}
										{run.reportState === "missing" ? (
											<p className="text-xs text-(--color-foreground-secondary)">
												{runOutcome(run)}，暂无法核对收益统计。
											</p>
										) : (
											<BacktestReturnsView jobId={runId} />
										)}
										{reportQuery.data ? <BacktestCorporateActions report={reportQuery.data} /> : null}
										{reportQuery.data ? (
											<BacktestYearlyTable
												jobId={runId}
												rows={reportQuery.data.yearlyPerformance}
												report={reportQuery.data}
												droppedRows={reportQuery.data.yearlyDroppedRows}
											/>
										) : null}
									</div>
								</WorkbenchPanel>
							</TabsContent>
							<TabsContent value="trades" className="m-0 h-full min-h-0 overflow-y-auto">
								<WorkbenchPanel
									title="成交记录"
									description="标的名称未进入公共契约时保留 instrument ID；J/K 切换行，Space 打开联动 K 线分屏。"
								>
									<div data-info-level="l1" data-info-unit="backtest-trades" className="space-y-3">
										{reportQuery.isLoading ? <p role="status">正在读取费用账单…</p> : null}
										{reportQuery.error ? (
											<div role="alert" className="mb-3 text-xs text-(--color-led-danger)">
												<p>{describeApiError(reportQuery.error)}</p>
												<Button size="sm" variant="outline" onClick={() => void reportQuery.refetch()}>
													重试费用账单
												</Button>
											</div>
										) : null}
										{reportQuery.data ? <BacktestFeeStatementView statement={reportQuery.data.feeStatement} /> : null}
										{reportQuery.data ? <BacktestDividends statement={reportQuery.data.dividendStatement} /> : null}
										<BacktestTrades
											key={runId}
											jobId={runId}
											runMode="snapshot"
											{...(onOpenTradeQuickChart ? { onOpenQuickChart: onOpenTradeQuickChart } : {})}
										/>
									</div>
								</WorkbenchPanel>
							</TabsContent>
							<TabsContent
								value="compare"
								data-testid="backtest-compare-tab-panel"
								className="m-0 h-full min-h-0 overflow-y-auto"
							>
								<WorkbenchPanel
									title="多运行区间与固定日对比台"
									description="按线型和右端标签辨认运行。框选区间核对收益差（百分点），固定交易日后可按证券比对成交与费用。"
								>
									{routeSearch.invalidRuns ? (
										<p role="alert">对比链接中的报告标识无效、重复或超过 8 份。请回到回测目录重新选择。</p>
									) : activeCompareIds.length < 2 ? (
										<div className="space-y-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4 text-xs text-(--color-foreground-secondary)">
											<p>
												当前对比集仅含 {activeCompareIds.length} 笔运行
												{activeCompareIds.length > 0 ? `（${activeCompareIds.join(" · ")}）` : ""}
												，需至少 2 笔方可对照差值。请前往 <CatalogLink /> 勾选 2–8 笔运行，或点击顶栏「加入对比」。
											</p>
										</div>
									) : failedCompareRunIds.length > 0 ? (
										<div
											role="alert"
											data-testid="compare-runs-load-error"
											className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-md) border border-(--color-risk-critical-fg) bg-(--color-surface-1) p-4 text-xs"
										>
											<span className="text-(--color-risk-critical-fg)">
												对比运行元数据读取失败：{failedCompareRunIds.join("、")}。
											</span>
											<Button
												type="button"
												size="xs"
												variant="outline"
												onClick={() => {
													for (const q of compareRunQueries) void q.refetch();
												}}
											>
												重试加载对比运行
											</Button>
										</div>
									) : compareRuns.length !== activeCompareIds.length ? (
										<p className="text-xs text-(--color-foreground-secondary)">正在读取所选对比运行元数据…</p>
									) : (
										<div key={sessionComparison ? "session" : "snapshot"} className="space-y-4">
											<Suspense
												fallback={
													<p className="py-4 text-center text-xs text-(--color-foreground-secondary)">
														正在加载多运行对比工作台…
													</p>
												}
											>
												<LazyBacktestMultiRunCompare
													runs={compareRuns}
													startWithFirstPair={isHistoricalMode || catalogComparison}
													initialBaselineId={baselineId}
													initialVariantId={variantId}
													onSelectPair={sessionComparison ? selectPair : undefined}
													initialFromDate={comparisonInterval?.from ?? null}
													initialToDate={comparisonInterval?.to ?? null}
													initialPinnedDate={comparisonDate}
													activeSubTab={tab === "robustness" ? "compare" : tab}
													suppressContinuePersist={isIndependentTab || isHistoricalMode}
													onContextChange={setCompareCtx}
													onRestoreEvidenceTab={openTab}
												/>
											</Suspense>
											<BacktestJudgmentSection
												runIds={activeCompareIds}
												selectionBlocked={compareCtx.selectionBlocked}
												runs={compareRuns}
												baselineRunId={compareCtx.baselineRunId}
												variantRunId={compareCtx.variantRunId}
												selectedStartDate={compareCtx.fromDate || null}
												selectedEndDate={compareCtx.toDate || null}
												pinnedDate={compareCtx.pinnedDate}
											/>
										</div>
									)}
								</WorkbenchPanel>
							</TabsContent>
							<TabsContent value="sweep" className="m-0 h-full min-h-0 overflow-y-auto">
								<WorkbenchPanel
									title="2D 参数邻域稳健性热图"
									description="Track 1 向量化 5×5 参数高原热图（统计发散色阶，点击任意格右侧即时联动净值曲线）。"
								>
									<Suspense
										fallback={
											<p className="py-4 text-center text-xs text-(--color-foreground-secondary)">
												正在加载 2D 参数稳健性热图…
											</p>
										}
									>
										<LazyBacktestParameterSweep defaultStrategyFamily={run.strategyId} />
									</Suspense>
								</WorkbenchPanel>
							</TabsContent>
							<TabsContent value="robustness" className="m-0 h-full min-h-0 overflow-y-auto">
								<WorkbenchPanel
									title="SOTA 稳健性压测 3 件套"
									description="调仓日运气偏移矩阵、1×–3× 成本倍数敏感度曲线与 10 日块状 Block Bootstrap 蒙特卡洛。"
								>
									<Suspense
										fallback={
											<p className="py-4 text-center text-xs text-(--color-foreground-secondary)">
												正在加载稳健性压测 3 件套…
											</p>
										}
									>
										<LazyBacktestRobustnessPanel
											runId={run.runId}
											strategyId={run.strategyId}
											defaultStartDate={report?.periodStart ?? null}
											defaultEndDate={report?.periodEnd ?? null}
											defaultRebalanceFreq={report?.rebalanceFreq ?? null}
										/>
									</Suspense>
								</WorkbenchPanel>
							</TabsContent>
							<TabsContent value="audit" className="m-0 h-full min-h-0 overflow-y-auto">
								<WorkbenchPanel
									title="运行审计与请求溯源"
									description="逐条保留 record type、instrument identity、冻结来源与原始 payload。"
								>
									<div data-info-level="l1" data-info-unit="backtest-audit" className="space-y-3">
										<BacktestRequestPanel key={run.runId} run={run} />
										<BacktestAuditView jobId={runId} />
									</div>
								</WorkbenchPanel>
							</TabsContent>
						</>
					}
					bottom={
						<div
							data-testid="backtest-detail-bottom"
							data-info-level="l1"
							data-info-unit="backtest-identity"
							className="flex h-8 min-w-0 items-center gap-3 overflow-hidden border-t border-(--color-border-subtle) bg-(--color-surface-strip) px-3 font-data text-xs text-(--color-foreground-secondary)"
						>
							<span className="shrink-0">RUN {run.runId}</span>
							<span aria-hidden="true">·</span>
							<span className="min-w-0 truncate">
								{run.strategyId} @ v{run.strategyVersion || "—"}
							</span>
							<span aria-hidden="true">·</span>
							<span className="shrink-0">
								{report?.periodStart || "期间 未发布"} → {report?.periodEnd || "未发布"}
							</span>
							<span className="ml-auto hidden shrink-0 xl:inline">started {run.startedAt || "未报告"}</span>
						</div>
					}
				/>
			</Tabs>

			<Sheet open={notesOpen && !inlineNotes} onOpenChange={setNotesOpen}>
				<SheetContent side="right" className="w-full max-w-xl space-y-4 overflow-y-auto p-4">
					<SheetHeader>
						<SheetTitle>私人研究手记</SheetTitle>
						<SheetDescription>
							绑定当前报告与{isHistoricalMode ? "历史快照日" : "报告截止日"} {noteDate}
							。同一报告同日共用手记，内容不计入当时可知信息。
						</SheetDescription>
					</SheetHeader>
					{notes}
				</SheetContent>
			</Sheet>

			{/* Expandable Caliber & Raw Run ID Popover Sheet (keeps first-screen compact) */}
			<Sheet open={caliberOpen} onOpenChange={setCaliberOpen}>
				<SheetContent side="right" className="w-full max-w-xl overflow-y-auto">
					<SheetHeader>
						<SheetTitle>运行口径明细与原始身份</SheetTitle>
						<SheetDescription>查看并复制完整 Run ID、数据版本、费用/退市假设及冻结请求证据。</SheetDescription>
					</SheetHeader>
					<div className="mt-4 space-y-3 text-xs">
						<RunIdentity key={run.runId} runId={run.runId} />
						<BacktestUsage report={report} />
						<BacktestRequestPanel key={`sheet-${run.runId}`} run={run} />
					</div>
				</SheetContent>
			</Sheet>

			<BacktestOverlays
				active={activeOverlay}
				onClose={() => setActiveOverlay(null)}
				onExport={() => exportMutation.mutate()}
				exportPending={exportMutation.isPending}
				exportError={exportMutation.error?.message ?? ""}
				period={`${report?.periodStart ?? "未发布"} → ${report?.periodEnd ?? "未发布"}`}
				runId={run.runId}
				strategyId={run.strategyId}
				strategyIdentity={`${run.strategyId}@${run.strategyVersion}`}
			/>
		</section>
	);
}
