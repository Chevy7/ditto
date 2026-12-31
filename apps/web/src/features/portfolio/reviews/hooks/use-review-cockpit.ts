import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ExecutionAlphaLegId, ExecutionAlphaStepId } from "@/components/data";
import { useInstrumentLabels } from "@/entities/instrument";
import { useQueryClockStore } from "@/entities/query-clock";
import { shanghaiTodayIso } from "@/lib/format-market";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { manualAccountChoice } from "../../accounts/hooks/use-manual-account-choice";
import { manualAccountsQueryOptions, paperAccountsQueryOptions } from "../../accounts/queries/accounts-queries";
import {
	isoDateOffset,
	matchesReview,
	type ReviewPeriodPreset,
	type ReviewTabId,
	selectReplayTrade,
} from "../model/review-view-model";
import { reviewsQueries } from "../queries/reviews-queries";

export interface ReviewStrategyOption {
	readonly strategyId: string;
	readonly name: string;
	readonly archived?: boolean | undefined;
}

export interface ReviewInstrumentLabel {
	readonly tsCode: string;
	readonly name: string;
}

export interface UseReviewCockpitParams {
	readonly initialAccountId?: string | undefined;
	readonly initialAccountKind?: "manual" | "paper" | undefined;
	readonly initialStartDate?: string | undefined;
	readonly initialEndDate?: string | undefined;
	readonly initialExpandedPlanId?: string | undefined;
	readonly initialTab?: ReviewTabId | undefined;
	readonly onTabChange?: ((tab: ReviewTabId) => void) | undefined;
	readonly strategyOptions?: readonly ReviewStrategyOption[] | undefined;
	readonly instrumentLabelsById?: Readonly<Record<number, ReviewInstrumentLabel>> | undefined;
}

