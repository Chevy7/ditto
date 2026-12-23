import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ExecutionAlphaLegId, ExecutionAlphaStepId } from "@/components/data";
import { useQueryClockStore } from "@/entities/query-clock";
import { shanghaiTodayIso } from "@/lib/format-market";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { fetchManualAccounts } from "../api/manual-accounts";
import { fetchPaperAccounts } from "../api/paper-accounts";
import { tradingKeys } from "../api/query-keys";
import {
	fetchLiveBacktestDrift,
	fetchReviewCalendar,
	fetchReviewCockpit,
	fetchReviewIntradayTca,
	fetchReviewTagStats,
	fetchReviewTrades,
	reviewCockpitKeys,
	type TradeReplayMetricsResponse,
} from "../api/review-cockpit";
import { isoDateOffset, type ReviewPeriodPreset, type ReviewTabId } from "../model/review-view-model";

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

	const [accountId, setAccountId] = useState(initialAccountId ?? "");
	const [comparePaperAccountId, setComparePaperAccountId] = useState("");
	const [compareStrategyId, setCompareStrategyId] = useState("");
	const comparatorSelectable =
		compareStrategyId !== "" &&
		(!strategyCatalogReady || selectableStrategyOptions.some((opt) => opt.strategyId === compareStrategyId));
	const [benchmarkIndexCode, setBenchmarkIndexCode] = useState("");
	const [periodPreset, setPeriodPreset] = useState<ReviewPeriodPreset>(initialStartDate ? "custom" : "week");
	const [startDate, setStartDate] = useState(initialStartDate ?? isoDateOffset(anchorDate, -7));
	const [endDate, setEndDate] = useState(initialEndDate ?? anchorDate);
	const [selectedLegId, setSelectedLegId] = useState<ExecutionAlphaLegId | null>(null);
	const [activeWaterfallStepId, setActiveWaterfallStepId] = useState<ExecutionAlphaStepId>("model");
	const [selectedTradeId, setSelectedTradeId] = useState<string | null>(null);
	const [selectedTradeInitialPeriod, setSelectedTradeInitialPeriod] = useState<"daily" | "5m">("daily");
	const [selectedCalendarDate, setSelectedCalendarDate] = useState<string | null>(null);
	const [expandedPlanId, setExpandedPlanId] = useState<string | null>(initialExpandedPlanId ?? null);
	const [activeDisciplineTag, setActiveDisciplineTag] = useState<string | null>(null);
	const [lastReadTag, setLastReadTag] = useState<string | null>(null);
	const [lastReadTcaTradeId, setLastReadTcaTradeId] = useState<string | null>(null);
	const [blindReplayOpen, setBlindReplayOpen] = useState(false);
	const [markdownModalOpen, setMarkdownModalOpen] = useState(false);
	const tradeReplayReturnFocusRef = useRef<HTMLElement | null>(null);
	const [calendarYm, setCalendarYm] = useState(() => {
		const [y, m] = (initialEndDate ?? anchorDate).split("-");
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

	const accountsQuery = useQuery({
		queryKey: tradingKeys.manualAccounts(),
		queryFn: fetchManualAccounts,
	});
	const paperAccountsQuery = useQuery({
		queryKey: tradingKeys.paperAccounts(),
		queryFn: fetchPaperAccounts,
	});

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

	const effectiveAccountId =
		accountId ||
		(initialAccountKind === "paper" ? paperAccountsQuery.data?.[0]?.account_id : accountsQuery.data?.[0]?.account_id) ||
		allAccountOptions[0]?.accountId ||
		"";

	const activeAccountKind: "manual" | "paper" =
		allAccountOptions.find((item) => item.accountId === effectiveAccountId)?.kind ?? initialAccountKind ?? "manual";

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

	const cockpitQuery = useQuery({
		queryKey: [
			...reviewCockpitKeys.cockpit({
				accountId: effectiveAccountId,
				startDate,
				endDate,
				paperAccountId: comparePaperAccountId || undefined,
				strategyId: comparatorSelectable ? compareStrategyId : undefined,
				benchmarkIndexCode: benchmarkIndexCode || undefined,
			}),
			clockMode,
			clockAsOfDate ?? "",
		] as const,
		queryFn: () =>
			fetchReviewCockpit({
				accountId: effectiveAccountId,
				startDate,
				endDate,
				paperAccountId: comparePaperAccountId || undefined,
				strategyId: comparatorSelectable ? compareStrategyId : undefined,
				benchmarkIndexCode: benchmarkIndexCode || undefined,
			}),
		enabled: Boolean(effectiveAccountId && startDate && endDate),
	});

	const tradesQuery = useQuery({
		queryKey: [
			...reviewCockpitKeys.trades({ accountId: effectiveAccountId, startDate, endDate }),
			clockMode,
			clockAsOfDate ?? "",
		] as const,
		queryFn: () => fetchReviewTrades({ accountId: effectiveAccountId, startDate, endDate, includeOverlays: true }),
		enabled: Boolean(effectiveAccountId && startDate && endDate),
	});

	const tagStatsQuery = useQuery({
		queryKey: [
			...reviewCockpitKeys.tagStats({ accountId: effectiveAccountId, startDate, endDate }),
			clockMode,
			clockAsOfDate ?? "",
		] as const,
		queryFn: () => fetchReviewTagStats({ accountId: effectiveAccountId, startDate, endDate }),
		enabled: Boolean(effectiveAccountId && startDate && endDate),
	});

	const calendarQuery = useQuery({
		queryKey: [
			...reviewCockpitKeys.calendar({
				accountId: effectiveAccountId,
				year: calendarYm.year,
				month: calendarYm.month,
			}),
			clockMode,
			clockAsOfDate ?? "",
		] as const,
		queryFn: () =>
			fetchReviewCalendar({
				accountId: effectiveAccountId,
				year: calendarYm.year,
				month: calendarYm.month,
			}),
		enabled: Boolean(effectiveAccountId),
	});

	const intradayTcaQuery = useQuery({
		queryKey: [
			...reviewCockpitKeys.intradayTca({
				accountId: effectiveAccountId,
				startDate,
				endDate,
				asOfDate: clockMode === "historical" ? clockAsOfDate : null,
			}),
			clockMode,
		] as const,
		queryFn: ({ signal }) =>
			fetchReviewIntradayTca(
				{
					accountId: effectiveAccountId,
					startDate,
					endDate,
					asOfDate: clockMode === "historical" ? clockAsOfDate : null,
				},
				signal,
			),
		enabled: Boolean(effectiveAccountId && startDate && endDate),
		retry: false,
	});

	const driftPaperAccountId = activeAccountKind === "paper" ? effectiveAccountId : comparePaperAccountId;
	const driftAccount = paperAccountsQuery.data?.find((acc) => acc.account_id === driftPaperAccountId);
	const driftBoundStrategyId = driftAccount?.bound_strategy_id || undefined;
	const driftStrategyId = [comparatorSelectable ? compareStrategyId : undefined, driftBoundStrategyId].find(
		(id) => id !== undefined && id !== "" && strategyOptions.some((opt) => opt.strategyId === id),
	);
	useEffect(() => {
		if (strategyCatalogReady && compareStrategyId && !comparatorSelectable) setCompareStrategyId("");
	}, [compareStrategyId, comparatorSelectable, strategyCatalogReady]);

	const liveBacktestDriftQuery = useQuery({
		queryKey: [
			...reviewCockpitKeys.liveBacktestDrift({
				paperAccountId: driftPaperAccountId,
				strategyId: driftStrategyId,
				startDate,
				endDate,
			}),
			clockMode,
			clockAsOfDate ?? "",
		] as const,
		queryFn: ({ signal }) =>
			fetchLiveBacktestDrift(
				{
					paperAccountId: driftPaperAccountId,
					strategyId: driftStrategyId,
					startDate,
					endDate,
				},
				signal,
			),
		enabled: Boolean(driftPaperAccountId && driftStrategyId && startDate && endDate),
		retry: false,
	});

	const planDeviations = cockpitQuery.data?.plan_deviations ?? [];
	useEffect(() => {
		if (planDeviations.length === 0) return;
		const firstDeviation = planDeviations.find((p) => p.status === "confirmed_deviation") ?? planDeviations[0];
		if (firstDeviation) {
			setExpandedPlanId((prev) =>
				prev && planDeviations.some((p) => p.plan_id === prev) ? prev : firstDeviation.plan_id,
			);
		}
	}, [planDeviations]);

	const allTrades = tradesQuery.data?.trades ?? [];
	const tradeTagsById = useMemo<Readonly<Record<string, readonly string[]>>>(() => {
		const map: Record<string, readonly string[]> = {};
		for (const tr of allTrades) map[tr.trade_id] = tr.tags;
		return map;
	}, [allTrades]);

	const filteredTrades = useMemo(() => {
		if (!selectedLegId || !cockpitQuery.data) return allTrades;
		const leg = cockpitQuery.data.alpha_waterfall?.legs.find((l) => l.leg_id === selectedLegId);
		if (!leg) return allTrades;
		if (leg.linked_trade_ids.length === 0) return [];
		const idSet = new Set(leg.linked_trade_ids);
		return allTrades.filter((t) => idSet.has(t.trade_id));
	}, [allTrades, cockpitQuery.data, selectedLegId]);

	const tcaTradeById = useMemo(() => {
		const map = new Map<string, NonNullable<NonNullable<typeof intradayTcaQuery.data>["trades"]>[number]>();
		for (const item of intradayTcaQuery.data?.trades ?? []) map.set(item.trade_id, item);
		return map;
	}, [intradayTcaQuery.data?.trades]);

	const activeTrade = useMemo<TradeReplayMetricsResponse | null>(() => {
		if (!selectedTradeId) return null;
		const matched = allTrades.find((t) => t.trade_id === selectedTradeId);
		if (matched) return matched;
		const tcaRow = tcaTradeById.get(selectedTradeId);
		if (!tcaRow) return null;
		return {
			trade_id: tcaRow.trade_id,
			instrument_id: tcaRow.instrument_id,
			ticker: tcaRow.ticker,
			name: tcaRow.name,
			entry_date: tcaRow.trade_date,
			exit_date: tcaRow.trade_date,
			entry_price: tcaRow.fill_price,
			exit_price: tcaRow.day_vwap ?? tcaRow.fill_price,
			quantity: tcaRow.quantity,
			net_pnl: tcaRow.net_excess_cny ?? 0,
			return_rate: tcaRow.timing_vs_vwap_bps != null ? tcaRow.timing_vs_vwap_bps / 10_000 : 0,
			mae_rate: tcaRow.t0_lockin_mae_rate ?? 0,
			mae_price: tcaRow.fill_price,
			mae_r: tcaRow.t0_lockin_mae_r ?? null,
			mfe_rate: tcaRow.t0_lockin_mfe_rate ?? 0,
			mfe_price: tcaRow.fill_price,
			mfe_r: tcaRow.t0_lockin_mfe_r ?? null,
			planned_stop: null,
			planned_target: null,
			risk_1r: null,
			realized_r: null,
			signal_id: null,
			attachment_refs: [],
			is_closed: true,
			tags: [],
		};
	}, [allTrades, selectedTradeId, tcaTradeById]);

	const activeTradeTca = useMemo(() => {
		if (!activeTrade) return null;
		const byId = tcaTradeById.get(activeTrade.trade_id);
		if (byId) return byId;
		return (
			(intradayTcaQuery.data?.trades ?? []).find(
				(item) => item.instrument_id === activeTrade.instrument_id && item.trade_date === activeTrade.entry_date,
			) ?? null
		);
	}, [activeTrade, intradayTcaQuery.data?.trades, tcaTradeById]);

	const activeOverlayBundle = useMemo(() => {
		if (!activeTrade || !tradesQuery.data) return null;
		return tradesQuery.data.overlays_by_instrument.find((b) => b.instrument_id === activeTrade.instrument_id) ?? null;
	}, [activeTrade, tradesQuery.data]);

	const instrumentLabelMap = useMemo(() => {
		const map = new Map<number, ReviewInstrumentLabel>();
		for (const [idStr, info] of Object.entries(instrumentLabelsById)) {
			const id = Number(idStr);
			if (Number.isFinite(id)) map.set(id, info);
		}
		for (const item of cockpitQuery.data?.top_contributors ?? []) {
			if (item.ticker || item.name) map.set(item.instrument_id, { tsCode: item.ticker, name: item.name });
		}
		for (const trade of allTrades) {
			if (trade.ticker || trade.name) map.set(trade.instrument_id, { tsCode: trade.ticker, name: trade.name });
		}
		return map;
	}, [allTrades, cockpitQuery.data?.top_contributors, instrumentLabelsById]);

	const selectedDayCell = useMemo(
		() =>
			selectedCalendarDate
				? (calendarQuery.data?.days.find((d) => d.trade_date === selectedCalendarDate) ?? null)
				: null,
		[calendarQuery.data?.days, selectedCalendarDate],
	);
	const selectedDayTrades = useMemo(
		() =>
			selectedCalendarDate
				? allTrades.filter((t) => t.entry_date === selectedCalendarDate || t.exit_date === selectedCalendarDate)
				: [],
		[allTrades, selectedCalendarDate],
	);

	return {
		strategyCatalogReady,
		selectableStrategyOptions,
		isHistoricalReadOnly,
		clockAsOfDate,
		activeTab,
		setActiveTab,
		allAccountOptions,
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
		cockpitQuery,
		tradesQuery,
		tagStatsQuery,
		calendarQuery,
		intradayTcaQuery,
		liveBacktestDriftQuery,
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
		selectedCalendarDate,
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
		blindReplayOpen,
		setBlindReplayOpen,
		markdownModalOpen,
		setMarkdownModalOpen,
		instrumentLabelMap,
	};
}
