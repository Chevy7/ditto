import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";
import type {
	CockpitMarker,
	CockpitOverlay,
	CockpitPriceZone,
	CockpitSeriesSpec,
	CollisionPriceLabelSpec,
} from "@/components/chart";
import type { BarPeriod } from "@/components/chart/cockpit/chart-data";
import { indexSignalPlans, signalPackageQuery } from "@/entities/account";
import {
	chartMinuteClock,
	INTRADAY_LABEL_PRIORITY,
	type IntradayOverlayLiteral,
	instrumentEntityQueries,
	isIntradayBarPeriod,
	mapIntradayBarsToCockpit,
	mapVolumeProfileToSpec,
	resolvePricePrecision,
	useLiveMicrostructure,
} from "@/entities/instrument";
import { type DecisionContextAnomaly, PrivateResearchNotesPanel } from "@/entities/query-clock";
import { returnThroughHistory, useNavigationTrailStore } from "@/features/navigation";
import { useBarReplay } from "@/hooks/use-bar-replay";
import { describeApiError } from "@/lib/api-error-text";
import { dateYearsBefore, isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { shortIdentity } from "@/lib/short-identity";
import { createInstrumentObservation, dualContextKeys } from "../api/dual-context";
import type { OverlayKind } from "../api/indicator-overlays";
import type { BarAdjustment } from "../api/instrument-workspace";
import { useCapitalProfile, useEtfNav, useIndicatorSeries, useInstrumentChart, useInstrumentDetail } from "../hooks";
import { useInstrumentPlan } from "../hooks/use-instrument-plan";
import { useActiveQueryClockKey } from "../hooks/use-instrument-workspace";
import {
	buildDisplayBarsWithMissingSessions,
	buildDualObjectChartOverlays,
	buildDualObjectOffsetBracket,
	buildManualDraftHref,
	type ChartObjectMode,
	computeChartLimitBand,
	tradeLevelAction,
} from "../lib/chart-dual-object-overlays";
import { primaryAnswerFromBars, toCockpitBars, tradeDateToUnix } from "../lib/chart-mapping";
import {
	buildSmartMoneySubPane,
	computePitIctFvgZones,
	computePitRelativeVolumePane,
	computePitSwingMarkers,
	type IndicatorToggles,
	indicatorOverlays,
	indicatorSubPanes,
	readIndicatorToggles,
	writeIndicatorToggles,
} from "../lib/indicator-overlays";
import { chartObservation, chartObservationTarget, transferCalendarIssue } from "../model/chart-observation";
import { chartQuoteComparison } from "../model/chart-quote";
import { instrumentQueries } from "../queries/instrument-queries";
import { chartSnapshot, chartVisit, chartVisitKey, previousChartVisit } from "../stores/chart-session";
import type { InstrumentDrillContext } from "../types";
import { InstrumentChartCanvas } from "./instrument-chart-canvas";
import { InstrumentChartDecisionRail } from "./instrument-chart-decision-rail";
import { hasActionableChartDiagnostic, InstrumentChartStatusBanners } from "./instrument-chart-status-banners";
import {
	BENCHMARK_OPTIONS,
	type ChartBenchmarkKey,
	type ChartLayoutMode,
	InstrumentChartToolbar,
} from "./instrument-chart-toolbar";

interface InstrumentChartViewProps {
	readonly id: string;
	/** 回测买卖点下钻上下文：定位日滚入可视中心 + 买卖 marker + as_of 水位线。 */
	readonly drill?: InstrumentDrillContext | undefined;
	/**
	 * 观察日锚点（如自选/筛选带入）：合法 YYYY-MM-DD 时成为初始截至日期，
	 * 使 K 线 Primary Answer 与来源观察面同日同口径；非法值忽略。
	 */
	readonly observeDate?: string | undefined;
	readonly visit?: string | undefined;
	/** 进入来源：screener 默认展示「明日候选」，signals 默认展示「今日已有计划」。 */
	readonly source?: "screener" | "signals" | "watchlist" | "calendar" | undefined;
	/** 账户上下文（从信号页/风控页携带）。 */
	readonly accountId?: string | undefined;
	/** 计划上下文（避免多计划冲突时误选其他计划）。 */
	readonly planVersion?: number | undefined;
	readonly planId?: string | undefined;
	/** 校验后的站内回跳路径。 */
	readonly returnTo?: string | undefined;
	/** URL 参数解析异常（显式提示，绝不静默退回当天）。 */
	readonly contextAnomalies?: readonly DecisionContextAnomaly[] | undefined;
	/** URL 深链周期 */
	readonly initialPeriod?: BarPeriod | undefined;
	/** URL 深链基准叠加 */
	readonly initialBenchmark?: ChartBenchmarkKey | undefined;
	/** URL 深链布局（单图 / 1+2 主从） */
	readonly initialLayout?: ChartLayoutMode | undefined;
	/** Optional callback to sync active object mode (`B2` vs `B3`) to parent header strip. */
	readonly onActiveObjectModeChange?: ((mode: ChartObjectMode) => void) | undefined;
}

function isEditableKeyboardTarget(target: EventTarget | null): boolean {
	if (!(target instanceof HTMLElement)) return false;
	if (target.isContentEditable) return true;
	const tag = target.tagName;
	return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
}

function dateDaysAgo(days: number): string {
	const date = new Date(Date.now() + 8 * 60 * 60 * 1000);
	date.setUTCDate(date.getUTCDate() - days);
	return date.toISOString().slice(0, 10);
}

export function InstrumentChartView(props: InstrumentChartViewProps) {
	// The router can reuse this component for a different chart on the same route.
	const entry = JSON.stringify([
		props.id,
		props.source,
		props.observeDate,
		props.visit,
		props.planId,
		props.planVersion,
		props.accountId,
		props.returnTo,
		props.drill,
	]);
	return <InstrumentChartWorkspace key={entry} {...props} />;
}

function InstrumentChartWorkspace({
	id,
	drill,
	observeDate,
	visit: screenerVisit,
	source,
	accountId,
	planVersion,
	planId,
	returnTo,
	contextAnomalies = [],
	initialPeriod,
	initialBenchmark,
	initialLayout,
	onActiveObjectModeChange,
}: InstrumentChartViewProps) {
	const queryClient = useQueryClient();
	const router = useRouter({ warn: false });
	const anchoredEndDate = observeDate !== undefined && isValidIsoCalendarDate(observeDate) ? observeDate : null;

	const clock = useActiveQueryClockKey();
	const { mode: clockMode, asOfDate: clockAsOfDate, phase: clockPhase } = clock;
	const numericInstrumentId = Number(id);
	const { syncedPlan, dualContext, fetching, clockDate, failures, unresolvedRun } = useInstrumentPlan(
		numericInstrumentId,
		{
			visit: screenerVisit,
			source,
			accountId,
			planId,
			planVersion,
			observeDate,
		},
	);
	const sourceFailed = failures.length > 0;
	// The screener starts without a plan in the URL. Its review link adds the same
	// verified plan to history; both directions must resolve to the same visit.
	const linked = source === "screener" && !planId ? syncedPlan : undefined;
	const visitKey =
		drill || contextAnomalies.length || sourceFailed || unresolvedRun || (planId && !syncedPlan)
			? null
			: chartVisitKey(
					{
						id,
						visit: screenerVisit,
						source,
						observeDate: anchoredEndDate ?? undefined,
						accountId: accountId ?? linked?.account_id,
						planId: planId ?? linked?.plan_id,
						planVersion: planVersion ?? linked?.plan_version,
						returnTo,
					},
					clock,
				);
	const [selectedPeriod, setPeriod] = useState<BarPeriod>();
	const [expiredVisit, setExpiredVisit] = useState<string | null>(null);
	const restored = visitKey !== expiredVisit ? previousChartVisit(visitKey) : undefined;
	const period = selectedPeriod ?? initialPeriod ?? restored?.period ?? "daily";
	const [benchmark, setBenchmark] = useState<ChartBenchmarkKey>(initialBenchmark ?? "none");
	const [layoutMode, setLayoutMode] = useState<ChartLayoutMode>(initialLayout ?? "single");
	const [multiSync, setMultiSync] = useState({ syncTime: true, syncSymbol: false, syncRange: false });
	const [multiPinnedTime, setMultiPinnedTime] = useState<number | null>(null);

	const syncSearchParam = (
		patch: Partial<{
			period: BarPeriod;
			compare: ChartBenchmarkKey;
			layout: ChartLayoutMode;
			plan: { plan_id: string; account_id: string; plan_version: number };
		}>,
	) => {
		if (!router) return;
		try {
			const url = new URL(window.location.href);
			if (patch.plan) {
				url.searchParams.set("plan_id", patch.plan.plan_id);
				url.searchParams.set("plan_version", String(patch.plan.plan_version));
				url.searchParams.set("account_id", patch.plan.account_id);
			}
			if (patch.period !== undefined) {
				if (patch.period === "daily") url.searchParams.delete("period");
				else url.searchParams.set("period", patch.period);
			}
			if (patch.compare !== undefined) {
				if (patch.compare === "none") url.searchParams.delete("compare");
				else url.searchParams.set("compare", patch.compare);
			}
			if (patch.layout !== undefined) {
				if (patch.layout === "single") url.searchParams.delete("layout");
				else url.searchParams.set("layout", patch.layout);
			}
			window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}${url.hash}`);
		} catch {
			// Ignore history sync failures in non-browser/jsdom test contexts
		}
	};

	const handlePeriodChange = (next: BarPeriod) => {
		setExpiredVisit(null);
		setPeriod(next);
		syncSearchParam({ period: next });
	};
	const handleBenchmarkChange = (next: ChartBenchmarkKey) => {
		setBenchmark(next);
		syncSearchParam({ compare: next });
	};
	const handleLayoutModeChange = (next: ChartLayoutMode) => {
		setLayoutMode(next);
		syncSearchParam({ layout: next });
	};

	const [showPlanLines, setShowPlanLines] = useState(true);
	const [trialOverride, setTrialOverride] = useState<{ readonly entry?: number; readonly stop?: number } | null>(null);
	const [adjustment, setAdjustment] = useState<BarAdjustment>("none");
	const [startDate, setStartDate] = useState(() =>
		anchoredEndDate ? dateYearsBefore(anchoredEndDate, 1) : dateDaysAgo(365),
	);
	const [endDate, setEndDate] = useState(() => anchoredEndDate ?? dateDaysAgo(0));
	const [weeklyCutoff, setWeeklyCutoff] = useState("");
	const chartAsOf = period === "weekly" && weeklyCutoff ? `${weeklyCutoff}:00+08:00` : null;
	const [toggles, setToggles] = useState<IndicatorToggles>(() => readIndicatorToggles());
	const [intradayToggles, setIntradayToggles] = useState({
		vwap: true,
		referenceLines: true,
		vpoc: false,
		structure: false,
	});
	const [focusMode, setFocusMode] = useState(false);
	const focusModeRef = useRef(focusMode);
	focusModeRef.current = focusMode;
	const [objectModeOverride, setObjectModeOverride] = useState<ChartObjectMode | null>(null);
	const [observationNote, setObservationNote] = useState("");
	const [observationFeedback, setObservationFeedback] = useState<string | null>(null);

	// Focus Mode F shortcut + layered Esc (priority: "default" runs BEFORE AppShell's "fallback" trail.pop)
	useEffect(() => {
		const onKeyDown = (event: KeyboardEvent) => {
			if (
				event.defaultPrevented ||
				event.isComposing ||
				event.keyCode === 229 ||
				event.metaKey ||
				event.ctrlKey ||
				event.altKey
			)
				return;
			if (isEditableKeyboardTarget(event.target)) return;
			if (event.key === "f" || event.key === "F") {
				event.preventDefault();
				setFocusMode((prev) => !prev);
			}
		};
		window.addEventListener("keydown", onKeyDown);
		const detachEsc = attachGlobalShortcuts({
			priority: "default",
			onEscape: () => {
				if (focusModeRef.current) {
					setFocusMode(false);
					return true;
				}
				return false;
			},
		});
		return () => {
			window.removeEventListener("keydown", onKeyDown);
			detachEsc();
		};
	}, []);

	const updateToggle = (key: keyof IndicatorToggles, value: boolean) => {
		setToggles((previous) => {
			const next = { ...previous, [key]: value };
			writeIndicatorToggles(next);
			return next;
		});
	};

	const detail = useInstrumentDetail(id);
	const intradaySelected = isIntradayBarPeriod(period);
	const validInstrumentId = Number.isInteger(numericInstrumentId) && numericInstrumentId > 0;
	const isEtf = detail.data?.asset_class === "etf";
	const effectiveAdjustment: BarAdjustment = adjustment;
	const effectiveEndDate =
		clockMode === "historical" && clockAsOfDate && isValidIsoCalendarDate(clockAsOfDate) && endDate > clockAsOfDate
			? clockAsOfDate
			: endDate;
	const effectiveStartDate =
		isValidIsoCalendarDate(effectiveEndDate) && startDate > effectiveEndDate
			? dateYearsBefore(effectiveEndDate, 1)
			: startDate;

	const dailyQueryPeriod: "daily" | "weekly" | "monthly" = intradaySelected ? "daily" : period;
	const query = useInstrumentChart(id, {
		adjustment: effectiveAdjustment,
		endDate: effectiveEndDate,
		startDate: effectiveStartDate,
		period: dailyQueryPeriod,
		...(chartAsOf ? { asOf: chartAsOf } : {}),
	});

	const intradayOverlaysList = useMemo<readonly IntradayOverlayLiteral[]>(() => {
		const list: IntradayOverlayLiteral[] = [];
		if (intradayToggles.referenceLines) list.push("reference_lines");
		if (intradayToggles.vwap) list.push("vwap");
		if (intradayToggles.structure) list.push("structure_events");
		return list;
	}, [intradayToggles.referenceLines, intradayToggles.structure, intradayToggles.vwap]);

	const intradayAdj = effectiveAdjustment === "qfq" ? "qfq" : "none";
	const minuteClock = chartMinuteClock(
		{ mode: clockMode, asOfDate: clockAsOfDate, phase: clockPhase },
		effectiveEndDate,
	);
	const minuteLabel =
		minuteClock.clockMode === "live" ? "盘中参考" : minuteClock.phase === "PRE_OPEN" ? "历史盘前" : "历史盘后";
	const intradayQuery = useQuery(
		instrumentEntityQueries.intradayBars({
			keyInstrumentId: validInstrumentId ? numericInstrumentId : 0,
			fetchInstrumentId: numericInstrumentId,
			period: intradaySelected ? period : "15m",
			adjustment: intradayAdj,
			...minuteClock,
			lookbackDays: 10,
			overlays: intradayOverlaysList,
			refresh: clockMode === "live",
			enabled: (intradaySelected || layoutMode === "1+2") && validInstrumentId,
		}),
	);

	const watchlistQuery = useQuery(instrumentEntityQueries.watchlistItems({ retry: false }));
	const watchlistItems = watchlistQuery.data ?? [];

	const benchmarkMeta = useMemo(() => BENCHMARK_OPTIONS.find((item) => item.value === benchmark), [benchmark]);
	const watchlistCompareId = benchmark.startsWith("watchlist:") ? benchmark.slice("watchlist:".length) : null;
	const benchmarkCatalogQuery = useQuery(instrumentQueries.benchmarkSearch(benchmarkMeta?.searchQuery));
	const resolvedBenchmarkInstrument = useMemo(() => {
		if (!benchmarkMeta?.canonicalTicker) return null;
		const rows = benchmarkCatalogQuery.data ?? [];
		const exactTicker = benchmarkMeta.canonicalTicker.toUpperCase();
		const shortCode = exactTicker.split(".")[0] ?? exactTicker;
		const etfCode = benchmarkMeta.etfTicker?.toUpperCase();
		return (
			rows.find((row) => row.ticker.toUpperCase() === exactTicker) ??
			rows.find((row) => row.asset_class === "index" && row.ticker.toUpperCase().startsWith(shortCode)) ??
			(etfCode
				? rows.find((row) => row.asset_class === "etf" && row.ticker.toUpperCase().startsWith(etfCode))
				: undefined) ??
			null
		);
	}, [benchmarkCatalogQuery.data, benchmarkMeta?.canonicalTicker, benchmarkMeta?.etfTicker]);
	const benchmarkInstrumentId =
		watchlistCompareId ?? (resolvedBenchmarkInstrument ? String(resolvedBenchmarkInstrument.instrument_id) : "");
	const benchmarkChartQuery = useInstrumentChart(benchmarkInstrumentId, {
		adjustment: "none",
		endDate: effectiveEndDate,
		startDate: effectiveStartDate,
		period: "daily",
	});
	const benchmarkLabel = useMemo(() => {
		if (benchmark === "none") return null;
		if (benchmarkMeta) return benchmarkMeta.label;
		if (watchlistCompareId) {
			const wl = watchlistQuery.data?.find((item) => String(item.instrument_id) === watchlistCompareId);
			return wl ? `${wl.name} (${wl.ticker})` : `自选 #${watchlistCompareId}`;
		}
		return benchmark;
	}, [benchmark, benchmarkMeta, watchlistCompareId, watchlistQuery.data]);
	const benchmarkStatusNote = useMemo(() => {
		if (benchmark === "none") return null;
		if (benchmarkMeta?.canonicalTicker && benchmarkCatalogQuery.isSuccess && !resolvedBenchmarkInstrument) {
			return `${benchmarkMeta.label} (${benchmarkMeta.canonicalTicker}) 未在主表就绪，已跳过叠加`;
		}
		if (benchmarkInstrumentId && benchmarkChartQuery.isError) {
			return `${benchmarkLabel ?? "对比标的"} 行情暂不可用`;
		}
		return null;
	}, [
		benchmark,
		benchmarkCatalogQuery.isSuccess,
		benchmarkChartQuery.isError,
		benchmarkInstrumentId,
		benchmarkLabel,
		benchmarkMeta,
		resolvedBenchmarkInstrument,
	]);
	const comparisonSeriesList = useMemo<readonly CockpitSeriesSpec[]>(() => {
		if (benchmark === "none" || !benchmarkInstrumentId || !benchmarkChartQuery.data?.bars?.length) return [];
		return [
			{
				id: `benchmark-${benchmark}`,
				label: benchmarkLabel ?? benchmark,
				color: "var(--chart-run-2)",
				lineStyle: "dashed",
				lineWidth: 2,
				bars: toCockpitBars(benchmarkChartQuery.data.bars),
			},
		];
	}, [benchmark, benchmarkChartQuery.data?.bars, benchmarkInstrumentId, benchmarkLabel]);

	const intradayFallbackActive =
		(intradaySelected || layoutMode === "1+2") &&
		(intradayQuery.isError || Boolean(intradayQuery.data?.fallback_to_daily));
	const hasValidIntradayBars =
		!intradayQuery.isError && !intradayQuery.data?.fallback_to_daily && (intradayQuery.data?.bars?.length ?? 0) > 0;
	const usingIntraday = layoutMode !== "1+2" && intradaySelected && !intradayFallbackActive && hasValidIntradayBars;
	const vpTradeDate = intradayQuery.data?.bars?.at(-1)?.trade_date ?? minuteClock.asOfDate ?? effectiveEndDate;
	const volumeProfileQuery = useQuery(
		instrumentEntityQueries.volumeProfile({
			keyInstrumentId: validInstrumentId ? numericInstrumentId : 0,
			fetchInstrumentId: numericInstrumentId,
			tradeDate: vpTradeDate,
			asOfDate: clockMode === "historical" ? minuteClock.asOfDate : null,
			phase: minuteClock.phase,
			enabled: usingIntraday && intradayToggles.vpoc && validInstrumentId && Boolean(vpTradeDate),
		}),
	);

	const liveMicrostructure = useLiveMicrostructure({
		instrumentIds: validInstrumentId ? [numericInstrumentId] : [],
		clockMode,
		asOfDate: clockAsOfDate,
		enabled: validInstrumentId,
	});
	const activeMicroItem = liveMicrostructure.query.data?.items?.[0] ?? null;

	const observationsQuery = useQuery(
		instrumentQueries.observations(validInstrumentId ? numericInstrumentId : 0, numericInstrumentId, validInstrumentId),
	);

	// J/K rapid watchlist cycling inside /instruments/$id when watchlist items are present
	useEffect(() => {
		if (watchlistItems.length < 2 || !router) return;
		return attachGlobalShortcuts({
			onListKey: (key) => {
				if (key !== "j" && key !== "k") return;
				const currentIdx = watchlistItems.findIndex((item) => item.instrument_id === numericInstrumentId);
				const nextIdx =
					key === "j"
						? currentIdx < 0
							? 0
							: (currentIdx + 1) % watchlistItems.length
						: currentIdx <= 0
							? watchlistItems.length - 1
							: currentIdx - 1;
				const target = watchlistItems[nextIdx];
				if (!target || target.instrument_id === numericInstrumentId) return;
				void router.navigate({
					to: "/instruments/$id",
					params: { id: String(target.instrument_id) },
					search: {
						tab: "chart",
						...(anchoredEndDate ? { observeDate: anchoredEndDate } : {}),
					},
				});
			},
		});
	}, [anchoredEndDate, numericInstrumentId, router, watchlistItems]);

	const hasBothObjects = Boolean(dualContext?.candidate_object && (syncedPlan || dualContext.today_plan_object));
	const defaultObjectMode: ChartObjectMode =
		source === "screener" && !planId
			? "tomorrow_candidate"
			: source === "signals" || planId
				? "today_plan"
				: dualContext?.today_plan_object || syncedPlan
					? "today_plan"
					: "tomorrow_candidate";
	const activeObjectMode: ChartObjectMode = objectModeOverride ?? defaultObjectMode;
	const activeObjectModeRef = useRef(activeObjectMode);
	activeObjectModeRef.current = activeObjectMode;
	const canStepBackToCandidate = source === "screener" && !planId && hasBothObjects;
	const canStepBackToCandidateRef = useRef(canStepBackToCandidate);
	canStepBackToCandidateRef.current = canStepBackToCandidate;

	useEffect(() => {
		onActiveObjectModeChange?.(activeObjectMode);
	}, [activeObjectMode, onActiveObjectModeChange]);

	// Restore B3 when returning from /portfolio/signals after launching from B2/B3.
	useEffect(() => {
		const pending = useNavigationTrailStore.getState().pendingRestore;
		if (pending?.route === `/instruments/${id}` && pending.planId) {
			setObjectModeOverride("today_plan");
		}
	}, [id]);

	// B4 layered Esc: B3 -> B2 (preserving period/pin/crosshair), then next Esc pops back to B1 Screener.
	useEffect(() => {
		return attachGlobalShortcuts({
			priority: "default",
			onEscape: () => {
				if (focusModeRef.current) return false;
				if (activeObjectModeRef.current === "today_plan" && canStepBackToCandidateRef.current) {
					setTrialOverride(null);
					setObjectModeOverride("tomorrow_candidate");
					return true;
				}
				return false;
			},
		});
	}, []);
	const isHalted = Boolean(dualContext?.is_suspended) || Boolean(detail.data && !detail.data.is_active);

	const selectedRun = dualContext?.candidate_object?.source === "screener" ? dualContext.candidate_object : null;
	const dailyState = query.isError ? "error" : query.isLoading || query.isPlaceholderData ? "loading" : "settled";
	const dailyCloseDate = dailyState === "settled" ? (query.data?.latest_price_date ?? null) : null;
	const lastMinute = hasValidIntradayBars ? intradayQuery.data?.bars?.at(-1) : undefined;
	const forming = Boolean(
		lastMinute &&
			!lastMinute.is_complete &&
			lastMinute.trade_date === dualContext?.clock.as_of_date &&
			intradayQuery.data?.freshness_semantics === "intraday_live_overlay",
	);
	const observationState = unresolvedRun
		? "原筛选未恢复，请返回选股器核对并重新运行。"
		: dualContext
			? chartObservation(dualContext, dailyCloseDate, { halted: isHalted, forming, dailyState })
			: "";
	const {
		basis: observationBasis,
		target: observationTarget,
		ready: calendarReady,
	} = chartObservationTarget(dualContext, dailyCloseDate);
	const observationReady = calendarReady && !unresolvedRun;
	const saveObservationMutation = useMutation({
		mutationFn: () => {
			if (!observationBasis || !observationTarget || !observationReady || clockMode === "historical")
				throw new Error("观察日历不可用");
			return createInstrumentObservation({
				instrument_id: numericInstrumentId,
				basis_close_date: observationBasis,
				earliest_executable_date: observationTarget,
				source_view: source ?? "chart",
				thesis: observationNote.trim() || "盘中/盘后候选观察记录",
				invalidation_condition: selectedRun?.invalidation_condition ?? "",
			});
		},
		onSuccess: () => {
			setObservationNote("");
			setObservationFeedback("已保存观察记录。");
			void queryClient.invalidateQueries({ queryKey: dualContextKeys.observations(numericInstrumentId) });
		},
		onError: (err) => {
			setObservationFeedback(`保存观察失败：${describeApiError(err)}`);
		},
	});

	const indicatorKinds = useMemo(() => {
		const kinds: OverlayKind[] = [];
		if (toggles.ma || toggles.donchian) kinds.push("ma", "donchian");
		if (toggles.macd) kinds.push("macd");
		if (toggles.rsi) kinds.push("rsi");
		if (toggles.atr) kinds.push("atr");
		return kinds;
	}, [toggles]);
	const indicatorsEnabled = period === "daily" && indicatorKinds.length > 0;
	const indicatorQuery = useIndicatorSeries(id, {
		adjustment: effectiveAdjustment,
		endDate: effectiveEndDate,
		indicators: indicatorKinds,
		startDate: effectiveStartDate,
	});
	const navQuery = useEtfNav(!chartAsOf && isEtf && toggles.nav ? id : "", {
		startDate: effectiveStartDate,
		endDate: effectiveEndDate,
	});
	const capitalQuery = useCapitalProfile(period === "daily" && toggles.smartMoney ? id : "", {
		startDate: effectiveStartDate,
		endDate: effectiveEndDate,
	});

	const bars = useMemo(() => (query.data ? toCockpitBars(query.data.bars) : []), [query.data]);
	const displayBars = useMemo(
		() =>
			query.data
				? buildDisplayBarsWithMissingSessions(
						bars,
						period,
						query.data.missing_sessions,
						query.data.missing_adjustment_sessions ?? [],
					)
				: bars,
		[bars, period, query.data],
	);
	const stale = query.data?.stale_reason != null;
	const sourceIdentities = query.data
		? `${query.data.data_version_id ? `版本 ${query.data.data_version_id} · ` : ""}快照 ${query.data.source_snapshot_ids.join(", ")} · 日历 ${query.data.calendar_snapshot_ids.join(", ")}`
		: "";

	const pricePrecision = useMemo(
		() =>
			resolvePricePrecision({
				priceIncrement: detail.data?.price_increment,
				assetClass: detail.data?.asset_class,
			}),
		[detail.data?.asset_class, detail.data?.price_increment],
	);

	const indicatorOverlaysList = useMemo(
		() =>
			indicatorsEnabled && indicatorQuery.data
				? indicatorOverlays(indicatorQuery.data, toggles).map((o) => ({
						...o,
						format: (v: number) => v.toFixed(pricePrecision.derivativePrecision),
					}))
				: [],
		[indicatorQuery.data, indicatorsEnabled, toggles, pricePrecision.derivativePrecision],
	);
	const indicatorSubPaneList = useMemo(
		() => (indicatorsEnabled && indicatorQuery.data ? indicatorSubPanes(indicatorQuery.data, toggles) : []),
		[indicatorQuery.data, indicatorsEnabled, toggles],
	);
	const navPoints = navQuery.data?.points ?? [];
	const navCoverage = navQuery.data?.data_coverage ?? null;
	const navOverlay = useMemo<CockpitOverlay | null>(() => {
		if (chartAsOf || !isEtf || !toggles.nav || navPoints.length === 0) return null;
		return {
			id: "etf-nav",
			color: "var(--chart-combo-manual)",
			label: "净值",
			format: (value: number) => value.toFixed(4),
			lineWidth: 2,
			points: navPoints.map((point: { nav_date: string; nav: number }) => ({
				time: tradeDateToUnix(point.nav_date),
				close: point.nav,
				volume: null,
			})),
		};
	}, [chartAsOf, isEtf, navPoints, toggles.nav]);
	const navUnavailable = !chartAsOf && isEtf && toggles.nav && !navQuery.isLoading && navPoints.length === 0;
	const navUnavailableTitle = navCoverage
		? `本地净值库覆盖 ${navCoverage.measured_start ?? "?"} ~ ${navCoverage.measured_end ?? "?"}（${navCoverage.status}；${navCoverage.gaps.join("；") || "无缺口说明"}；测量时点 ${navCoverage.measured_at}）`
		: "本地净值库无该标的数据（etf_nav 摄取未覆盖）";
	const overlayShown =
		indicatorOverlaysList.length > 0 ||
		indicatorSubPaneList.length > 0 ||
		navOverlay !== null ||
		toggles.swing ||
		toggles.fvg ||
		toggles.rvol ||
		toggles.smartMoney;

	const paSwingMarkers = useMemo<readonly CockpitMarker[]>(
		() => (period === "daily" && toggles.swing ? computePitSwingMarkers(bars, 2, pricePrecision.precision) : []),
		[bars, period, toggles.swing, pricePrecision.precision],
	);
	const paFvgZones = useMemo<readonly CockpitPriceZone[]>(
		() => (period === "daily" && toggles.fvg ? computePitIctFvgZones(bars) : []),
		[bars, period, toggles.fvg],
	);
	const rvolPane = useMemo(
		() => (period === "daily" && toggles.rvol ? computePitRelativeVolumePane(bars) : null),
		[bars, period, toggles.rvol],
	);
	const smartMoneyPane = useMemo(() => {
		if (period !== "daily" || !toggles.smartMoney) return null;
		return buildSmartMoneySubPane(
			capitalQuery.data?.moneyflow?.rows ?? [],
			isEtf ? "ETF 份额 / 主力净流" : "主力大单净流",
		);
	}, [capitalQuery.data?.moneyflow?.rows, isEtf, period, toggles.smartMoney]);

	const drillTime = drill ? tradeDateToUnix(drill.date) : null;
	const drillMarkers = useMemo<readonly CockpitMarker[]>(
		() =>
			drill && drillTime !== null && period === "daily"
				? [
						{
							id: `drill-${drill.runId}-${drill.date}-${drill.direction}`,
							time: drillTime,
							direction: drill.direction,
							label: `${drill.direction === "buy" ? "买入" : "卖出"} · ${shortIdentity(drill.runId)}`,
						},
					]
				: [],
		[drill, drillTime, period],
	);
	const drillAsOf = useMemo(
		() =>
			drill?.asOf
				? {
						time: tradeDateToUnix(drill.asOf.slice(0, 10)),
						label: `as_of ${drill.asOf.slice(0, 10)} · 回测下钻 ${shortIdentity(drill.runId)}`,
					}
				: null,
		[drill],
	);

	const mappedIntraday = useMemo(
		() =>
			usingIntraday || (layoutMode === "1+2" && hasValidIntradayBars)
				? mapIntradayBarsToCockpit(
						intradayQuery.data,
						{
							showReferenceLines: intradayToggles.referenceLines,
							showVwap: intradayToggles.vwap,
							showStructure: intradayToggles.structure,
						},
						pricePrecision,
					)
				: null,
		[
			hasValidIntradayBars,
			intradayQuery.data,
			intradayToggles.referenceLines,
			intradayToggles.structure,
			intradayToggles.vwap,
			layoutMode,
			pricePrecision,
			usingIntraday,
		],
	);
	const intradayVolumeProfile = useMemo(
		() => (usingIntraday && intradayToggles.vpoc ? mapVolumeProfileToSpec(volumeProfileQuery.data) : null),
		[intradayToggles.vpoc, usingIntraday, volumeProfileQuery.data],
	);
	const activePriceLabels = useMemo<readonly CollisionPriceLabelSpec[]>(() => {
		const list: CollisionPriceLabelSpec[] = [...(mappedIntraday?.priceLabels ?? [])];
		if (intradayVolumeProfile?.vpocPrice != null) {
			list.push({
				id: "lbl-vpoc",
				label: "VPOC",
				price: intradayVolumeProfile.vpocPrice,
				valueText: intradayVolumeProfile.vpocPrice.toFixed(pricePrecision.precision),
				color: "var(--brand-accent)",
				priority: INTRADAY_LABEL_PRIORITY.vpoc,
			});
		}
		return list;
	}, [intradayVolumeProfile?.vpocPrice, mappedIntraday?.priceLabels, pricePrecision.precision]);

	const primaryMinutes = usingIntraday ? mappedIntraday : null;
	const activeDisplayBars = primaryMinutes ? primaryMinutes.bars : displayBars;
	const combinedOverlays = useMemo(() => {
		if (primaryMinutes) return primaryMinutes.overlays;
		return navOverlay ? [...indicatorOverlaysList, navOverlay] : indicatorOverlaysList;
	}, [indicatorOverlaysList, primaryMinutes, navOverlay]);
	const combinedSubPanes = useMemo(
		() =>
			primaryMinutes
				? []
				: [...indicatorSubPaneList, ...(rvolPane ? [rvolPane] : []), ...(smartMoneyPane ? [smartMoneyPane] : [])],
		[indicatorSubPaneList, primaryMinutes, rvolPane, smartMoneyPane],
	);
	const combinedMarkers = useMemo(
		() => (primaryMinutes ? primaryMinutes.markers : [...drillMarkers, ...paSwingMarkers]),
		[drillMarkers, primaryMinutes, paSwingMarkers],
	);
	const combinedPriceZones = useMemo(
		() => (primaryMinutes ? primaryMinutes.priceZones : paFvgZones),
		[primaryMinutes, paFvgZones],
	);
	const replaySupported = period === "daily" || intradaySelected;
	const barReplay = useBarReplay({
		bars: activeDisplayBars,
		overlays: combinedOverlays,
		subPanes: combinedSubPanes,
		markers: combinedMarkers,
		priceZones: combinedPriceZones,
		referenceLines: primaryMinutes?.referenceLines ?? [],
		volumeProfile: intradayVolumeProfile,
	});
	const { stopReplay, replayActive } = barReplay;
	useEffect(() => {
		if (period || id) stopReplay();
	}, [period, id, stopReplay]);
	useEffect(() => {
		if (!replayActive) return;
		return attachGlobalShortcuts({
			onEscape: () => {
				stopReplay();
				return true;
			},
		});
	}, [replayActive, stopReplay]);

	const snapshot =
		visitKey &&
		layoutMode === "single" &&
		!replayActive &&
		dailyState === "settled" &&
		query.data &&
		query.data.instrument_id === numericInstrumentId &&
		query.data.period === dailyQueryPeriod &&
		(!intradaySelected || usingIntraday)
			? chartSnapshot(query.data, usingIntraday ? intradayQuery.data : undefined)
			: null;
	const visit = useMemo(
		() => (visitKey && snapshot ? chartVisit(visitKey, period, snapshot) : null),
		[visitKey, period, snapshot],
	);

	// The last period is a request hint. Only the response can confirm the data identity.
	useEffect(() => {
		if (visit?.changed && !selectedPeriod && !initialPeriod) setExpiredVisit(visitKey);
	}, [initialPeriod, selectedPeriod, visit?.changed, visitKey]);

	const effectiveAnswerBars = useMemo(
		() => (barReplay.replayActive ? barReplay.visibleBars : primaryMinutes ? primaryMinutes.bars : bars),
		[barReplay.replayActive, barReplay.visibleBars, bars, primaryMinutes],
	);
	const effectiveAnswer = useMemo(() => primaryAnswerFromBars(effectiveAnswerBars), [effectiveAnswerBars]);
	const effectiveLatestBar = useMemo(() => {
		const raw = query.data?.bars;
		if (!raw || raw.length === 0) return undefined;
		if (!barReplay.replayActive || barReplay.cutoffTime === null) return raw.at(-1);
		for (let i = raw.length - 1; i >= 0; i -= 1) {
			const bar = raw[i];
			if (bar && tradeDateToUnix(bar.trade_date) <= barReplay.cutoffTime) return bar;
		}
		return undefined;
	}, [barReplay.cutoffTime, barReplay.replayActive, query.data?.bars]);

	const activeTodayPlanMeta =
		activeObjectMode === "today_plan" ? (syncedPlan ?? dualContext?.today_plan_object ?? null) : null;
	const activeTodayPlanProgress = activeTodayPlanMeta?.progress ?? null;
	const activeTodayPlanAccountId = accountId ?? activeTodayPlanMeta?.account_id ?? undefined;
	const candidate = activeObjectMode === "tomorrow_candidate" ? dualContext?.candidate_object : null;
	const defaultTrialEntry = activeTodayPlanMeta
		? Number(activeTodayPlanMeta.plan_price)
		: (candidate?.planned_entry ?? null);
	const defaultTrialStop =
		activeTodayPlanMeta?.stop_price != null
			? Number(activeTodayPlanMeta.stop_price)
			: (candidate?.planned_stop ?? null);
	const lookupPlan = activeTodayPlanMeta && syncedPlan && !syncedPlan.signal_id ? syncedPlan : undefined;
	const packageQuery = useQuery(
		signalPackageQuery({
			signalDate: lookupPlan?.signal_date ?? "",
			manualAccountId: lookupPlan?.account_id,
			clockMode,
			phase: clockPhase,
			clockAsOfDate: clockDate ?? effectiveEndDate,
		}),
	);
	const targetId =
		syncedPlan?.signal_id ??
		(lookupPlan
			? indexSignalPlans(packageQuery.data?.signals ?? [], [lookupPlan]).byPlan.get(lookupPlan.plan_id)?.signal_id
			: undefined);
	const planHref =
		syncedPlan && targetId
			? `/portfolio/signals?${new URLSearchParams({
					signal_id: targetId,
					signal_date: syncedPlan.signal_date,
					account_id: syncedPlan.account_id,
					plan_id: syncedPlan.plan_id,
					plan_version: String(syncedPlan.plan_version),
					mode: "verify",
					...(clockMode === "historical" && clockAsOfDate
						? { as_of_date: clockAsOfDate, phase: clockPhase, historical: "1" }
						: {}),
				})}`
			: undefined;
	const actionable = syncedPlan?.progress.actionable_remaining_shares;
	const transferIssue =
		source === undefined && syncedPlan
			? transferCalendarIssue(dualContext, clockAsOfDate, syncedPlan.earliest_executable_date)
			: null;
	const planError = sourceFailed
		? "计划或候选读取失败"
		: fetching
			? "正在核对原计划"
			: activeTodayPlanMeta?.status === "blocked"
				? "该计划已拦截，仅供核对"
				: (syncedPlan?.progress.stopped_remaining_shares ?? 0) > 0 && actionable === 0
					? "余量已停执，仅供核对"
					: planId && !syncedPlan
						? "原计划已过期或不属于该账户，请返回信号台重新核对"
						: !activeTodayPlanMeta
							? "未找到与来源匹配的计划"
							: activeTodayPlanMeta.status === "vetoed"
								? "该计划已否决，仅供核对"
								: isHalted
									? "停牌中，仅供核对"
									: clockMode === "historical"
										? "历史只读，仅供核对"
										: transferIssue;
	const reviewHref = source === "signals" && returnTo?.startsWith("/portfolio/signals?") ? returnTo : planHref;
	const reviewPlan = (event: React.MouseEvent<HTMLAnchorElement>) => {
		if (
			!router ||
			!reviewHref ||
			event.button !== 0 ||
			event.metaKey ||
			event.ctrlKey ||
			event.shiftKey ||
			event.altKey
		)
			return;
		if (source === "signals") {
			if (returnThroughHistory("/portfolio/signals")) event.preventDefault();
			return;
		}
		if (!syncedPlan) return;
		event.preventDefault();
		// Do NOT overwrite chart URL with plan_id (local-240 B4): trail frame restores B3 on return,
		// then Esc steps B3 -> B2 preserving period/pin/crosshair, then pops back to B1 Screener.
		useNavigationTrailStore.getState().pushFrame({
			route: `/instruments/${id}`,
			destination: "/portfolio/signals",
			label: "已有计划",
			planId: syncedPlan.plan_id,
			planVersion: syncedPlan.plan_version,
			accountId: syncedPlan.account_id,
			focusSelector: '[data-testid="chart-review-plan"]',
		});
		void router.navigate({ href: reviewHref });
	};
	const activeTrialEntry = trialOverride?.entry ?? defaultTrialEntry;
	const activeTrialStop = trialOverride?.stop ?? defaultTrialStop;

	// Plan, candidate and trial levels are quoted in original prices. The main
	// axis follows the actual pane, including daily fallback and the 1+2 layout.
	const rawDaily = effectiveAdjustment === "none" && query.data?.adjustment === "none";
	const rawAxis = usingIntraday ? intradayAdj === "none" && intradayQuery.data?.adjustment === "none" : rawDaily;
	const allowTrialLevels = rawAxis && !replayActive;
	const drawPlanLines = allowTrialLevels && showPlanLines;
	const dualObjectLines = useMemo(
		() =>
			buildDualObjectChartOverlays(activeObjectMode, syncedPlan, dualContext, {
				digits: pricePrecision.precision,
				entry: activeTrialEntry,
				stop: activeTrialStop,
			}),
		[activeObjectMode, dualContext, syncedPlan, pricePrecision.precision, activeTrialEntry, activeTrialStop],
	);
	// Use the price visible in this chart. A separately refreshed order book can
	// belong to a different session or survive a clock switch as placeholder data.
	const dualObjectBracket = useMemo(
		() =>
			buildDualObjectOffsetBracket({
				activeObjectMode,
				syncedPlan,
				dualContext,
				measurePrice: effectiveAnswer?.close,
			}),
		[activeObjectMode, dualContext, effectiveAnswer?.close, syncedPlan],
	);

	const mergedReferenceLines = useMemo(
		() => [...barReplay.visibleReferenceLines, ...(drawPlanLines ? dualObjectLines.referenceLines : [])],
		[barReplay.visibleReferenceLines, dualObjectLines.referenceLines, drawPlanLines],
	);
	const mergedPriceLabels = useMemo(
		() => [...(usingIntraday ? activePriceLabels : []), ...(drawPlanLines ? dualObjectLines.priceLabels : [])],
		[activePriceLabels, dualObjectLines.priceLabels, drawPlanLines, usingIntraday],
	);

	const quoteComparison =
		!barReplay.replayActive && dailyQueryPeriod === "daily" && (intradaySelected || layoutMode === "1+2")
			? chartQuoteComparison({
					daily: effectiveLatestBar,
					dailyAdjustment: query.data?.adjustment,
					sources: query.data?.sources,
					intraday: hasValidIntradayBars ? intradayQuery.data : undefined,
					minutePeriod: intradaySelected ? period : "15m",
					digits: pricePrecision.precision,
					plan: activeTodayPlanMeta,
					minuteLabel,
					dailyState,
					staleDaily: query.data?.stale_reason != null,
					minuteState: intradayFallbackActive ? "error" : intradayQuery.isLoading ? "loading" : "settled",
				})
			: null;

	const limitBand = useMemo(
		() => computeChartLimitBand(query.data?.bars, detail.data?.ticker ?? ""),
		[detail.data?.ticker, query.data?.bars],
	);
	const draftHref = useMemo(
		() =>
			buildManualDraftHref({
				numericInstrumentId,
				ticker: detail.data?.ticker ?? dualContext?.ticker ?? String(numericInstrumentId),
				name: detail.data?.name ?? dualContext?.name ?? String(numericInstrumentId),
				side: activeTodayPlanMeta?.side,
				accountId: activeTodayPlanAccountId,
				planPrice: activeTodayPlanMeta?.plan_price,
				stopPrice: activeTodayPlanMeta?.stop_price,
				targetPrice: activeTodayPlanMeta?.target_price,
				quantity: actionable,
			}),
		[
			activeTodayPlanAccountId,
			activeTodayPlanMeta,
			actionable,
			detail.data?.name,
			detail.data?.ticker,
			dualContext?.name,
			dualContext?.ticker,
			numericInstrumentId,
		],
	);

	const showRightRail =
		!replayActive &&
		!focusMode &&
		Boolean(dualContext || watchlistItems.length > 0 || (liveMicrostructure.isActive && activeMicroItem));

	return (
		<div className="bg-(--surface-panel-base)">
			<section aria-label="行情图表" className="min-w-0">
				<h2 className="sr-only">行情图表</h2>

				{(visit?.changed || (expiredVisit && expiredVisit === visitKey)) && (
					<p role="status" className="px-2 text-sm text-(--status-warn-fg)">
						数据快照已变化，原视窗和钉住的锚点失效。
					</p>
				)}
				{failures.map(({ label, date, phase, query }) => (
					<div role="alert" key={label} className="px-2 text-sm text-(--status-warn-fg)">
						{date} {phase === "PRE_OPEN" ? "盘前" : "盘后"} · {label}读取失败，操作已暂停。{" "}
						<button
							type="button"
							className="min-h-6 text-(--text-link) underline"
							disabled={query.isFetching}
							onClick={() => void query.refetch()}
						>
							重查{label}
						</button>
					</div>
				))}
				{contextAnomalies.length > 0 && (
					<div
						role="alert"
						data-testid="chart-context-anomaly-banner"
						className="border-b border-(--status-danger-fg)/40 bg-(--status-danger-bg) px-3 py-2 text-sm text-(--status-danger-fg)"
					>
						<span className="font-semibold">来源上下文异常：</span>
						{contextAnomalies.map((a) => a.message).join("；")}
						{returnTo && (
							<a href={returnTo} className="ml-2 underline underline-offset-2">
								返回来源页
							</a>
						)}
					</div>
				)}

				<InstrumentChartToolbar
					id={id}
					isHalted={isHalted}
					isEtf={isEtf}
					period={period}
					onPeriodChange={handlePeriodChange}
					adjustment={effectiveAdjustment}
					onAdjustmentChange={setAdjustment}
					startDate={startDate}
					onStartDateChange={setStartDate}
					endDate={endDate}
					onEndDateChange={setEndDate}
					weeklyCutoff={weeklyCutoff}
					onWeeklyCutoffChange={setWeeklyCutoff}
					chartAsOf={chartAsOf}
					benchmark={benchmark}
					onBenchmarkChange={handleBenchmarkChange}
					watchlistCompareOptions={watchlistItems
						.filter((item) => String(item.instrument_id) !== id)
						.slice(0, 12)
						.map((item) => ({
							instrumentId: item.instrument_id,
							label: `${item.name} (${item.ticker})`,
						}))}
					benchmarkStatusNote={benchmarkStatusNote}
					layoutMode={layoutMode}
					onLayoutModeChange={handleLayoutModeChange}
					focusMode={focusMode}
					onToggleFocusMode={() => setFocusMode((prev) => !prev)}
					showPlanLines={drawPlanLines}
					planLinesDisabled={!allowTrialLevels}
					onTogglePlanLines={() => setShowPlanLines((prev) => !prev)}
					hasDualContext={Boolean(dualContext)}
					candidateLabel={
						!selectedRun
							? "标的观察"
							: selectedRun.temporal_context.earliest_executable_date === dualContext?.next_trading_date
								? "明日候选"
								: "选股候选"
					}
					candidateHeaderText={(() => {
						const obsMd = selectedRun?.temporal_context.observation_date?.slice(5);
						const execMd = selectedRun?.temporal_context.earliest_executable_date?.slice(5);
						const label = !selectedRun
							? "标的观察"
							: selectedRun.temporal_context.earliest_executable_date === dualContext?.next_trading_date
								? "明日候选"
								: "选股候选";
						if (obsMd && execMd) {
							const settled = selectedRun?.screening_phase === "POST_CLOSE";
							return `${label} · ${settled ? `${obsMd} 已收盘确认` : `待 ${obsMd} 收盘`} · 最早 ${execMd}`;
						}
						return label;
					})()}
					planHeaderText={(() => {
						const sigMd = activeTodayPlanMeta?.signal_date?.slice(5);
						const basisMd = activeTodayPlanMeta?.basis_close_date?.slice(5);
						if (sigMd && basisMd) return `${sigMd} 计划 · 依据 ${basisMd} 收盘`;
						if (basisMd) return `计划 · 依据 ${basisMd} 收盘`;
						if (!activeTodayPlanMeta && planError) return "核对原计划 · 未匹配当前账户";
						return "已有计划";
					})()}
					planSwitchDateLabel={
						(syncedPlan?.signal_date ?? dualContext?.today_plan_object?.signal_date)?.slice(5) ?? null
					}
					hasBothObjects={hasBothObjects}
					activeObjectMode={activeObjectMode}
					onSwitchObjectMode={() => {
						setTrialOverride(null);
						setObjectModeOverride(activeObjectMode === "tomorrow_candidate" ? "today_plan" : "tomorrow_candidate");
					}}
					intradaySelected={intradaySelected}
					minuteAdjustment={intradaySelected || layoutMode === "1+2" ? intradayAdj : null}
					intradayToggles={intradayToggles}
					onIntradayToggleChange={(key, value) => setIntradayToggles((prev) => ({ ...prev, [key]: value }))}
					toggles={toggles}
					onIndicatorToggleChange={updateToggle}
					replaySupported={replaySupported && activeDisplayBars.length > 0}
					replayActive={barReplay.replayActive}
					replayCutoffIndex={barReplay.cutoffIndex}
					replayCutoffTime={barReplay.cutoffTime}
					replayTotalBars={barReplay.totalBars}
					replayCanStepBack={barReplay.canStepBack}
					replayCanStepForward={barReplay.canStepForward}
					onToggleReplay={barReplay.toggleReplay}
					onStepReplay={barReplay.step}
					effectiveAnswer={effectiveAnswer}
					quoteComparison={quoteComparison}
					mainPeriod={usingIntraday ? period : dailyQueryPeriod}
					pricePrecision={pricePrecision}
					stale={stale}
					latestPriceDate={replayActive ? null : (query.data?.latest_price_date ?? null)}
					staleReason={query.data?.stale_reason ?? null}
					sourcesSummary={
						query.data ? `决策 ${query.data.as_of} · 来源 ${query.data.sources.join(", ")}` : "读取图表来源中"
					}
					sourceIdentities={sourceIdentities}
					knowledgeCutoff={query.data?.knowledge_cutoff}
					publicationCutoff={query.data?.publication_cutoff}
					degradedSource={intradayQuery.data?.degraded_source}
					anchoredEndDate={anchoredEndDate}
					availabilityNote={
						effectiveLatestBar
							? `价格可得 ${effectiveLatestBar.available_at.slice(0, 10)} · 发布 ${effectiveLatestBar.published_at.slice(0, 10)}`
							: null
					}
					overlayExportNote={overlayShown ? "CSV 导出仅含 K 线；叠加线（MA/轨道/净值）不入导出，身份见图例" : null}
					hasActionableDiagnostic={hasActionableChartDiagnostic({
						queryData: query.data,
						hasEffectiveAnswer: Boolean(effectiveAnswer),
						navUnavailable,
					})}
				/>

				<div
					data-testid="chart-workspace-layout"
					data-focus-mode={String(focusMode)}
					className={showRightRail ? "grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_300px]" : "grid grid-cols-1"}
				>
					<div className="min-w-0">
						{!rawAxis &&
							!replayActive &&
							dualObjectLines.referenceLines.length > 0 &&
							(usingIntraday || dailyState === "settled") && (
								<p role="status" className="px-3 text-sm text-(--status-warn-fg)">
									原价未换算，主图已隐藏计划、候选、试算价位及偏离。切回原始价查看。
								</p>
							)}
						<InstrumentChartStatusBanners
							id={id}
							period={period}
							drill={drill}
							queryData={query.data}
							queryError={query.error}
							queryIsLoading={query.isLoading}
							queryIsError={query.isError}
							onRetryChart={() => void query.refetch()}
							hasEffectiveAnswer={Boolean(effectiveAnswer)}
							effectiveLatestBar={effectiveLatestBar}
							navUnavailable={navUnavailable}
							navCoverage={navCoverage}
							navUnavailableTitle={navUnavailableTitle}
							overlayShown={overlayShown}
							intradaySelected={intradaySelected}
							intradayFallbackActive={intradayFallbackActive}
							intradayIsLoading={intradayQuery.isLoading}
							intradayDegradedReason={intradayQuery.data?.degraded_reason}
							intradayError={intradayQuery.error}
							onRetryIntraday={() => void intradayQuery.refetch()}
							usingIntraday={usingIntraday}
						/>

						{(usingIntraday || query.data) && (
							<InstrumentChartCanvas
								id={id}
								visit={visit}
								displayName={detail.data?.name ?? id}
								isEtf={isEtf}
								pricePrecision={pricePrecision}
								period={period}
								dailyQueryPeriod={dailyQueryPeriod}
								effectiveAdjustment={effectiveAdjustment}
								intradayAdj={intradayAdj}
								usingIntraday={usingIntraday}
								layoutMode={replayActive ? "single" : layoutMode}
								benchmark={benchmark}
								benchmarkLabel={benchmarkLabel}
								benchmarkStatusNote={benchmarkStatusNote}
								onClearBenchmark={() => handleBenchmarkChange("none")}
								comparisonSeriesList={replayActive ? [] : comparisonSeriesList}
								multiSync={multiSync}
								onToggleMultiSync={(dim) =>
									setMultiSync((prev) => ({
										...prev,
										...(dim === "time" ? { syncTime: !prev.syncTime } : {}),
										...(dim === "symbol" ? { syncSymbol: !prev.syncSymbol } : {}),
										...(dim === "range" ? { syncRange: !prev.syncRange } : {}),
									}))
								}
								multiPinnedTime={multiPinnedTime}
								onPinTimeChange={setMultiPinnedTime}
								limitBand={allowTrialLevels && rawDaily ? limitBand : null}
								trialEntryLabel={`试算${tradeLevelAction(activeTodayPlanMeta?.side)}`}
								activeTrialEntry={allowTrialLevels ? activeTrialEntry : null}
								activeTrialStop={allowTrialLevels ? activeTrialStop : null}
								onTrialLevelChange={(kind, price) => setTrialOverride((prev) => ({ ...prev, [kind]: price }))}
								visibleBars={barReplay.visibleBars}
								visibleOverlays={barReplay.visibleOverlays}
								visibleSubPanes={barReplay.visibleSubPanes}
								visibleMarkers={barReplay.visibleMarkers}
								visiblePriceZones={barReplay.visiblePriceZones}
								visibleVolumeProfile={barReplay.visibleVolumeProfile}
								mergedReferenceLines={replayActive ? [] : mergedReferenceLines}
								mergedPriceLabels={replayActive ? [] : mergedPriceLabels}
								dualObjectBracket={allowTrialLevels ? dualObjectBracket : null}
								drillTime={drillTime}
								drillAsOf={drillAsOf}
								queryData={query.data}
								intradayBars={mappedIntraday?.bars}
								intradayOverlays={mappedIntraday?.overlays}
								intradaySource={intradayQuery.data?.source}
								minuteUnavailable={intradayFallbackActive}
								minuteLabel={minuteLabel}
								intradayFetchedAt={intradayQuery.data?.fetched_at}
								intradayIsLoading={intradayQuery.isLoading}
								chartAsOf={chartAsOf}
								navEnabled={toggles.nav}
								navCoverage={navCoverage}
								overlayShown={overlayShown}
							/>
						)}
					</div>

					{showRightRail && (
						<InstrumentChartDecisionRail
							reviewHref={reviewHref}
							onReviewPlan={reviewPlan}
							planError={planError}
							isHalted={isHalted}
							actionableShares={actionable}
							observationState={observationState}
							observationReady={observationReady}
							quoteDigits={pricePrecision.precision}
							allowManualTransfer={source === undefined && !planError && !!syncedPlan && (actionable ?? 0) > 0}
							numericInstrumentId={numericInstrumentId}
							ticker={detail.data?.ticker ?? dualContext?.ticker ?? String(numericInstrumentId)}
							name={detail.data?.name ?? dualContext?.name ?? String(numericInstrumentId)}
							anchoredEndDate={anchoredEndDate}
							hasRouter={Boolean(router)}
							clockMode={clockMode}
							activeObjectMode={activeObjectMode}
							dualContext={dualContext ?? undefined}
							activeTodayPlanProgress={activeTodayPlanProgress}
							activeTodayPlanMeta={activeTodayPlanMeta}
							activeTodayPlanAccountId={activeTodayPlanAccountId}
							draftHref={draftHref}
							observationNote={observationNote}
							onObservationNoteChange={setObservationNote}
							onSaveObservation={() => saveObservationMutation.mutate()}
							savingObservation={saveObservationMutation.isPending || sourceFailed || fetching}
							observationFeedback={observationFeedback}
							observations={observationsQuery.data ?? []}
							watchlistItems={watchlistItems}
							activeMicroItem={activeMicroItem ?? undefined}
							liveMicroActive={liveMicrostructure.isActive}
							trialEntry={allowTrialLevels ? activeTrialEntry : null}
							trialStop={allowTrialLevels ? activeTrialStop : null}
							onResetTrialLevels={trialOverride ? () => setTrialOverride(null) : undefined}
						/>
					)}
				</div>
				{clockMode === "historical" && validInstrumentId && (
					<div className="p-3">
						<PrivateResearchNotesPanel
							snapshotAsOfDate={clockAsOfDate ?? effectiveEndDate}
							subjectType="instrument"
							subjectId={String(numericInstrumentId)}
							isHistoricalMode
							title="看图私人研究手记（绑定快照日）"
						/>
					</div>
				)}
			</section>
		</div>
	);
}