export function useReviewCockpit({
	initialAccountId,
	initialAccountKind,
	initialStartDate,
	initialEndDate,
	initialExpandedPlanId,
	initialTab = "attribution",
	onTabChange,
	strategyOptions: catalogStrategyOptions,
	instrumentLabelsById = {},
}: UseReviewCockpitParams) {
	const strategyCatalogReady = catalogStrategyOptions !== undefined;
	const strategyOptions = catalogStrategyOptions ?? [];
	const selectableStrategyOptions = strategyOptions.filter((opt) => !opt.archived);

	const clockMode = useQueryClockStore((s) => s.mode);
	const clockPhase = useQueryClockStore((s) => s.phase);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockLiveDate = useQueryClockStore((s) => s.liveDate);
	const isHistoricalReadOnly = clockMode === "historical";
	const anchorDate =
		clockMode === "historical" && clockAsOfDate ? clockAsOfDate : (clockLiveDate ?? shanghaiTodayIso());

	const [activeTab, setActiveTabState] = useState<ReviewTabId>(initialTab);
	useEffect(() => {
		setActiveTabState(initialTab);
	}, [initialTab]);
	const setActiveTab = useCallback(
		(next: ReviewTabId) => {
			setActiveTabState(next);
			onTabChange?.(next);
		},
		[onTabChange],
	);

	const [comparePaperAccountId, setComparePaperAccountId] = useState("");
	const [compareStrategyId, setCompareStrategyId] = useState("");
	const comparatorSelectable =
		compareStrategyId !== "" &&
		(!strategyCatalogReady || selectableStrategyOptions.some((opt) => opt.strategyId === compareStrategyId));
	const [benchmarkIndexCode, setBenchmarkIndexCode] = useState("");
	const [periodPreset, setPeriodPreset] = useState<ReviewPeriodPreset>(initialStartDate ? "custom" : "week");
	const [requestedStart, setStartDate] = useState(initialStartDate ?? isoDateOffset(anchorDate, -7));
	const [requestedEnd, setEndDate] = useState(initialEndDate ?? anchorDate);
	// Apply the historical ceiling before queries subscribe, including the first URL load
	// and the render before the clock-change effect synchronizes the date controls.
	const ceiling = isHistoricalReadOnly ? clockAsOfDate : null;
	const endDate = ceiling && requestedEnd > ceiling ? ceiling : requestedEnd;
	const startDate = ceiling && requestedStart > ceiling ? isoDateOffset(endDate || ceiling, -7) : requestedStart;
	const quotePhase = useQueryClockStore((s) => (s.mode === "historical" ? s.phase : s.livePhase));
	// The default ledger range may use the local date. A persisted replay needs a confirmed market clock.
	const clockReady = useQueryClockStore((s) => s.liveDate !== null && s.liveRefreshError === null);
	const quoteDate = isHistoricalReadOnly ? clockAsOfDate : clockLiveDate;
	const lastClose = quoteDate && quotePhase === "PRE_OPEN" ? isoDateOffset(quoteDate, -1) : quoteDate;
	const replayCutoff = clockReady && lastClose ? (endDate < lastClose ? endDate : lastClose) : null;
	const [selectedLegId, setSelectedLegId] = useState<ExecutionAlphaLegId | null>(null);
	const [activeWaterfallStepId, setActiveWaterfallStepId] = useState<ExecutionAlphaStepId>("model");
	const [selectedTradeId, setSelectedTradeId] = useState<string | null>(null);
	const [selectedTradeInitialPeriod, setSelectedTradeInitialPeriod] = useState<"daily" | "5m">("daily");
	const [selectedCalendarDate, setSelectedCalendarDate] = useState<string | null>(null);
	const [expandedPlanId, setExpandedPlanId] = useState<string | null>(initialExpandedPlanId ?? null);
	const [activeDisciplineTag, setActiveDisciplineTag] = useState<string | null>(null);
	const [lastReadTag, setLastReadTag] = useState<string | null>(null);
	const [lastReadTcaTradeId, setLastReadTcaTradeId] = useState<string | null>(null);
	const [markdownModalOpen, setMarkdownModalOpen] = useState(false);
	const tradeReplayReturnFocusRef = useRef<HTMLElement | SVGCircleElement | null>(null);
	const [calendarYm, setCalendarYm] = useState(() => {
		const [y, m] = endDate.split("-");
		return { year: Number(y) || 2026, month: Number(m) || 12 };
	});

	// Close trade replay drawer on Escape and restore exact focus
	useEffect(() => {
		if (!selectedTradeId) return;
		return attachGlobalShortcuts({
			onEscape: () => {
				setSelectedTradeId(null);
				setSelectedTradeInitialPeriod("daily");
				const target = tradeReplayReturnFocusRef.current;
				tradeReplayReturnFocusRef.current = null;
				if (target?.isConnected) target.focus({ preventScroll: true });
				return true;
			},
		});
	}, [selectedTradeId]);

	// React immediately to global QueryClock changes (including live cross-day rollover)
	const effectiveClockDate = clockMode === "historical" ? (clockAsOfDate ?? "") : (clockLiveDate ?? "");
	// A phase change cannot retain a previously selected fill. Keep the
	// independent review date range intact when only the phase changes.
	const priorPhase = useRef(clockPhase);
	useEffect(() => {
		if (priorPhase.current !== clockPhase && selectedTradeInitialPeriod === "5m") {
			setSelectedTradeId(null);
			setSelectedTradeInitialPeriod("daily");
			setLastReadTcaTradeId(null);
		}
		priorPhase.current = clockPhase;
	}, [clockPhase, selectedTradeInitialPeriod]);
	const prevClockSigRef = useRef(`${clockMode}|${effectiveClockDate}`);
	useEffect(() => {
		const prevSig = prevClockSigRef.current;
		const nextSig = `${clockMode}|${effectiveClockDate}`;
		if (nextSig === prevSig) return;
		prevClockSigRef.current = nextSig;
		// Initial liveDate hydration (live| -> live|D) must not clobber explicit URL dates.
		if (prevSig === "live|" && clockMode === "live") return;
		setSelectedLegId(null);
		setSelectedTradeId(null);
		setSelectedTradeInitialPeriod("daily");
		setSelectedCalendarDate(null);
		setExpandedPlanId(null);
		if (clockMode === "historical" && clockAsOfDate) {
			setEndDate(clockAsOfDate);
			setStartDate((prev) => (prev > clockAsOfDate ? isoDateOffset(clockAsOfDate, -7) : prev));
			const [y, m] = clockAsOfDate.split("-");
			setCalendarYm({ year: Number(y) || 2026, month: Number(m) || 12 });
		} else if (clockMode === "live" && clockLiveDate) {
			setEndDate(clockLiveDate);
			setStartDate(isoDateOffset(clockLiveDate, -7));
			const [y, m] = clockLiveDate.split("-");
			setCalendarYm({ year: Number(y) || 2026, month: Number(m) || 12 });
		}
	}, [clockAsOfDate, clockLiveDate, clockMode, effectiveClockDate]);

	const accountsQuery = useQuery(manualAccountsQueryOptions());
	const paperAccountsQuery = useQuery(paperAccountsQueryOptions());

	const allAccountOptions = useMemo(
		() => [
			...(accountsQuery.data ?? []).map((acc) => ({
				accountId: acc.account_id,
				accountName: acc.account_name,
				kind: "manual" as const,
			})),
			...(paperAccountsQuery.data ?? []).map((acc) => ({
				accountId: acc.account_id,
				accountName: acc.account_name,
				kind: "paper" as const,
			})),
		],
		[accountsQuery.data, paperAccountsQuery.data],
	);

	// Read the working account once. Reviewing another book must not retarget orders.
	const [account, setAccount] = useState(() => ({
		id: initialAccountId ?? (initialAccountKind === "paper" ? undefined : manualAccountChoice.getState()),
		kind: initialAccountKind ?? (initialAccountId ? undefined : ("manual" as const)),
	}));
	const directory = account.kind === "paper" ? paperAccountsQuery : accountsQuery;
	const sole = account.id === undefined && directory.data?.length === 1 ? directory.data[0]?.account_id : undefined;
	useEffect(() => {
		if (sole) setAccount((current) => ({ ...current, id: sole }));
	}, [sole]);
	const requestedId = account.id ?? sole;
	const selected = allAccountOptions.find(
		(item) => item.accountId === requestedId && (!account.kind || item.kind === account.kind),
	);
	const activeAccountKind = selected?.kind ?? account.kind ?? "manual";
	// An explicit Paper review is independent of the strategy binding directory.
	const explicitPaper = account.kind === "paper" && !paperAccountsQuery.isSuccess ? requestedId : undefined;
	const effectiveAccountId =
		activeAccountKind === "manual" && accountsQuery.isError ? "" : (selected?.accountId ?? explicitPaper ?? "");
	const failedDirectory = accountsQuery.isError
		? { name: "实盘", query: accountsQuery }
		: paperAccountsQuery.isError
			? { name: "模拟", query: paperAccountsQuery }
			: null;
	const accountPrompt =
		accountsQuery.isPending || paperAccountsQuery.isPending
			? "正在读取复盘账户…"
			: requestedId
				? "原复盘账户已不可用，请重新选择账户。"
				: allAccountOptions.length
					? "请选择复盘账户。"
					: null;
	const setAccountId = (id: string) => {
		setAccount({ id, kind: allAccountOptions.find((item) => item.accountId === id)?.kind });
	};

	const applyPreset = (preset: ReviewPeriodPreset) => {
		setPeriodPreset(preset);
		if (preset === "week") {
			setStartDate(isoDateOffset(anchorDate, -7));
			setEndDate(anchorDate);
		} else if (preset === "month") {
			setStartDate(isoDateOffset(anchorDate, -30));
			setEndDate(anchorDate);
		} else if (preset === "quarter") {
			setStartDate(isoDateOffset(anchorDate, -90));
			setEndDate(anchorDate);
		}
	};

	const cockpitQuery = useQuery(
		reviewsQueries.cockpit({
			accountId: effectiveAccountId,
			startDate,
			endDate,
			paperAccountId: comparePaperAccountId || undefined,
			strategyId: comparatorSelectable ? compareStrategyId : undefined,
			benchmarkIndexCode: benchmarkIndexCode || undefined,
			clockMode,
			clockAsOfDate,
		}),
	);

	const tradesQuery = useQuery(
		reviewsQueries.trades({
			accountId: effectiveAccountId,
			startDate,
			endDate,
			clockMode,
			clockAsOfDate,
		}),
	);

	const tagStatsQuery = useQuery(
		reviewsQueries.tagStats({
			accountId: effectiveAccountId,
			startDate,
			endDate,
			clockMode,
			clockAsOfDate,
		}),
	);

	const calendarQuery = useQuery(
		reviewsQueries.calendar({
			accountId: effectiveAccountId,
			year: calendarYm.year,
			month: calendarYm.month,
			clockMode,
			clockAsOfDate,
		}),
	);

	const intradayTcaQuery = useQuery(
		reviewsQueries.intradayTca({
			accountId: effectiveAccountId,
			startDate,
			endDate,
			phase: clockMode === "historical" ? clockPhase : "POST_CLOSE",
			asOfDate: clockMode === "historical" ? clockAsOfDate : null,
			clockMode,
		}),
	);

	const driftPaperAccountId = activeAccountKind === "paper" ? effectiveAccountId : comparePaperAccountId;
	const driftAccount = paperAccountsQuery.data?.find((acc) => acc.account_id === driftPaperAccountId);
	const driftBoundStrategyId = driftAccount?.bound_strategy_id || undefined;
	const driftStrategyId = [comparatorSelectable ? compareStrategyId : undefined, driftBoundStrategyId].find(
		(id) => id !== undefined && id !== "" && strategyOptions.some((opt) => opt.strategyId === id),
	);
	useEffect(() => {
		if (strategyCatalogReady && compareStrategyId && !comparatorSelectable) setCompareStrategyId("");
	}, [compareStrategyId, comparatorSelectable, strategyCatalogReady]);

	const liveBacktestDriftQuery = useQuery(
		reviewsQueries.liveBacktestDrift({
			paperAccountId: driftPaperAccountId,
			strategyId: driftStrategyId,
			startDate,
			endDate,
			clockMode,
			clockAsOfDate,
		}),
	);

	const scope = { accountId: effectiveAccountId, startDate, endDate };
	const liveBacktestDrift =
		liveBacktestDriftQuery.isSuccess &&
		liveBacktestDriftQuery.data.paper_account_id === driftPaperAccountId &&
		liveBacktestDriftQuery.data.strategy_id === driftStrategyId &&
		liveBacktestDriftQuery.data.start_date === startDate &&
		liveBacktestDriftQuery.data.end_date === endDate
			? liveBacktestDriftQuery.data
			: undefined;
	const cockpit =
		cockpitQuery.isSuccess &&
		matchesReview(cockpitQuery.data, scope) &&
		cockpitQuery.data.account_kind === activeAccountKind
			? cockpitQuery.data
			: undefined;
	useEffect(() => {
		if (!cockpit) setMarkdownModalOpen(false);
	}, [cockpit]);
	const planDeviations = cockpit?.plan_deviations ?? [];
	useEffect(() => {
		if (planDeviations.length === 0) return;
		const firstDeviation = planDeviations.find((p) => p.status === "confirmed_deviation") ?? planDeviations[0];
		if (firstDeviation) {
			setExpandedPlanId((prev) =>
				prev && planDeviations.some((p) => p.plan_id === prev) ? prev : firstDeviation.plan_id,
			);
		}
	}, [planDeviations]);

	const tradeRecord = tradesQuery.isSuccess && matchesReview(tradesQuery.data, scope) ? tradesQuery.data : undefined;
	const tagRows =
		tagStatsQuery.isSuccess && matchesReview(tagStatsQuery.data, scope) ? tagStatsQuery.data.rows : undefined;
	const allTrades = tradeRecord?.trades ?? [];
	const tradeTagsById = useMemo<Readonly<Record<string, readonly string[]>>>(() => {
		const map: Record<string, readonly string[]> = {};
		for (const tr of allTrades) map[tr.trade_id] = tr.tags;
		return map;
	}, [allTrades]);

	const filteredTrades = useMemo(() => {
		if (!selectedLegId || !cockpit) return allTrades;
		const leg = cockpit.alpha_waterfall?.legs.find((l) => l.leg_id === selectedLegId);
		if (!leg) return allTrades;
		if (leg.linked_trade_ids.length === 0) return [];
		const idSet = new Set(leg.linked_trade_ids);
		return allTrades.filter((t) => idSet.has(t.trade_id));
	}, [allTrades, cockpit, selectedLegId]);

	// The server echoes the requested period, and separately the daily cutoff (D−1 before open).
	const intradayTca =
		intradayTcaQuery.isSuccess &&
		matchesReview(intradayTcaQuery.data, scope) &&
		(intradayTcaQuery.data.as_of_date ?? null) === (isHistoricalReadOnly ? lastClose : null) &&
		(intradayTcaQuery.data.trades?.every(
			(row) =>
				row.trade_date >= startDate &&
				row.trade_date <= endDate &&
				(!isHistoricalReadOnly || (lastClose !== null && row.trade_date <= lastClose)),
		) ??
			intradayTcaQuery.data.total_trades === 0)
			? intradayTcaQuery.data
			: undefined;
	const { activeTrade, activeTradeTca } = selectReplayTrade({
		id: selectedTradeId,
		period: selectedTradeInitialPeriod,
		trades: allTrades,
		fills: intradayTca?.trades,
		historical: isHistoricalReadOnly,
	});

	const activeOverlayBundle = useMemo(() => {
		if (!activeTrade || !tradeRecord || (isHistoricalReadOnly && selectedTradeInitialPeriod === "5m")) return null;
		return tradeRecord.overlays_by_instrument.find((b) => b.instrument_id === activeTrade.instrument_id) ?? null;
	}, [activeTrade, tradeRecord, isHistoricalReadOnly, selectedTradeInitialPeriod]);

	const localLabels = useMemo(() => {
		const map = new Map<number, ReviewInstrumentLabel>();
		for (const [idStr, info] of Object.entries(instrumentLabelsById)) {
			const id = Number(idStr);
			if (Number.isFinite(id)) map.set(id, info);
		}
		for (const item of cockpit?.top_contributors ?? []) {
			if (item.ticker?.trim() && item.name?.trim())
				map.set(item.instrument_id, { tsCode: item.ticker, name: item.name });
		}
		for (const trade of allTrades) {
			if (trade.ticker?.trim() && trade.name?.trim())
				map.set(trade.instrument_id, { tsCode: trade.ticker, name: trade.name });
		}
		return map;
	}, [allTrades, cockpit?.top_contributors, instrumentLabelsById]);

	// Only the plan list needs a lookup. Dates/account ids do not change the master label.
	const catalogLabels = useInstrumentLabels(
		planDeviations
			.filter((plan) => (!plan.instrument_name?.trim() || !plan.ticker?.trim()) && !localLabels.has(plan.instrument_id))
			.map((plan) => plan.instrument_id),
	);
	const instrumentLabelMap = useMemo(() => {
		if (!catalogLabels.size) return localLabels;
		const labels = new Map(localLabels);
		for (const [id, label] of catalogLabels) labels.set(id, { tsCode: label.ticker, name: label.name });
		return labels;
	}, [localLabels, catalogLabels]);

	const monthKey = `${calendarYm.year}-${String(calendarYm.month).padStart(2, "0")}`;
	const calendarDays =
		calendarQuery.isSuccess &&
		calendarQuery.data.account_id === effectiveAccountId &&
		calendarQuery.data.year === calendarYm.year &&
		calendarQuery.data.month === calendarYm.month &&
		calendarQuery.data.days.every((day) => day.trade_date.startsWith(`${monthKey}-`))
			? calendarQuery.data.days.filter((day) => !ceiling || day.trade_date <= ceiling)
			: undefined;
	const selectedDayCell = calendarDays?.find((day) => day.trade_date === selectedCalendarDate) ?? null;
	const selectedDayTrades = useMemo(
		() =>
			selectedCalendarDate
				? allTrades.filter((t) => t.entry_date === selectedCalendarDate || t.exit_date === selectedCalendarDate)
				: [],
		[allTrades, selectedCalendarDate],
	);

	return {
		replayCutoff,
		strategyCatalogReady,
		selectableStrategyOptions,
		isHistoricalReadOnly,
		clockAsOfDate,
		activeTab,
		setActiveTab,
		allAccountOptions,
		activeDirectory: activeAccountKind === "paper" ? paperAccountsQuery : accountsQuery,
		failedDirectory,
		accountPrompt,
		paperAccountOptions: paperAccountsQuery.data ?? [],
		paperAccountsQuery,
		effectiveAccountId,
		setAccountId,
		activeAccountKind,
		comparePaperAccountId,
		setComparePaperAccountId,
		compareStrategyId,
		setCompareStrategyId,
		benchmarkIndexCode,
		setBenchmarkIndexCode,
		periodPreset,
		setPeriodPreset,
		applyPreset,
		startDate,
		setStartDate: (raw: string) => {
			setPeriodPreset("custom");
			setStartDate(isHistoricalReadOnly && clockAsOfDate && raw > clockAsOfDate ? clockAsOfDate : raw);
		},
		endDate,
		setEndDate: (raw: string) => {
			setPeriodPreset("custom");
			setEndDate(isHistoricalReadOnly && clockAsOfDate && raw > clockAsOfDate ? clockAsOfDate : raw);
		},
		cockpit,
		cockpitQuery,
		tradesQuery,
		tradeRecord,
		tagStatsQuery,
		tagRows,
		calendarQuery,
		calendarDays,
		intradayTcaQuery,
		intradayTca,
		liveBacktestDriftQuery,
		liveBacktestDrift,
		driftPaperAccountId,
		driftAccount,
		driftBoundStrategyId,
		driftStrategyId,
		planDeviations,
		allTrades,
		filteredTrades,
		tradeTagsById,
		selectedLegId,
		setSelectedLegId,
		activeWaterfallStepId,
		setActiveWaterfallStepId,
		selectedTradeId,
		setSelectedTradeId,
		selectedTradeInitialPeriod,
		setSelectedTradeInitialPeriod,
		activeTrade,
		activeTradeExecutedAt: activeTradeTca?.executed_at ?? null,
		activeTradeReferencePrice:
			activeTradeTca?.day_vwap ?? activeTradeTca?.open_price ?? activeTradeTca?.prev_close ?? null,
		activeOverlayBundle,
		tradeReplayReturnFocusRef,
		calendarYm,
		setCalendarYm,
		selectedCalendarDate:
			selectedCalendarDate?.startsWith(`${monthKey}-`) && (!ceiling || selectedCalendarDate <= ceiling)
				? selectedCalendarDate
				: null,
		setSelectedCalendarDate,
		selectedDayCell,
		selectedDayTrades,
		expandedPlanId,
		setExpandedPlanId,
		activeDisciplineTag,
		setActiveDisciplineTag,
		lastReadTag,
		setLastReadTag,
		lastReadTcaTradeId,
		setLastReadTcaTradeId,
		markdownModalOpen,
		setMarkdownModalOpen,
		instrumentLabelMap,
	};
}
