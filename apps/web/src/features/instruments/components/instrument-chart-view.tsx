import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useRouter } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";
import {
	fetchIntradayBars,
	fetchIntradayVolumeProfile,
	type IntradayOverlayLiteral,
	intradayQueryKeys,
} from "@/api/intraday";
import { formatPlanProgressShort } from "@/api/signal-plans";
import { listWatchlistItems, watchlistItemsKeys } from "@/api/watchlist-items";
import {
	ChartCockpit,
	type CockpitMarker,
	type CockpitOverlay,
	type CockpitPriceZone,
	type CollisionPriceLabelSpec,
	type OffsetBracketSpec,
	type ReferenceLineSpec,
} from "@/components/chart";
import type { BarPeriod, CockpitBar } from "@/components/chart/cockpit/chart-data";
import { OrderBookDepthLadder, ShareConservationScale } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { PrivateResearchNotesPanel } from "@/components/domain";
import { Button } from "@/components/ui/button";
import { IdentityText } from "@/components/ui/identity-text";
import { useQueryClockStore } from "@/features/shell";
import { useBarReplay } from "@/hooks/use-bar-replay";
import { useLiveMicrostructure } from "@/hooks/use-live-quotes";
import { useSignalPlansProgress } from "@/hooks/use-signal-plans-progress";
import { ErrorState } from "@/lib/error-boundary";
import {
	INTRADAY_LABEL_PRIORITY,
	isIntradayBarPeriod,
	mapIntradayBarsToCockpit,
	mapVolumeProfileToSpec,
} from "@/lib/intraday-chart-mapping";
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
import { BAR_PERIOD_OPTIONS, primaryAnswerFromBars, toCockpitBars, tradeDateToUnix } from "../lib/chart-mapping";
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
}

function isEditableKeyboardTarget(target: EventTarget | null): boolean {
	if (!(target instanceof HTMLElement)) return false;
	if (target.isContentEditable) return true;
	const tag = target.tagName;
	return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
}

const ADJUSTMENT_OPTIONS: ReadonlyArray<{ readonly value: BarAdjustment; readonly label: string }> = [
	{ value: "none", label: "原始" },
	{ value: "qfq", label: "前复权" },
	{ value: "hfq", label: "后复权" },
];

function dateDaysAgo(days: number): string {
	const date = new Date(Date.now() + 8 * 60 * 60 * 1000);
	date.setUTCDate(date.getUTCDate() - days);
	return date.toISOString().slice(0, 10);
}

function formatSigned(value: number, digits = 2): string {
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	return `${sign}${Math.abs(value).toFixed(digits)}`;
}

function SegmentedControl<T extends string>({
	label,
	options,
	value,
	onChange,
	disabled = false,
	note,
}: {
	readonly label: string;
	readonly options: ReadonlyArray<{ readonly value: T; readonly label: string }>;
	readonly value: T;
	readonly onChange: (value: T) => void;
	readonly disabled?: boolean | undefined;
	readonly note?: string | undefined;
}) {
	return (
		<div className="flex items-center gap-2" data-testid={`chart-${label}-control`}>
			<span className="text-xs text-(--color-foreground-tertiary)">{label}</span>
			<div className="inline-flex overflow-hidden rounded-md border border-(--color-border-primary)">
				{options.map((option) => (
					<button
						key={option.value}
						type="button"
						aria-pressed={option.value === value}
						disabled={disabled}
						onClick={() => onChange(option.value)}
						className={`px-2.5 py-1 text-xs whitespace-nowrap transition-colors disabled:pointer-events-none disabled:opacity-50 ${
							option.value === value
								? "bg-(--color-interaction-active-bg) text-(--color-foreground)"
								: "bg-(--color-surface-1) text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
						}`}
					>
						{option.label}
					</button>
				))}
			</div>
			{note && <span className="text-xs text-(--color-foreground-tertiary)">{note}</span>}
		</div>
	);
}

