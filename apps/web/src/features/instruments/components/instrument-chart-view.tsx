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
import { useSignalPlansProgress } from "@/entities/account";
import {
	fetchIntradayBars,
	fetchIntradayVolumeProfile,
	INTRADAY_LABEL_PRIORITY,
	type IntradayOverlayLiteral,
	intradayQueryKeys,
	isIntradayBarPeriod,
	listWatchlistItems,
	mapIntradayBarsToCockpit,
	mapVolumeProfileToSpec,
	searchInstrumentCatalog,
	useLiveMicrostructure,
	watchlistItemsKeys,
} from "@/entities/instrument";
import { PrivateResearchNotesPanel } from "@/entities/query-clock";
import { useQueryClockStore } from "@/features/shell";
import { useBarReplay } from "@/hooks/use-bar-replay";
import { describeApiError } from "@/lib/api-error-text";
import { dateYearsBefore, isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { shortIdentity } from "@/lib/short-identity";
import {
	createInstrumentObservation,
	dualContextKeys,
	fetchInstrumentDualContext,
	listInstrumentObservations,
} from "../api/dual-context";
import type { OverlayKind } from "../api/indicator-overlays";
import type { BarAdjustment } from "../api/instrument-workspace";
import { useCapitalProfile, useEtfNav, useIndicatorSeries, useInstrumentChart, useInstrumentDetail } from "../hooks";
import {
	buildDisplayBarsWithMissingSessions,
	buildDualObjectChartOverlays,
	buildDualObjectOffsetBracket,
	buildManualDraftHref,
	type ChartObjectMode,
	computeChartLimitBand,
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
import type { InstrumentDrillContext } from "../types";
import { InstrumentChartCanvas } from "./instrument-chart-canvas";
import { InstrumentChartDecisionRail } from "./instrument-chart-decision-rail";
import { InstrumentChartStatusBanners } from "./instrument-chart-status-banners";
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
	/** 进入来源：screener 默认展示「明日候选」，signals 默认展示「今日已有计划」。 */
	readonly source?: "screener" | "signals" | "watchlist" | "calendar" | undefined;
	/** URL 深链周期 */
	readonly initialPeriod?: BarPeriod | undefined;
	/** URL 深链基准叠加 */
	readonly initialBenchmark?: ChartBenchmarkKey | undefined;
	/** URL 深链布局（单图 / 1+2 主从） */
	readonly initialLayout?: ChartLayoutMode | undefined;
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

export function InstrumentChartView({
	id,
	drill,
	observeDate,
	source,
	initialPeriod,
	initialBenchmark,
	initialLayout,
}: InstrumentChartViewProps) {
	const queryClient = useQueryClient();
	const router = useRouter({ warn: false });
	const anchoredEndDate = observeDate !== undefined && isValidIsoCalendarDate(observeDate) ? observeDate : null;

	const [period, setPeriod] = useState<BarPeriod>(initialPeriod ?? "daily");
	const [benchmark, setBenchmark] = useState<ChartBenchmarkKey>(initialBenchmark ?? "none");
	const [layoutMode, setLayoutMode] = useState<ChartLayoutMode>(initialLayout ?? "single");
	const [multiSync, setMultiSync] = useState({ syncTime: true, syncSymbol: false, syncRange: false });
	const [multiPinnedTime, setMultiPinnedTime] = useState<number | null>(null);

	const syncSearchParam = (
		patch: Partial<{ period: BarPeriod; compare: ChartBenchmarkKey; layout: ChartLayoutMode }>,
	) => {
		if (!router) return;
		try {
			const url = new URL(window.location.href);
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
	const [includeExperimental, setIncludeExperimental] = useState(false);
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

	useEffect(() => {
		void id;
		void source;
		setObjectModeOverride(null);
		setTrialOverride(null);
		setObservationNote("");
		setObservationFeedback(null);
	}, [id, source]);

	// Focus Mode F shortcut + layered Esc (priority: "default" runs BEFORE AppShell's "fallback" trail.pop)
	useEffect(() => {
		const onKeyDown = (event: KeyboardEvent) => {
			if (event.metaKey || event.ctrlKey || event.altKey) return;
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
	const clockMode = useQueryClockStore((state) => state.mode);
	const clockAsOfDate = useQueryClockStore((state) => state.asOfDate);
	const clockPhase = useQueryClockStore((state) => state.phase);
	const intradaySelected = isIntradayBarPeriod(period);
	const numericInstrumentId = Number(id);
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
		allowExperimental: includeExperimental,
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
	const intradayAsOfDate = clockMode === "historical" ? clockAsOfDate : effectiveEndDate;
	const intradayQuery = useQuery({
		queryKey: intradayQueryKeys.intradayBars({
			instrumentId: validInstrumentId ? numericInstrumentId : 0,
			period: intradaySelected ? period : "15m",
			adjustment: intradayAdj,
			clockMode,
			asOfDate: intradayAsOfDate ?? null,
			overlays: intradayOverlaysList,
		}),
		queryFn: ({ signal }) =>
			fetchIntradayBars(
				{
					instrument_id: numericInstrumentId,
					period: intradaySelected ? period : "15m",
					adjustment: intradayAdj,
					clock_mode: clockMode,
					as_of_date: intradayAsOfDate ?? null,
					lookback_days: 10,
					overlays: [...intradayOverlaysList],
					refresh: clockMode === "live",
				},
				signal,
			),
		enabled: (intradaySelected || layoutMode === "1+2") && validInstrumentId,
		retry: false,
	});

	const watchlistQuery = useQuery({
		queryKey: watchlistItemsKeys.list(),
		queryFn: ({ signal }) => listWatchlistItems(undefined, signal),
		retry: false,
	});
	const watchlistItems = watchlistQuery.data ?? [];

	const benchmarkMeta = useMemo(() => BENCHMARK_OPTIONS.find((item) => item.value === benchmark), [benchmark]);
	const watchlistCompareId = benchmark.startsWith("watchlist:") ? benchmark.slice("watchlist:".length) : null;
	const benchmarkCatalogQuery = useQuery({
		queryKey: ["instrument-benchmark-resolve", benchmarkMeta?.searchQuery ?? ""],
		queryFn: () => searchInstrumentCatalog(benchmarkMeta!.searchQuery!, 20),
		enabled: Boolean(benchmarkMeta?.searchQuery),
		staleTime: 5 * 60_000,
		retry: false,
	});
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
		allowExperimental: false,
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
		intradaySelected && (intradayQuery.isError || Boolean(intradayQuery.data?.fallback_to_daily));
	const hasValidIntradayBars =
		!intradayQuery.isError && !intradayQuery.data?.fallback_to_daily && (intradayQuery.data?.bars?.length ?? 0) > 0;
	const usingIntraday = intradaySelected && !intradayFallbackActive && hasValidIntradayBars;
	const vpTradeDate = intradayQuery.data?.bars?.at(-1)?.trade_date ?? intradayAsOfDate ?? effectiveEndDate;
	const volumeProfileQuery = useQuery({
		queryKey: intradayQueryKeys.volumeProfile(
			validInstrumentId ? numericInstrumentId : 0,
			vpTradeDate,
			clockMode === "historical" ? clockAsOfDate : null,
		),
		queryFn: ({ signal }) =>
			fetchIntradayVolumeProfile(
				{
					instrument_id: numericInstrumentId,
					trade_date: vpTradeDate,
					num_bins: 32,
					as_of_date: clockMode === "historical" ? clockAsOfDate : null,
				},
				signal,
			),
		enabled: usingIntraday && intradayToggles.vpoc && validInstrumentId && Boolean(vpTradeDate),
		retry: false,
	});

	const liveMicrostructure = useLiveMicrostructure({
		instrumentIds: validInstrumentId ? [numericInstrumentId] : [],
		clockMode,
		asOfDate: clockAsOfDate,
		enabled: validInstrumentId,
	});
	const activeMicroItem = liveMicrostructure.query.data?.items?.[0] ?? null;

	const dualContextClockParams =
		clockMode === "historical" && clockAsOfDate && isValidIsoCalendarDate(clockAsOfDate)
			? { asOfDate: clockAsOfDate, phase: clockPhase }
			: anchoredEndDate
				? { asOfDate: anchoredEndDate, phase: clockPhase }
				: {};
	const dualContextQuery = useQuery({
		queryKey: dualContextKeys.context(validInstrumentId ? numericInstrumentId : 0, dualContextClockParams),
		queryFn: () => fetchInstrumentDualContext(numericInstrumentId, dualContextClockParams),
		enabled: validInstrumentId,
		retry: false,
	});

	const observationsQuery = useQuery({
		queryKey: dualContextKeys.observations(validInstrumentId ? numericInstrumentId : 0),
		queryFn: () => listInstrumentObservations({ instrumentId: numericInstrumentId }),
		enabled: validInstrumentId,
		retry: false,
	});

	const syncedPlansProgress = useSignalPlansProgress({
		instrumentId: validInstrumentId ? numericInstrumentId : undefined,
		enabled: validInstrumentId,
	});
	const syncedPlan = validInstrumentId ? syncedPlansProgress.byInstrumentId.get(numericInstrumentId) : undefined;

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

	const dualContext = dualContextQuery.data ?? null;
	const hasBothObjects = Boolean(
		dualContext?.has_both_objects || (dualContext?.candidate_object && (dualContext?.today_plan_object || syncedPlan)),
	);
	const defaultObjectMode: ChartObjectMode =
		source === "screener"
			? "tomorrow_candidate"
			: source === "signals"
				? "today_plan"
				: dualContext?.today_plan_object || syncedPlan
					? "today_plan"
					: "tomorrow_candidate";
	const activeObjectMode: ChartObjectMode = objectModeOverride ?? defaultObjectMode;
	const isHalted = Boolean(dualContext?.is_suspended) || Boolean(detail.data && !detail.data.is_active);

	const saveObservationMutation = useMutation({
		mutationFn: () => {
			const candidate = dualContext?.candidate_object;
			return createInstrumentObservation({
				instrument_id: numericInstrumentId,
				basis_close_date: candidate?.temporal_context.basis_close_date ?? effectiveEndDate,
				earliest_executable_date: candidate?.temporal_context.earliest_executable_date ?? effectiveEndDate,
				source_view: source ?? "chart",
				thesis: observationNote.trim() || "盘中/盘后候选观察记录",
				invalidation_condition: candidate?.invalidation_condition ?? "",
			});
		},
		onSuccess: () => {
			setObservationNote("");
			setObservationFeedback("已保存观察记录至 SQLite。");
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
		allowExperimental: includeExperimental,
		endDate: effectiveEndDate,
		indicators: indicatorKinds,
		startDate: effectiveStartDate,
	});
	const navQuery = useEtfNav(chartAsOf ? "" : id, { startDate: effectiveStartDate, endDate: effectiveEndDate });
	const capitalQuery = useCapitalProfile(period === "daily" && toggles.smartMoney ? id : "", {
		startDate: effectiveStartDate,
		endDate: effectiveEndDate,
		allowExperimental: includeExperimental,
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

	const indicatorOverlaysList = useMemo(
		() => (indicatorsEnabled && indicatorQuery.data ? indicatorOverlays(indicatorQuery.data, toggles) : []),
		[indicatorQuery.data, indicatorsEnabled, toggles],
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
		() => (period === "daily" && toggles.swing ? computePitSwingMarkers(bars) : []),
		[bars, period, toggles.swing],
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

	const experimentalBlocked =
		query.isError && String((query.error as Error | null)?.message ?? "").includes("experimental");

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
				? mapIntradayBarsToCockpit(intradayQuery.data, {
						showReferenceLines: intradayToggles.referenceLines,
						showVwap: intradayToggles.vwap,
						showStructure: intradayToggles.structure,
					})
				: null,
		[
			hasValidIntradayBars,
			intradayQuery.data,
			intradayToggles.referenceLines,
			intradayToggles.structure,
			intradayToggles.vwap,
			layoutMode,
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
				valueText: intradayVolumeProfile.vpocPrice.toFixed(2),
				color: "var(--brand-accent)",
				priority: INTRADAY_LABEL_PRIORITY.vpoc,
			});
		}
		return list;
	}, [intradayVolumeProfile?.vpocPrice, mappedIntraday?.priceLabels]);

	const activeDisplayBars = mappedIntraday ? mappedIntraday.bars : displayBars;
	const combinedOverlays = useMemo(() => {
		if (mappedIntraday) return mappedIntraday.overlays;
		return navOverlay ? [...indicatorOverlaysList, navOverlay] : indicatorOverlaysList;
	}, [indicatorOverlaysList, mappedIntraday, navOverlay]);
	const combinedSubPanes = useMemo(
		() =>
			mappedIntraday
				? []
				: [...indicatorSubPaneList, ...(rvolPane ? [rvolPane] : []), ...(smartMoneyPane ? [smartMoneyPane] : [])],
		[indicatorSubPaneList, mappedIntraday, rvolPane, smartMoneyPane],
	);
	const combinedMarkers = useMemo(
		() => (mappedIntraday ? mappedIntraday.markers : [...drillMarkers, ...paSwingMarkers]),
		[drillMarkers, mappedIntraday, paSwingMarkers],
	);
	const combinedPriceZones = useMemo(
		() => (mappedIntraday ? mappedIntraday.priceZones : paFvgZones),
		[mappedIntraday, paFvgZones],
	);
	const replaySupported = period === "daily" || intradaySelected;
	const barReplay = useBarReplay({
		bars: activeDisplayBars,
		overlays: combinedOverlays,
		subPanes: combinedSubPanes,
		markers: combinedMarkers,
		priceZones: combinedPriceZones,
		referenceLines: mappedIntraday?.referenceLines ?? [],
		volumeProfile: intradayVolumeProfile,
	});
	const { stopReplay } = barReplay;
	useEffect(() => {
		if (period || id) stopReplay();
	}, [period, id, stopReplay]);

	const effectiveAnswerBars = useMemo(
		() => (barReplay.replayActive ? barReplay.visibleBars : mappedIntraday ? mappedIntraday.bars : bars),
		[barReplay.replayActive, barReplay.visibleBars, bars, mappedIntraday],
	);
	const effectiveAnswer = useMemo(() => primaryAnswerFromBars(effectiveAnswerBars), [effectiveAnswerBars]);
	const effectiveLatestBar = useMemo(() => {
		const raw = query.data?.bars;
		if (!raw || raw.length === 0) return undefined;
		if (!barReplay.replayActive || barReplay.cutoffTime === null) return raw.at(-1);
		for (let i = raw.length - 1; i >= 0; i -= 1) {
			if (tradeDateToUnix(raw[i]!.trade_date) <= barReplay.cutoffTime) return raw[i];
		}
		return raw[0];
	}, [barReplay.cutoffTime, barReplay.replayActive, query.data?.bars]);

	const dualObjectLines = useMemo(
		() => buildDualObjectChartOverlays(activeObjectMode, syncedPlan, dualContext),
		[activeObjectMode, dualContext, syncedPlan],
	);
	const dualObjectBracket = useMemo(
		() =>
			buildDualObjectOffsetBracket({
				activeObjectMode,
				syncedPlan,
				dualContext,
				activeMicroLastPrice: activeMicroItem?.last_price,
				fallbackClose: effectiveAnswer?.close,
			}),
		[activeMicroItem?.last_price, activeObjectMode, dualContext, effectiveAnswer?.close, syncedPlan],
	);

	const mergedReferenceLines = useMemo(
		() => [...barReplay.visibleReferenceLines, ...(showPlanLines ? dualObjectLines.referenceLines : [])],
		[barReplay.visibleReferenceLines, dualObjectLines.referenceLines, showPlanLines],
	);
	const mergedPriceLabels = useMemo(
		() => [...(usingIntraday ? activePriceLabels : []), ...(showPlanLines ? dualObjectLines.priceLabels : [])],
		[activePriceLabels, dualObjectLines.priceLabels, showPlanLines, usingIntraday],
	);

	const activeTodayPlanProgress = syncedPlan?.progress ?? dualContext?.today_plan_object?.progress ?? null;
	const activeTodayPlanMeta = syncedPlan ?? dualContext?.today_plan_object ?? null;
	const activeTodayPlanAccountId = syncedPlan?.account_id ?? undefined;
	const defaultTrialEntry =
		activeTodayPlanMeta?.plan_price != null
			? Number(activeTodayPlanMeta.plan_price)
			: (dualContext?.candidate_object?.planned_entry ?? null);
	const defaultTrialStop = activeTodayPlanMeta?.stop_price != null ? Number(activeTodayPlanMeta.stop_price) : null;
	const activeTrialEntry = trialOverride?.entry ?? defaultTrialEntry;
	const activeTrialStop = trialOverride?.stop ?? defaultTrialStop;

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
				quantity: activeTodayPlanProgress
					? activeTodayPlanProgress.remaining_shares || activeTodayPlanProgress.planned_shares
					: undefined,
			}),
		[
			activeTodayPlanAccountId,
			activeTodayPlanMeta,
			activeTodayPlanProgress,
			detail.data?.name,
			detail.data?.ticker,
			dualContext?.name,
			dualContext?.ticker,
			numericInstrumentId,
		],
	);

	const showRightRail =
		!focusMode && Boolean(dualContext || watchlistItems.length > 0 || (liveMicrostructure.isActive && activeMicroItem));

	return (
		<div className="bg-(--surface-panel-base)">
			<section aria-label="行情图表" className="min-w-0">
				<h2 className="sr-only">行情图表</h2>

				<InstrumentChartToolbar
					id={id}
					isHalted={isHalted}
					isEtf={isEtf}
					period={period}
					onPeriodChange={handlePeriodChange}
					adjustment={effectiveAdjustment}
					onAdjustmentChange={setAdjustment}
					includeExperimental={includeExperimental}
					onIncludeExperimentalChange={setIncludeExperimental}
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
					showPlanLines={showPlanLines}
					onTogglePlanLines={() => setShowPlanLines((prev) => !prev)}
					hasDualContext={Boolean(dualContext)}
					hasBothObjects={hasBothObjects}
					activeObjectMode={activeObjectMode}
					onSwitchObjectMode={() =>
						setObjectModeOverride(activeObjectMode === "tomorrow_candidate" ? "today_plan" : "tomorrow_candidate")
					}
					intradaySelected={intradaySelected}
					intradayToggles={intradayToggles}
					onIntradayToggleChange={(key, value) => setIntradayToggles((prev) => ({ ...prev, [key]: value }))}
					toggles={toggles}
					onIndicatorToggleChange={updateToggle}
					replaySupported={replaySupported && activeDisplayBars.length > 0}
					replayActive={barReplay.replayActive}
					replayCutoffIndex={barReplay.cutoffIndex}
					replayTotalBars={barReplay.totalBars}
					replayCanStepBack={barReplay.canStepBack}
					replayCanStepForward={barReplay.canStepForward}
					onToggleReplay={barReplay.toggleReplay}
					onStepReplay={barReplay.step}
					effectiveAnswer={effectiveAnswer}
					stale={stale}
					latestPriceDate={query.data?.latest_price_date ?? null}
					staleReason={query.data?.stale_reason ?? null}
					sourcesSummary={
						query.data ? `决策 ${query.data.as_of} · 来源 ${query.data.sources.join(", ")}` : "读取图表来源中"
					}
					sourceIdentities={sourceIdentities}
					knowledgeCutoff={query.data?.knowledge_cutoff}
					publicationCutoff={query.data?.publication_cutoff}
					degradedSource={intradayQuery.data?.degraded_source}
				/>

				<div
					data-testid="chart-workspace-layout"
					data-focus-mode={String(focusMode)}
					className={showRightRail ? "grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_300px]" : "grid grid-cols-1"}
				>
					<div className="min-w-0">
						<InstrumentChartStatusBanners
							id={id}
							period={period}
							drill={drill}
							anchoredEndDate={anchoredEndDate}
							endDate={endDate}
							chartAsOf={chartAsOf}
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
							experimentalBlocked={experimentalBlocked}
						/>

						{(usingIntraday || query.data) && (
							<InstrumentChartCanvas
								id={id}
								displayName={detail.data?.name ?? id}
								isEtf={isEtf}
								period={period}
								dailyQueryPeriod={dailyQueryPeriod}
								effectiveAdjustment={effectiveAdjustment}
								intradayAdj={intradayAdj}
								usingIntraday={usingIntraday}
								layoutMode={layoutMode}
								benchmark={benchmark}
								benchmarkLabel={benchmarkLabel}
								benchmarkStatusNote={benchmarkStatusNote}
								onClearBenchmark={() => handleBenchmarkChange("none")}
								comparisonSeriesList={comparisonSeriesList}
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
								limitBand={limitBand}
								activeTrialEntry={activeTrialEntry}
								activeTrialStop={activeTrialStop}
								onTrialLevelChange={(kind, price) => setTrialOverride((prev) => ({ ...prev, [kind]: price }))}
								visibleBars={barReplay.visibleBars}
								visibleOverlays={barReplay.visibleOverlays}
								visibleSubPanes={barReplay.visibleSubPanes}
								visibleMarkers={barReplay.visibleMarkers}
								visiblePriceZones={barReplay.visiblePriceZones}
								visibleVolumeProfile={barReplay.visibleVolumeProfile}
								mergedReferenceLines={mergedReferenceLines}
								mergedPriceLabels={mergedPriceLabels}
								dualObjectBracket={dualObjectBracket}
								drillTime={drillTime}
								drillAsOf={drillAsOf}
								queryData={query.data}
								intradayBars={mappedIntraday?.bars}
								intradayOverlays={mappedIntraday?.overlays}
								intradaySource={intradayQuery.data?.source}
								intradayFreshness={intradayQuery.data?.freshness_semantics}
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
							savingObservation={saveObservationMutation.isPending}
							observationFeedback={observationFeedback}
							observations={observationsQuery.data ?? []}
							watchlistItems={watchlistItems}
							activeMicroItem={activeMicroItem ?? undefined}
							liveMicroActive={liveMicrostructure.isActive}
							trialEntry={activeTrialEntry}
							trialStop={activeTrialStop}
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
