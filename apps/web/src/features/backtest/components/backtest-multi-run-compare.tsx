import { useQueries, useQuery } from "@tanstack/react-query";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "@/api/errors";
import type { SavedComparisonEvidenceResponse } from "@/api/research-workspace";
import { ChartCockpit, ChartLegend } from "@/components/chart";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { Button } from "@/components/ui/button";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { buildBacktestCompareHref, saveRecentResearchSnapshot } from "@/lib/recent-research";

const LazyBacktestDivergencePanel = lazy(() =>
	import("./backtest-divergence-panel").then((module) => ({ default: module.BacktestDivergencePanel })),
);

import {
	fetchBacktestBenchmark,
	fetchBacktestNav,
	fetchBacktestReport,
	fetchBacktestTradesByDate,
} from "../api/backtests";
import { backtestKeys } from "../hooks";
import {
	CALIBER_AXES,
	CALIBER_AXIS_LABELS,
	type CaliberAxis,
	type CaliberFacts,
	type ComparabilityExcluded,
	commonWindowBasis,
	commonWindowReturns,
	partitionByComparability,
	type ReportReadOutcome,
} from "../lib/comparability";
import { toComparisonCsv } from "../lib/comparison-csv";
import { downloadTextBlob } from "../lib/download";
import { backtestExportContext } from "../lib/export-context";
import {
	buildPinnedDaySecurityComparison,
	computeIntervalComparison,
	formatNavPointDiff,
	formatSignedPct4,
	formatSignedPp,
	MAX_COMPARE_RUNS,
	type MultiRunMetricsRow,
	metricsRows,
	multiRunSeries,
	type PinnedDaySecurityDiffRow,
	runColor,
	runLineStyle,
	variantMinusBaselinePointSeries,
} from "../lib/multi-run-mapping";
import {
	alignedBenchmarkPoints,
	archivedBenchmarkLabel,
	drawdownPoints,
	formatSignedPercent,
} from "../lib/nav-chart-mapping";
import type { BacktestNavPoint, BacktestReport, BacktestRun } from "../types";
import { BacktestRunCoverage } from "./backtest-run-coverage";

/**
 * 12-03 定案多运行对比工作台（Phase 2 Batch 2B）：
 * - 槽位色 + 实/虚/点线型强同步 + 曲线右端直接标注 + 细灰市场基准 + 下窗归一净值点差与可选回撤；
 * - 显式框选/日期区间与滚轮缩放严格解耦；曲线终点右侧并列区间统计输出「变体 − 基线」百分点差（pp）；
 * - 悬停预览 ≠ 点击/Enter 固定日，日期检查区支持左右方向键逐交易日步进；
 * - 图下按证券并排展开差异优先的固定日逐笔成交与实际入账费用（区分 0 笔与读取失败+重试），收起还焦原入口；
 * - 支持 PNG / Markdown / CSV 导出、独立对照标签与 Today 主标签一键续研持久化。
 */

type RunResources = {
	readonly run: BacktestRun;
	readonly nav: readonly BacktestNavPoint[];
	readonly navLoading: boolean;
	readonly report: BacktestReport | undefined;
	readonly reportPending: boolean;
	readonly reportFailed: boolean;
	readonly fetchError: { readonly kind: "nav" | "report"; readonly cause: Error } | null;
};

export interface BacktestCompareContextState {
	readonly baselineRunId: string | null;
	readonly variantRunId: string | null;
	readonly fromDate: string;
	readonly toDate: string;
	readonly pinnedDate: string | null;
}

export interface BacktestMultiRunCompareProps {
	readonly runs: readonly BacktestRun[];
	readonly initialBaselineId?: string | null;
	readonly initialVariantId?: string | null;
	readonly initialFromDate?: string | null;
	readonly initialToDate?: string | null;
	readonly initialPinnedDate?: string | null;
	readonly activeSubTab?: string | undefined;
	readonly suppressContinuePersist?: boolean;
	readonly onContextChange?: (state: BacktestCompareContextState) => void;
	readonly onRestoreEvidenceTab?: ((tab: string) => void) | undefined;
}

function dateToUnix(iso: string): number | null {
	if (!isValidIsoCalendarDate(iso)) return null;
	const ms = Date.parse(`${iso}T00:00:00Z`);
	return Number.isFinite(ms) ? Math.floor(ms / 1000) : null;
}

function unixToIso(sec: number): string {
	return new Date(sec * 1000).toISOString().slice(0, 10);
}

function toFetchError(kind: "nav" | "report", error: unknown) {
	if (error instanceof ApiError && error.status === 404) return null;
	return { kind, cause: error instanceof Error ? error : new Error(String(error)) };
}

function reportOutcome(item: RunResources): ReportReadOutcome {
	if (item.report !== undefined && !item.reportFailed) return { state: "published", report: item.report };
	if (item.reportPending) return { state: "pending" };
	if (item.reportFailed) return { state: "failed" };
	return { state: "unpublished" };
}

function useRunResources(runs: readonly BacktestRun[]) {
	const navs = useQueries({
		queries: runs.map((run) => ({
			queryKey: backtestKeys.nav(run.runId),
			queryFn: () => fetchBacktestNav(run.runId),
			retry: false,
			throwOnError: false,
		})),
	});
	const reports = useQueries({
		queries: runs.map((run) => ({
			queryKey: backtestKeys.report(run.runId),
			queryFn: () => fetchBacktestReport(run.runId),
			retry: false,
			throwOnError: false,
		})),
	});
	const resources: RunResources[] = runs.map((run, index) => {
		const navQuery = navs[index];
		const reportQuery = reports[index];
		const navFirstLoad = navQuery?.isLoading ?? false;
		const navRefetching = (navQuery?.fetchStatus ?? "idle") !== "idle";
		const navData = navQuery?.data ?? [];
		const reportData = reportQuery?.data;
		const reportFetching = (reportQuery?.fetchStatus ?? "idle") !== "idle";
		const navError = navQuery?.isError ? toFetchError("nav", navQuery.error) : null;
		const reportError = reportQuery?.isError ? toFetchError("report", reportQuery.error) : null;
		return {
			run,
			nav: navData,
			navLoading: navFirstLoad || (navRefetching && navData.length === 0),
			report: reportData,
			reportPending: (reportQuery?.isLoading ?? false) || (reportFetching && reportData === undefined),
			reportFailed: reportError !== null,
			fetchError: navError ?? reportError,
		};
	});
	const refetchAll = () => {
		for (const result of [...navs, ...reports]) void result.refetch();
	};
	return { resources, refetchAll };
}

