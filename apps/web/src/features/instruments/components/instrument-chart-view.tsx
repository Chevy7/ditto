import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";
import {
	ChartCockpit,
	type CockpitMarker,
	type CockpitOverlay,
	type CockpitPriceZone,
	type CockpitSeriesSpec,
	type CollisionPriceLabelSpec,
	type OffsetBracketSpec,
	type ReferenceLineSpec,
} from "@/components/chart";
import type { BarPeriod, CockpitBar } from "@/components/chart/cockpit/chart-data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { IdentityText } from "@/components/ui/identity-text";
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
import { ErrorState } from "@/lib/error-boundary";
import { dateYearsBefore, isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { shortIdentity } from "@/lib/short-identity";
import { StaleIndicator } from "@/lib/stale-indicator";
import {
	createInstrumentObservation,
	dualContextKeys,
	fetchInstrumentDualContext,
	listInstrumentObservations,
} from "../api/dual-context";
import type { OverlayKind } from "../api/indicator-overlays";
import type { BarAdjustment } from "../api/instrument-workspace";
import { useCapitalProfile, useEtfNav, useIndicatorSeries, useInstrumentChart, useInstrumentDetail } from "../hooks";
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
import { InstrumentChartDecisionRail } from "./instrument-chart-decision-rail";
import { InstrumentChartMultiLayout } from "./instrument-chart-multi-layout";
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
	// 观察日锚点：来自观察面（自选等）的合法日期成为初始截至日期；与图表
	// 默认窗口同一状态位，用户手动改期即覆盖锚点（不锁死后续分析）。
	// 观察日经 Date 往返校验：正则放行的假日期（如 2026-13-45）会让
	// 日期算术抛 RangeError 炸掉整页，两层（route + view）同规则拒绝。
	const anchoredEndDate = observeDate !== undefined && isValidIsoCalendarDate(observeDate) ? observeDate : null;
	// 下钻状态条挂载即滚入最近滚动祖先（block:"nearest"）：已完整可见时是
	// no-op；跨界（任意边缘）时最小滚动到完整可见——落地瞬间不呈现半裁形态。
	const drillBannerRef = useRef<HTMLDivElement | null>(null);
	useEffect(() => {
		if (!drill) return;
		const element = drillBannerRef.current;
		if (!element || typeof element.scrollIntoView !== "function") return;
		element.scrollIntoView({ block: "nearest" });
		const followUp = requestAnimationFrame(() => element.scrollIntoView({ block: "nearest" }));
		return () => cancelAnimationFrame(followUp);
	}, [drill]);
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
	const [objectModeOverride, setObjectModeOverride] = useState<"tomorrow_candidate" | "today_plan" | null>(null);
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
	// ETF 复权已接入服务端留存 payload 链（fund_adj，批次3）——
	// 股票/ETF 同一复权切换，缺因子由服务端 fail closed 而非前端静默降级。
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
	const defaultObjectMode: "tomorrow_candidate" | "today_plan" =
		source === "screener"
			? "tomorrow_candidate"
			: source === "signals"
				? "today_plan"
				: dualContext?.today_plan_object || syncedPlan
					? "today_plan"
					: "tomorrow_candidate";
	const activeObjectMode: "tomorrow_candidate" | "today_plan" = objectModeOverride ?? defaultObjectMode;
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
			void queryClient.invalidateQueries({
				queryKey: dualContextKeys.observations(numericInstrumentId),
			});
		},
		onError: (err) => {
			setObservationFeedback(`保存观察失败：${describeApiError(err)}`);
		},
	});

	// 指标序列口径为日线（周/月指标窗口语义不同，不近似换算）。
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
	// 缺失会话补 whitespace 点：chart engine 只对 close === null 的 bar 渲染
	// 断口，服务端 missing_sessions 若不合并会相邻连线（合同：缺口不插值）。
	// 日频按天补点；周/月频只在整桶无 bar 时补一个点，桶内有 bar 的缺口由
	// 服务端 partial 语义表达，客户端不能再拆 candle。
	const displayBars = useMemo(() => {
		if (!query.data) return bars;
		const missing = [...query.data.missing_sessions, ...(query.data.missing_adjustment_sessions ?? [])];
		if (missing.length === 0) return bars;
		if (period === "daily") {
			const present = new Set(bars.map((bar) => bar.time));
			const holes: CockpitBar[] = missing
				.filter((day) => !present.has(tradeDateToUnix(day)))
				.map((day) => ({ time: tradeDateToUnix(day), close: null, volume: null }));
			return [...bars, ...holes].sort((left, right) => left.time - right.time);
		}
		const bucketOf = (unix: number): string => {
			const date = new Date(unix * 1000);
			if (period === "weekly") {
				const monday = new Date(date);
				monday.setUTCDate(monday.getUTCDate() - ((monday.getUTCDay() + 6) % 7));
				return `w${monday.getUTCFullYear()}-${monday.getUTCMonth() + 1}-${monday.getUTCDate()}`;
			}
			return `m${date.getUTCFullYear()}-${date.getUTCMonth() + 1}`;
		};
		const populated = new Set(bars.map((bar) => bucketOf(bar.time)));
		const emptyBuckets = new Map<string, number>();
		for (const day of missing) {
			const time = tradeDateToUnix(day);
			const bucket = bucketOf(time);
			if (populated.has(bucket)) continue;
			const current = emptyBuckets.get(bucket);
			if (current === undefined || time > current) emptyBuckets.set(bucket, time);
		}
		const holes: CockpitBar[] = [...emptyBuckets.values()].map((time) => ({
			time,
			close: null,
			volume: null,
		}));
		return [...bars, ...holes].sort((left, right) => left.time - right.time);
	}, [bars, period, query.data]);
	const latestWeek = query.data?.bars.at(-1)?.week;
	const emptyWeek = query.data?.latest_week?.price_sessions.length === 0 ? query.data.latest_week : null;
	const stale = query.data?.stale_reason != null;
	const missingSessions = query.data?.missing_sessions ?? [];
	const partial = query.data?.bars.some((bar) => bar.partial) ?? false;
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
		const mfRows = capitalQuery.data?.moneyflow?.rows ?? [];
		return buildSmartMoneySubPane(mfRows, isEtf ? "ETF 份额 / 主力净流" : "主力大单净流");
	}, [capitalQuery.data?.moneyflow?.rows, isEtf, period, toggles.smartMoney]);

	const experimentalBlocked =
		query.isError && String((query.error as Error | null)?.message ?? "").includes("experimental");

	// 下钻定位（跨域跳转合同）：日线锚定 marker + as_of 水位线；周/月重采样不承载 marker 语义。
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
		// Changing timeframe or instrument resets active replay cursor cleanly.
		if (period || id) {
			stopReplay();
		}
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

	// Dual-object in-place reference lines & labels (updating ONLY these triggers ChartCockpit's lightweight
	// primitive refresh without destroying series or resetting zoom window / crosshair!).
	const dualObjectLines = useMemo<{
		readonly referenceLines: readonly ReferenceLineSpec[];
		readonly priceLabels: readonly CollisionPriceLabelSpec[];
	}>(() => {
		const refs: ReferenceLineSpec[] = [];
		const labels: CollisionPriceLabelSpec[] = [];
		if (activeObjectMode === "today_plan") {
			const planPrice = syncedPlan
				? Number(syncedPlan.plan_price)
				: dualContext?.today_plan_object
					? Number(dualContext.today_plan_object.plan_price)
					: null;
			const stopPrice =
				syncedPlan?.stop_price != null
					? Number(syncedPlan.stop_price)
					: dualContext?.today_plan_object?.stop_price != null
						? Number(dualContext.today_plan_object.stop_price)
						: null;
			const targetPrice =
				syncedPlan?.target_price != null
					? Number(syncedPlan.target_price)
					: dualContext?.today_plan_object?.target_price != null
						? Number(dualContext.today_plan_object.target_price)
						: null;
			if (planPrice !== null && Number.isFinite(planPrice) && planPrice > 0) {
				refs.push({
					id: "dual-plan-entry",
					label: "计划入场",
					price: planPrice,
					color: "var(--brand-accent)",
					lineStyle: "solid",
				});
				labels.push({
					id: "dual-lbl-entry",
					label: "计划入场",
					price: planPrice,
					valueText: planPrice.toFixed(2),
					color: "var(--brand-accent)",
					priority: INTRADAY_LABEL_PRIORITY.plan,
					solid: true,
				});
			}
			if (stopPrice !== null && Number.isFinite(stopPrice) && stopPrice > 0) {
				refs.push({
					id: "dual-plan-stop",
					label: "结构止损",
					price: stopPrice,
					color: "var(--market-down-fg)",
					lineStyle: "dashed",
				});
				labels.push({
					id: "dual-lbl-stop",
					label: "止损",
					price: stopPrice,
					valueText: stopPrice.toFixed(2),
					color: "var(--market-down-fg)",
					priority: INTRADAY_LABEL_PRIORITY.stop,
				});
			}
			if (targetPrice !== null && Number.isFinite(targetPrice) && targetPrice > 0) {
				refs.push({
					id: "dual-plan-target",
					label: "计划目标",
					price: targetPrice,
					color: "var(--market-up-fg)",
					lineStyle: "dotted",
				});
				labels.push({
					id: "dual-lbl-target",
					label: "目标",
					price: targetPrice,
					valueText: targetPrice.toFixed(2),
					color: "var(--market-up-fg)",
					priority: INTRADAY_LABEL_PRIORITY.note,
				});
			}
		} else if (dualContext?.candidate_object?.planned_entry) {
			const candPrice = dualContext.candidate_object.planned_entry;
			refs.push({
				id: "dual-cand-ref",
				label: "明日候选观察价",
				price: candPrice,
				color: "var(--chart-series-neutral)",
				lineStyle: "dashed",
			});
			labels.push({
				id: "dual-lbl-cand",
				label: "明日候选",
				price: candPrice,
				valueText: candPrice.toFixed(2),
				color: "var(--chart-series-neutral)",
				priority: INTRADAY_LABEL_PRIORITY.note,
			});
		}
		return { referenceLines: refs, priceLabels: labels };
	}, [activeObjectMode, dualContext, syncedPlan]);

	const dualObjectBracket = useMemo<OffsetBracketSpec | null>(() => {
		const anchorPrice =
			activeObjectMode === "today_plan"
				? syncedPlan
					? Number(syncedPlan.plan_price)
					: dualContext?.today_plan_object
						? Number(dualContext.today_plan_object.plan_price)
						: null
				: (dualContext?.candidate_object?.planned_entry ?? null);
		const measurePrice =
			activeMicroItem?.last_price != null &&
			Number.isFinite(activeMicroItem.last_price) &&
			activeMicroItem.last_price > 0
				? activeMicroItem.last_price
				: (effectiveAnswer?.close ?? null);
		if (
			anchorPrice === null ||
			measurePrice === null ||
			!Number.isFinite(anchorPrice) ||
			!Number.isFinite(measurePrice) ||
			anchorPrice <= 0 ||
			measurePrice <= 0 ||
			Math.abs(measurePrice - anchorPrice) <= 1e-6
		) {
			return null;
		}
		const diffPct = ((measurePrice - anchorPrice) / anchorPrice) * 100;
		const sign = diffPct > 0 ? "+" : diffPct < 0 ? "−" : "";
		return {
			planPrice: anchorPrice,
			measurePrice,
			label: `偏离 ${sign}${Math.abs(diffPct).toFixed(2)}%`,
			color: "var(--status-warn-fg)",
			planColor: "var(--brand-accent)",
			kind: "live",
		};
	}, [activeMicroItem?.last_price, activeObjectMode, dualContext, effectiveAnswer?.close, syncedPlan]);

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

	const limitBand = useMemo(() => {
		const rawBars = query.data?.bars;
		if (!rawBars || rawBars.length < 2) return null;
		const prevClose = rawBars.at(-2)?.close;
		if (typeof prevClose !== "number" || !Number.isFinite(prevClose) || prevClose <= 0) return null;
		const ticker = detail.data?.ticker ?? "";
		const limitRatio = /^(300|301|688|689)/.test(ticker) ? 0.2 : /^(8|4|92)/.test(ticker) ? 0.3 : 0.1;
		return { prevClose, limitRatio };
	}, [detail.data?.ticker, query.data?.bars]);
	const draftHref = useMemo(() => {
		const params = new URLSearchParams({
			tab: "manual",
			draft_instrument_id: String(numericInstrumentId),
			draft_ts_code: detail.data?.ticker ?? dualContext?.ticker ?? String(numericInstrumentId),
			draft_name: detail.data?.name ?? dualContext?.name ?? String(numericInstrumentId),
			draft_side: activeTodayPlanMeta?.side ?? "buy",
		});
		if (activeTodayPlanAccountId) params.set("account_id", activeTodayPlanAccountId);
		if (activeTodayPlanMeta?.plan_price) params.set("draft_price", String(activeTodayPlanMeta.plan_price));
		if (activeTodayPlanMeta?.stop_price) params.set("draft_stop", String(activeTodayPlanMeta.stop_price));
		if (activeTodayPlanMeta?.target_price) params.set("draft_target", String(activeTodayPlanMeta.target_price));
		if (activeTodayPlanProgress)
			params.set(
				"draft_quantity",
				String(activeTodayPlanProgress.remaining_shares || activeTodayPlanProgress.planned_shares),
			);
		return `/portfolio/accounts?${params.toString()}`;
	}, [
		activeTodayPlanAccountId,
		activeTodayPlanMeta,
		activeTodayPlanProgress,
		detail.data?.name,
		detail.data?.ticker,
		dualContext?.name,
		dualContext?.ticker,
		numericInstrumentId,
	]);

	const showRightRail =
		!focusMode && Boolean(dualContext || watchlistItems.length > 0 || (liveMicrostructure.isActive && activeMicroItem));

	const primaryChartNode = (
		<ChartCockpit
			chartId={`instrument-candles-${id}`}
			rangeId={`instrument-${id}`}
			ariaLabel={`${detail.data?.name ?? id} ${usingIntraday ? period : period === "daily" ? "日" : period === "weekly" ? "周" : "月"}K 线（${effectiveAdjustment === "none" ? "原始价" : effectiveAdjustment === "qfq" ? "前复权" : "后复权"}），含成交量`}
			series={[{ id: "ohlc", kind: "candle", color: "var(--chart-series-neutral)", bars: barReplay.visibleBars }]}
			overlays={barReplay.visibleOverlays}
			comparisonSeries={comparisonSeriesList}
			comparisonActive={benchmark !== "none" && comparisonSeriesList.length > 0}
			onComparisonActiveChange={(active) => {
				if (!active) handleBenchmarkChange("none");
			}}
			{...(layoutMode === "1+2" && multiSync.syncTime
				? { pinnedTime: multiPinnedTime, onPinTimeChange: setMultiPinnedTime }
				: {})}
			drawingPersistenceKey={`ditto.chart-drawings.v1.${id}`}
			decisionMargin
			limitBand={limitBand}
			trialLevels={
				activeTrialEntry !== null || activeTrialStop !== null
					? {
							entry: activeTrialEntry,
							stop: activeTrialStop,
							tickSize: isEtf ? 0.001 : 0.01,
							onTrialLevelChange: (kind, price) =>
								setTrialOverride((prev) => ({
									...prev,
									[kind]: price,
								})),
						}
					: null
			}
			subPanes={barReplay.visibleSubPanes}
			markers={barReplay.visibleMarkers}
			priceZones={barReplay.visiblePriceZones}
			referenceLines={mergedReferenceLines}
			volumeProfile={barReplay.visibleVolumeProfile}
			priceLabels={mergedPriceLabels}
			offsetBracket={dualObjectBracket}
			timeVisible={usingIntraday}
			initialFocusTime={usingIntraday ? null : drillTime}
			asOf={
				usingIntraday
					? null
					: (drillAsOf ??
						(query.data
							? {
									time: Date.parse(query.data.as_of) / 1000,
									label: `行情决策 ${query.data.as_of}`,
								}
							: null))
			}
			asOfIsDecisionClock
			showVolumePane
			height={layoutMode === "1+2" ? 480 : 560}
			identity={{
				dataSourceName: usingIntraday
					? `分钟线 ${intradayQuery.data?.source ?? "eltdx"} (${intradayQuery.data?.freshness_semantics ?? "intraday_cached_non_pit"})`
					: `K线 ${query.data?.sources.join(", ") ?? ""}${query.data?.data_version_id ? `；版本 ${query.data.data_version_id}` : ""}${overlayShown ? "；叠加线不入 CSV 导出" : ""}${!chartAsOf && isEtf && toggles.nav ? `；etf_nav ${navCoverage ? `${navCoverage.status}(库内至 ${navCoverage.measured_end ?? "?"}, 测量 ${navCoverage.measured_at})` : "覆盖未知"}` : ""}`,
				asOfIso: usingIntraday ? (intradayQuery.data?.fetched_at ?? null) : (query.data?.as_of ?? null),
				snapshotId: usingIntraday ? null : (query.data?.source_snapshot_ids.join(",") ?? null),
				calendarSnapshotIds: usingIntraday ? null : (query.data?.calendar_snapshot_ids.join(",") ?? null),
				missingSessions: usingIntraday ? [] : missingSessions,
				knowledgeCutoff: usingIntraday ? null : (query.data?.knowledge_cutoff ?? null),
				publicationCutoff: usingIntraday ? null : (query.data?.publication_cutoff ?? null),
				adjustment: usingIntraday ? intradayAdj : effectiveAdjustment,
				period: usingIntraday ? period : dailyQueryPeriod,
			}}
			exportName={`instrument-${id}-${period}`}
		/>
	);

	return (
		<div className="bg-(--surface-panel-base)">
			<section aria-label="行情图表" className="min-w-0">
				<h2 className="sr-only">行情图表</h2>

				{/* V15 Compact 2-Row Control Bar (<= 80px) */}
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
						{drill && (
							<div
								ref={drillBannerRef}
								data-state="drill-focus"
								data-testid={`drill-focus-${id}`}
								className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-(--color-border-subtle) bg-(--color-interaction-hover-subtle-bg) px-3 py-2.5 text-xs leading-5"
							>
								<span className="font-medium text-(--color-foreground)">回测买卖点下钻</span>
								<span className="font-data text-(--color-foreground-secondary)">
									{drill.direction === "buy" ? "买入" : "卖出"} · {drill.date}
								</span>
								<span className="font-data text-(--color-foreground-secondary)">
									run <IdentityText value={drill.runId} />
								</span>
								<span className="font-data text-(--color-foreground-secondary)">as_of {drill.asOf || "—"}</span>
								<span className="text-(--color-foreground-secondary)">
									决策线为源 run as_of；K 线按当前图表来源截止
								</span>
								{drill.runId.trim() ? (
									<a
										href={`/research/backtests/${encodeURIComponent(drill.runId)}`}
										className="font-medium text-(--color-accent) underline underline-offset-2 hover:text-(--brand-accent-hover)"
									>
										返回回测 {shortIdentity(drill.runId)}
									</a>
								) : null}
							</div>
						)}

						{anchoredEndDate && (
							<div
								data-state="observe-anchor"
								data-testid={`observe-anchor-${id}`}
								className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-(--color-border-subtle) px-3 py-1.5 text-xs"
							>
								<span className="font-medium text-(--color-foreground)">观察日锚定</span>
								<span className="font-data text-(--color-foreground-secondary)">{anchoredEndDate}</span>
								<span className="text-(--color-foreground-tertiary)">
									来自观察面（自选/筛选）的同一交易日；
									{endDate === anchoredEndDate ? "K 线截至该日" : "截至日期已手动覆盖"} ·{" "}
									{chartAsOf ? "使用所选信息截止" : "知识截止为服务端当前时钟"}
								</span>
							</div>
						)}

						{/* Compact PIT/gap/availability diagnostic strip (only renders when metadata present) */}
						{(missingSessions.length > 0 ||
							effectiveLatestBar ||
							latestWeek ||
							partial ||
							(!effectiveAnswer && query.data && (stale || query.data.latest_price_date)) ||
							emptyWeek ||
							query.data?.provisional_adjustment ||
							query.data?.missing_adjustment_sessions?.length ||
							navUnavailable ||
							overlayShown) && (
							<div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 border-b border-(--border-subtle) px-3 py-1 text-xs text-(--text-tertiary)">
								{!effectiveAnswer && query.data && (stale || query.data.latest_price_date) && (
									<span className="inline-flex items-center gap-1.5 whitespace-nowrap">
										{stale && <StaleIndicator isStale />}
										数据截至 {query.data.latest_price_date ?? "—"}
										{stale &&
											` · ${query.data.stale_reason === "missing_expected_session" ? "交易日价格缺失" : "当前没有可见价格"}`}
									</span>
								)}
								{missingSessions.length > 0 && (
									<details data-testid={`chart-gaps-${id}`} data-state="bars-partial">
										<summary className="cursor-pointer list-none underline underline-offset-2">
											缺失交易日 {missingSessions.length} 天（展开查看）
										</summary>
										<span className="tabular-nums break-words">{missingSessions.join("、")}</span>
									</details>
								)}
								{effectiveLatestBar && (
									<span className="font-data tabular-nums">
										价格可得 {effectiveLatestBar.available_at} · 发布 {effectiveLatestBar.published_at}
									</span>
								)}
								{latestWeek && (
									<details>
										<summary className="cursor-pointer underline underline-offset-2">
											{latestWeek.status === "closed"
												? "已收周"
												: latestWeek.status === "forming"
													? "本周形成中"
													: "周线数据不完整"}
											{" · 最后开市日 "}
											{latestWeek.last_open_session ?? "待证"}
											{" · 已含日线 "}
											{latestWeek.price_sessions.length} 日
										</summary>
										<p>日线 {latestWeek.price_sessions.join("、")}</p>
										{latestWeek.no_trade_sessions.length > 0 && (
											<p>已证无交易 {latestWeek.no_trade_sessions.join("、")}</p>
										)}
										{latestWeek.uncovered_sessions.length > 0 && (
											<p>未纳入 {latestWeek.uncovered_sessions.join("、")}</p>
										)}
										{latestWeek.missing_adjustment_sessions.length > 0 && (
											<p>复权待证 {latestWeek.missing_adjustment_sessions.join("、")}</p>
										)}
									</details>
								)}
								{partial && (!latestWeek || query.data?.bars.slice(0, -1).some((bar) => bar.partial)) && (
									<span data-state="bars-partial">部分周期不完整</span>
								)}
								{emptyWeek && (
									<span>
										请求末周
										{emptyWeek.status === "forming"
											? "形成中"
											: emptyWeek.status === "no_trades"
												? "无交易"
												: "数据不完整"}
										{" · 最后开市日 "}
										{emptyWeek.last_open_session ?? "待证或休市"}
										{" · 已含日线 0 日"}
										{emptyWeek.uncovered_sessions.length > 0 && ` · 未纳入 ${emptyWeek.uncovered_sessions.join("、")}`}
									</span>
								)}
								{query.data?.provisional_adjustment && (
									<span>
										{query.data.adjustment_anchor_date
											? `前复权暂按 ${query.data.adjustment_anchor_date} 已知因子对齐，最新锚尚待证。`
											: "前复权锚待证。当前没有具备复权依据的日线。"}
									</span>
								)}
								{query.data?.missing_adjustment_sessions?.length ? (
									<details>
										<summary className="cursor-pointer underline">
											复权待证 {query.data.missing_adjustment_sessions.length} 个交易日
										</summary>
										<p className="break-words">{query.data.missing_adjustment_sessions.join("、")}</p>
									</details>
								) : null}
								{navUnavailable && (
									<span data-state="nav-unavailable" title={navUnavailableTitle}>
										净值数据不可得
										{navCoverage?.measured_end ? `（库内至 ${navCoverage.measured_end}）` : ""}
									</span>
								)}
								{overlayShown && <span>CSV 导出仅含 K 线；叠加线（MA/轨道/净值）不入导出，身份见图例</span>}
							</div>
						)}

						{intradayFallbackActive && (
							<div
								role="status"
								data-testid="intraday-fallback-banner"
								className="mx-3 mt-2 flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--feedback-banner-warning-border) bg-(--status-warn-bg) px-3 py-2 text-xs text-(--status-warn-fg)"
							>
								<span>
									日内分钟源暂不可用（
									{intradayQuery.data?.degraded_reason ?? describeApiError(intradayQuery.error)}
									），已优雅回退日线视图并保留所选周期 {period}。
								</span>
								<Button
									type="button"
									size="xs"
									variant="outline"
									data-testid="intraday-retry-button"
									onClick={() => void intradayQuery.refetch()}
								>
									恢复分钟源
								</Button>
							</div>
						)}
						{((intradaySelected && intradayQuery.isLoading && !query.data) ||
							(!intradaySelected && query.isLoading)) && <LoadingSkeleton variant="chart" />}
						{!intradaySelected && query.isError && !experimentalBlocked && (
							<ErrorState description={describeApiError(query.error)} onRetry={() => void query.refetch()} />
						)}
						{experimentalBlocked && (
							<div
								data-state="experimental-disabled"
								className="m-3 rounded-(--radius-3) border border-(--border-default) bg-(--surface-panel-base) p-4 text-sm text-(--text-secondary)"
							>
								该资产类别行情数据集尚未晋级（实验性数据成熟度门控，fail closed）。
								<br />
								可在「区间与复权」中勾选「包含实验性研究数据」用于研究浏览。
								<ButtonLikeRetry onClick={() => void query.refetch()} />
							</div>
						)}
						{!usingIntraday && query.data?.bars.length === 0 && (
							<div className="p-10 text-center text-sm text-(--text-tertiary)">
								所选日期范围没有可见行情；可放宽日期范围或在数据看台确认该标的的摄取覆盖。
							</div>
						)}
						{(usingIntraday || query.data) &&
							(layoutMode === "1+2" ? (
								<InstrumentChartMultiLayout
									primaryLabel={`${detail.data?.name ?? id} · 日线结构与计划位`}
									intradayLabel={`${detail.data?.name ?? id} · 15m 日内 VWAP`}
									benchmarkLabel={
										benchmarkLabel
											? `相对走势对照 · ${benchmarkLabel}${multiSync.syncSymbol ? "（同步标的）" : ""}`
											: "相对走势对照 · 未选择基准或自选"
									}
									syncState={multiSync}
									onToggleSync={(dim) =>
										setMultiSync((prev) => ({
											...prev,
											...(dim === "time" ? { syncTime: !prev.syncTime } : {}),
											...(dim === "symbol" ? { syncSymbol: !prev.syncSymbol } : {}),
											...(dim === "range" ? { syncRange: !prev.syncRange } : {}),
										}))
									}
									primaryChart={primaryChartNode}
									intradayChart={
										mappedIntraday?.bars?.length ? (
											<ChartCockpit
												chartId={`instrument-multi-intraday-${id}`}
												rangeId={multiSync.syncRange ? `instrument-${id}` : `instrument-${id}-intraday`}
												ariaLabel={`${detail.data?.name ?? id} 15m 日内分时`}
												series={[
													{
														id: "intraday",
														kind: "candle",
														color: "var(--chart-series-neutral)",
														bars: mappedIntraday.bars,
													},
												]}
												overlays={mappedIntraday.overlays}
												timeVisible
												height={220}
												identity={{ dataSourceName: "日内 15m VWAP", period: "15m" }}
												exportName={`instrument-${id}-15m`}
											/>
										) : (
											<div
												data-testid="instrument-multi-intraday-unavailable"
												className="flex h-[220px] items-center justify-center rounded-(--radius-3) border border-dashed border-(--border-subtle) bg-(--surface-canvas) px-4 text-center text-xs text-(--text-secondary)"
											>
												{intradayQuery.isLoading
													? "正在加载 15m 日内分时与 VWAP…"
													: "当前标的暂无可用 15m 日内分时（已 fail-closed，未用日线冒充 15m）"}
											</div>
										)
									}
									benchmarkChart={
										comparisonSeriesList.length > 0 ? (
											<ChartCockpit
												chartId={`instrument-multi-bench-${id}`}
												rangeId={multiSync.syncRange ? `instrument-${id}` : `instrument-${id}-bench`}
												ariaLabel={`${detail.data?.name ?? id} 与 ${benchmarkLabel ?? "基准"} 对比`}
												series={[
													{
														id: "ohlc-line",
														kind: "line",
														label: detail.data?.name ?? id,
														color: "var(--chart-run-1)",
														bars: barReplay.visibleBars,
													},
												]}
												comparisonSeries={comparisonSeriesList}
												comparisonActive
												{...(multiSync.syncTime
													? { pinnedTime: multiPinnedTime, onPinTimeChange: setMultiPinnedTime }
													: {})}
												height={220}
												identity={{ dataSourceName: `相对走势 · ${benchmarkLabel ?? "对比"}`, period: "daily" }}
												exportName={`instrument-${id}-bench`}
											/>
										) : (
											<div
												data-testid="instrument-multi-bench-empty"
												className="flex h-[220px] items-center justify-center rounded-(--radius-3) border border-dashed border-(--border-subtle) bg-(--surface-canvas) px-4 text-center text-xs text-(--text-secondary)"
											>
												{benchmarkStatusNote ?? "请在顶部工具栏选择宽基指数或自选标的开启相对走势对照"}
											</div>
										)
									}
								/>
							) : (
								<div className="px-2 py-2">{primaryChartNode}</div>
							))}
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

function ButtonLikeRetry({ onClick }: { readonly onClick: () => void }) {
	return (
		<button
			type="button"
			onClick={onClick}
			className="mt-3 rounded-md border border-(--color-border-primary) bg-(--color-surface-1) px-3 py-1.5 text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
		>
			重试
		</button>
	);
}
