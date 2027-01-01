import { useQueries, useQuery } from "@tanstack/react-query";
import { lazy, Suspense, useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { ChartCockpit, ChartLegend } from "@/components/chart";
import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { IdentityText } from "@/components/ui/identity-text";
import type { SavedComparisonEvidenceResponse } from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { buildBacktestCompareHref, MAX_COMPARE_RUNS, saveRecentResearchSnapshot } from "@/lib/recent-research";
import { useReportClock, useRetryRequiredReport } from "../hooks/use-report-comparison";
import {
	CALIBER_AXIS_LABELS,
	commonWindowBasis,
	commonWindowReturns,
	partitionByComparability,
	type ReportReadOutcome,
} from "../lib/comparability";
import { toComparisonCsv } from "../lib/comparison-csv";
import { divergenceLabel, divergenceRecord } from "../lib/divergence-readings";
import { downloadTextBlob } from "../lib/download";
import { backtestExportContext } from "../lib/export-context";
import {
	buildPinnedDaySecurityComparison,
	checkDrawdownConflict,
	computeIntervalComparison,
	formatNavPointDiff,
	formatRawFeeDelta,
	formatSignedPp,
	hasPinnedFeeEvidence,
	metricsRows,
	multiRunSeries,
	observedDates,
	runColor,
	runLineStyle,
	runSlotMarker,
	variantMinusBaselinePointSeries,
} from "../lib/multi-run-mapping";
import { alignedBenchmarkPoints, drawdownPoints, formatSignedPercent } from "../lib/nav-chart-mapping";
import { benchmarkPath, isMissingReport, reportPath, requiredReportReason, validNav } from "../lib/report-evidence";
import { backtestDisplayTitle, strategyRevision } from "../lib/run-display";
import {
	backtestBenchmarkQueryOptions,
	backtestCompareDivergenceQueryOptions,
	backtestNavQueryOptions,
	backtestReportQueryOptions,
	backtestTradesByDateQueryOptions,
} from "../queries/backtest-queries";
import type { ComparisonInterval, SelectComparisonPair } from "../stores/backtest-comparison-store";
import type { BacktestNavPoint, BacktestReport, BacktestRun } from "../types";
import {
	BacktestCompareCommonWindow,
	BacktestCompareMetricsTable,
	CaliberTable,
} from "./backtest-compare-caliber-table";
import { BacktestCompareIntervalAside } from "./backtest-compare-interval-aside";
import { BacktestComparePinnedTrades } from "./backtest-compare-pinned-trades";

const LazyBacktestDivergencePanel = lazy(() =>
	import("./backtest-divergence-panel").then((module) => ({ default: module.BacktestDivergencePanel })),
);

type RunResources = {
	readonly run: BacktestRun;
	readonly nav: readonly BacktestNavPoint[];
	readonly navLoading: boolean;
	readonly report: BacktestReport | undefined;
	readonly reportPending: boolean;
	readonly reportFailed: boolean;
	readonly requiredReportMissing: boolean;
	readonly fetchError: ReturnType<typeof toFetchError>;
};

export interface BacktestCompareContextState {
	readonly selectionBlocked: boolean;
	readonly baselineRunId: string | null;
	readonly variantRunId: string | null;
	readonly fromDate: string;
	readonly toDate: string;
	readonly pinnedDate: string | null;
}

export interface BacktestMultiRunCompareProps {
	readonly runs: readonly BacktestRun[];
	readonly startWithFirstPair?: boolean;
	readonly onSelectPair?: SelectComparisonPair | undefined;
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

function toFetchError(runId: string, kind: "nav" | "report", error: Error, refetch: () => Promise<unknown>) {
	if (isMissingReport(error)) return null;
	return { runId, kind, cause: error, retry: () => void refetch() };
}

function reportOutcome(item: RunResources): ReportReadOutcome {
	if (item.report !== undefined && !item.reportFailed) return { state: "published", report: item.report };
	if (item.reportPending) return { state: "pending" };
	if (item.reportFailed) return { state: "failed" };
	return { state: "unpublished" };
}

function useRunResources(runs: readonly BacktestRun[]) {
	const navs = useQueries({
		queries: runs.map((run) => backtestNavQueryOptions(run.runId, { throwOnError: false })),
	});
	const reports = useQueries({
		queries: runs.map((run) => backtestReportQueryOptions(run.runId, { throwOnError: false })),
	});
	const resources: RunResources[] = runs.map((run, index) => {
		const navQuery = navs[index];
		const reportQuery = reports[index];
		const navFirstLoad = navQuery?.isLoading ?? false;
		const navRefetching = navQuery !== undefined && navQuery.fetchStatus !== "idle";
		// A failed refresh can retain the last successful payload, including after a 404.
		const navData = navQuery?.isSuccess ? navQuery.data : [];
		const requiredReportMissing = isMissingReport(navQuery?.error);
		const reportData = reportQuery?.isSuccess && !requiredReportMissing ? reportQuery.data : undefined;
		const reportFirstLoad = reportQuery?.isLoading ?? false;
		const reportRefetching = reportQuery !== undefined && reportQuery.fetchStatus !== "idle";
		const navError = navQuery?.isError ? toFetchError(run.runId, "nav", navQuery.error, navQuery.refetch) : null;
		const reportError = reportQuery?.isError
			? toFetchError(run.runId, "report", reportQuery.error, reportQuery.refetch)
			: null;
		return {
			run,
			nav: navData,
			navLoading: navFirstLoad || (navRefetching && navData.length === 0),
			report: reportData,
			reportPending: reportFirstLoad || (reportRefetching && reportData === undefined),
			reportFailed: reportError !== null,
			requiredReportMissing,
			fetchError: reportError ?? navError,
		};
	});
	return resources;
}

export function BacktestMultiRunCompare({
	runs,
	startWithFirstPair = false,
	onSelectPair,
	initialBaselineId: routeBaselineId,
	initialVariantId: routeVariantId,
	initialFromDate = null,
	initialToDate = null,
	initialPinnedDate = null,
	activeSubTab = "compare",
	suppressContinuePersist: independent = false,
	onContextChange,
	onRestoreEvidenceTab,
}: BacktestMultiRunCompareProps) {
	const clock = useReportClock();
	const suppressContinuePersist = independent || Boolean(clock);
	const resources = useRunResources(runs);
	const retryRequiredReport = useRetryRequiredReport();
	const [hiddenRuns, setHiddenRuns] = useState<ReadonlySet<string>>(new Set());
	// Membership changes must not overwrite a hand-picked direction or select a substitute.
	const [openingIds] = useState(() => (startWithFirstPair ? runs.slice(0, 2).map((run) => run.runId) : []));
	const initialBaselineId = routeBaselineId ?? openingIds[0] ?? null;
	const initialVariantId = routeVariantId ?? openingIds[1] ?? null;
	const [baselineId, setBaselineId] = useState<string | null>(initialBaselineId);
	const [variantId, setVariantId] = useState<string | null>(initialVariantId);
	const [snapshotDate, setSnapshotDate] = useState<string | null>(initialPinnedDate);
	const pinnedDate = onSelectPair ? initialPinnedDate : snapshotDate;
	const [showDrawdownSubPane, setShowDrawdownSubPane] = useState(false);
	const [tradeSource, setTradeSource] = useState<"first" | "pinned" | null>(null);
	const missingSelectRef = useRef<HTMLSelectElement>(null);
	const tradesTriggerRef = useRef<HTMLButtonElement | null>(null);
	const firstDayTrigger = useRef<HTMLButtonElement | null>(null);
	const tradesResult = useRef<HTMLElement>(null);
	const retryNav = useRef<HTMLButtonElement>(null);

	useEffect(() => setBaselineId(initialBaselineId), [initialBaselineId]);
	useEffect(() => setVariantId(initialVariantId), [initialVariantId]);
	useEffect(() => {
		if (!onSelectPair) setSnapshotDate(initialPinnedDate);
	}, [initialPinnedDate, onSelectPair]);

	const partition = useMemo(
		() => partitionByComparability(resources.map((item) => ({ run: item.run, reportOutcome: reportOutcome(item) }))),
		[resources],
	);
	const memberResources = useMemo(
		() => resources.filter((item) => partition.members.includes(item.run.runId)),
		[resources, partition.members],
	);

	// Explicit choices keep their identity even if one report fails or lags.
	// An unpinned comparison can default only after the member list settles.
	const pendingSelection = resources.some((item) => item.reportPending);
	const availableId = (requested: string | null, other: string | null) => {
		if (requested !== null) return partition.members.includes(requested) ? requested : null;
		if (pendingSelection) return null;
		return partition.members.find((id) => id !== other) ?? null;
	};
	const effectiveBaselineId = availableId(baselineId, variantId);
	const effectiveVariantId =
		variantId !== null && variantId === effectiveBaselineId ? null : availableId(variantId, effectiveBaselineId);
	// Once the default pair has been shown, a failed refresh must not promote
	// a third report. Keep this local so it never overwrites a manual choice.
	useEffect(() => {
		if (baselineId === null && variantId === null && effectiveBaselineId && effectiveVariantId) {
			setBaselineId(effectiveBaselineId);
			setVariantId(effectiveVariantId);
		}
	}, [baselineId, variantId, effectiveBaselineId, effectiveVariantId]);

	// Returning from a report must restore the selection, even if it cannot be compared yet.
	const selectedBaselineId = baselineId ?? effectiveBaselineId;
	const selectedVariantId = variantId ?? effectiveVariantId;
	// Only a complete pair can own a session window. A standalone snapshot or
	// an unpaired inspection of the remaining reports keeps its own edits.
	const canSaveInterval =
		onSelectPair &&
		selectedBaselineId &&
		selectedVariantId &&
		runs.some((r) => r.runId === selectedBaselineId) &&
		runs.some((r) => r.runId === selectedVariantId);
	const [localInterval, setLocalInterval] = useState<ComparisonInterval | null>(null);
	const draft = canSaveInterval ? null : localInterval;
	const commonStart = draft?.from ?? initialFromDate ?? "";
	const commonEnd = draft?.to ?? initialToDate ?? "";
	useEffect(() => {
		setLocalInterval(canSaveInterval ? null : { from: initialFromDate ?? "", to: initialToDate ?? "" });
	}, [canSaveInterval, initialFromDate, initialToDate]);
	const choosePair = useCallback(
		(baseline: string | null, variant: string | null, date: string | null, interval?: ComparisonInterval) => {
			if (baseline && variant && onSelectPair && !onSelectPair(baseline, variant, date, interval)) return false;
			if (!onSelectPair) {
				setSnapshotDate(date);
				if (interval) setLocalInterval(interval);
			}
			if (!date) setTradeSource(null);
			setBaselineId(baseline);
			setVariantId(variant);
			return true;
		},
		[onSelectPair],
	);
	const setPinnedDate = useCallback(
		(date: string | null) => choosePair(selectedBaselineId, selectedVariantId, date),
		[choosePair, selectedBaselineId, selectedVariantId],
	);
	function selectInterval(from: string, to: string) {
		if (canSaveInterval) onSelectPair(selectedBaselineId, selectedVariantId, pinnedDate, { from, to });
		else setLocalInterval({ from, to });
	}
	const missingSelection =
		(baselineId !== null && effectiveBaselineId === null) || (variantId !== null && effectiveVariantId === null);
	const selectionBlocked = pendingSelection || missingSelection;

	const baselineResource = resources.find((item) => item.run.runId === effectiveBaselineId) ?? null;
	const variantResource = resources.find((item) => item.run.runId === effectiveVariantId) ?? null;

	const unionDates = useMemo(() => {
		const set = new Set<string>();
		for (const item of memberResources) {
			for (const pt of item.nav) set.add(pt.tradeDate);
		}
		return [...set].sort();
	}, [memberResources]);

	const effectiveFromDate = commonStart || unionDates[0] || "";
	const effectiveToDate = commonEnd || unionDates.at(-1) || "";

	const baselineHasBenchmark =
		baselineResource !== null &&
		!baselineResource.report?.benchmarkGap &&
		baselineResource.report?.benchmarkStatus !== "not_configured" &&
		baselineResource.report?.benchmarkStatus !== "unavailable" &&
		(baselineResource.run.benchmarkReturn !== null ||
			baselineResource.report?.benchmarkInstrumentId != null ||
			baselineResource.report?.benchmarkStatus === "complete");
	const benchmarkQuery = useQuery(
		backtestBenchmarkQueryOptions(
			effectiveBaselineId ?? "",
			Boolean(effectiveBaselineId && memberResources.length >= 2 && baselineHasBenchmark),
		),
	);

	useEffect(() => {
		onContextChange?.({
			selectionBlocked,
			baselineRunId: effectiveBaselineId,
			variantRunId: effectiveVariantId,
			fromDate: commonStart,
			toDate: commonEnd,
			pinnedDate,
		});
	}, [commonEnd, commonStart, effectiveBaselineId, effectiveVariantId, onContextChange, pinnedDate, selectionBlocked]);

	useEffect(() => {
		if (suppressContinuePersist || !baselineResource || !variantResource || !effectiveBaselineId || !effectiveVariantId)
			return;
		const baseNav = baselineResource.nav;
		const varNav = variantResource.nav;
		const anchorBase = baseNav[0]?.nav ?? 0;
		const anchorVar = varNav[0]?.nav ?? 0;
		if (
			anchorBase <= 0 ||
			anchorVar <= 0 ||
			!validNav(baseNav) ||
			!validNav(varNav) ||
			baseNav[0]?.tradeDate !== varNav[0]?.tradeDate
		)
			return;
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
			title: `基线 ${strategyRevision(baselineResource.run)} → 变体 ${strategyRevision(variantResource.run)}`,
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
		pinnedDate,
		runs,
		suppressContinuePersist,
		unionDates,
		variantResource,
	]);

	const pairQuery = useQuery(
		backtestCompareDivergenceQueryOptions(effectiveBaselineId ?? "", effectiveVariantId ?? ""),
	);
	const comparison = useMemo(
		() =>
			effectiveBaselineId && effectiveVariantId && pairQuery.data && !pairQuery.isError
				? {
						baseline: pairQuery.data.baseline_run_id,
						variant: pairQuery.data.variant_run_id,
						analysis: pairQuery.data.analysis,
					}
				: null,
		[pairQuery.data, pairQuery.isError, effectiveBaselineId, effectiveVariantId],
	);
	const pairVerified = comparison !== null && comparison.analysis.comparison_status !== "incomparable_no_overlap";
	const firstDay = pairVerified ? comparison.analysis.first_divergence_date : null;
	const commonRequested = Boolean(commonStart && commonEnd);
	const exportPending =
		selectionBlocked || pairQuery.isFetching || (commonRequested && resources.some((item) => item.navLoading));
	const verifiedCurve = useMemo(() => {
		const path = benchmarkQuery.data;
		if (!baselineHasBenchmark || !path || benchmarkQuery.isError) return undefined;
		const basis = benchmarkPath(baselineResource?.nav ?? [], path, baselineResource?.report?.coverage?.plannedSessions);
		return basis.status === "matched" || basis.status === "series_only" ? path : undefined;
	}, [
		baselineHasBenchmark,
		baselineResource?.report?.coverage?.plannedSessions,
		baselineResource?.nav,
		benchmarkQuery.data,
		benchmarkQuery.isError,
	]);
	const publishedReports = useMemo(
		() => new Map(resources.map((item) => [item.run.runId, item.reportFailed ? undefined : item.report] as const)),
		[resources],
	);
	const sharedCurrency = new Set(partition.facts.map((f) => f.values.currency)).size === 1;
	const commonWindow = !sharedCurrency
		? null
		: commonWindowReturns(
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
					!sharedCurrency
						? "币种未对齐，不计算跨币种收益差。"
						: resources.some((item) => item.fetchError)
							? "有运行的报告或净值读取失败，暂无法核对。"
							: "缺少所有运行共同的连续净值证据。请从各实际区间选择起止交易日。"
				}`
			: null;

	const intervalComparison = useMemo(
		() =>
			pairVerified
				? computeIntervalComparison(
						baselineResource?.nav ?? [],
						variantResource?.nav ?? [],
						effectiveFromDate,
						effectiveToDate,
					)
				: {
						baselineReturnPct: null,
						variantReturnPct: null,
						diffPp: null,
						navPointDiff: null,
						missingReason: comparison ? "全期不可比较，无法确认两轨口径与区间" : "配对结果待核，暂不计算差值",
					},
		[pairVerified, comparison, baselineResource?.nav, effectiveFromDate, effectiveToDate, variantResource?.nav],
	);

	const series = useMemo(() => {
		const baseSeries = multiRunSeries(
			resources
				.map((item, index) => ({ runId: item.run.runId, nav: item.nav, slot: index }))
				.filter((item) => partition.members.includes(item.runId) && !hiddenRuns.has(item.runId)),
			{ base100: true, rebaseDate: commonStart || null },
		);
		if (verifiedCurve && verifiedCurve.dates.length > 0 && baseSeries[0]?.bars.length) {
			const rawAligned = alignedBenchmarkPoints(baseSeries[0].bars, verifiedCurve);
			const anchorUnix = commonStart ? dateToUnix(commonStart) : null;
			const anchorPoint = anchorUnix !== null ? rawAligned.find((bar) => bar.time === anchorUnix) : rawAligned[0];
			const anchorClose = anchorPoint?.close ?? null;
			const aligned =
				anchorClose !== null && anchorClose > 0
					? rawAligned.map((bar) => ({ ...bar, close: bar.close !== null ? (bar.close / anchorClose) * 100 : null }))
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
	}, [verifiedCurve, commonStart, hiddenRuns, partition.members, resources]);

	const spreadBars = useMemo(
		() =>
			pairVerified
				? variantMinusBaselinePointSeries(baselineResource?.nav ?? [], variantResource?.nav ?? [], commonStart || null)
				: [],
		[pairVerified, baselineResource?.nav, commonStart, variantResource?.nav],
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

	const tradeDates = useMemo(() => {
		const baseline = observedDates(baselineResource?.nav, baselineResource?.report);
		const variant = new Set(observedDates(variantResource?.nav, variantResource?.report));
		return baseline.filter((day) => variant.has(day));
	}, [baselineResource?.nav, baselineResource?.report, variantResource?.nav, variantResource?.report]);
	const pairNavError = [baselineResource, variantResource].find((item) => item?.fetchError?.kind === "nav")?.fetchError;
	function tradeNotice(day: string | null) {
		if (!day) return null;
		if (!baselineResource || !variantResource) return "请先核对所选的两份报告。";
		if (baselineResource.navLoading || variantResource.navLoading) return "正在读取两份报告的净值…";
		if (pairNavError) return "所选报告净值读取失败，请在净值图处重试。";
		return tradeDates.includes(day)
			? null
			: `${day} 缺少双方同日有效净值，无法核对成交与费用。可用方向键选共同交易日。`;
	}
	const firstNoticeId = useId();
	const firstNotice = tradeNotice(firstDay);
	const pinnedNotice = tradeNotice(pinnedDate);
	const pinnedDayCovered = pinnedDate !== null && !pinnedNotice;
	const tradesDrawerOpen = tradeSource !== null && pinnedDayCovered;
	// A late recovery cannot reopen a hidden drawer and steal focus.
	useEffect(() => {
		if (pinnedDayCovered || !tradeSource) return;
		// A removed focused panel falls back to body. Leave any other active control alone.
		if (pairNavError && document.activeElement === document.body) retryNav.current?.focus();
		setTradeSource(null);
	}, [pinnedDayCovered, tradeSource, pairNavError]);
	const baselineDayTradesQuery = useQuery(
		backtestTradesByDateQueryOptions(effectiveBaselineId ?? "", pinnedDate ?? "", tradesDrawerOpen),
	);
	const variantDayTradesQuery = useQuery(
		backtestTradesByDateQueryOptions(effectiveVariantId ?? "", pinnedDate ?? "", tradesDrawerOpen),
	);

	const pinnedSecurityRows = useMemo(() => {
		const baselineTrades = baselineDayTradesQuery.data;
		const variantTrades = variantDayTradesQuery.data;
		if (!pinnedDate || !tradesDrawerOpen || !baselineTrades || !variantTrades) return null;
		const baselineFeeStatement = baselineResource?.report?.feeStatement ?? null;
		const variantFeeStatement = variantResource?.report?.feeStatement ?? null;
		if (
			!hasPinnedFeeEvidence(baselineTrades, baselineFeeStatement) ||
			!hasPinnedFeeEvidence(variantTrades, variantFeeStatement)
		) {
			return null;
		}
		return buildPinnedDaySecurityComparison({
			pinnedDate,
			baselineTrades,
			variantTrades,
			baselineFeeStatement,
			variantFeeStatement,
		});
	}, [
		baselineDayTradesQuery.data,
		baselineResource?.report?.feeStatement,
		pinnedDate,
		tradesDrawerOpen,
		variantDayTradesQuery.data,
		variantResource?.report?.feeStatement,
	]);

	const stepPinnedDate = useCallback(
		(delta: -1 | 1) => {
			const next =
				delta > 0
					? tradeDates.find((day) => !pinnedDate || day > pinnedDate)
					: tradeDates.findLast((day) => !pinnedDate || day < pinnedDate);
			if (next) setPinnedDate(next);
		},
		[pinnedDate, setPinnedDate, tradeDates],
	);

	const closeTradesDrawer = useCallback(() => {
		setTradeSource(null);
		window.requestAnimationFrame(() => {
			const trigger = tradeSource === "first" ? firstDayTrigger.current : null;
			(trigger ?? tradesTriggerRef.current)?.focus();
		});
	}, [tradeSource]);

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

	const drawdownConflicts = useMemo(() => {
		const map = new Map<string, { readonly reportedPct: number; readonly curvePct: number }>();
		for (const item of resources) {
			const reported = item.report?.alphaStats?.maxDrawdown ?? null;
			if (!item.report || item.nav.length === 0 || reported == null) continue;
			const basis = reportPath(item.nav, {
				initialCash: item.report.initialCash,
				finalNav: item.report.finalNav,
				reportedDrawdownPct: reported,
				currency: item.report.feeStatement?.currency ?? item.report.dividendStatement?.currency ?? null,
				plannedSessions: item.report.coverage?.plannedSessions ?? null,
				periodStart: item.report.periodStart,
				periodEnd: item.report.periodEnd,
			});
			if (basis.status === "conflict") {
				const conflict = checkDrawdownConflict(reported, basis.deepestPct);
				if (conflict) map.set(item.run.runId, { reportedPct: conflict.reportedPct, curvePct: conflict.curvePct });
			}
		}
		return map;
	}, [resources]);

	const survivingSingleSeries = useMemo(() => {
		const candidates = memberResources.filter((item) => item.nav.length > 0 && validNav(item.nav));
		if (candidates.length !== 1) return [];
		const survivor = candidates[0];
		if (!survivor) return [];
		const slot = resources.indexOf(survivor);
		return multiRunSeries([{ runId: survivor.run.runId, nav: survivor.nav, slot }], {
			base100: true,
			rebaseDate: commonStart || null,
		});
	}, [commonStart, memberResources, resources]);

	const headerFeeDelta = useMemo(() => {
		const totalDelta = comparison?.analysis.cost_breakdown?.delta.total_cost;
		return formatRawFeeDelta(totalDelta);
	}, [comparison?.analysis.cost_breakdown?.delta.total_cost]);

	const headerUnexplainedPp = comparison?.analysis.unexplained_return_diff_pp ?? null;

	const navLoading = memberResources.some((item) => item.navLoading);
	const navFetchError =
		pairNavError ?? memberResources.find((item) => item.fetchError?.kind === "nav")?.fetchError ?? null;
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

	const direction =
		effectiveVariantId && effectiveBaselineId
			? `变体 ${effectiveVariantId} − 基线 ${effectiveBaselineId}`
			: "比较方向待选";
	const identity = useMemo(
		() => ({
			dataSourceName: `运行产物（共同起点归一 100，#N 为槽位）：${visibleRunLabels.join(" · ")}；${direction}；${resources
				.filter(
					(item, index) =>
						index < MAX_COMPARE_RUNS && partition.members.includes(item.run.runId) && !hiddenRuns.has(item.run.runId),
				)
				.map((item) => backtestExportContext(item.run.runId, strategyRevision(item.run), item.report))
				.join("；")}；口径核对：${
				!comparison
					? "配对待核"
					: !pairVerified
						? "不可比较"
						: partition.unverifiedAxes.length > 0
							? `已记录轴相同（未记录轴：${partition.unverifiedAxes.map((axis) => CALIBER_AXIS_LABELS[axis]).join("、")}）`
							: "各轴一致"
			}`,
			snapshotId: null,
			knowledgeCutoff: null,
			publicationCutoff: null,
		}),
		[visibleRunLabels, direction, resources, partition, hiddenRuns, comparison, pairVerified],
	);

	const exportMarkdown = useCallback(() => {
		const lines = [
			"# Ditto 多运行对比报告",
			`- 基线 ${effectiveBaselineId ?? "—"}`,
			comparison ? `- 全期比较 ${divergenceRecord(comparison)}` : "- 首分歧日未核实",
			`- 变体：${effectiveVariantId ?? "—"}`,
			`- 对比区间：${effectiveFromDate || "—"} → ${effectiveToDate || "—"}`,
			`- 区间差值（变体 − 基线）：${intervalComparison.diffPp !== null ? formatSignedPp(intervalComparison.diffPp) : (intervalComparison.missingReason ?? "—")}`,
			...(commonWindow
				? [
						`- 共同区间 ${commonWindow.start} 至 ${commonWindow.end} · ${commonWindow.sessions} 个交易日 · ${commonWindowBasis}`,
						...commonWindow.rows.map(
							(row) => `  - ${row.runId} · 期初净值 ${row.openingNav} · 绝对收益 ${row.returnLabel}`,
						),
					]
				: commonWindowUnavailable
					? [`- 共同区间未核实 · ${commonWindowUnavailable}`]
					: []),
			`- 固定日：${pinnedDate ?? "未固定"}`,
			"",
			"| 槽位 | 运行 | 区间 | 年化收益 | 最大回撤 | 夏普 |",
			"|---|---|---|---|---|---|",
			...rows.map(
				(r, idx) =>
					`| #${idx + 1} (${runLineStyle(idx)}) | ${r.runId} ${r.strategyName ?? r.strategyId}（修订 ${r.strategyVersion || "—"}） | ${r.period} | ${r.annualizedReturn} | ${r.maxDrawdown} | ${r.sharpe} |`,
			),
			"",
			...identity.dataSourceName
				.split(/\s*(?:·|;)\s*/)
				.filter(Boolean)
				.map((part, idx) => (idx === 0 ? `> PIT 脚注：${part}` : `>   - ${part}`)),
		];
		downloadTextBlob(lines.join("\n"), "backtest-compare.md", "text/markdown;charset=utf-8;");
	}, [
		commonWindow,
		commonWindowUnavailable,
		comparison,
		effectiveBaselineId,
		effectiveFromDate,
		effectiveToDate,
		effectiveVariantId,
		identity.dataSourceName,
		intervalComparison,
		pinnedDate,
		rows,
	]);

	const compareTabHref =
		!clock && !selectionBlocked && effectiveBaselineId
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
			{resources
				.filter((item) => item.requiredReportMissing)
				.map(({ run, reportPending, navLoading, fetchError }) => (
					<div
						key={run.runId}
						role="status"
						className="flex flex-wrap items-center gap-2 text-sm text-(--status-warn-fg)"
					>
						<IdentityText value={run.runId} /> {requiredReportReason(fetchError?.cause)}，无法核对净值。
						<Button
							type="button"
							size="sm"
							variant="outline"
							disabled={reportPending || navLoading}
							onClick={() => void retryRequiredReport(run.runId)}
						>
							重试核对报告与净值
						</Button>
					</div>
				))}
			{missingSelection && (
				<p role="status" className="text-sm text-(--status-warn-fg)">
					指定对照 <IdentityText value={baselineId ?? "待选"} /> → <IdentityText value={variantId ?? "待选"} />{" "}
					尚不可用。图中其他运行仅供查看。
					{partition.members.length >= 2 && !pendingSelection ? (
						<Button type="button" size="xs" variant="outline" onClick={() => missingSelectRef.current?.focus()}>
							{effectiveBaselineId ? "重选变体" : "重选基线"}
						</Button>
					) : (
						"请在下方核对报告或回目录补选。"
					)}
				</p>
			)}
			<div className="flex flex-wrap items-center justify-between gap-2 text-xs">
				<div className="space-y-1">
					<span className="block text-(--status-warn-fg)">
						受限历史研究对比 · 变体 − 基线 · 区间收益差按百分点，净值差按归一净值点
					</span>
					{(baselineResource || variantResource) && (
						<div
							data-testid="compare-headline-summary"
							className="flex flex-wrap items-center gap-x-2.5 gap-y-1 font-data text-xs text-(--text-secondary) tabular-nums"
						>
							<span>
								基线{" "}
								<strong className="font-sans text-(--text-primary)">
									{baselineResource
										? `${backtestDisplayTitle(baselineResource.run)} v${baselineResource.run.strategyVersion || "—"}`
										: "待选"}
								</strong>
							</span>
							<span>
								变体{" "}
								<strong className="font-sans text-(--text-primary)">
									{variantResource
										? `${backtestDisplayTitle(variantResource.run)} v${variantResource.run.strategyVersion || "—"}`
										: "待选"}
								</strong>
							</span>
							<span>
								首分歧日{" "}
								<strong className="text-(--text-primary)">
									{firstDay ?? (comparison?.analysis.comparison_status === "coincident" ? "无（未达阈值）" : "待核")}
								</strong>
							</span>
							{headerFeeDelta !== null && (
								<span data-testid="compare-header-fee-delta">
									费用差 <strong className="text-(--text-primary)">{headerFeeDelta}</strong>
								</span>
							)}
							{headerUnexplainedPp !== null && Number.isFinite(headerUnexplainedPp) && (
								<span
									data-testid="compare-header-unexplained-pp"
									className="rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-1.5 py-0.5 text-(--status-warn-fg)"
								>
									未解释收益差 {headerUnexplainedPp > 0 ? "+" : headerUnexplainedPp < 0 ? "−" : ""}
									{Math.abs(headerUnexplainedPp).toFixed(2)} pp
								</span>
							)}
						</div>
					)}
					{comparison && (
						<strong className="block text-sm text-(--text-primary) tabular-nums" data-testid="full-period-decision">
							<IdentityText value={comparison.variant} /> − <IdentityText value={comparison.baseline} /> ·{" "}
							{comparison.analysis.comparison_status === "incomparable_no_overlap"
								? "全期不可比较"
								: comparison.analysis.comparison_status === "coincident"
									? "全期单日差绝对值未达 0.15 个百分点"
									: `全期单日差绝对值 · ${comparison.analysis.first_divergence_date} 首次达到 0.15 个百分点`}
							{comparison.analysis.comparison_status === "incomparable_no_overlap"
								? comparison.analysis.summary_sentence && ` · ${comparison.analysis.summary_sentence}`
								: comparison.analysis.first_divergence_date && (
										<>
											{" · 当日 "}
											{comparison.analysis.same_day_return_diff_pp === null
												? "待核"
												: formatSignedPp(comparison.analysis.same_day_return_diff_pp)}
											{" · "}
											{comparison.analysis.comparison_status === "divergent" &&
											comparison.analysis.post_5d_cumulative_diff_pp !== null
												? `后续 5 日复合收益差 ${formatSignedPp(comparison.analysis.post_5d_cumulative_diff_pp)}（次日起算）`
												: divergenceLabel(comparison.analysis)}
										</>
									)}
						</strong>
					)}
				</div>
				<div className="flex flex-wrap items-center gap-1.5">
					{firstDay && (
						<Button
							ref={firstDayTrigger}
							disabled={firstNotice !== null}
							aria-describedby={firstNotice ? firstNoticeId : undefined}
							type="button"
							size="xs"
							variant="outline"
							onClick={() => {
								if (!setPinnedDate(firstDay)) return;
								setTradeSource("first");
								tradesResult.current?.focus();
							}}
						>
							核对首分歧日逐笔与费用
						</Button>
					)}
					{firstNotice && (
						<span role="status" id={firstNoticeId} className="text-(--status-warn-fg)">
							{firstNotice}
						</span>
					)}
					{compareTabHref && (
						<a
							href={compareTabHref}
							target="_blank"
							rel="noreferrer"
							data-testid="open-independent-compare-tab"
							className="inline-flex items-center gap-1 rounded-(--radius-xs) border border-(--border-subtle) px-2 py-1 text-xs text-(--text-primary) hover:border-(--brand-accent)"
						>
							独立对照标签打开
							<DittoIcon name="arrow-up-right" size={12} />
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
								toComparisonCsv(rows, partition, {
									reports: publishedReports,
									pinnedDate,
									commonWindow,
									commonWindowUnavailable,
									comparison,
								}),
								"backtest-compare.csv",
							)
						}
					>
						导出对比 CSV
					</Button>
				</div>
			</div>

			{partition.members.length === 0 ? (
				<div
					data-testid="multi-run-caliber-empty"
					className="flex h-44 flex-col items-center justify-center gap-2 border-y border-(--border-subtle) p-4 text-center text-xs text-(--text-secondary)"
				>
					<p>所选 run 中没有已发布 report 的 run，口径无法核对，不产生叠加图。</p>
					<p>可在下方口径核对表中查看逐 run 原因；移出后重新选择。</p>
				</div>
			) : partition.members.length === 1 ? (
				<div
					data-testid="multi-run-caliber-single"
					className="space-y-3 border-y border-(--border-subtle) py-3 text-xs text-(--text-secondary)"
				>
					<div className="flex flex-wrap items-center justify-between gap-2">
						<div>
							<p className="font-medium text-(--text-primary)">可并入同一叠加的 run 只有一个，不构成对比。</p>
							<p>
								其余 run 已按口径分开解释（见下表结论列）；保留当前单侧曲线仅供核对，移出不相容 run 或补回同口径运行。
							</p>
						</div>
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="compare-recover-run-btn"
							onClick={() => {
								const failedItem = resources.find((item) => item.fetchError || item.requiredReportMissing);
								if (failedItem) {
									if (failedItem.requiredReportMissing) void retryRequiredReport(failedItem.run.runId);
									else failedItem.fetchError?.retry();
								} else {
									missingSelectRef.current?.focus();
								}
							}}
						>
							补回
						</Button>
					</div>
					{survivingSingleSeries.length > 0 && (
						<div data-single-side="true" className="min-w-0">
							<ChartCockpit
								chartId="backtest-multi-run-single-survivor"
								rangeId="backtest-multi-run-nav"
								ariaLabel="单侧留存净值曲线（不构成对比）"
								height={240}
								series={survivingSingleSeries}
								showRightEndLabels
								identity={identity}
								exportName="backtest-single-survivor"
							/>
						</div>
					)}
				</div>
			) : (
				<div className="space-y-3">
					<div className="flex flex-wrap items-center justify-between gap-2">
						<span className="min-w-0 text-xs text-(--text-secondary) [overflow-wrap:anywhere]">
							{direction} · {commonStart || commonEnd ? "自选区间" : "默认全窗"}
						</span>
						<ChartLegend
							ariaLabel="净值叠加序列显隐"
							testId="multi-run-legend"
							items={memberResources.map((item) => {
								const slot = resources.indexOf(item);
								const marker = runSlotMarker(slot);
								const name = backtestDisplayTitle(item.run);
								const rev = item.run.strategyVersion ? `v${item.run.strategyVersion}` : "—";
								const label =
									name === item.run.runId
										? `${marker} ${item.run.runId} ${rev}`
										: `${marker} ${name} ${rev} · ${item.run.runId}`;
								return {
									id: item.run.runId,
									label,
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
						<DittoCheckbox
							checked={showDrawdownSubPane}
							onCheckedChange={setShowDrawdownSubPane}
							label="叠加水下回撤副图"
						/>
					</div>

					<div className="grid min-w-0 grid-cols-1 gap-3 border-y border-(--border-subtle) xl:grid-cols-[minmax(0,1fr)_21rem]">
						<div className="min-w-0 py-3">
							{navFetchError ? (
								<div className="space-y-3">
									<div role="alert" data-state="fetch-error" className="flex flex-col items-start gap-2 p-4 text-xs">
										<p className="font-medium text-(--text-primary)">
											<IdentityText value={navFetchError.runId} /> 净值证据读取失败：
											{describeApiError(navFetchError.cause)}
										</p>
										<p className="text-(--text-secondary)">已发布的报告指标仍可核对。请重试读取这份报告的净值。</p>
										<div className="flex flex-wrap items-center gap-2">
											<Button ref={retryNav} type="button" size="sm" variant="outline" onClick={navFetchError.retry}>
												重试读取所选 run 证据
											</Button>
											<Button
												type="button"
												size="sm"
												variant="outline"
												data-testid="compare-recover-run-btn"
												onClick={navFetchError.retry}
											>
												补回
											</Button>
										</div>
									</div>
									{survivingSingleSeries.length > 0 && (
										<div data-single-side="true" className="min-w-0">
											<p className="mb-1 text-xs text-(--text-secondary)">
												保留单侧留存曲线仅供核对；缺席侧恢复前不计算收益差。
											</p>
											<ChartCockpit
												chartId="backtest-multi-run-single-survivor"
												rangeId="backtest-multi-run-nav"
												ariaLabel="单侧留存净值曲线（缺席侧读取失败）"
												height={220}
												series={survivingSingleSeries}
												showRightEndLabels
												identity={identity}
												exportName="backtest-single-survivor"
											/>
										</div>
									)}
								</div>
							) : navLoading ? (
								<div
									className="flex h-64 items-center justify-center text-xs text-(--text-secondary)"
									data-state="loading"
								>
									正在读取所选 run 的净值证据…
								</div>
							) : series.every((spec) => spec.bars.length === 0) ? (
								<div
									className="flex h-64 flex-col items-center justify-center gap-2 p-4 text-center text-xs text-(--text-secondary)"
									data-state="nav-empty"
								>
									<p>
										{memberResources.every((item) => item.nav.length === 0)
											? "所选回测均无净值序列。"
											: "当前可见回测均无净值序列；隐藏的回测中仍有数据，点击图例恢复。"}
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
									onRangeSelect={(range) =>
										selectInterval(range ? unixToIso(range.from) : "", range ? unixToIso(range.to) : "")
									}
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

						<BacktestCompareIntervalAside
							missingSelectRef={missingSelectRef}
							memberRuns={memberResources.map((m) => m.run)}
							effectiveBaselineId={effectiveBaselineId}
							effectiveVariantId={effectiveVariantId}
							effectiveFromDate={effectiveFromDate}
							effectiveToDate={effectiveToDate}
							pinnedDate={pinnedDate}
							pinnedNotice={pinnedNotice}
							tradesDrawerOpen={tradesDrawerOpen}
							tradesTriggerRef={tradesTriggerRef}
							intervalComparison={intervalComparison}
							onBaselineChange={(next) =>
								next === effectiveVariantId
									? choosePair(next, selectedBaselineId, pinnedDate)
									: choosePair(next, selectedVariantId, null)
							}
							onVariantChange={(next) => choosePair(selectedBaselineId, next, null)}
							onPinnedDateChange={setPinnedDate}
							onStepPinnedDate={stepPinnedDate}
							onToggleTradesDrawer={() => {
								if (tradesDrawerOpen) return closeTradesDrawer();
								setTradeSource("pinned");
							}}
							onCloseTradesDrawer={closeTradesDrawer}
						/>
					</div>

					{effectiveBaselineId && effectiveVariantId && baselineResource && variantResource && (
						<Suspense
							fallback={
								<p className="py-3 text-center text-xs text-(--text-secondary)">正在加载首分歧日与比较证据面板…</p>
							}
						>
							<LazyBacktestDivergencePanel
								slots={{ baseline: resources.indexOf(baselineResource), variant: resources.indexOf(variantResource) }}
								baselineLabel={`${baselineResource.run.strategyName ?? baselineResource.run.strategyId}（修订 ${baselineResource.run.strategyVersion || "—"}）`}
								variantLabel={`${variantResource.run.strategyName ?? variantResource.run.strategyId}（修订 ${variantResource.run.strategyVersion || "—"}）`}
								key={JSON.stringify([effectiveBaselineId, effectiveVariantId])}
								baselineRunId={effectiveBaselineId}
								variantRunId={effectiveVariantId}
								activeSubTab={activeSubTab}
								cursorDate={pinnedDate}
								zoomStart={commonStart}
								zoomEnd={commonEnd}
								benchmarkPoints={
									verifiedCurve
										? (() => {
												const navs = verifiedCurve.navs;
												const baseVal = navs.find(
													(v): v is number => typeof v === "number" && Number.isFinite(v) && v > 0,
												);
												return verifiedCurve.dates.map((d, i) => {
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
									if (
										!choosePair(ev.baseline_run_id, ev.variant_run_id, ev.cursor_date ?? null, {
											from: ev.zoom_start ?? "",
											to: ev.zoom_end ?? "",
										})
									)
										return;
									if (ev.active_tab && onRestoreEvidenceTab) onRestoreEvidenceTab(ev.active_tab);
								}}
							/>
						</Suspense>
					)}

					{tradesDrawerOpen && pinnedDate && (
						<BacktestComparePinnedTrades
							result={tradesResult}
							pinnedDate={pinnedDate}
							effectiveBaselineId={effectiveBaselineId}
							effectiveVariantId={effectiveVariantId}
							rows={pinnedSecurityRows}
							baselineLoading={baselineDayTradesQuery.isLoading}
							variantLoading={variantDayTradesQuery.isLoading}
							baselineError={baselineDayTradesQuery.isError}
							variantError={variantDayTradesQuery.isError}
							onRetry={() => {
								if (baselineDayTradesQuery.isError) void baselineDayTradesQuery.refetch();
								if (variantDayTradesQuery.isError) void variantDayTradesQuery.refetch();
							}}
							onClose={closeTradesDrawer}
						/>
					)}
				</div>
			)}

			{runs.length >= 2 && (
				<BacktestCompareCommonWindow
					commonStart={commonStart}
					commonEnd={commonEnd}
					onCommonStartChange={(from) => selectInterval(from, commonEnd)}
					onCommonEndChange={(to) => selectInterval(commonStart, to)}
					commonRequested={commonRequested}
					exportPending={exportPending}
					commonWindow={commonWindow}
					commonWindowUnavailable={commonWindowUnavailable}
				/>
			)}

			<BacktestCompareMetricsTable
				origin={onSelectPair ? (startWithFirstPair ? "catalog" : "automatic") : "snapshot"}
				runs={runs}
				rows={rows}
				reports={reports}
				drawdownConflicts={drawdownConflicts}
				selectedBaselineId={selectedBaselineId}
				selectedVariantId={selectedVariantId}
				commonStart={commonStart}
				commonEnd={commonEnd}
				pinnedDate={pinnedDate}
			/>

			<section aria-label="比较口径核对" className="min-w-0">
				<h3 className="mb-2 text-xs font-semibold uppercase tracking-[0.08em] text-(--text-secondary)">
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
					className="flex flex-wrap items-center gap-2 border-l-2 border-(--status-warn-fg) pl-3 py-1.5 text-xs"
				>
					<span className="text-(--text-primary)">
						<IdentityText value={reportFetchError.runId} /> report 证据读取失败：
						{describeApiError(reportFetchError.cause)}（指标表按「读取失败」标注）
					</span>
					<Button type="button" size="sm" variant="outline" onClick={reportFetchError.retry}>
						重试读取 report 证据
					</Button>
				</div>
			)}

			<p className="text-xs text-(--text-secondary)">
				主图曲线按共同起点归一
				100（实/虚/点线型按槽位锁定，隐藏不重排）；下窗为归一净值点差，右栏区间差值单位为百分点（pp）；表内为 run
				原值，金额单位 CNY。
			</p>
		</div>
	);
}