function CaliberTable({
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
				header: "Run",
				alwaysVisible: true,
				render: (fact) => <span className="font-data text-(--color-foreground)">{fact.runId}</span>,
			},
			...CALIBER_AXES.map<DittoTableColumn<CaliberFacts>>((axis) => ({
				id: axis,
				header: CALIBER_AXIS_LABELS[axis],
				render: (fact) => (
					<span
						className="font-data text-(--color-foreground-secondary)"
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
			<p data-testid="multi-run-caliber-disclosure" className="text-xs text-(--color-foreground-secondary)">
				{unverifiedAxes.length > 0
					? `未核对轴（成员双方均未记录，不阻断合并但不构成核对）：${unverifiedAxes
							.map((axis) => CALIBER_AXIS_LABELS[axis])
							.join("、")}。`
					: "各口径轴均已按各 run 已发布 report 核对。"}
			</p>
		</div>
	);
}

export function BacktestMultiRunCompare({
	runs,
	initialBaselineId = null,
	initialVariantId = null,
	initialFromDate = null,
	initialToDate = null,
	initialPinnedDate = null,
	activeSubTab = "compare",
	suppressContinuePersist = false,
	onContextChange,
	onRestoreEvidenceTab,
}: BacktestMultiRunCompareProps) {
	const { resources, refetchAll } = useRunResources(runs);
	const [hiddenRuns, setHiddenRuns] = useState<ReadonlySet<string>>(new Set());
	const [commonStart, setCommonStart] = useState(initialFromDate ?? "");
	const [commonEnd, setCommonEnd] = useState(initialToDate ?? "");
	const [baselineId, setBaselineId] = useState<string | null>(initialBaselineId);
	const [variantId, setVariantId] = useState<string | null>(initialVariantId);
	const [pinnedDate, setPinnedDate] = useState<string | null>(initialPinnedDate);
	const [showDrawdownSubPane, setShowDrawdownSubPane] = useState(false);
	const [tradesDrawerOpen, setTradesDrawerOpen] = useState(false);
	const tradesTriggerRef = useRef<HTMLButtonElement | null>(null);

	// Sync controlled route-search props when SPA-navigating between saved judgments or Today links on the same run
	useEffect(() => {
		setBaselineId(initialBaselineId);
	}, [initialBaselineId]);
	useEffect(() => {
		setVariantId(initialVariantId);
	}, [initialVariantId]);
	useEffect(() => {
		setCommonStart(initialFromDate ?? "");
	}, [initialFromDate]);
	useEffect(() => {
		setCommonEnd(initialToDate ?? "");
	}, [initialToDate]);
	useEffect(() => {
		setPinnedDate(initialPinnedDate);
	}, [initialPinnedDate]);

	const partition = useMemo(
		() => partitionByComparability(resources.map((item) => ({ run: item.run, reportOutcome: reportOutcome(item) }))),
		[resources],
	);
	const memberResources = useMemo(
		() => resources.filter((item) => partition.members.includes(item.run.runId)),
		[resources, partition.members],
	);

	// Resolve effective baseline & variant (default: first & second comparable members, or first two runs)
	const effectiveBaselineId = useMemo(() => {
		const pool = memberResources.length >= 2 ? memberResources : resources;
		if (baselineId && pool.some((item) => item.run.runId === baselineId)) return baselineId;
		return pool[0]?.run.runId ?? null;
	}, [baselineId, memberResources, resources]);

	const effectiveVariantId = useMemo(() => {
		const pool = memberResources.length >= 2 ? memberResources : resources;
		if (variantId && variantId !== effectiveBaselineId && pool.some((item) => item.run.runId === variantId)) {
			return variantId;
		}
		return pool.find((item) => item.run.runId !== effectiveBaselineId)?.run.runId ?? null;
	}, [effectiveBaselineId, memberResources, resources, variantId]);

	const baselineResource = resources.find((item) => item.run.runId === effectiveBaselineId) ?? null;
	const variantResource = resources.find((item) => item.run.runId === effectiveVariantId) ?? null;

	// Union trading dates across comparable members for keyboard stepping & range defaults
	const unionDates = useMemo(() => {
		const set = new Set<string>();
		for (const item of memberResources) {
			for (const pt of item.nav) set.add(pt.tradeDate);
		}
		return [...set].sort();
	}, [memberResources]);

	const effectiveFromDate = commonStart || unionDates[0] || "";
	const effectiveToDate = commonEnd || unionDates.at(-1) || "";

	// Optional market benchmark from baseline run (neutral thin gray line) — only request when archived to avoid 404 console noise
	const baselineHasBenchmark =
		baselineResource !== null &&
		(baselineResource.run.benchmarkReturn !== null || archivedBenchmarkLabel(baselineResource.report) !== null);
	const benchmarkQuery = useQuery({
		queryKey: backtestKeys.benchmark(effectiveBaselineId ?? ""),
		queryFn: () => fetchBacktestBenchmark(effectiveBaselineId!),
		enabled: Boolean(effectiveBaselineId && memberResources.length >= 2 && baselineHasBenchmark),
		retry: false,
	});

	// Notify parent context & persist Today continue snapshot (primary tab only)
	useEffect(() => {
		onContextChange?.({
			baselineRunId: effectiveBaselineId,
			variantRunId: effectiveVariantId,
			fromDate: commonStart,
			toDate: commonEnd,
			pinnedDate,
		});
	}, [commonEnd, commonStart, effectiveBaselineId, effectiveVariantId, onContextChange, pinnedDate]);

	useEffect(() => {
		if (suppressContinuePersist) return;
		if (!effectiveBaselineId || !effectiveVariantId || memberResources.length < 2) return;
		const baseNav = baselineResource?.nav ?? [];
		const varNav = variantResource?.nav ?? [];
		if (baseNav.length === 0 || varNav.length === 0) return;
		const anchorBase = baseNav[0]!.nav;
		const anchorVar = varNav[0]!.nav;
		if (anchorBase <= 0 || anchorVar <= 0) return;
		const href = buildBacktestCompareHref({
			primaryRunId: effectiveBaselineId,
			tab: "compare",
			runs: runs.map((r) => r.runId),
			baseline: effectiveBaselineId,
			variant: effectiveVariantId,
			from: commonStart || null,
			to: commonEnd || null,
			pinnedDate,
		});
		const dates = unionDates.slice(-40);
		const bMap = new Map(baseNav.map((p) => [p.tradeDate, (p.nav / anchorBase) * 100]));
		const vMap = new Map(varNav.map((p) => [p.tradeDate, (p.nav / anchorVar) * 100]));
		saveRecentResearchSnapshot({
			title: `${variantResource?.run.strategyId ?? effectiveVariantId} vs ${baselineResource?.run.strategyId ?? effectiveBaselineId}`,
			kind: "backtest",
			href,
			dateRange: `${effectiveFromDate || "—"} → ${effectiveToDate || "—"}`,
			pinnedDate,
			baselineLabel: effectiveBaselineId,
			variantLabel: effectiveVariantId,
			dates,
			baselineValues: dates.map((d) => bMap.get(d) ?? null),
			variantValues: dates.map((d) => vMap.get(d) ?? null),
		});
	}, [
		baselineResource,
		commonEnd,
		commonStart,
		effectiveBaselineId,
		effectiveFromDate,
		effectiveToDate,
		effectiveVariantId,
		memberResources.length,
		pinnedDate,
		runs,
		suppressContinuePersist,
		unionDates,
		variantResource,
	]);

	const commonRequested = Boolean(commonStart && commonEnd);
	const exportPending = resources.some((item) => item.reportPending || (commonRequested && item.navLoading));
	const publishedReports = useMemo(
		() => new Map(resources.map((item) => [item.run.runId, item.reportFailed ? undefined : item.report] as const)),
		[resources],
	);

	const commonWindow = commonWindowReturns(
		resources.map((item) => {
			const report = publishedReports.get(item.run.runId);
			return {
				runId: item.run.runId,
				nav: item.fetchError?.kind === "nav" ? [] : item.nav,
				actualStart: report?.coverage?.actualStart ?? null,
				actualEnd: report?.coverage?.actualEnd ?? null,
				plannedSessions: report?.coverage?.plannedSessions ?? null,
				skippedSessions: report?.skippedSessions ?? null,
			};
		}),
		commonStart,
		commonEnd,
	);
	const commonWindowUnavailable =
		commonRequested && !exportPending && !commonWindow
			? `${commonStart} 至 ${commonEnd} · ${
					resources.some((item) => item.fetchError)
						? "有运行的报告或净值读取失败，暂无法核对。"
						: "缺少所有运行共同的连续净值证据。请从各实际区间选择起止交易日。"
				}`
			: null;

	const intervalComparison = useMemo(
		() =>
			computeIntervalComparison(
				baselineResource?.nav ?? [],
				variantResource?.nav ?? [],
				effectiveFromDate,
				effectiveToDate,
			),
		[baselineResource?.nav, effectiveFromDate, effectiveToDate, variantResource?.nav],
	);

	// Base-100 common-start series with slot-locked color & lineStyle
	const series = useMemo(() => {
		const baseSeries = multiRunSeries(
			resources
				.map((item, index) => ({ runId: item.run.runId, nav: item.nav, slot: index }))
				.filter((item) => partition.members.includes(item.runId) && !hiddenRuns.has(item.runId)),
			{ base100: true, rebaseDate: commonStart || null },
		);
		if (benchmarkQuery.data && benchmarkQuery.data.dates.length > 0 && baseSeries[0] && baseSeries[0].bars.length > 0) {
			const rawAligned = alignedBenchmarkPoints(baseSeries[0].bars, benchmarkQuery.data);
			const anchorUnix = commonStart ? dateToUnix(commonStart) : null;
			const anchorPoint =
				(anchorUnix !== null
					? rawAligned.find((bar) => bar.time >= anchorUnix && bar.close !== null && bar.close > 0)
					: rawAligned.find((bar) => bar.close !== null && bar.close > 0)) ??
				rawAligned.find((bar) => bar.close !== null && bar.close > 0);
			const anchorClose = anchorPoint?.close ?? null;
			const aligned =
				anchorClose !== null && anchorClose > 0
					? rawAligned.map((bar) => ({
							...bar,
							close: bar.close !== null ? (bar.close / anchorClose) * 100 : null,
						}))
					: [];
			if (aligned.length > 0) {
				return [
					...baseSeries,
					{
						id: "market-benchmark",
						label: "市场基准",
						bars: aligned,
						color: "var(--chart-series-neutral)",
						lineWidth: 1 as const,
						lineStyle: "solid" as const,
						format: (v: number) => v.toFixed(2),
					},
				];
			}
		}
		return baseSeries;
	}, [benchmarkQuery.data, commonStart, hiddenRuns, partition.members, resources]);

	// Lower spread pane: Variant − Baseline (normalized NAV points)
	const spreadBars = useMemo(
		() => variantMinusBaselinePointSeries(baselineResource?.nav ?? [], variantResource?.nav ?? [], commonStart || null),
		[baselineResource?.nav, commonStart, variantResource?.nav],
	);

	const drawdownSubPaneSeries = useMemo(() => {
		if (!showDrawdownSubPane) return [];
		return memberResources
			.filter((item) => !hiddenRuns.has(item.run.runId))
			.map((item) => {
				const slot = resources.indexOf(item);
				const bars = multiRunSeries([{ runId: item.run.runId, nav: item.nav, slot }])[0]?.bars ?? [];
				return {
					id: `dd-${item.run.runId}`,
					label: `${item.run.runId} 回撤`,
					points: drawdownPoints(bars),
					color: runColor(slot),
					lineStyle: runLineStyle(slot),
					format: formatSignedPercent,
				};
			});
	}, [hiddenRuns, memberResources, resources, showDrawdownSubPane]);

	// Pinned-day per-security trade & fee queries (fetched only when pinnedDate is set & drawer is open)
	const baselineDayTradesQuery = useQuery({
		queryKey: backtestKeys.tradesByDate(effectiveBaselineId ?? "", pinnedDate ?? ""),
		queryFn: ({ signal }) => fetchBacktestTradesByDate(effectiveBaselineId!, pinnedDate!, signal),
		enabled: Boolean(tradesDrawerOpen && pinnedDate && effectiveBaselineId),
		retry: false,
	});
	const variantDayTradesQuery = useQuery({
		queryKey: backtestKeys.tradesByDate(effectiveVariantId ?? "", pinnedDate ?? ""),
		queryFn: ({ signal }) => fetchBacktestTradesByDate(effectiveVariantId!, pinnedDate!, signal),
		enabled: Boolean(tradesDrawerOpen && pinnedDate && effectiveVariantId),
		retry: false,
	});

	const pinnedSecurityRows = useMemo(() => {
		if (!pinnedDate || !tradesDrawerOpen) return [];
		return buildPinnedDaySecurityComparison({
			pinnedDate,
			baselineTrades: baselineDayTradesQuery.data ?? [],
			variantTrades: variantDayTradesQuery.data ?? [],
			baselineFeeStatement: baselineResource?.report?.feeStatement ?? null,
			variantFeeStatement: variantResource?.report?.feeStatement ?? null,
		});
	}, [
		baselineDayTradesQuery.data,
		baselineResource?.report?.feeStatement,
		pinnedDate,
		tradesDrawerOpen,
		variantDayTradesQuery.data,
		variantResource?.report?.feeStatement,
	]);

	const pinnedTotalBaseFee = pinnedSecurityRows.reduce((acc, r) => acc + r.baseline.billedFee, 0);
	const pinnedTotalVarFee = pinnedSecurityRows.reduce((acc, r) => acc + r.variant.billedFee, 0);
	const pinnedTotalFeeDiff = pinnedTotalVarFee - pinnedTotalBaseFee;
	const pinnedTotalBaseCount = pinnedSecurityRows.reduce((acc, r) => acc + r.baseline.count, 0);
	const pinnedTotalVarCount = pinnedSecurityRows.reduce((acc, r) => acc + r.variant.count, 0);
	const pinnedTotalCountDiff = pinnedTotalVarCount - pinnedTotalBaseCount;

	const stepPinnedDate = useCallback(
		(delta: -1 | 1) => {
			if (unionDates.length === 0) return;
			if (!pinnedDate) {
				setPinnedDate(delta > 0 ? unionDates[0]! : unionDates.at(-1)!);
				return;
			}
			const idx = unionDates.indexOf(pinnedDate);
			const nextIdx = idx < 0 ? unionDates.length - 1 : Math.max(0, Math.min(unionDates.length - 1, idx + delta));
			setPinnedDate(unionDates[nextIdx] ?? pinnedDate);
		},
		[pinnedDate, unionDates],
	);

	const closeTradesDrawer = useCallback(() => {
		setTradesDrawerOpen(false);
		window.requestAnimationFrame(() => tradesTriggerRef.current?.focus());
	}, []);

	const reports = useMemo(
		() =>
			new Map(
				resources.map((item) => [
					item.run.runId,
					{ report: item.report, pending: item.reportPending, failed: item.reportFailed },
				]),
			),
		[resources],
	);
	const rows = useMemo(
		() =>
			metricsRows(
				resources.map((item) => item.run),
				reports,
			),
		[resources, reports],
	);

	const navLoading = memberResources.some((item) => item.navLoading);
	const navFetchError = memberResources.find((item) => item.fetchError?.kind === "nav")?.fetchError ?? null;
	const reportFetchError = resources.find((item) => item.fetchError?.kind === "report")?.fetchError ?? null;

	const visibleRunLabels = useMemo(
		() =>
			resources
				.map((item, index) => ({ item, slot: index + 1 }))
				.filter(
					({ item, slot }) =>
						slot <= MAX_COMPARE_RUNS && partition.members.includes(item.run.runId) && !hiddenRuns.has(item.run.runId),
				)
				.map(({ item, slot }) => `${item.run.runId}#${slot}`),
		[resources, partition.members, hiddenRuns],
	);

	const identity = useMemo(
		() => ({
			dataSourceName: `运行产物（共同起点归一 100，#N 为槽位）：${visibleRunLabels.join(" · ")}；${resources
				.filter(
					(item, index) =>
						index < MAX_COMPARE_RUNS && partition.members.includes(item.run.runId) && !hiddenRuns.has(item.run.runId),
				)
				.map((item) =>
					backtestExportContext(item.run.runId, `${item.run.strategyId}@${item.run.strategyVersion}`, item.report),
				)
				.join("；")}；口径核对：${
				partition.unverifiedAxes.length > 0
					? `一致（未记录轴：${partition.unverifiedAxes.map((axis) => CALIBER_AXIS_LABELS[axis]).join("、")}）`
					: "各轴一致"
			}`,
			snapshotId: null,
			knowledgeCutoff: null,
			publicationCutoff: null,
		}),
		[visibleRunLabels, resources, partition, hiddenRuns],
	);

	const exportMarkdown = useCallback(() => {
		const lines = [
			"# Ditto 多运行对比报告",
			`- 基线：${effectiveBaselineId ?? "—"}`,
			`- 变体：${effectiveVariantId ?? "—"}`,
			`- 对比区间：${effectiveFromDate || "—"} → ${effectiveToDate || "—"}`,
			`- 区间差值（变体 − 基线）：${intervalComparison.diffPp !== null ? formatSignedPp(intervalComparison.diffPp) : (intervalComparison.missingReason ?? "—")}`,
			`- 固定日：${pinnedDate ?? "未固定"}`,
			"",
			"| 槽位 | Run | Period | 年化收益 | 最大回撤 | Sharpe |",
			"|---|---|---|---|---|---|",
			...rows.map(
				(r, idx) =>
					`| #${idx + 1} (${runLineStyle(idx)}) | ${r.runId} | ${r.period} | ${r.annualizedReturn} | ${r.maxDrawdown} | ${r.sharpe} |`,
			),
			"",
			`> PIT 脚注：${identity.dataSourceName}`,
		];
		downloadTextBlob(lines.join("\n"), "backtest-compare.md", "text/markdown;charset=utf-8;");
	}, [
		effectiveBaselineId,
		effectiveFromDate,
		effectiveToDate,
		effectiveVariantId,
		identity.dataSourceName,
		intervalComparison,
		pinnedDate,
		rows,
	]);

	const metricsColumns = useMemo<readonly DittoTableColumn<MultiRunMetricsRow>[]>(
		() => [
			{
				id: "runId",
				header: "Run",
				alwaysVisible: true,
				sortable: true,
				sortKey: "runId",
				render: (r) => {
					const reportHref = buildBacktestCompareHref({
						primaryRunId: r.runId,
						tab: "overview",
						runs: runs.map((item) => item.runId),
						baseline: effectiveBaselineId,
						variant: effectiveVariantId,
						from: commonStart || null,
						to: commonEnd || null,
						pinnedDate,
					});
					return (
						<a
							href={reportHref}
							className="font-data text-(--color-foreground) underline-offset-2 hover:text-(--brand-accent) hover:underline"
						>
							{r.runId}
						</a>
					);
				},
			},
			{
				id: "period",
				header: "Period",
				render: (r) => <span className="font-data text-(--color-foreground-secondary)">{r.period}</span>,
			},
			{
				id: "benchmark",
				header: "对照基准",
				render: (r) => (
					<span className="text-(--color-foreground-secondary)">
						{archivedBenchmarkLabel(reports.get(r.runId)?.report) ?? "未记录"}
					</span>
				),
			},
			{
				id: "initialCash",
				header: "Initial cash",
				numeric: true,
				render: (r) => (
					<span className="font-data tabular-nums text-(--color-foreground-secondary)">{r.initialCash}</span>
				),
			},
			{
				id: "finalNav",
				header: "Final NAV",
				numeric: true,
				render: (r) => <span className="font-data tabular-nums text-(--color-foreground-secondary)">{r.finalNav}</span>,
			},
			{
				id: "annualizedReturn",
				header: "年化收益",
				numeric: true,
				alwaysVisible: true,
				render: (r) => <span className="font-data tabular-nums text-(--color-foreground)">{r.annualizedReturn}</span>,
			},
			{
				id: "maxDrawdown",
				header: "最大回撤",
				numeric: true,
				render: (r) => (
					<span className="font-data tabular-nums text-(--color-foreground-secondary)">{r.maxDrawdown}</span>
				),
			},
			{
				id: "sharpe",
				header: "Sharpe",
				numeric: true,
				render: (r) => <span className="font-data tabular-nums text-(--color-foreground-secondary)">{r.sharpe}</span>,
			},
		],
		[commonEnd, commonStart, effectiveBaselineId, effectiveVariantId, pinnedDate, reports, runs],
	);

	const pinnedSecurityColumns = useMemo<readonly DittoTableColumn<PinnedDaySecurityDiffRow>[]>(
		() => [
			{
				id: "symbol",
				header: "证券",
				alwaysVisible: true,
				sortable: true,
				sortKey: "symbol",
				render: (r) => (
					<span className="font-data font-medium text-(--color-foreground)">
						{r.symbol}
						{r.hasDifference && (
							<span className="ml-1.5 rounded-(--radius-xs) border border-(--brand-accent) px-1 py-0.5 text-xs text-(--brand-accent)">
								差异
							</span>
						)}
					</span>
				),
			},
			{
				id: "diffSummary",
				header: "分歧摘要（差异优先）",
				alwaysVisible: true,
				render: (r) => <span className="text-(--color-foreground-secondary)">{r.diffSummary}</span>,
			},
			{
				id: "baseline",
				header: `基线 (${effectiveBaselineId ?? "—"})`,
				numeric: true,
				render: (r) => (
					<span className="font-data tabular-nums">
						{r.baseline.count} 笔 · {r.baseline.directions} · {r.baseline.billedFee.toFixed(2)} 元
					</span>
				),
			},
			{
				id: "variant",
				header: `变体 (${effectiveVariantId ?? "—"})`,
				numeric: true,
				render: (r) => (
					<span className="font-data tabular-nums">
						{r.variant.count} 笔 · {r.variant.directions} · {r.variant.billedFee.toFixed(2)} 元
					</span>
				),
			},
			{
				id: "feeDiff",
				header: "费用差（变体−基线）",
				numeric: true,
				alwaysVisible: true,
				sortable: true,
				sortKey: "feeDiff",
				render: (r) => (
					<span className="font-data font-medium tabular-nums">
						{r.feeDiff > 0 ? "+" : r.feeDiff < 0 ? "−" : ""}
						{Math.abs(r.feeDiff).toFixed(2)} 元
					</span>
				),
			},
		],
		[effectiveBaselineId, effectiveVariantId],
	);

	const compareTabHref = effectiveBaselineId
		? buildBacktestCompareHref({
				primaryRunId: effectiveBaselineId,
				tab: "compare",
				runs: runs.map((r) => r.runId),
				baseline: effectiveBaselineId,
				variant: effectiveVariantId,
				from: commonStart || null,
				to: commonEnd || null,
				pinnedDate,
				compareTab: true,
			})
		: null;

	return (
		<div className="flex min-w-0 flex-col gap-4" data-testid="backtest-multi-run-compare">
			<div className="flex flex-wrap items-center justify-between gap-2 text-xs">
				<p className="text-(--color-risk-warning-fg)">
					受限历史研究对比 · 所有差值统一采用「变体 − 基线」口径（区间差值单位 pp，净值差单位归一净值点）。
				</p>
				<div className="flex flex-wrap items-center gap-1.5">
					{compareTabHref && (
						<a
							href={compareTabHref}
							target="_blank"
							rel="noreferrer"
							data-testid="open-independent-compare-tab"
							className="rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-1) px-2 py-1 text-xs text-(--color-foreground) hover:border-(--brand-accent)"
						>
							独立对照标签打开 ↗
						</a>
					)}
					<Button type="button" size="xs" variant="outline" disabled={exportPending} onClick={exportMarkdown}>
						导出 Markdown
					</Button>
					<Button
						type="button"
						size="xs"
						variant="outline"
						disabled={exportPending}
						onClick={() =>
							downloadTextBlob(
								toComparisonCsv(rows, partition, { reports: publishedReports, commonWindow, commonWindowUnavailable }),
								"backtest-compare.csv",
							)
						}
					>
						导出对比 CSV
					</Button>
				</div>
			</div>

			{/* Primary 12-03 Chart + Side-by-Side Interval Diff Panel */}
			{partition.members.length === 0 ? (
				<div
					data-testid="multi-run-caliber-empty"
					className="flex h-48 flex-col items-center justify-center gap-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4 text-center text-xs text-(--color-foreground-secondary)"
				>
					<p>所选 run 中没有已发布 report 的 run，口径无法核对，不产生叠加图。</p>
					<p>可在下方口径核对表中查看逐 run 原因；移出后重新选择。</p>
				</div>
			) : partition.members.length === 1 ? (
				<div
					data-testid="multi-run-caliber-single"
					className="flex h-48 flex-col items-center justify-center gap-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4 text-center text-xs text-(--color-foreground-secondary)"
				>
					<p>可并入同一叠加的 run 只有一个，不构成对比。</p>
					<p>其余 run 已按口径分开解释（见下表结论列）；移出不相容 run 或选择同口径运行。</p>
				</div>
			) : (
				<div className="space-y-3">
					<div className="flex flex-wrap items-center justify-between gap-2">
						<ChartLegend
							ariaLabel="净值叠加序列显隐"
							testId="multi-run-legend"
							items={memberResources.map((item) => {
								const slot = resources.indexOf(item);
								return {
									id: item.run.runId,
									label: item.run.runId,
									color: runColor(slot),
									lineStyle: runLineStyle(slot),
									visible: !hiddenRuns.has(item.run.runId),
								};
							})}
							onToggle={(runId) =>
								setHiddenRuns((previous) => {
									const next = new Set(previous);
									if (next.has(runId)) {
										next.delete(runId);
									} else {
										const presentHidden = [...next].filter((id) =>
											memberResources.some((item) => item.run.runId === id),
										);
										if (presentHidden.length >= memberResources.length - 1) return previous;
										next.add(runId);
									}
									return next;
								})
							}
						/>
						<label className="inline-flex items-center gap-1.5 text-xs text-(--color-foreground-secondary)">
							<input
								type="checkbox"
								checked={showDrawdownSubPane}
								onChange={(e) => setShowDrawdownSubPane(e.currentTarget.checked)}
								className="h-3.5 w-3.5 accent-(--brand-accent)"
							/>
							<span>叠加水下回撤副图</span>
						</label>
					</div>

					{/* Desktop wide-screen: main chart left + interval diff card right */}
					<div className="grid min-w-0 grid-cols-1 gap-3 xl:grid-cols-[minmax(0,1fr)_21rem]">
						<div className="min-w-0">
							{navFetchError ? (
								<div
									role="alert"
									data-state="fetch-error"
									className="flex flex-col items-start gap-2 rounded-(--radius-md) border border-(--color-risk-critical-fg) bg-(--color-surface-1) p-4 text-xs"
								>
									<p className="font-medium text-(--color-foreground)">
										净值证据读取失败：{navFetchError.cause.message}
									</p>
									<p className="text-(--color-foreground-secondary)">
										获取失败不会折算为「未发布」或空净值；404 才是未落盘/未发布的业务态。
									</p>
									<Button type="button" size="sm" variant="outline" onClick={refetchAll}>
										重试读取所选 run 证据
									</Button>
								</div>
							) : navLoading ? (
								<div
									className="flex h-64 items-center justify-center rounded-(--radius-md) border border-(--color-border-subtle) text-xs text-(--color-foreground-secondary)"
									data-state="loading"
								>
									正在读取所选 run 的净值证据…
								</div>
							) : series.every((spec) => spec.bars.length === 0) ? (
								<div
									className="flex h-64 flex-col items-center justify-center gap-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4 text-center text-xs text-(--color-foreground-secondary)"
									data-state="nav-empty"
								>
									<p>
										{memberResources.every((item) => item.nav.length === 0)
											? "所选 run 均未落盘净值证据（无 nav.parquet）。"
											: "当前可见 run 均未落盘净值证据；隐藏的 run 中仍有数据，点击图例恢复。"}
									</p>
									<p>指标差异表仍按各 run report 状态呈现。</p>
								</div>
							) : (
								<ChartCockpit
									chartId="backtest-multi-run-nav"
									rangeId="backtest-multi-run-nav"
									ariaLabel="多 run 共同起点归一 100 净值叠加与点差"
									height={340}
									series={series}
									showRightEndLabels
									pinnedTime={pinnedDate ? dateToUnix(pinnedDate) : null}
									onPinTimeChange={(sec) => setPinnedDate(sec !== null ? unixToIso(sec) : null)}
									selectedRange={(() => {
										const from = commonStart ? dateToUnix(commonStart) : null;
										const to = commonEnd ? dateToUnix(commonEnd) : null;
										return from !== null && to !== null ? { from, to } : null;
									})()}
									onRangeSelect={(range) => {
										if (!range) {
											setCommonStart("");
											setCommonEnd("");
										} else {
											setCommonStart(unixToIso(range.from));
											setCommonEnd(unixToIso(range.to));
										}
									}}
									subPanes={[
										...(spreadBars.length > 0
											? [
													{
														id: "nav-point-spread",
														label: "归一净值点差（变体 − 基线）",
														series: [
															{
																id: "spread",
																label: "净值点差",
																points: spreadBars,
																color: "var(--chart-run-2)",
																format: formatNavPointDiff,
															},
														],
														height: 92,
													},
												]
											: []),
										...(drawdownSubPaneSeries.length > 0
											? [
													{
														id: "compare-drawdown",
														label: "水下回撤对比（%）",
														series: drawdownSubPaneSeries,
														height: 92,
													},
												]
											: []),
									]}
									identity={identity}
									exportName="backtest-multi-run-compare"
								/>
							)}
						</div>

						{/* Right-side Interval Diff & Pinned-Day Control Panel */}
						<aside
							aria-label="区间差值与固定日检查"
							data-testid="multi-run-interval-panel"
							className="flex flex-col gap-3 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs"
						>
							<div className="grid grid-cols-2 gap-2">
								<label className="space-y-1">
									<span className="text-(--color-foreground-secondary)">基线（Baseline）</span>
									<select
										aria-label="选择基线运行"
										data-testid="compare-baseline-select"
										value={effectiveBaselineId ?? ""}
										onChange={(e) => setBaselineId(e.currentTarget.value)}
										className="h-7 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-1.5 font-data text-xs"
									>
										{memberResources.map((item) => (
											<option key={item.run.runId} value={item.run.runId}>
												{item.run.runId}
											</option>
										))}
									</select>
								</label>
								<label className="space-y-1">
									<span className="text-(--color-foreground-secondary)">变体（Variant）</span>
									<select
										aria-label="选择变体运行"
										data-testid="compare-variant-select"
										value={effectiveVariantId ?? ""}
										onChange={(e) => setVariantId(e.currentTarget.value)}
										className="h-7 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-1.5 font-data text-xs"
									>
										{memberResources
											.filter((item) => item.run.runId !== effectiveBaselineId)
											.map((item) => (
												<option key={item.run.runId} value={item.run.runId}>
													{item.run.runId}
												</option>
											))}
									</select>
								</label>
							</div>

							<div className="rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-0) p-2.5">
								<div className="text-(--color-foreground-secondary)">
									区间收益差值（变体 − 基线，{effectiveFromDate || "—"} → {effectiveToDate || "—"}）
								</div>
								<div
									data-testid="compare-interval-diff-pp"
									className="mt-1 font-data text-base font-semibold text-(--color-foreground) tabular-nums"
								>
									{intervalComparison.diffPp !== null ? formatSignedPp(intervalComparison.diffPp) : "端点缺失"}
								</div>
								{intervalComparison.missingReason ? (
									<p data-testid="compare-interval-missing" className="mt-1 text-xs text-(--color-risk-warning-fg)">
										{intervalComparison.missingReason}（不填零）
									</p>
								) : (
									<dl className="mt-2 grid grid-cols-[1fr_auto] gap-y-1 font-data tabular-nums">
										<dt className="text-(--color-foreground-secondary)">基线区间收益</dt>
										<dd>
											{intervalComparison.baselineReturnPct !== null
												? formatSignedPct4(intervalComparison.baselineReturnPct)
												: "—"}
										</dd>
										<dt className="text-(--color-foreground-secondary)">变体区间收益</dt>
										<dd>
											{intervalComparison.variantReturnPct !== null
												? formatSignedPct4(intervalComparison.variantReturnPct)
												: "—"}
										</dd>
										<dt className="text-(--color-foreground-secondary)">归一净值点差</dt>
										<dd>
											{intervalComparison.navPointDiff !== null
												? formatNavPointDiff(intervalComparison.navPointDiff)
												: "—"}
										</dd>
									</dl>
								)}
							</div>

							{/* Pinned-day keyboard stepper + trade drill toggle */}
							<section
								aria-label="固定交易日检查区"
								data-testid="pinned-date-inspector"
								// biome-ignore lint/a11y/noNoninteractiveTabindex: 日期检查区需承载左右方向键逐交易日步进
								tabIndex={0}
								onKeyDown={(e) => {
									if (e.key === "ArrowLeft") {
										e.preventDefault();
										stepPinnedDate(-1);
									} else if (e.key === "ArrowRight") {
										e.preventDefault();
										stepPinnedDate(1);
									} else if (e.key === "Escape" && tradesDrawerOpen) {
										e.preventDefault();
										closeTradesDrawer();
									}
								}}
								className="space-y-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-0) p-2.5 focus-visible:outline-2 focus-visible:outline-(--border-focus)"
							>
								<div className="flex items-center justify-between">
									<span className="font-medium text-(--color-foreground)">固定交易日（←/→ 步进）</span>
									{pinnedDate && (
										<button
											type="button"
											onClick={() => setPinnedDate(null)}
											className="text-xs text-(--color-foreground-secondary) underline"
										>
											清除
										</button>
									)}
								</div>
								<div className="flex items-center gap-1.5">
									<Button
										type="button"
										size="xs"
										variant="outline"
										aria-label="上一交易日"
										data-testid="pinned-date-prev"
										onClick={() => stepPinnedDate(-1)}
									>
										←
									</Button>
									<input
										type="date"
										aria-label="固定交易日"
										data-testid="pinned-date-input"
										value={pinnedDate ?? ""}
										onChange={(e) => setPinnedDate(e.currentTarget.value || null)}
										className="h-7 min-w-0 flex-1 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-1) px-1.5 font-data text-xs"
									/>
									<Button
										type="button"
										size="xs"
										variant="outline"
										aria-label="下一交易日"
										data-testid="pinned-date-next"
										onClick={() => stepPinnedDate(1)}
									>
										→
									</Button>
								</div>
								<Button
									ref={tradesTriggerRef}
									type="button"
									size="xs"
									variant={tradesDrawerOpen ? "default" : "outline"}
									disabled={!pinnedDate}
									data-testid="toggle-pinned-day-trades"
									className="w-full"
									onClick={() => (tradesDrawerOpen ? closeTradesDrawer() : setTradesDrawerOpen(true))}
								>
									{tradesDrawerOpen
										? "收起逐笔成交与费用"
										: pinnedDate
											? `看 ${pinnedDate} 逐笔成交`
											: "先固定交易日以查成交"}
								</Button>
							</section>
						</aside>
					</div>

					{/* Stage N3C: First-Divergence-Day, Real-Calendar Gap Breaking, 4-Item Cost & Saved Evidence (lazy-loaded) */}
					{effectiveBaselineId && effectiveVariantId && (
						<Suspense
							fallback={
								<p className="py-3 text-center text-xs text-(--color-foreground-secondary)">
									正在加载首分歧日与比较证据面板…
								</p>
							}
						>
							<LazyBacktestDivergencePanel
								baselineRunId={effectiveBaselineId}
								variantRunId={effectiveVariantId}
								activeSubTab={activeSubTab}
								cursorDate={pinnedDate}
								zoomStart={commonStart}
								zoomEnd={commonEnd}
								benchmarkPoints={
									benchmarkQuery.data
										? (() => {
												const navs = benchmarkQuery.data.navs;
												const baseVal = navs.find(
													(v): v is number => typeof v === "number" && Number.isFinite(v) && v > 0,
												);
												return benchmarkQuery.data.dates.map((d, i) => {
													const raw = navs[i] ?? null;
													const rebased =
														raw !== null && Number.isFinite(raw) && baseVal !== undefined
															? Number(((raw / baseVal) * 100).toFixed(4))
															: null;
													return { tradeDate: d, value: rebased };
												});
											})()
										: undefined
								}
								onJumpToDate={(iso) => setPinnedDate(iso)}
								onApplyEvidence={(ev: SavedComparisonEvidenceResponse) => {
									setBaselineId(ev.baseline_run_id);
									setVariantId(ev.variant_run_id);
									setPinnedDate(ev.cursor_date ?? null);
									setCommonStart(ev.zoom_start ?? "");
									setCommonEnd(ev.zoom_end ?? "");
									if (ev.active_tab && onRestoreEvidenceTab) {
										onRestoreEvidenceTab(ev.active_tab);
									}
								}}
							/>
						</Suspense>
					)}

					{/* Below-chart Diff-First Pinned-Day Trades & Billed Fees Panel */}
					{tradesDrawerOpen && pinnedDate && (
						<section
							aria-label="固定日逐笔成交与费用对比"
							data-testid="pinned-day-trades-panel"
							className="space-y-2 rounded-(--radius-md) border border-(--brand-accent) bg-(--color-surface-1) p-3 text-xs"
						>
							<div className="flex flex-wrap items-center justify-between gap-2">
								<div className="flex flex-wrap items-center gap-3">
									<h4 className="font-semibold text-(--color-foreground)">
										固定日 {pinnedDate} 逐笔成交与实际入账费用对比（差异优先）
									</h4>
									{!baselineDayTradesQuery.isError &&
										!variantDayTradesQuery.isError &&
										!baselineDayTradesQuery.isLoading &&
										!variantDayTradesQuery.isLoading && (
											<span data-testid="pinned-day-fee-summary" className="font-data tabular-nums">
												基线 {pinnedTotalBaseFee.toFixed(2)} 元（{pinnedTotalBaseCount} 笔） vs 变体{" "}
												{pinnedTotalVarFee.toFixed(2)} 元（{pinnedTotalVarCount} 笔） · 费用差{" "}
												<strong>
													{pinnedTotalFeeDiff > 0 ? "+" : pinnedTotalFeeDiff < 0 ? "−" : ""}
													{Math.abs(pinnedTotalFeeDiff).toFixed(2)} 元
												</strong>{" "}
												· 笔数差{" "}
												<strong>
													{pinnedTotalCountDiff > 0 ? "+" : pinnedTotalCountDiff < 0 ? "−" : ""}
													{Math.abs(pinnedTotalCountDiff)} 笔
												</strong>
											</span>
										)}
								</div>
								<Button
									type="button"
									size="xs"
									variant="outline"
									data-testid="collapse-pinned-day-trades"
									onClick={closeTradesDrawer}
								>
									收起（还焦原按钮）
								</Button>
							</div>
							<p className="text-(--color-foreground-secondary)">
								费用口径：实际入账费用含佣金、卖出印花税与过户费，滑点另计；单侧无成交显示 0
								笔，取数失败显示「未取得」并支持原地重试。
							</p>

							{baselineDayTradesQuery.isError || variantDayTradesQuery.isError ? (
								<div
									role="alert"
									data-testid="pinned-day-trades-error"
									className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-sm) border border-(--color-risk-critical-fg) bg-(--color-surface-0) px-3 py-2"
								>
									<span className="text-(--color-risk-critical-fg)">
										未取得当日逐笔成交：
										{baselineDayTradesQuery.isError ? `基线读取失败；` : ""}
										{variantDayTradesQuery.isError ? `变体读取失败；` : ""}
										不以 0 笔冒充。
									</span>
									<Button
										type="button"
										size="xs"
										variant="outline"
										onClick={() => {
											void baselineDayTradesQuery.refetch();
											void variantDayTradesQuery.refetch();
										}}
									>
										原地重试
									</Button>
								</div>
							) : baselineDayTradesQuery.isLoading || variantDayTradesQuery.isLoading ? (
								<p className="py-4 text-center text-(--color-foreground-secondary)">正在读取 {pinnedDate} 逐笔成交…</p>
							) : pinnedSecurityRows.length === 0 ? (
								<p data-testid="pinned-day-trades-zero" className="py-3 text-(--color-foreground-secondary)">
									当日基线 0 笔、变体 0 笔（真实零成交）。
								</p>
							) : (
								<DittoTable
									tableId="pinned-day-security-diff"
									tableTestId="pinned-day-security-diff-table"
									caption={`${pinnedDate} 按证券并排成交与费用差异`}
									rows={pinnedSecurityRows}
									columns={pinnedSecurityColumns}
									getRowKey={(r) => r.key}
									renderExpandedRow={(row) => (
										<div className="grid grid-cols-1 gap-2 text-xs md:grid-cols-2">
											<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2 font-data tabular-nums">
												<div className="font-semibold">基线明细 ({row.baseline.count} 笔)</div>
												<div>
													佣金 {row.baseline.commission.toFixed(2)} · 印花税 {row.baseline.stampDuty.toFixed(2)} ·
													过户费 {row.baseline.transferFee.toFixed(2)} · 滑点(另计) {row.baseline.slippage.toFixed(2)}
												</div>
											</div>
											<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2 font-data tabular-nums">
												<div className="font-semibold">变体明细 ({row.variant.count} 笔)</div>
												<div>
													佣金 {row.variant.commission.toFixed(2)} · 印花税 {row.variant.stampDuty.toFixed(2)} · 过户费{" "}
													{row.variant.transferFee.toFixed(2)} · 滑点(另计) {row.variant.slippage.toFixed(2)}
												</div>
											</div>
										</div>
									)}
								/>
							)}
						</section>
					)}
				</div>
			)}

			{/* Common Window Explicit Date Inputs (keeps backward compat with region "共同区间收益") */}
			{runs.length >= 2 && (
				<section aria-label="共同区间收益" className="space-y-2 border-t border-(--color-border-subtle) pt-2 text-xs">
					<div className="flex flex-wrap items-center gap-3">
						<h3 className="font-medium">共同区间收益</h3>
						<label className="flex items-center gap-1">
							开始{" "}
							<input type="date" value={commonStart} onChange={(event) => setCommonStart(event.currentTarget.value)} />
						</label>
						<label className="flex items-center gap-1">
							结束 <input type="date" value={commonEnd} onChange={(event) => setCommonEnd(event.currentTarget.value)} />
						</label>
					</div>
					<p className="text-(--color-foreground-secondary)">{commonWindowBasis}</p>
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
			)}

			{/* Multi-run Metrics Table (migrated to DittoTable) */}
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

			{/* Caliber Table (migrated to DittoTable) */}
			<section aria-label="比较口径核对" className="min-w-0">
				<h3 className="mb-2 text-xs font-semibold uppercase tracking-[0.08em] text-(--color-foreground-secondary)">
					口径核对（资产池 · 币种 · 时间样本 · 收益定义 · 费用）
				</h3>
				<CaliberTable
					facts={partition.facts}
					members={partition.members}
					excluded={partition.excluded}
					unverifiedAxes={partition.unverifiedAxes}
					reports={publishedReports}
				/>
			</section>

			{reportFetchError && (
				<div
					role="alert"
					data-state="report-fetch-error"
					className="flex flex-wrap items-center gap-2 rounded-(--radius-sm) border border-(--color-risk-warning-fg) bg-(--color-surface-1) px-3 py-2 text-xs"
				>
					<span className="text-(--color-foreground)">
						report 证据读取失败：{reportFetchError.cause.message}（指标表按「读取失败」标注）
					</span>
					<Button type="button" size="sm" variant="outline" onClick={refetchAll}>
						重试读取 report 证据
					</Button>
				</div>
			)}

			<p className="text-xs text-(--color-foreground-secondary)">
				主图曲线按共同起点归一
				100（实/虚/点线型按槽位锁定，隐藏不重排）；下窗为归一净值点差，右栏区间差值单位为百分点（pp）；表内为 run
				原值，金额单位 CNY。
			</p>
		</div>
	);
}