export function InstrumentChartView({ id, drill, observeDate, source }: InstrumentChartViewProps) {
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
	const [period, setPeriod] = useState<BarPeriod>("daily");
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
		enabled: intradaySelected && validInstrumentId,
		retry: false,
	});

	const intradayFallbackActive =
		intradaySelected && (intradayQuery.isError || Boolean(intradayQuery.data?.fallback_to_daily));
	const usingIntraday = intradaySelected && !intradayFallbackActive && (intradayQuery.data?.bars?.length ?? 0) > 0;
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

	const watchlistQuery = useQuery({
		queryKey: watchlistItemsKeys.list(),
		queryFn: ({ signal }) => listWatchlistItems(undefined, signal),
		retry: false,
	});
	const watchlistItems = watchlistQuery.data ?? [];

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
			setObservationFeedback(`保存观察失败：${err instanceof Error ? err.message : String(err)}`);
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
	const snapshotCount = query.data?.source_snapshot_ids.length ?? 0;
	const calendarCount = query.data?.calendar_snapshot_ids.length ?? 0;
	const sourceIdentities = query.data && (
		<>
			{query.data.data_version_id && (
				<>
					版本 <IdentityText value={query.data.data_version_id} /> ·{" "}
				</>
			)}
			快照 <IdentityText value={query.data.source_snapshot_ids.join(", ")} /> · 日历{" "}
			<IdentityText value={query.data.calendar_snapshot_ids.join(", ")} />
		</>
	);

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
			usingIntraday
				? mapIntradayBarsToCockpit(intradayQuery.data, {
						showReferenceLines: intradayToggles.referenceLines,
						showVwap: intradayToggles.vwap,
						showStructure: intradayToggles.structure,
					})
				: null,
		[
			intradayQuery.data,
			intradayToggles.referenceLines,
			intradayToggles.structure,
			intradayToggles.vwap,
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
		() => [...barReplay.visibleReferenceLines, ...dualObjectLines.referenceLines],
		[barReplay.visibleReferenceLines, dualObjectLines.referenceLines],
	);
	const mergedPriceLabels = useMemo(
		() => [...(usingIntraday ? activePriceLabels : []), ...dualObjectLines.priceLabels],
		[activePriceLabels, dualObjectLines.priceLabels, usingIntraday],
	);

	const activeTodayPlanProgress = syncedPlan?.progress ?? dualContext?.today_plan_object?.progress ?? null;
	const activeTodayPlanMeta = syncedPlan ?? dualContext?.today_plan_object ?? null;
	const activeTodayPlanAccountId = syncedPlan?.account_id ?? undefined;
	const draftHref = useMemo(() => {
		const params = new URLSearchParams({
			tab: "manual",
			draft_instrument_id: String(numericInstrumentId),
			draft_ts_code: detail.data?.ticker ?? dualContext?.ts_code ?? String(numericInstrumentId),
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
		dualContext?.ts_code,
		numericInstrumentId,
	]);

	const showRightRail =
		!focusMode && Boolean(dualContext || watchlistItems.length > 0 || (liveMicrostructure.isActive && activeMicroItem));

	return (
		<div className="bg-(--surface-panel-base)">
			<section aria-label="行情图表" className="min-w-0">
				<h2 className="sr-only">行情图表</h2>
				{/* Compact single-row status + toolbar strip (V15 hairline, lifts ChartCockpit >=560px at 1366x768) */}
				<div className="hairline-band flex flex-wrap items-center justify-between gap-2 bg-(--surface-strip) px-3 py-1 text-xs">
					<div className="flex flex-wrap items-center gap-2">
						{isHalted && (
							<span
								data-testid="chart-persistent-halt-indicator"
								className="rounded-(--radius-2) border border-(--status-warn-fg)/50 bg-(--status-warn-bg) px-2 py-0.5 font-semibold text-(--status-warn-fg)"
							>
								停牌 · 当前标的暂停交易（跨周期常驻提示）
							</span>
						)}
						{dualContext && (
							<span className="font-medium text-(--text-secondary)">
								当前视角：
								<strong className="text-(--text-primary)">
									{activeObjectMode === "today_plan" ? "今日已有计划" : "明日候选"}
								</strong>
							</span>
						)}
						{hasBothObjects && (
							<Button
								type="button"
								size="xs"
								variant="outline"
								data-testid="chart-dual-object-switch-btn"
								onClick={() =>
									setObjectModeOverride(activeObjectMode === "tomorrow_candidate" ? "today_plan" : "tomorrow_candidate")
								}
							>
								{activeObjectMode === "tomorrow_candidate" ? "查看今日已有计划" : "切回明日候选"}
							</Button>
						)}
					</div>
					<Button
						type="button"
						size="xs"
						variant={focusMode ? "default" : "outline"}
						aria-pressed={focusMode}
						data-testid="chart-focus-mode-btn"
						onClick={() => setFocusMode((prev) => !prev)}
					>
						{focusMode ? "退出专注看图 (F / Esc)" : "专注看图 (F)"}
					</Button>
				</div>

				<div
					data-testid="chart-workspace-layout"
					data-focus-mode={String(focusMode)}
					className={showRightRail ? "grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_300px]" : "grid grid-cols-1"}
				>
					<div className="min-w-0">
						<div
							className="hairline-band flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5 px-3 py-1.5"
							data-info-unit="instrument-chart-toolbar"
						>
							<div className="flex flex-wrap items-center gap-3">
								<SegmentedControl label="周期" options={BAR_PERIOD_OPTIONS} value={period} onChange={setPeriod} />
								<SegmentedControl
									label="复权"
									options={ADJUSTMENT_OPTIONS}
									value={effectiveAdjustment}
									onChange={setAdjustment}
								/>
								<label className="flex items-center gap-1.5 text-xs text-(--color-foreground-tertiary)">
									<input
										type="checkbox"
										checked={includeExperimental}
										onChange={(event) => setIncludeExperimental(event.currentTarget.checked)}
										data-testid="chart-experimental-toggle"
									/>
									含 experimental 数据
								</label>
								<label className="flex items-center gap-1.5 text-xs text-(--color-foreground-tertiary)">
									<span>开始日期</span>
									<input
										type="date"
										aria-label="开始日期"
										value={startDate}
										onChange={(event) => setStartDate(event.currentTarget.value)}
										className="rounded-(--radius-2) border border-(--color-border-primary) bg-(--color-surface-1) px-1.5 py-0.5 font-data text-xs text-(--color-foreground)"
									/>
								</label>
								<label className="flex items-center gap-1.5 text-xs text-(--color-foreground-tertiary)">
									<span>截至日期</span>
									<input
										type="date"
										aria-label="截至日期"
										value={endDate}
										onChange={(event) => setEndDate(event.currentTarget.value)}
										className="rounded-(--radius-2) border border-(--color-border-primary) bg-(--color-surface-1) px-1.5 py-0.5 font-data text-xs text-(--color-foreground)"
									/>
								</label>
								{period === "weekly" && (
									<label className="flex items-center gap-1.5 text-xs text-(--color-foreground-tertiary)">
										<span>信息截止（北京时间，选填）</span>
										<input
											type="datetime-local"
											value={weeklyCutoff}
											onChange={(event) => setWeeklyCutoff(event.currentTarget.value)}
											className="rounded-(--radius-2) border border-(--color-border-primary) bg-(--color-surface-1) px-1.5 py-0.5 font-data text-xs text-(--color-foreground)"
										/>
									</label>
								)}
							</div>
							<div className="flex flex-wrap items-center justify-end gap-x-2 gap-y-0.5 text-right text-xs text-(--color-foreground-tertiary)">
								{query.data ? (
									<>
										<span className="font-data">
											决策 {query.data.as_of} · 来源 {query.data.sources.join(", ")}
										</span>
										<span className="sr-only">
											复权：{effectiveAdjustment} · experimental：{includeExperimental ? "开" : "关"} · 可得截止{" "}
											{query.data.knowledge_cutoff} · 发布截止 {query.data.publication_cutoff}
										</span>
										{snapshotCount + calendarCount > 2 ? (
											<details>
												<summary className="cursor-pointer underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2">
													行情快照 {snapshotCount} · 日历快照 {calendarCount}
												</summary>
												<div className="mt-1 max-h-48 overflow-auto text-left">{sourceIdentities}</div>
											</details>
										) : (
											<span>· {sourceIdentities}</span>
										)}
									</>
								) : (
									"读取图表来源中"
								)}
							</div>
						</div>

						{drill && (
							<div
								ref={drillBannerRef}
								data-state="drill-focus"
								data-testid={`drill-focus-${id}`}
								// leading-5（20px 行盒）：CJK 字体（如 Noto Sans CJK）的
								// 实际墨高 ≈1.45em ≈ 17.4px@12px，默认 13.33px 行盒在部分
								// 渲染栈会把字形下半切在行盒外；行高由内容撑开，容器无固定高度。
								className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-(--color-border-subtle) bg-(--color-interaction-hover-subtle-bg) px-3 py-2 text-xs leading-5"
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
								{/* 定位标的与日期后可返回源运行：跨域跳转合同的回程入口。
						    runId 缺失（旧链接未携带来源）时不虚构返回目标。 */}
								{drill.runId.trim() ? (
									<a
										href={`/research/backtests/${encodeURIComponent(drill.runId)}`}
										className="font-medium text-(--color-accent) underline underline-offset-2 hover:text-(--brand-accent-hover) focus-visible:outline-2 focus-visible:outline-offset-2"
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
								className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-(--color-border-subtle) px-3 py-2 text-xs"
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

						<div
							className="flex flex-wrap items-center gap-x-4 gap-y-1.5 border-b border-(--color-border-subtle) px-3 py-2"
							data-info-unit="instrument-chart-indicators"
						>
							<span className="text-xs text-(--color-foreground-tertiary)">
								{intradaySelected ? "日内图层" : "指标"}
							</span>
							{intradaySelected ? (
								<>
									{(
										[
											["vwap", "VWAP ±1σ/2σ"],
											["referenceLines", "PDH/PDL/ORB"],
											["vpoc", "VPOC 分布"],
											["structure", "FVG/Sweep/威科夫"],
										] as const
									).map(([key, label]) => (
										<label key={key} className="flex items-center gap-1.5 text-xs text-(--color-foreground-secondary)">
											<input
												type="checkbox"
												checked={intradayToggles[key]}
												onChange={(event) => {
													const checked = event.currentTarget.checked;
													setIntradayToggles((prev) => ({ ...prev, [key]: checked }));
												}}
												data-testid={`intraday-toggle-${key}`}
											/>
											{label}
										</label>
									))}
									{intradayQuery.data?.degraded_source && (
										<span
											data-testid="intraday-degraded-source-badge"
											className="rounded-(--radius-2) bg-(--status-warn-bg) px-1.5 py-0.5 font-data text-xs text-(--status-warn-fg)"
										>
											降级源：{intradayQuery.data.degraded_source}
										</span>
									)}
								</>
							) : (
								(
									[
										["ma", "MA(5/20/60)"],
										["donchian", "DON(20)"],
										["macd", "MACD"],
										["rsi", "RSI"],
										["atr", "ATR"],
										["swing", "Swing H/L"],
										["fvg", "ICT FVG"],
										["rvol", "相对量 RVOL"],
										["smartMoney", isEtf ? "主力/份额流" : "主力净流"],
									] as const
								).map(([key, label]) => (
									<label key={key} className="flex items-center gap-1.5 text-xs text-(--color-foreground-secondary)">
										<input
											type="checkbox"
											checked={toggles[key]}
											disabled={period !== "daily"}
											onChange={(event) => updateToggle(key, event.currentTarget.checked)}
											data-testid={`indicator-toggle-${key}`}
										/>
										{label}
									</label>
								))
							)}
							{replaySupported && activeDisplayBars.length > 0 && (
								<div className="ml-auto flex items-center gap-1.5">
									<button
										type="button"
										aria-pressed={barReplay.replayActive}
										data-testid="instrument-bar-replay-toggle"
										onClick={barReplay.toggleReplay}
										className={`rounded-(--radius-sm) border px-2 py-0.5 text-xs ${
											barReplay.replayActive
												? "border-(--brand-accent) bg-(--brand-accent) text-(--brand-accent-fg)"
												: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground)"
										}`}
									>
										{barReplay.replayActive
											? `逐根推演 (${barReplay.cutoffIndex + 1}/${barReplay.totalBars}) · 退出`
											: "逐根推演 [ / ]"}
									</button>
									{barReplay.replayActive && (
										<>
											<button
												type="button"
												disabled={!barReplay.canStepBack}
												onClick={() => barReplay.step(-1)}
												className="rounded-(--radius-sm) border border-(--color-border-subtle) px-1.5 py-0.5 text-xs text-(--color-foreground) disabled:opacity-40"
											>
												[
											</button>
											<button
												type="button"
												disabled={!barReplay.canStepForward}
												onClick={() => barReplay.step(1)}
												className="rounded-(--radius-sm) border border-(--color-border-subtle) px-1.5 py-0.5 text-xs text-(--color-foreground) disabled:opacity-40"
											>
												]
											</button>
										</>
									)}
								</div>
							)}
							{isEtf && !chartAsOf && !intradaySelected && (
								<label className="flex items-center gap-1.5 text-xs text-(--color-foreground-secondary)">
									<input
										type="checkbox"
										checked={toggles.nav}
										onChange={(event) => updateToggle("nav", event.currentTarget.checked)}
										data-testid="indicator-toggle-nav"
									/>
									净值
								</label>
							)}
							{!intradaySelected && period !== "daily" && (
								<span className="text-xs text-(--color-foreground-tertiary)">指标叠加仅日线周期</span>
							)}
							{navUnavailable && (
								<span
									data-state="nav-unavailable"
									className="text-xs text-(--color-foreground-tertiary)"
									title={navUnavailableTitle}
								>
									净值数据不可得
									{navCoverage?.measured_end ? `（库内至 ${navCoverage.measured_end}）` : ""}
								</span>
							)}
							{overlayShown && (
								// 导出范围说明（P4 裁决）：叠加线/净值线只在图上，不入 CSV——
								// 不是"线没画出来"或来源缺失；线本身的身份见图例与覆盖说明。
								<span className="text-xs text-(--color-foreground-tertiary)">
									CSV 导出仅含 K 线；叠加线（MA/轨道/净值）不入导出，身份见图例
								</span>
							)}
						</div>

						{effectiveAnswer && (
							<div
								data-primary-answer
								className="hairline-band flex flex-wrap items-baseline gap-x-5 gap-y-1 px-3 py-1.5 text-sm"
							>
								<span data-answer-metric className="font-data text-base font-semibold tabular-nums">
									{effectiveAnswer.close.toFixed(2)}
								</span>
								<span
									data-answer-metric
									className={`font-data tabular-nums font-medium ${
										effectiveAnswer.direction === "up"
											? "text-(--color-market-up)"
											: effectiveAnswer.direction === "down"
												? "text-(--color-market-down)"
												: "text-(--color-foreground-secondary)"
									}`}
								>
									{effectiveAnswer.change !== null ? formatSigned(effectiveAnswer.change) : "—"}{" "}
									{effectiveAnswer.changePercent !== null ? `(${formatSigned(effectiveAnswer.changePercent)}%)` : ""}
								</span>
								<span data-answer-scope className="font-data tabular-nums text-xs text-(--color-foreground-tertiary)">
									{effectiveAnswer.tradeDate} 收盘 · 区间 {effectiveAnswer.windowLow.toFixed(2)}–
									{effectiveAnswer.windowHigh.toFixed(2)}
								</span>
								{query.data && (stale || query.data.latest_price_date || missingSessions.length > 0) && (
									<span className="inline-flex items-center gap-1.5 whitespace-nowrap font-data text-xs text-(--color-foreground-tertiary)">
										{stale && <StaleIndicator isStale />}
										数据截至 {query.data.latest_price_date ?? "—"}
										{stale &&
											` · ${query.data.stale_reason === "missing_expected_session" ? "交易日价格缺失" : "当前没有可见价格"}`}
									</span>
								)}
								{missingSessions.length > 0 && (
									<details
										className="text-xs text-(--color-foreground-tertiary)"
										data-testid={`chart-gaps-${id}`}
										data-state="bars-partial"
									>
										<summary className="cursor-pointer list-none underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2">
											缺失交易日 {missingSessions.length} 天（展开查看）
										</summary>
										<span className="tabular-nums break-words">{missingSessions.join("、")}</span>
									</details>
								)}
								{effectiveLatestBar && (
									<span className="font-data tabular-nums text-xs text-(--color-foreground-tertiary)">
										价格可得 {effectiveLatestBar.available_at} · 发布 {effectiveLatestBar.published_at}
									</span>
								)}
								{latestWeek && (
									<details className="text-xs">
										<summary className="cursor-pointer underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2">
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
									<span data-state="bars-partial" className="text-xs">
										部分周期不完整
									</span>
								)}
							</div>
						)}

						{!effectiveAnswer &&
							query.data &&
							(stale || query.data.latest_price_date || missingSessions.length > 0) && (
								<div className="hairline-band flex flex-wrap items-baseline gap-x-5 gap-y-1 px-3 py-1.5 text-xs text-(--color-foreground-tertiary)">
									<span className="inline-flex items-center gap-1.5 whitespace-nowrap">
										{stale && <StaleIndicator isStale />}
										数据截至 {query.data.latest_price_date ?? "—"}
										{stale &&
											` · ${query.data.stale_reason === "missing_expected_session" ? "交易日价格缺失" : "当前没有可见价格"}`}
									</span>
									{missingSessions.length > 0 && (
										<details
											className="text-xs text-(--color-foreground-tertiary)"
											data-testid={`chart-gaps-${id}`}
											data-state="bars-partial"
										>
											<summary className="cursor-pointer list-none underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2">
												缺失交易日 {missingSessions.length} 天（展开查看）
											</summary>
											<span className="tabular-nums break-words">{missingSessions.join("、")}</span>
										</details>
									)}
								</div>
							)}

						{emptyWeek || query.data?.provisional_adjustment || query.data?.missing_adjustment_sessions?.length ? (
							<div className="space-y-1 px-3 py-1.5 text-xs text-(--color-foreground-secondary)">
								{emptyWeek && (
									<p>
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
									</p>
								)}
								{query.data?.provisional_adjustment && (
									<p>
										{query.data.adjustment_anchor_date
											? `前复权暂按 ${query.data.adjustment_anchor_date} 已知因子对齐，最新锚尚待证。`
											: "前复权锚待证。当前没有具备复权依据的日线。"}
									</p>
								)}
								{query.data?.missing_adjustment_sessions?.length ? (
									<details>
										<summary className="cursor-pointer underline">
											复权待证 {query.data.missing_adjustment_sessions.length} 个交易日
										</summary>
										<p className="break-words">{query.data.missing_adjustment_sessions.join("、")}</p>
									</details>
								) : null}
							</div>
						) : null}

						{intradayFallbackActive && (
							<div
								role="status"
								data-testid="intraday-fallback-banner"
								className="mx-3 mt-2 flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--feedback-banner-warning-border) bg-(--status-warn-bg) px-3 py-2 text-xs text-(--status-warn-fg)"
							>
								<span>
									⚠ 日内分钟源暂不可用（
									{intradayQuery.data?.degraded_reason ??
										(intradayQuery.error instanceof Error ? intradayQuery.error.message : "源故障")}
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
							<ErrorState description={query.error.message} onRetry={() => void query.refetch()} />
						)}
						{experimentalBlocked && (
							<div
								data-state="experimental-disabled"
								className="m-3 rounded-md border border-(--color-border-primary) bg-(--color-surface-1) p-4 text-sm text-(--color-foreground-secondary)"
							>
								该资产类别行情数据集尚未晋级（experimental 成熟度门控，fail closed）。
								<br />
								勾选「含 experimental 数据」仅用于显式研究浏览；晋级治理见数据成熟度看板。
								<ButtonLikeRetry onClick={() => void query.refetch()} />
							</div>
						)}
						{!usingIntraday && query.data?.bars.length === 0 && (
							<div className="p-10 text-center text-sm text-(--color-foreground-tertiary)">
								所选日期范围没有可见行情；可放宽日期范围或在数据看台确认该标的的摄取覆盖。
							</div>
						)}
						{(usingIntraday || query.data) && (
							<div className="px-2 py-2">
								<ChartCockpit
									chartId={`instrument-candles-${id}`}
									rangeId={`instrument-${id}`}
									ariaLabel={`${detail.data?.name ?? id} ${usingIntraday ? period : period === "daily" ? "日" : period === "weekly" ? "周" : "月"}K 线（${effectiveAdjustment === "none" ? "原始价" : effectiveAdjustment === "qfq" ? "前复权" : "后复权"}），含成交量`}
									series={[
										{ id: "ohlc", kind: "candle", color: "var(--chart-series-neutral)", bars: barReplay.visibleBars },
									]}
									overlays={barReplay.visibleOverlays}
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
									// as_of 是服务端决策时钟，不是数据观测新鲜度；
									// 陈旧状态由外层面板按 stale_reason 表达。
									asOfIsDecisionClock
									showVolumePane
									height={560}
									identity={{
										// P4（issue 628）：叠加限制随身份进导出——NAV 不入 CSV，
										// 其覆盖限制（状态/库尾/测量时点）随 dataSourceName 携带。
										dataSourceName: usingIntraday
											? `分钟线 ${intradayQuery.data?.source ?? "eltdx"} (${intradayQuery.data?.freshness_semantics ?? "intraday_cached_non_pit"})`
											: `K线 ${query.data?.sources.join(", ") ?? ""}${query.data?.data_version_id ? `；版本 ${query.data.data_version_id}` : ""}${overlayShown ? "；叠加线不入 CSV 导出" : ""}${!chartAsOf && isEtf && toggles.nav ? `；etf_nav ${navCoverage ? `${navCoverage.status}(库内至 ${navCoverage.measured_end ?? "?"}, 测量 ${navCoverage.measured_at})` : "覆盖未知"}` : ""}`,
										// A drill marker can show a separate source-run clock.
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
							</div>
						)}
					</div>

					{/* Collapsible Right Rail: 5-level DOM + Dual-Object Decision + Watchlist Quick-Switcher (J/K) */}
					{showRightRail && (
						<aside
							aria-label="双对象决策侧栏"
							data-testid="chart-decision-rail"
							data-object-mode={activeObjectMode}
							className="hairline-divider space-y-3 border-t bg-(--surface-panel-base) p-3 text-xs lg:border-t-0 lg:border-l"
						>
							{liveMicrostructure.isActive && activeMicroItem && (
								<div data-testid="chart-rail-dom-orderbook">
									<OrderBookDepthLadder
										buyLevels={activeMicroItem.buy_levels ?? []}
										sellLevels={activeMicroItem.sell_levels ?? []}
										spreadBps={activeMicroItem.spread_bps}
										obi5={activeMicroItem.obi_5}
										sameSideDepth5Cny={activeMicroItem.same_side_depth_5_cny}
										orderToDepthRatio={activeMicroItem.order_to_depth_ratio}
										warningReasons={activeMicroItem.warning_reasons}
										compact
									/>
								</div>
							)}

							{dualContext &&
								(activeObjectMode === "tomorrow_candidate" ? (
									<>
										<div className="space-y-1 border-b border-(--border-subtle) pb-2">
											<div className="flex flex-wrap items-center justify-between gap-1.5">
												<span className="text-sm font-semibold text-(--text-primary)">明日候选观察</span>
												<span className="rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1.5 py-0.5 font-medium text-(--brand-accent-stamp-fg)">
													观察中 · 待今日收盘确认 · 最早明日开盘
												</span>
											</div>
											{dualContext.candidate_object && (
												<p className="font-data text-xs text-(--text-secondary)">
													{dualContext.candidate_object.screener_name ?? "观察候选"} · 排名{" "}
													{dualContext.candidate_object.prev_rank != null
														? `#${dualContext.candidate_object.prev_rank} → `
														: ""}
													{dualContext.candidate_object.rank != null ? `#${dualContext.candidate_object.rank}` : "—"} ·
													最早可执行 {dualContext.candidate_object.temporal_context.earliest_executable_date}
												</p>
											)}
										</div>

										<label className="grid gap-1 text-(--text-secondary)">
											盘面观察记录（落盘 SQLite，不干扰今日计划）
											<textarea
												data-testid="chart-observation-note-input"
												rows={3}
												placeholder="记录结构位、突破量能或明日开盘验证条件…"
												value={observationNote}
												onChange={(e) => setObservationNote(e.currentTarget.value)}
												className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2 text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
											/>
										</label>

										<Button
											type="button"
											size="sm"
											variant="default"
											data-testid="chart-save-observation-btn"
											disabled={saveObservationMutation.isPending || clockMode === "historical"}
											onClick={() => saveObservationMutation.mutate()}
											className="w-full"
										>
											{saveObservationMutation.isPending ? "保存中…" : "保存观察"}
										</Button>

										{observationFeedback && (
											<p role="status" className="text-xs text-(--text-secondary)">
												{observationFeedback}
											</p>
										)}

										{(observationsQuery.data?.length ?? 0) > 0 && (
											<div className="space-y-1.5 border-t border-(--border-subtle) pt-2">
												<p className="font-medium text-(--text-secondary)">
													已保存观察（{observationsQuery.data?.length ?? 0}）
												</p>
												<ul className="space-y-1.5">
													{(observationsQuery.data ?? []).map((obs) => (
														<li
															key={obs.observation_id}
															className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2 space-y-0.5"
														>
															<div className="font-data text-xs text-(--text-tertiary)">
																基准收盘 {obs.basis_close_date} · 最早 {obs.earliest_executable_date}
															</div>
															<p className="text-(--text-primary)">{obs.thesis}</p>
														</li>
													))}
												</ul>
											</div>
										)}
									</>
								) : (
									<>
										<div className="space-y-1 border-b border-(--border-subtle) pb-2">
											<div className="flex flex-wrap items-center justify-between gap-1.5">
												<span className="text-sm font-semibold text-(--text-primary)">今日已有计划</span>
												<span className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-strip) px-1.5 py-0.5 font-medium text-(--text-primary)">
													今日计划 · 依据昨日收盘
												</span>
											</div>
											{activeTodayPlanProgress && (
												<p className="font-data text-xs text-(--brand-accent)">
													{formatPlanProgressShort(activeTodayPlanProgress)}
												</p>
											)}
										</div>

										{activeTodayPlanProgress && (
											<ShareConservationScale
												plannedShares={activeTodayPlanProgress.planned_shares}
												bookedShares={activeTodayPlanProgress.booked_shares}
												confirmedPendingShares={activeTodayPlanProgress.confirmed_pending_shares}
											/>
										)}

										{activeTodayPlanMeta && (
											<dl className="grid grid-cols-2 gap-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2 font-data tabular-nums">
												<div>
													<dt className="text-(--text-tertiary)">计划入场价</dt>
													<dd className="text-(--text-primary)">¥{activeTodayPlanMeta.plan_price}</dd>
												</div>
												<div>
													<dt className="text-(--text-tertiary)">结构止损</dt>
													<dd className="text-(--text-primary)">
														{activeTodayPlanMeta.stop_price ? `¥${activeTodayPlanMeta.stop_price}` : "—"}
													</dd>
												</div>
												<div>
													<dt className="text-(--text-tertiary)">计划目标</dt>
													<dd className="text-(--text-primary)">
														{activeTodayPlanMeta.target_price ? `¥${activeTodayPlanMeta.target_price}` : "—"}
													</dd>
												</div>
												<div>
													<dt className="text-(--text-tertiary)">方向</dt>
													<dd className="text-(--text-primary)">
														{activeTodayPlanMeta.side === "sell" ? "卖出" : "买入"}
													</dd>
												</div>
											</dl>
										)}

										{router ? (
											<Link
												to="/portfolio/accounts"
												search={{
													tab: "manual",
													...(activeTodayPlanAccountId ? { account_id: activeTodayPlanAccountId } : {}),
													draft_instrument_id: numericInstrumentId,
													draft_ts_code: detail.data?.ticker ?? dualContext.ts_code,
													draft_name: detail.data?.name ?? dualContext.name,
													draft_side: activeTodayPlanMeta?.side ?? "buy",
													draft_price: activeTodayPlanMeta ? Number(activeTodayPlanMeta.plan_price) : undefined,
													draft_stop: activeTodayPlanMeta?.stop_price
														? Number(activeTodayPlanMeta.stop_price)
														: undefined,
													draft_target: activeTodayPlanMeta?.target_price
														? Number(activeTodayPlanMeta.target_price)
														: undefined,
													draft_quantity: activeTodayPlanProgress
														? activeTodayPlanProgress.remaining_shares || activeTodayPlanProgress.planned_shares
														: undefined,
												}}
												data-testid="chart-create-plan-draft-link"
												className="inline-flex w-full items-center justify-center rounded-(--radius-3) border border-(--brand-accent) bg-(--brand-accent-subtle) px-3 py-1.5 font-medium text-(--brand-accent-stamp-fg) hover:bg-(--interaction-selected-bg)"
											>
												建计划草稿（保护现有草稿）→
											</Link>
										) : (
											<a
												href={draftHref}
												data-testid="chart-create-plan-draft-link"
												className="inline-flex w-full items-center justify-center rounded-(--radius-3) border border-(--brand-accent) bg-(--brand-accent-subtle) px-3 py-1.5 font-medium text-(--brand-accent-stamp-fg) hover:bg-(--interaction-selected-bg)"
											>
												建计划草稿（保护现有草稿）→
											</a>
										)}
									</>
								))}

							{/* Right-docked Watchlist Quick-Switcher (标的速切 J/K) */}
							{watchlistItems.length > 0 && (
								<div
									data-testid="instrument-watchlist-quick-switcher"
									className="hairline-divider space-y-1.5 border-t pt-2.5"
								>
									<div className="flex items-center justify-between gap-2">
										<span className="font-semibold text-(--text-primary)">标的速切（J / K）</span>
										<span className="font-data text-(--text-tertiary)">{watchlistItems.length} 只自选</span>
									</div>
									<ul className="max-h-56 divide-y divide-(--border-subtle) overflow-y-auto rounded-(--radius-3) border border-(--border-subtle)">
										{watchlistItems.map((item) => {
											const active = item.instrument_id === numericInstrumentId;
											return (
												<li key={item.instrument_id}>
													{router ? (
														<Link
															to="/instruments/$id"
															params={{ id: String(item.instrument_id) }}
															search={{
																tab: "chart",
																...(anchoredEndDate ? { observeDate: anchoredEndDate } : {}),
															}}
															aria-current={active ? "page" : undefined}
															data-row-selected={active ? "true" : undefined}
															className={`flex items-center justify-between gap-2 px-2 py-1.5 text-xs transition-colors ${
																active
																	? "font-semibold text-(--text-primary)"
																	: "text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg)"
															}`}
														>
															<span className="truncate">{item.name}</span>
															<span className="shrink-0 font-data text-(--text-tertiary)">{item.ts_code}</span>
														</Link>
													) : (
														<a
															href={`/instruments/${item.instrument_id}?tab=chart`}
															aria-current={active ? "page" : undefined}
															data-row-selected={active ? "true" : undefined}
															className={`flex items-center justify-between gap-2 px-2 py-1.5 text-xs ${
																active ? "font-semibold text-(--text-primary)" : "text-(--text-secondary)"
															}`}
														>
															<span className="truncate">{item.name}</span>
															<span className="shrink-0 font-data text-(--text-tertiary)">{item.ts_code}</span>
														</a>
													)}
												</li>
											);
										})}
									</ul>
								</div>
							)}
						</aside>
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
