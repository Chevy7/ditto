import { hashKey, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { readFailure } from "@/api/operation-result";
import { DataLineageCapsule, LiveMarketPulseBar } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { AlertRibbon, WorkspaceSplitLayout } from "@/components/layout";
import { Button } from "@/components/ui/button";
import { DittoIcon } from "@/components/ui/ditto-icon";
import {
	bookManualCorporateAction,
	formatPlanProgressShort,
	indexSignalPlans,
	needsSignalReview,
	refreshManualAccount,
	type SignalQueueHealth,
	signalPackageQuery,
	useSignalPlansProgress,
} from "@/entities/account";
import { instrumentCaption, useInstrumentLabels, useLiveQuotes, useTodayLivePulse } from "@/entities/instrument";
import { useQueryClockStore } from "@/entities/query-clock";
import { useNavigationTrailStore } from "@/features/navigation";
import { useUIPreferences } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { ActionDiagnostic, ErrorState } from "@/lib/error-boundary";
import { formatSignedPct, pctDirectionClass } from "@/lib/format-market";
import { instrumentFallbackLabels } from "@/lib/instrument-label";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import type { RecentResearchSnapshot } from "@/lib/recent-research";
import {
	adaptTodayPreOpenCheck,
	type HomeAccountOption,
	resolveHomeAccountSelection,
	runTodayPreOpenCheck,
	type TodayPendingCorporateActionViewModel,
	type TodayPreOpenCheckRequest,
} from "../api/today-summary";
import { useTodaySummary } from "../hooks";
import { buildSignalQueue } from "../model/today-signal-queue";
import { mapTodaySummaryToViewModel, type TodayHoldingSortMode } from "../model/today-view-model";
import { todayQueries } from "../queries/today-queries";
import { TodayAccountSection } from "./today-account-section";
import { TodayContinueRail } from "./today-continue-rail";
import { TodayHeroBand } from "./today-hero-band";
import { TodayMacroStrip } from "./today-macro-strip";

export interface TodayQuickChartTarget {
	readonly instrumentId: number;
	readonly ticker: string;
	readonly name: string;
	readonly observeDate?: string | null;
}

export interface TodayQuickChartSlotProps {
	readonly children: ReactNode;
	readonly open: boolean;
	readonly target: TodayQuickChartTarget | null;
	readonly onClose: () => void;
	readonly returnFocusEl?: HTMLElement | null;
}

export interface HomePageProps {
	readonly signalHealth?: SignalQueueHealth | undefined;
	readonly availableAccounts?: readonly HomeAccountOption[];
	readonly accountsDegraded?: boolean;
	readonly accountsLoading?: boolean;
	readonly readiness?: ReactNode;
	readonly accountRecovery?: ReactNode;
	readonly clockCheck?:
		| "pending"
		| { readonly error: unknown; readonly retry: () => void; readonly retrying: boolean }
		| undefined;
	readonly recentResearch?: RecentResearchSnapshot | null;
	readonly initialSortMode?: TodayHoldingSortMode;
	readonly onSortModeChange?: (mode: TodayHoldingSortMode) => void;
	readonly renderQuickChartSplit?: (props: TodayQuickChartSlotProps) => ReactNode;
}

function accountGap(loading: boolean, degraded: boolean, historical: boolean, accountsExist: boolean) {
	if (loading) return { label: "核对账户中", action: null };
	if (historical) return { label: "历史时点无账户估值", action: null };
	if (degraded) return { label: "账户清单待核", action: "check" as const };
	if (accountsExist) return { label: "账户估值待核", action: "check" as const };
	return { label: "待建账", action: "create" as const };
}

export function HomePage({
	signalHealth,
	availableAccounts = [],
	accountsDegraded = false,
	accountsLoading = false,
	readiness,
	clockCheck,
	accountRecovery,
	recentResearch,
	initialSortMode = "risk",
	onSortModeChange,
	renderQuickChartSplit,
}: HomePageProps) {
	const defaultHomeAccount = useUIPreferences((state) => state.defaultHomeAccount);
	// An incomplete catalog cannot prove the saved account is gone.
	const resolvedAccounts = useMemo(
		() =>
			accountsDegraded
				? availableAccounts.filter((a) => a.accountId === defaultHomeAccount || a.kind === defaultHomeAccount)
				: availableAccounts,
		[accountsDegraded, availableAccounts, defaultHomeAccount],
	);
	const accountSelection = useMemo(
		() => resolveHomeAccountSelection(defaultHomeAccount, resolvedAccounts),
		[resolvedAccounts, defaultHomeAccount],
	);
	const { summaryQuery, watchlistQuery } = useTodaySummary(
		defaultHomeAccount,
		resolvedAccounts,
		!accountsLoading && !clockCheck,
	);
	const alertsVerified =
		!clockCheck && summaryQuery.isSuccess && summaryQuery.data.data_available && watchlistQuery.isSuccess;
	const summaryWritable = !clockCheck && summaryQuery.isSuccess && !accountsDegraded && !accountsLoading;
	const clockMode = useQueryClockStore((state) => state.mode);
	const clockAsOfDate = useQueryClockStore((state) => state.asOfDate);
	const livePulse = useTodayLivePulse({ clockMode, asOfDate: clockAsOfDate });
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const [bookingActionId, setBookingActionId] = useState<string | null>(null);
	const [bookingErrorText, setBookingErrorText] = useState<string | null>(null);
	const bookPendingActionMutation = useMutation({
		networkMode: "always",
		retry: false,
		mutationFn: async (item: TodayPendingCorporateActionViewModel) => {
			setBookingActionId(item.actionId);
			setBookingErrorText(null);
			await bookManualCorporateAction(item);
			return item.accountId;
		},
		onSuccess: (accountId) => refreshManualAccount(queryClient, accountId),
		onError: (err) => {
			setBookingErrorText(describeApiError(err));
		},
		onSettled: () => {
			setBookingActionId(null);
		},
	});

	const [sortMode, setSortMode] = useState<TodayHoldingSortMode>(initialSortMode);
	const [reconcileOpen, setReconcileOpen] = useState(false);
	const [activeInstrumentId, setActiveInstrumentId] = useState<number | null>(null);
	const [quickChartOpen, setQuickChartOpen] = useState(false);
	const [quickChartTarget, setQuickChartTarget] = useState<TodayQuickChartTarget | null>(null);
	const returnFocusRef = useRef<HTMLElement | null>(null);

	useEffect(() => {
		setSortMode(initialSortMode);
	}, [initialSortMode]);

	const handleSortChange = useCallback(
		(next: TodayHoldingSortMode) => {
			setSortMode(next);
			onSortModeChange?.(next);
		},
		[onSortModeChange],
	);

	const rememberQueue = (entry: string) =>
		useNavigationTrailStore.getState().pushFrame({
			route: "/",
			destination: "/portfolio/signals",
			label: "今日驾驶舱",
			selectionKey: entry,
			focusSelector: `[data-testid="${entry}"]`,
		});
	const openInstrumentFullScreen = useCallback(
		(instrumentId: number, observeDate?: string | null) => {
			useNavigationTrailStore.getState().pushFrame({
				route: "/",
				label: "今日驾驶舱",
				selectionKey: String(instrumentId),
				focusSelector: `[data-trail-selection-key="today-instrument-${instrumentId}"]`,
			});
			void navigate({
				to: "/instruments/$id",
				params: { id: String(instrumentId) },
				search: {
					tab: "chart",
					...(observeDate ? { observeDate } : {}),
				},
			});
		},
		[navigate],
	);

	const summary = useMemo(() => {
		if (!summaryQuery.data || alertsVerified) return summaryQuery.data;
		return { ...summaryQuery.data, watchlist_alerts: [] };
	}, [summaryQuery.data, alertsVerified]);
	const missingNames = useMemo(
		() => (summary?.account_pnl?.contributions ?? []).filter((c) => !c.name || !c.ticker).map((c) => c.instrument_id),
		[summary],
	);
	const master = useInstrumentLabels(missingNames);
	const vm = useMemo(() => {
		if (!summary) return null;
		if (!missingNames.length || !summary.account_pnl?.contributions) return mapTodaySummaryToViewModel(summary);
		return mapTodaySummaryToViewModel({
			...summary,
			account_pnl: {
				...summary.account_pnl,
				contributions: summary.account_pnl.contributions.map((c) => {
					const label = master.get(c.instrument_id);
					return { ...c, name: c.name || label?.name || "名称待解析", ticker: c.ticker || label?.ticker || null };
				}),
			},
		});
	}, [summary, missingNames, master]);

	const holdingInstrumentIds = useMemo(
		() => (vm?.accountPnl?.contributions ?? []).map((item) => item.instrumentId),
		[vm?.accountPnl?.contributions],
	);
	const liveQuotes = useLiveQuotes({
		instrumentIds: holdingInstrumentIds,
		clockMode,
		asOfDate: clockAsOfDate,
	});
	const accountNotice = clockCheck
		? { label: "业务时钟待核", action: null }
		: summaryQuery.isError
			? { label: "账户估值待核", action: null }
			: vm?.accountPnl && !accountsLoading && !accountsDegraded
				? null
				: accountGap(
						accountsLoading,
						accountsDegraded,
						clockMode === "historical",
						availableAccounts.length > 0 || Boolean(vm?.pendingCorporateActions.length),
					);
	const queueAccount = !accountNotice && vm?.accountPnl?.accountKind === "manual" ? vm.accountPnl.accountId : "";
	// Resolve today's queue against the active business clock. The market summary
	// can reflect an older close even while the ledger has newer events.
	const queueDate = useQueryClockStore(
		(state) => (state.mode === "historical" ? state.asOfDate : state.liveDate) ?? "",
	);
	const phase = useQueryClockStore((state) => (state.mode === "historical" ? state.phase : state.livePhase));
	const packages = useQuery(
		signalPackageQuery({
			signalDate: queueAccount ? queueDate : "",
			clockMode,
			clockAsOfDate: queueDate,
			phase,
			manualAccountId: queueAccount,
			isLatestVisible: true,
		}),
	);
	const packageDate = packages.data?.has_package || packages.data?.signals.length ? packages.data.signal_date : null;
	const signalPlansProgress = useSignalPlansProgress({
		accountId: queueAccount,
		isReopening: true,
		valuation: { asOfDate: queueDate, phase, historical: clockMode === "historical" },
		enabled: !!queueAccount && !!queueDate,
	});
	const plans = signalPlansProgress.query;
	const progressReady =
		plans.isSuccess && plans.fetchStatus === "idle" && packages.isSuccess && packages.fetchStatus === "idle";
	const planHoldings = useMemo(
		() => new Map(vm?.accountPnl?.contributions.map((c) => [c.instrumentId, c])),
		[vm?.accountPnl],
	);
	const absentIds = useMemo(
		() => signalPlansProgress.plans.filter((p) => !planHoldings.has(p.instrument_id)).map((p) => p.instrument_id),
		[planHoldings, signalPlansProgress.plans],
	);
	const otherNames = useInstrumentLabels(absentIds);
	const links = useMemo(
		() => indexSignalPlans(packages.data?.signals ?? [], signalPlansProgress.plans),
		[packages.data?.signals, signalPlansProgress.plans],
	);
	const queue = buildSignalQueue({
		accountNotice: accountNotice?.label,
		paper: !accountNotice && vm?.accountPnl?.accountKind === "paper",
		accountId: queueAccount,
		date: queueDate,
		phase,
		historical: clockMode === "historical",
		generation: packages.data?.lake_generation_id,
		active: packages.data?.signal_date === queueDate ? packages.data.active_strategy_count : undefined,
		health: signalHealth,
		packageDate,
		busy: packages.isPending || packages.fetchStatus !== "idle" || (!!packageDate && !progressReady),
		failed: packages.isError || (!!packageDate && plans.isError),
		total: packages.data?.signals.length ?? 0,
		pending: (packages.data?.signals ?? []).flatMap((row) => {
			const plan = links.bySignal.get(row.signal_id) ?? null;
			return needsSignalReview(row, plan)
				? [
						{
							signalId: row.signal_id,
							name: row.name || row.ticker,
							plan,
							intendedDate: row.intended_trade_date,
							suspended: row.is_suspended,
							confirmedPending: plan?.progress.confirmed_pending_shares ?? 0,
						},
					]
				: [];
		}),
	});
	const priorityDecision = accountNotice
		? null
		: vm?.priorityDecision?.ctaTo === "/system"
			? vm.priorityDecision
			: queue.search
				? {
						verdict: queue.label,
						subtitle: queue.description,
						ctaLabel: "核对信号",
						ctaTo: "/portfolio/signals" as const,
						tone: "warn" as const,
						instrumentId: undefined,
					}
				: vm?.priorityDecision;

	const studyDraftsQuery = useQuery(todayQueries.studyDrafts(clockMode !== "historical"));

	const alertInstrumentIds = useMemo(
		() => new Set((vm?.watchlistAlerts ?? []).map((a) => a.instrument_id)),
		[vm?.watchlistAlerts],
	);

	const navigableTargets = useMemo<readonly TodayQuickChartTarget[]>(() => {
		if (!vm) return [];
		const seen = new Set<number>();
		const list: TodayQuickChartTarget[] = [];
		for (const item of vm.accountPnl?.contributions ?? []) {
			if (seen.has(item.instrumentId)) continue;
			seen.add(item.instrumentId);
			const labels = instrumentFallbackLabels(item.instrumentId, item.tsCode);
			list.push({
				instrumentId: item.instrumentId,
				ticker: labels.tsCode,
				name: item.name,
				observeDate: vm.accountPnl?.asOf ?? vm.asOfDate ?? null,
			});
		}
		for (const alert of vm.watchlistAlerts) {
			if (seen.has(alert.instrument_id)) continue;
			seen.add(alert.instrument_id);
			list.push({
				instrumentId: alert.instrument_id,
				ticker: alert.ticker,
				name: alert.name,
				observeDate: alert.trade_date ?? vm.asOfDate ?? null,
			});
		}
		return list;
	}, [vm]);

	const openQuickChartFor = useCallback(
		(target: TodayQuickChartTarget, el: HTMLElement | null) => {
			returnFocusRef.current = el;
			setActiveInstrumentId(target.instrumentId);
			if (quickChartOpen && quickChartTarget?.instrumentId === target.instrumentId) {
				setQuickChartOpen(false);
				return;
			}
			setQuickChartTarget(target);
			setQuickChartOpen(true);
		},
		[quickChartOpen, quickChartTarget],
	);

	useEffect(() => {
		if (navigableTargets.length === 0) return;
		return attachGlobalShortcuts({
			onListKey: (key) => {
				if (key !== "j" && key !== "k" && key !== "space" && key !== "enter") return;
				const currentIdx = navigableTargets.findIndex((item) => item.instrumentId === activeInstrumentId);
				if (key === "j") {
					const nextIdx = currentIdx < 0 ? 0 : Math.min(navigableTargets.length - 1, currentIdx + 1);
					const next = navigableTargets[nextIdx];
					if (next) {
						setActiveInstrumentId(next.instrumentId);
						if (quickChartOpen) setQuickChartTarget(next);
					}
					return;
				}
				if (key === "k") {
					const prevIdx = currentIdx <= 0 ? 0 : currentIdx - 1;
					const prev = navigableTargets[prevIdx];
					if (prev) {
						setActiveInstrumentId(prev.instrumentId);
						if (quickChartOpen) setQuickChartTarget(prev);
					}
					return;
				}
				if (key === "space") {
					const current = navigableTargets[currentIdx >= 0 ? currentIdx : 0];
					if (current) {
						openQuickChartFor(current, document.activeElement as HTMLElement | null);
					}
					return;
				}
				if (key === "enter") {
					const current = navigableTargets[currentIdx >= 0 ? currentIdx : 0];
					if (current) {
						openInstrumentFullScreen(current.instrumentId, current.observeDate ?? null);
					}
				}
			},
		});
	}, [navigableTargets, activeInstrumentId, quickChartOpen, openQuickChartFor, openInstrumentFullScreen]);

	const csi300 = vm?.coreIndices.find((idx) => idx.name.includes("300") || idx.code.includes("000300"));
	const preOpenRequestItems = useMemo(() => {
		const byInstrument = new Map<
			number,
			{ readonly instrument_id: number; readonly side: "buy" | "sell"; readonly stop_loss_price?: number }
		>();
		for (const plan of signalPlansProgress.plans) {
			const stopNum = plan.stop_price != null ? Number(plan.stop_price) : Number.NaN;
			byInstrument.set(plan.instrument_id, {
				instrument_id: plan.instrument_id,
				side: plan.side === "sell" ? "sell" : "buy",
				...(Number.isFinite(stopNum) && stopNum > 0 ? { stop_loss_price: stopNum } : {}),
			});
		}
		for (const item of vm?.accountPnl?.contributions ?? []) {
			if (byInstrument.has(item.instrumentId)) continue;
			const matchedPlan = signalPlansProgress.byInstrumentId.get(item.instrumentId);
			const stopNum = matchedPlan?.stop_price != null ? Number(matchedPlan.stop_price) : Number.NaN;
			byInstrument.set(item.instrumentId, {
				instrument_id: item.instrumentId,
				side: "sell",
				...(Number.isFinite(stopNum) && stopNum > 0 ? { stop_loss_price: stopNum } : {}),
			});
		}
		for (const alert of vm?.watchlistAlerts ?? []) {
			if (byInstrument.has(alert.instrument_id)) continue;
			byInstrument.set(alert.instrument_id, {
				instrument_id: alert.instrument_id,
				side: "buy",
			});
		}
		return Array.from(byInstrument.values()).slice(0, 30);
	}, [
		signalPlansProgress.byInstrumentId,
		signalPlansProgress.plans,
		vm?.accountPnl?.contributions,
		vm?.watchlistAlerts,
	]);

	const firstStrategyId = vm?.activeStrategySignals[0]?.strategy_id;
	const preOpenRequest: TodayPreOpenCheckRequest | null =
		clockMode === "live" && queueDate && summaryWritable && alertsVerified
			? {
					as_of_date: queueDate,
					clock_mode: clockMode,
					...(vm?.accountPnl?.accountId ? { account_id: vm.accountPnl.accountId } : {}),
					...(firstStrategyId ? { strategy_id: firstStrategyId } : {}),
					items: preOpenRequestItems,
				}
			: null;
	// Detach the old observer on a clock, account or input change. Check the submitted
	// identity at render too, before React Query applies the new mutation key.
	const preOpenKey = preOpenRequest ? hashKey([defaultHomeAccount, phase, preOpenRequest]) : null;
	const todayPreOpenMutation = useMutation({
		mutationKey: ["today", "pre-open", preOpenKey],
		mutationFn: async ({ request }: { key: string; request: TodayPreOpenCheckRequest }) =>
			adaptTodayPreOpenCheck(await runTodayPreOpenCheck(request)),
	});
	const currentCheck = todayPreOpenMutation.variables?.key === preOpenKey ? todayPreOpenMutation : null;
	const todayPreOpenVm = currentCheck?.data;
	const todayPreOpenError = currentCheck?.error;

	const leftPane = (
		<div data-testid="today-canvas" className="day-sheet flex min-h-full flex-col bg-(--surface-panel-base)">
			<header className="flex items-center justify-between gap-3 border-b border-(--border-subtle) px-4 py-2">
				<div className="flex flex-wrap items-center gap-2.5">
					<h1 className="ditto-page-title font-semibold text-(--text-primary)">今日驾驶舱</h1>
					{vm?.asOfDate && (
						<span className="font-tabular text-xs text-(--text-tertiary)">
							{queueDate && !clockCheck ? `业务钟 ${queueDate} ${phase === "PRE_OPEN" ? "盘前" : "盘后"} · ` : null}
							摘要 {vm.asOfDate} {vm.phase === "PRE_OPEN" ? "盘前" : "盘后"}
						</span>
					)}
					<DataLineageCapsule summary={vm?.dataLineageSummary} testId="today-data-lineage-capsule" />
				</div>
				<div className="flex items-center gap-3 text-sm text-(--text-tertiary)">
					{vm?.accountPnl && clockMode !== "historical" && preOpenRequestItems.length > 0 && (
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="today-preopen-check-btn"
							disabled={!preOpenKey || currentCheck?.isPending}
							onClick={() => {
								if (preOpenKey && preOpenRequest)
									todayPreOpenMutation.mutate({ key: preOpenKey, request: preOpenRequest });
							}}
						>
							{currentCheck?.isPending ? "盘前复核中…" : "09:20 盘前复核"}
						</Button>
					)}
					<Link to="/portfolio/review" className="hover:text-(--text-primary) hover:underline">
						复盘与归因
					</Link>
					<Link to="/portfolio/risk" className="hover:text-(--text-primary) hover:underline">
						风险约束
					</Link>
				</div>
			</header>
			{accountRecovery}
			{watchlistQuery.isError && (
				<div className="flex flex-wrap items-center gap-2 p-3 text-xs">
					<span role="alert">自选清单{readFailure(watchlistQuery.error)}，暂不判断提醒数量。</span>
					<Button
						type="button"
						variant="outline"
						size="xs"
						disabled={watchlistQuery.isFetching}
						onClick={() => void watchlistQuery.refetch()}
					>
						重试读取自选
					</Button>
					<ActionDiagnostic operation="watchlist" error={watchlistQuery.error} />
				</div>
			)}
			{summaryQuery.isError && summary && (
				<div className="flex flex-wrap items-center gap-2 p-3 text-xs">
					<span role="alert">
						摘要刷新失败。上次读取于{" "}
						{new Date(summaryQuery.dataUpdatedAt).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false })}
						，暂不可入账。
					</span>
					<Button
						type="button"
						variant="outline"
						size="xs"
						disabled={!!clockCheck || summaryQuery.isFetching}
						onClick={() => void summaryQuery.refetch()}
					>
						重试今日摘要
					</Button>
					<ActionDiagnostic operation="today" error={summaryQuery.error} />
				</div>
			)}
			{clockCheck && clockCheck !== "pending" && (
				<div className="flex flex-wrap items-center gap-2 p-(--density-panel-padding) text-sm">
					<span role="alert" aria-label="业务时钟">
						{summary
							? "业务时钟刷新失败。当前显示上次核实的摘要，暂停盘前复核与入账。"
							: "业务日期和时相尚未核实，暂缓读取今日摘要。"}
					</span>
					<Button type="button" variant="outline" size="sm" disabled={clockCheck.retrying} onClick={clockCheck.retry}>
						重试业务时钟
					</Button>
					<ActionDiagnostic operation="health" error={clockCheck.error} />
				</div>
			)}
			{clockCheck === "pending" || (!clockCheck && summaryQuery.isPending) ? (
				<div className="space-y-4 p-(--density-panel-padding)">
					{clockCheck === "pending" && (
						<p role="status" className="text-sm">
							正在核对业务日期和时相…
						</p>
					)}
					<LoadingSkeleton variant="panel" rows={4} />
					<LoadingSkeleton variant="table" rows={5} />
				</div>
			) : !clockCheck && summaryQuery.isError && !summary ? (
				<div className="space-y-3 p-(--density-panel-padding)">
					<ErrorState
						title="今日驾驶舱数据加载失败"
						description={readFailure(summaryQuery.error)}
						onRetry={() => void summaryQuery.refetch()}
					/>
					<ActionDiagnostic operation="today" error={summaryQuery.error} />
				</div>
			) : summary && vm ? (
				<>
					{/* 1. V15 102px 4-Cell Primary Figure Hairline Band */}
					<TodayHeroBand
						accountAction={accountNotice?.action ?? null}
						accountPnl={vm.accountPnl}
						activeClockDate={queueDate || null}
						csi300ChangeRate={csi300?.changeRate ?? null}
						queue={queue}
						onOpenQueue={() => rememberQueue("today-signal-badge")}
						onRetry={() => {
							void packages.refetch();
							if (packageDate) void plans.refetch();
						}}
						triggerCount={alertsVerified ? vm.triggerCount : null}
						liveQuotesActive={liveQuotes.isActive}
						liveQuotesFetching={liveQuotes.isLiveFetching}
						reconcileOpen={reconcileOpen}
						onToggleReconcile={() => setReconcileOpen((prev) => !prev)}
					/>

					{/* 1b. Conditional 09:20 Pre-Open Auction + Wave 4 Overnight Diff Strip */}
					{(todayPreOpenVm || todayPreOpenError) && (
						<section
							aria-label="09:20 盘前复核摘要"
							data-testid="today-preopen-summary-strip"
							className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) bg-(--surface-canvas) px-4 py-1.5 text-sm"
						>
							{todayPreOpenError ? (
								<span role="alert" className="text-(--risk-critical-fg)">
									盘前复核未完成，{readFailure(todayPreOpenError)}
									<ActionDiagnostic operation="today" error={todayPreOpenError} />
								</span>
							) : (
								todayPreOpenVm && (
									<>
										<div className="flex flex-wrap items-center gap-2 font-tabular">
											<span className="font-semibold text-(--text-primary)">09:20 盘前复核</span>
											<span className="text-(--status-ok-fg)">可执行 {todayPreOpenVm.executableCount}</span>
											<span className="text-(--status-warn-fg)">追高 {todayPreOpenVm.chaseWarningCount}</span>
											<span className="text-(--status-danger-fg)">拦截 {todayPreOpenVm.blockedCount}</span>
											{todayPreOpenVm.nearUpLimitCount > 0 && (
												<span className="text-(--risk-medium-fg)">逼近涨停 {todayPreOpenVm.nearUpLimitCount}</span>
											)}
											{todayPreOpenVm.etfPremiumCount > 0 && (
												<span className="text-(--risk-medium-fg)">ETF溢价 {todayPreOpenVm.etfPremiumCount}</span>
											)}
											{todayPreOpenVm.gapStopCount > 0 && (
												<span className="text-(--risk-critical-fg)">破1R止损 {todayPreOpenVm.gapStopCount}</span>
											)}
											{todayPreOpenVm.overnightMinefieldCount > 0 && (
												<span className="text-(--risk-critical-fg)">
													隔夜排雷 {todayPreOpenVm.overnightMinefieldCount}
												</span>
											)}
										</div>
										<div className="flex flex-wrap items-center gap-2">
											{todayPreOpenVm.wave4Status === "pending" && (
												<span
													data-testid="today-wave4-pending-badge"
													className="rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--risk-medium-bg) px-1.5 py-0.5 font-medium text-(--risk-medium-fg)"
												>
													隔夜公告补拉中（未知）
												</span>
											)}
											{todayPreOpenVm.wave4Status === "ready" && (
												<span data-testid="today-wave4-ready-badge" className="text-(--status-ok-fg)">
													隔夜公告 · Wave 4 已就绪
												</span>
											)}
											{todayPreOpenVm.crossMarketAlertCount > 0 && (
												<span data-testid="today-cross-market-count" className="text-(--risk-medium-fg)">
													跨市场异动 {todayPreOpenVm.crossMarketAlertCount} 项
												</span>
											)}
											<Link
												to="/portfolio/signals"
												search={queue.search ?? {}}
												className="text-(--text-link) hover:underline"
											>
												前往信号台
											</Link>
										</div>
									</>
								)
							)}
						</section>
					)}

					{/* 2. Conditional V15 Priority Decision AlertRibbon (only when urgent conflict exists) */}
					{priorityDecision && (
						<AlertRibbon
							testId="today-priority-ribbon"
							tone={priorityDecision.tone}
							verdict={priorityDecision.verdict}
							subtitle={priorityDecision.subtitle}
							action={
								priorityDecision.ctaTo === "/instruments/$id" && priorityDecision.instrumentId ? (
									<Button asChild size="sm">
										<Link
											to="/instruments/$id"
											params={{ id: String(priorityDecision.instrumentId) }}
											search={{ tab: "chart" }}
										>
											<span>{priorityDecision.ctaLabel}</span>
											<DittoIcon name="arrow-right" size={13} />
										</Link>
									</Button>
								) : priorityDecision.ctaTo === "/system" ? (
									<Button asChild size="sm">
										<Link to="/system">
											<span>{priorityDecision.ctaLabel}</span>
											<DittoIcon name="arrow-right" size={13} />
										</Link>
									</Button>
								) : (
									<Button asChild size="sm">
										<Link
											to="/portfolio/signals"
											data-testid="today-primary-signals"
											onClick={() => rememberQueue("today-primary-signals")}
											search={queue.search ?? {}}
										>
											<span>{priorityDecision.ctaLabel}</span>
											<DittoIcon name="arrow-right" size={13} />
										</Link>
									</Button>
								)
							}
						/>
					)}

					{/* 2b. Conditional Manual pending dividend / FIFO dividend tax cards */}
					{vm.pendingCorporateActions.length > 0 && (
						<section
							aria-label="待确认分红与红利税"
							data-testid="today-pending-ca-strip"
							className="border-b border-(--border-subtle) bg-(--risk-medium-bg)/35 px-4 py-2 text-xs"
						>
							<div className="flex flex-wrap items-center justify-between gap-2">
								<span className="font-semibold text-(--text-primary)">
									待确认派息 / 红利税 ({vm.pendingCorporateActions.length})
								</span>
								<Link to="/portfolio/accounts" className="text-(--text-link) underline underline-offset-2">
									前往实盘账本查看全部
								</Link>
							</div>
							{bookingErrorText && (
								<p role="alert" data-testid="today-pending-ca-error" className="mt-1 text-(--risk-critical-fg)">
									入账失败：{bookingErrorText}
								</p>
							)}
							<div className="mt-1.5 space-y-1">
								{vm.pendingCorporateActions.slice(0, 3).map((item) => (
									<div
										key={item.actionId}
										data-testid={`today-pending-ca-item-${item.actionKind}`}
										className="flex flex-wrap items-center justify-between gap-2"
									>
										<span className="truncate font-data text-(--text-secondary)">
											<strong className="text-(--text-primary)">
												{item.ticker} {item.instrumentName}
											</strong>{" "}
											· {item.eventDate} · {item.explanation}
										</span>
										{clockMode === "historical" ? (
											<span>历史只读</span>
										) : item.actionKind === "dividend_tax_manual_verify" ? (
											<Button
												asChild
												size="xs"
												variant="outline"
												data-testid={`today-pending-ca-verify-${item.actionId}`}
											>
												<Link to="/portfolio/accounts">前往账本人工核对</Link>
											</Button>
										) : (
											<Button
												type="button"
												size="xs"
												variant="outline"
												data-testid={`today-pending-ca-book-${item.actionId}`}
												disabled={!summaryWritable || bookingActionId !== null}
												onClick={() => bookPendingActionMutation.mutate(item)}
											>
												{bookingActionId === item.actionId ? "入账中…" : "一键入账"}
											</Button>
										)}
									</div>
								))}
							</div>
						</section>
					)}

					{/* Compact single-line market breadth + macro pulse strip */}
					<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) bg-(--surface-canvas) px-4 py-1.5 text-sm">
						<div className="flex flex-wrap items-center gap-3">
							<span className="text-(--text-tertiary)">市场宽度</span>
							<span data-testid="today-breadth-primary" className="font-tabular font-semibold text-(--text-primary)">
								{vm.upRatioPct !== null ? `${vm.upRatioPct.toFixed(1)}%` : "—"}
							</span>
							<span className="font-tabular text-(--market-up-fg)">涨 {vm.upCount}</span>
							<span className="font-tabular text-(--market-down-fg)">跌 {vm.downCount}</span>
							<span data-testid="today-breadth-denominator" className="font-tabular text-(--text-tertiary)">
								有效 {vm.validCount} 只{vm.suspendedCount > 0 ? ` · 停牌 ${vm.suspendedCount}` : ""}
							</span>
							{vm.coreIndices.slice(0, 3).map((idx) => (
								<span key={idx.code} className="hidden items-baseline gap-1 sm:inline-flex">
									<span className="text-(--text-tertiary)">{idx.name}</span>
									<span className={`font-tabular ${pctDirectionClass(idx.changeRate)}`}>
										{formatSignedPct(idx.changeRate)}
									</span>
								</span>
							))}
						</div>
						<Link to="/markets" search={{ view: "industry" }} className="text-(--text-link) hover:underline">
							市场全景
						</Link>
					</div>

					<TodayMacroStrip
						tradeDate={vm.asOfDate}
						phase={vm.phase}
						pulse={summary.macro_pulse}
						generation={summary.lake_generation_id ?? null}
					/>

					<LiveMarketPulseBar
						pulse={livePulse.query.data ?? null}
						isActive={livePulse.isActive}
						isFetching={livePulse.query.isFetching}
					/>

					{!vm.dataAvailable && (
						<div
							role="status"
							data-testid="today-data-unavailable"
							className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) bg-(--feedback-banner-warning-bg) px-4 py-1.5 text-sm text-(--text-primary)"
						>
							<span>当前业务时点黄金湖暂无完整日线快照，以下指标按实际可得范围如实展示。</span>
							<Button asChild size="xs" variant="outline">
								<Link to="/system">前往数据湖运维</Link>
							</Button>
						</div>
					)}

					{/* 3. High-Density 5-Column Holdings Table */}
					{vm.accountPnl && (
						<TodayAccountSection
							accountPnl={vm.accountPnl}
							accountsDegraded={accountsDegraded}
							fallbackReason={accountSelection.fallbackReason}
							sortMode={sortMode}
							onSortModeChange={handleSortChange}
							reconcileOpen={reconcileOpen}
							activeInstrumentId={activeInstrumentId}
							alertInstrumentIds={alertInstrumentIds}
							onFocusInstrument={setActiveInstrumentId}
							onOpenInstrument={openInstrumentFullScreen}
							onToggleQuickChart={openQuickChartFor}
							liveQuotes={liveQuotes.quoteByInstrumentId}
							liveQuotesActive={liveQuotes.isActive}
							planByInstrumentId={progressReady ? signalPlansProgress.byInstrumentId : undefined}
						/>
					)}

					{/* Synced Multi-Fill Execution Plan Progress Strip */}
					{progressReady && signalPlansProgress.plans.length > 0 && (
						<div
							data-testid="today-execution-plans-strip"
							className="flex flex-wrap items-center gap-2 border-t border-(--border-subtle) bg-(--surface-canvas) px-4 py-2 text-sm"
						>
							<span className="font-medium text-(--text-secondary)">
								分批执行进度（{signalPlansProgress.plans.length}）：
							</span>
							{signalPlansProgress.plans.map((plan) => {
								const row = links.byPlan.get(plan.plan_id);
								const holding = planHoldings.get(plan.instrument_id);
								const caption =
									row?.name && row.ticker
										? `${row.name} ${row.ticker}`
										: holding
											? `${holding.name} ${holding.tsCode}`
											: instrumentCaption(otherNames, plan.instrument_id);
								const signalId = row?.signal_id ?? (plan.signal_date !== packageDate ? plan.signal_id : null);
								if (!signalId)
									return (
										<span key={plan.plan_id} data-testid={`today-plan-progress-${plan.plan_id}`}>
											{plan.signal_date} · {caption} · {formatPlanProgressShort(plan.progress)} · 未能唯一匹配原信号
										</span>
									);
								return (
									<Link
										key={plan.plan_id}
										to="/portfolio/signals"
										search={{
											signal_date: plan.signal_date,
											signal_id: signalId,
											account_id: plan.account_id,
											mode: "verify",
											plan_id: plan.plan_id,
											plan_version: plan.plan_version,
											as_of_date: queueDate,
											phase,
											...(clockMode === "historical" ? { historical: 1 } : {}),
											...(row && packages.data?.lake_generation_id != null
												? { lake_generation_id: packages.data.lake_generation_id }
												: {}),
										}}
										data-testid={`today-plan-progress-${plan.plan_id}`}
										data-trail-selection-key={`today-plan-${plan.plan_id}`}
										onClick={() =>
											useNavigationTrailStore.getState().pushFrame({
												route: "/",
												label: "今日驾驶舱",
												selectionKey: plan.plan_id,
												focusSelector: `[data-testid="today-plan-progress-${plan.plan_id}"]`,
											})
										}
										className="inline-flex items-center gap-1.5 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 py-0.5 font-data text-sm text-(--text-primary) hover:border-(--brand-accent)"
									>
										<span>
											{plan.signal_date.slice(5)} · {caption}
										</span>
										<span className="text-(--brand-accent)">{formatPlanProgressShort(plan.progress)}</span>
									</Link>
								);
							})}
						</div>
					)}
				</>
			) : null}
		</div>
	);

	const rightPane = !quickChartOpen ? (
		<TodayContinueRail
			readiness={readiness}
			historical={clockMode === "historical"}
			snapshot={recentResearch ?? null}
			studyDrafts={studyDraftsQuery.data?.drafts}
			watchlistAlerts={vm?.watchlistAlerts}
			alertsVerified={alertsVerified}
			dataAvailable={!clockCheck && summaryQuery.isSuccess ? vm?.dataAvailable : undefined}
			asOfDate={vm?.asOfDate}
			onFocusInstrument={setActiveInstrumentId}
			onToggleQuickChart={openQuickChartFor}
		/>
	) : undefined;

	const splitCanvas = (
		<WorkspaceSplitLayout
			testId="today-split-layout"
			rightWidth="300px"
			stackRightFirstOnNarrow
			left={leftPane}
			right={rightPane}
			leftHint="J/K 切换持仓 · Space 快览 · Enter 看图 · T 主题"
			rightHint="点击研究条目直达 · Esc 退回"
		/>
	);

	if (renderQuickChartSplit) {
		return (
			<>
				{renderQuickChartSplit({
					children: splitCanvas,
					open: quickChartOpen,
					target: quickChartTarget,
					onClose: () => setQuickChartOpen(false),
					returnFocusEl: returnFocusRef.current,
				})}
			</>
		);
	}

	return splitCanvas;
}
