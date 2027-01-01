import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
	indexSignalPlans,
	ledgerCashCents,
	ledgerDay,
	needsSignalReview,
	type SignalPlanDetailResponse,
	type SignalQueueRow,
	signalPackageQuery,
	useSignalPlansProgress,
} from "@/entities/account";
import {
	instrumentEntityQueries,
	type LiveMicrostructureItemResponse,
	useLiveMicrostructure,
	useLiveQuotes,
} from "@/entities/instrument";
import { useQueryClockStore } from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";
import { shanghaiTodayIso } from "@/lib/format-market";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { QuantDecimal } from "@/lib/quant-decimal";
import { useManualTarget } from "../../accounts/hooks/use-manual-account-choice";
import { type PreOpenCheckRequest, type PreOpenCheckResponse, runSignalsPreOpenCheck } from "../../api/signals";
import { readBasketReview } from "../model/basket-review";
import type { PendingPlanReceipt } from "../model/pending-plan-receipt";
import { matchPreOpenChecks, type OrderRestrictions, updateOrderRestrictions } from "../model/signal-precheck";
import { receiptConflict, type SignalReceipt } from "../model/signal-receipt";
import {
	isAuctionAnomaly,
	isMorningAuctionWindow,
	resolveSignalSide,
	type SignalFeedback,
	type SignalsViewMode,
} from "../model/signals-view-model";
import { signalsQueries } from "../queries/signals-queries";
import { updatePlanReceipt, usePlanReceipts } from "../stores/plan-receipts";
import { useSignals1RSizer } from "./use-signals-1r-sizer";
import { useSignalsBatchBasket } from "./use-signals-batch-basket";
import { useSignalsVetoController } from "./use-signals-veto-controller";

/**
 * 次日信号工作台会话协调器。
 * 全局 QueryClock 切换时由 `SignalsPage` 的复合 `key`（`${mode}:${date}:${phase}`）
 * 自动销毁并重建本 Hook，从结构上消除跨日陈旧草稿残留；本协调器仅组合取数查询、
 * 盘前预检与三个正交子控制器（1R 仓位试算、否决预演、批量模拟与篮子导出）。
 */
export function useSignalsWorkbench(
	initialViewMode: SignalsViewMode,
	onViewModeChange?: (m: SignalsViewMode) => void,
	receipt?: SignalReceipt,
) {
	const queryClient = useQueryClient();
	const currentMode = useQueryClockStore((s) => s.mode);
	const currentDate = useQueryClockStore((s) => s.asOfDate);
	const currentPhase = useQueryClockStore((s) => s.phase);
	const clockLiveDate = useQueryClockStore((s) => s.liveDate);
	const [followClock, setFollowClock] = useState(false);
	const useReceiptClock =
		!!receipt?.date &&
		!followClock &&
		(receipt.historical ||
			(clockLiveDate && receipt.date !== clockLiveDate) ||
			receipt.phase !== currentPhase ||
			currentMode === "historical");
	const clockMode = useReceiptClock ? "historical" : currentMode;
	const clockPhase = useReceiptClock && receipt.phase ? receipt.phase : currentPhase;
	const clockAsOfDate = useReceiptClock && receipt.date ? receipt.date : currentDate;
	const isHistoricalReadOnly = clockMode === "historical";

	const [viewMode, setViewModeState] = useState<SignalsViewMode>(initialViewMode);
	useEffect(() => {
		setViewModeState(initialViewMode);
	}, [initialViewMode]);

	const setViewMode = useCallback(
		(next: SignalsViewMode) => {
			setViewModeState(next);
			onViewModeChange?.(next);
		},
		[onViewModeChange],
	);

	const [signalDate, setSignalDateState] = useState(
		() =>
			receipt?.signalDate ??
			(clockMode === "historical" && clockAsOfDate ? clockAsOfDate : (clockLiveDate ?? shanghaiTodayIso())),
	);
	const [paperAccountId, setPaperAccountId] = useState("");
	const [selectedSignalId, setSelectedSignalId] = useState<string | null>(receipt?.signalId ?? null);
	const [quickChartOpen, setQuickChartOpen] = useState(false);
	const [returnFocusEl, setReturnFocusEl] = useState<HTMLElement | null>(null);
	const [feedback, setFeedback] = useState<SignalFeedback | null>(null);
	const [restrictions, setRestrictions] = useState<OrderRestrictions>(() => ({ buy: new Set(), sell: new Set() }));
	const [precheck, setPrecheck] = useState<{
		result: PreOpenCheckResponse;
		bySignal: ReturnType<typeof matchPreOpenChecks>;
		depthKey: string;
		depth: LiveMicrostructureItemResponse | null;
	} | null>(null);
	const preOpenResult = precheck?.result;
	const [strategyFilter, setStrategyFilter] = useState(receipt?.strategy ?? "");
	const [nettedPortfolioOnly, setNettedPortfolioOnly] = useState(!!receipt?.netted);
	const [auctionAnomalyOnly, setAuctionAnomalyOnly] = useState(!!receipt?.auction);
	const preOpenSeqRef = useRef(0);
	const clearVetoDraftRef = useRef<() => void>(() => {});

	const manualAccountsQuery = useQuery(signalsQueries.manualAccounts());
	const paperAccountsQuery = useQuery(signalsQueries.paperAccounts());

	const account = useManualTarget(receipt?.accountId, manualAccountsQuery.data);
	// Reopening starts with a receipt-bound selection. Keep that identity during
	// directory hydration (writes are paused), then reject it if it no longer exists.
	const effectiveManualId =
		account.selected?.account_id ?? (manualAccountsQuery.isPending ? receipt?.accountId : undefined) ?? "";
	const activeManualAccountName = account.selected?.account_name ?? "未选择 Manual 账户";
	const effectivePaperId = paperAccountId || paperAccountsQuery.data?.[0]?.account_id || "";

	const effectiveSimAsOfDate =
		isHistoricalReadOnly && clockAsOfDate ? clockAsOfDate : (clockLiveDate ?? receipt?.date ?? signalDate);
	// Only an older live receipt can advance to reconciliation after a trade on the new business day.
	const reconcile = Boolean(
		!isHistoricalReadOnly && effectiveManualId && clockPhase === "PRE_OPEN" && signalDate < effectiveSimAsOfDate,
	);
	const liveLedger = useQuery(
		signalsQueries.manualLedger(reconcile ? effectiveManualId : "", effectiveSimAsOfDate, "POST_CLOSE", {
			isReopening: !!receipt,
			markToMarket: false,
			historical: false,
		}),
	);
	const sameDayTrade =
		reconcile &&
		liveLedger.data?.events.some(
			(e) => e.trade_date === effectiveSimAsOfDate && (e.event_type === "buy" || e.event_type === "sell"),
		);
	const effectiveSimPhase = sameDayTrade ? "POST_CLOSE" : clockPhase;
	const manualLedgerQuery = useQuery(
		signalsQueries.manualLedger(effectiveManualId, effectiveSimAsOfDate, effectiveSimPhase, {
			isReopening: !!receipt,
			markToMarket: true,
			historical: isHistoricalReadOnly,
		}),
	);
	const snapshot = manualLedgerQuery.data?.snapshot;
	const plansProgress = useSignalPlansProgress({
		accountId: effectiveManualId || undefined,
		enabled: Boolean(
			signalDate &&
				effectiveManualId &&
				((!receipt && !isHistoricalReadOnly) ||
					(manualLedgerQuery.isSuccess &&
						manualLedgerQuery.fetchStatus === "idle" &&
						(!reconcile || (liveLedger.isSuccess && liveLedger.fetchStatus === "idle")))),
		),
		isReopening: !!receipt,
		valuation: {
			asOfDate: effectiveSimAsOfDate,
			phase: effectiveSimPhase,
			historical: isHistoricalReadOnly,
			ledgerHash:
				isHistoricalReadOnly &&
				(snapshot?.account_id !== effectiveManualId ||
					snapshot.account_kind !== "manual" ||
					!snapshot.ledger_hash?.trim())
					? null
					: snapshot?.ledger_hash,
		},
	});
	const clearPreOpen = useCallback(() => {
		preOpenSeqRef.current += 1;
		setPrecheck(null);
		setFeedback((current) => (current?.source === "precheck" ? null : current));
	}, []);
	const signalsQuery = useQuery(
		signalPackageQuery({
			isReopening: !!receipt,
			signalDate,
			manualAccountId: effectiveManualId || undefined,
			paperAccountId: effectivePaperId || undefined,
			clockMode,
			clockAsOfDate: effectiveSimAsOfDate,
			phase: clockPhase,
		}),
	);

	const strategyFilterOptions = useMemo(() => {
		const raw = signalsQuery.data?.signals ?? [];
		const map = new Map<string, { readonly id: string; readonly name: string; readonly isPortfolio: boolean }>();
		for (const row of raw) {
			if (!map.has(row.strategy_id)) {
				map.set(row.strategy_id, {
					id: row.strategy_id,
					name: row.strategy_name,
					isPortfolio: row.strategy_id.startsWith("portfolio:"),
				});
			}
		}
		return Array.from(map.values());
	}, [signalsQuery.data?.signals]);

	const hasNettedPortfolioSignals = useMemo(
		() => strategyFilterOptions.some((o) => o.isPortfolio),
		[strategyFilterOptions],
	);

	const preOpenBySignalId = precheck?.bySignal;
	const planIndex = useMemo(
		() => indexSignalPlans(signalsQuery.data?.signals ?? [], plansProgress.plans),
		[signalsQuery.data?.signals, plansProgress.plans],
	);
	const getPlanForSignal = useCallback(
		(row: SignalQueueRow): SignalPlanDetailResponse | null => planIndex.bySignal.get(row.signal_id) ?? null,
		[planIndex],
	);
	const [showAll, setShowAll] = useState(false);
	const pendingOnly =
		!!receipt?.queueCount && !showAll && signalDate === receipt.signalDate && effectiveManualId === receipt.accountId;
	const queueRows = useMemo(() => {
		const rows = signalsQuery.data?.signals ?? [];
		return pendingOnly ? rows.filter((row) => needsSignalReview(row, getPlanForSignal(row))) : rows;
	}, [signalsQuery.data?.signals, pendingOnly, getPlanForSignal]);
	const queueChanged =
		pendingOnly &&
		signalsQuery.isSuccess &&
		plansProgress.query.isSuccess &&
		(queueRows.length !== receipt.queueCount ||
			!queueRows.some((s) => s.signal_id === receipt.signalId) ||
			receipt.queuePreview?.some((id, i) => queueRows[i]?.signal_id !== id) === true);
	const baseSignals = useMemo(() => {
		let rows = queueRows;
		if (clockMode === "historical" && clockAsOfDate) {
			rows = rows.filter((s) => s.signal_date <= clockAsOfDate);
		}
		if (nettedPortfolioOnly) {
			rows = rows.filter((s) => s.strategy_id.startsWith("portfolio:"));
		} else if (strategyFilter) {
			rows = rows.filter((s) => s.strategy_id === strategyFilter);
		}
		return rows;
	}, [clockAsOfDate, clockMode, nettedPortfolioOnly, queueRows, strategyFilter]);

	const anomalyCount = useMemo(
		() => baseSignals.filter((s) => isAuctionAnomaly(s, preOpenBySignalId?.get(s.signal_id))).length,
		[baseSignals, preOpenBySignalId],
	);

	const signals = useMemo(() => {
		if (!auctionAnomalyOnly) return baseSignals;
		return baseSignals.filter((s) => isAuctionAnomaly(s, preOpenBySignalId?.get(s.signal_id)));
	}, [auctionAnomalyOnly, baseSignals, preOpenBySignalId]);

	const [receiptChecked, setReceiptChecked] = useState(false);
	// Selecting a row accepts the latest signal, never the old basket's market data.
	const [reviewGeneration, setReviewGeneration] = useState(receipt?.reviewKey ? receipt.generation : undefined);
	const checkReceipt =
		!receiptChecked &&
		receipt?.signalId === selectedSignalId &&
		receipt.signalDate === signalDate &&
		receipt.accountId === effectiveManualId;
	const sources = [
		manualAccountsQuery,
		signalsQuery,
		...(effectiveManualId ? [plansProgress.query, manualLedgerQuery] : []),
		...(reconcile ? [liveLedger] : []),
	];
	const settled = sources.every((source) => source.isSuccess && source.fetchStatus === "idle");
	const generationMismatch =
		settled && reviewGeneration !== undefined && reviewGeneration !== signalsQuery.data?.lake_generation_id;
	const focusedId = selectedSignalId ?? signals[0]?.signal_id;
	// A final fill drops out of Today's queue. Keep verification with the original account
	// and signal even if a failed refresh or a change of selection unmounts its panel.
	const { pending, storage } = usePlanReceipts();
	const pendingReceipts = isHistoricalReadOnly ? undefined : pending;
	const receiptStorage = isHistoricalReadOnly ? "ok" : storage;
	const keyForSignal = useCallback(
		(id: string | undefined) => JSON.stringify([effectiveManualId, signalDate, id]),
		[effectiveManualId, signalDate],
	);
	const hasPendingReceipt = useCallback(
		(id: string) =>
			receiptStorage === "invalid" || receiptStorage === "unread" || !!pendingReceipts?.has(keyForSignal(id)),
		[pendingReceipts, keyForSignal, receiptStorage],
	);
	const rowWriteBlocked = useCallback(
		(id: string) => planIndex.unresolved.has(id) || hasPendingReceipt(id),
		[planIndex.unresolved, hasPendingReceipt],
	);
	const receiptKey = keyForSignal(focusedId);
	const pendingReceipt = pendingReceipts?.get(receiptKey) ?? null;
	const updateReceipt = useCallback(
		(value: PendingPlanReceipt | null) => {
			updatePlanReceipt(receiptKey, value);
		},
		[receiptKey],
	);
	const verifyingRow =
		pendingOnly && pendingReceipt
			? signalsQuery.data?.signals.find((row) => row.signal_id === focusedId && row.signal_date === signalDate)
			: undefined;
	// A successful write can advance the version and remove the final fill from today's queue.
	// On re-entry allow only the exact next version from this tab's pending intent into
	// verification. All mutation controls remain locked until ledger and plan agree.
	const intent = pendingReceipt?.kind === "submitting" ? pendingReceipt.intent : pendingReceipt;
	const verifyingNextVersion = intent && receipt?.planId === intent.planId && receipt.version === intent.version - 1;
	const original = checkReceipt
		? (signals.find((row) => row.signal_id === receipt?.signalId) ?? (verifyingNextVersion ? verifyingRow : undefined))
		: undefined;
	const originalPlan = original ? getPlanForSignal(original) : null;
	const conflict =
		account.issue ??
		(generationMismatch ? "行情代际已变化，请清除旧试算" : null) ??
		(focusedId && planIndex.unresolved.has(focusedId)
			? "计划归属或方向不明"
			: checkReceipt && settled && receipt
				? original
					? receiptConflict(
							verifyingNextVersion && originalPlan?.plan_version === intent.version
								? { ...receipt, version: intent.version }
								: receipt,
							originalPlan,
							signalsQuery.data?.lake_generation_id,
						)
					: "原信号已过期、不在筛选内或已处理"
				: null);
	useEffect(() => {
		if (checkReceipt && settled && !conflict) setReceiptChecked(true);
	}, [checkReceipt, settled, conflict]);
	const selectedSignal = useMemo(
		() =>
			conflict
				? null
				: selectedSignalId
					? (signals.find((s) => s.signal_id === selectedSignalId) ?? verifyingRow ?? null)
					: (signals[0] ?? null),
		[selectedSignalId, signals, conflict, verifyingRow],
	);
	const selectedPlan = selectedSignal ? getPlanForSignal(selectedSignal) : null;
	const selectedHasConfirmedPending = Boolean(selectedPlan?.confirmed_pending);

	const signalInstrumentIds = useMemo(() => signals.map((s) => s.instrument_id), [signals]);
	const liveQuotes = useLiveQuotes({
		instrumentIds: signalInstrumentIds,
		clockMode,
		asOfDate: clockMode === "historical" ? clockAsOfDate : null,
		enabled: signalInstrumentIds.length > 0,
	});

	const onBeforeOpenFillDraft = useCallback(() => {
		clearVetoDraftRef.current();
	}, []);

	const manualFillStatus = useCallback(
		(row: SignalQueueRow) => {
			if (!settled) return "checking";
			// A missing signal also has no plan index entry. Check the full package before trusting a miss.
			const [current, duplicate] = signalsQuery.data?.signals.filter((s) => s.signal_id === row.signal_id) ?? [];
			if (
				!current ||
				duplicate ||
				current.signal_date !== row.signal_date ||
				current.instrument_id !== row.instrument_id ||
				current.strategy_id !== row.strategy_id ||
				current.direction !== row.direction ||
				resolveSignalSide(current) !== resolveSignalSide(row) ||
				planIndex.unresolved.has(row.signal_id)
			)
				return "changed";
			return planIndex.bySignal.has(row.signal_id) ? "planned" : "unplanned";
		},
		[settled, signalsQuery.data?.signals, planIndex],
	);

	const [savedReview] = useState(() => readBasketReview(receipt));
	const sizer = useSignals1RSizer({
		savedReview,
		valuationDate: effectiveSimAsOfDate,
		signalDate,
		clockPhase: effectiveSimPhase,
		isHistoricalReadOnly,
		effectiveManualId,
		activeManualAccountName,
		manualLedgerTotalValue: Number(manualLedgerQuery.data?.snapshot.total_value ?? 0),
		manualLedgerAvailableCash: Number(manualLedgerQuery.data?.snapshot.cash.available ?? 0),
		hasManualLedger: manualLedgerQuery.data?.snapshot.valuation_complete === true,
		baseSignals,
		selectedSignal,
		manualFillStatus,
		onSelectSignalId: setSelectedSignalId,
		onBeforeOpenFillDraft,
		onFeedback: setFeedback,
	});

	const factsPending = sources.some((source) => source.fetchStatus !== "idle" || source.isPending);
	const factsPaused = sources.some((source) => source.fetchStatus === "paused");
	const failedSource = sources.find((source) => source.isError);
	const factsError = factsPaused
		? "离线，核对已暂停。联网后将重新读取。"
		: failedSource
			? describeApiError(failedSource.error)
			: null;
	// The sizing calculator may contain hypothetical capital. Only the ledger snapshot
	// paired with this plan list can supply the cash beside the booking action.
	const availableCents =
		settled &&
		!conflict &&
		snapshot?.account_id === effectiveManualId &&
		snapshot.account_kind === "manual" &&
		snapshot.currency === "CNY" &&
		snapshot.ledger_hash?.trim() &&
		isValidIsoCalendarDate(effectiveSimAsOfDate) &&
		snapshot.as_of === ledgerDay(effectiveSimAsOfDate, effectiveSimPhase === "PRE_OPEN")
			? ledgerCashCents(snapshot.cash?.available)
			: null;
	const retryFacts = () => {
		for (const source of sources) void source.refetch();
	};
	// A replaced plan, signal package or sizing input invalidates in-flight and displayed checks.
	const orderInputs = useMemo(
		() => ({
			signals: signalsQuery.data?.signals,
			plans: plansProgress.query.data,
			sizing: sizer.sizingForRow,
		}),
		[signalsQuery.data?.signals, plansProgress.query.data, sizer.sizingForRow],
	);
	const previousInputs = useRef(orderInputs);
	useLayoutEffect(() => {
		if (previousInputs.current === orderInputs) return;
		previousInputs.current = orderInputs;
		clearPreOpen();
	}, [orderInputs, clearPreOpen]);
	const basket = useSignalsBatchBasket({
		unresolved: planIndex.unresolved,
		hasPendingReceipt,
		restrictions,
		scope: viewMode,
		readOnly: isHistoricalReadOnly || sizer.hypothetical,
		initialSelection: receipt?.selectedIds,
		generationMismatch,
		savedReview,
		capitalOverride: sizer.capitalOverride,
		ledgerHash: manualLedgerQuery.data?.snapshot.ledger_hash,
		generation: signalsQuery.data?.lake_generation_id,
		factsPending,
		factsFailed: !!factsError || !!conflict,
		retryFacts,
		signalDate,
		effectiveClockAsOfDate: effectiveSimAsOfDate,
		effectiveClockPhase: effectiveSimPhase,
		effectiveManualId,
		effectiveStartingCash: sizer.effectiveStartingCash,
		effectiveCapitalNum: sizer.effectiveCapitalNum,
		riskPctStr: sizer.riskPctStr,
		signals: isHistoricalReadOnly
			? signals.filter((row) => row.direction !== "hold" || getPlanForSignal(row))
			: signals,
		selectedSignal,
		selectedPlan,
		getPlanForSignal,
		getPlanForRow: sizer.getPlanForRow,
		onFeedback: setFeedback,
	});

	const onBeforeOpenVeto = useCallback(() => {
		sizer.setFillDraft(null);
	}, [sizer.setFillDraft]);

	const veto = useSignalsVetoController({
		signals: baseSignals,
		generation: signalsQuery.data?.lake_generation_id ?? null,
		signalDate,
		effectiveClockAsOfDate: effectiveSimAsOfDate,
		effectiveClockPhase: effectiveSimPhase,
		isHistoricalReadOnly: isHistoricalReadOnly || sizer.hypothetical,
		effectiveManualId,
		effectiveStartingCash: sizer.effectiveStartingCash,
		effectiveCapitalNum: sizer.effectiveCapitalNum,
		batchSelectedIds: basket.batchSelectedIds,
		batchRevision: basket.batchRevision,
		selectedBatchItems: basket.selectedBatchItems,
		getPlanForSignal,
		buildBatchItemForRow: basket.buildBatchItemForRow,
		onBeforeOpenVeto,
		onRemoveFromBatch: basket.removeFromBatch,
		onRestoreToBatch: basket.restoreToBatch,
		onFeedback: setFeedback,
	});
	clearVetoDraftRef.current = veto.clearVetoDraft;

	function executableOrder(plan: SignalPlanDetailResponse) {
		const shares = plan.progress.actionable_remaining_shares ?? plan.progress.remaining_shares;
		const amount = QuantDecimal.from(plan.plan_price).mul(shares).round(2).toNumber();
		return {
			instrument_id: plan.instrument_id,
			side: plan.side,
			...(amount > 0 ? { planned_order_cny: amount } : {}),
			...(plan.stop_price != null ? { stop_loss_price: Number(plan.stop_price) } : {}),
		};
	}

	const requestedRows = signals.slice(0, 50);
	const canPreOpen =
		settled &&
		!conflict &&
		requestedRows.length > 0 &&
		requestedRows.every((row) => !planIndex.unresolved.has(row.signal_id));
	const canReadDepth = settled && selectedSignal !== null && !planIndex.unresolved.has(selectedSignal.signal_id);
	const selectedOrder = selectedPlan ? executableOrder(selectedPlan) : null;
	const selectedSide: "buy" | "sell" =
		selectedOrder?.side ?? (selectedSignal ? resolveSignalSide(selectedSignal) : "buy");
	const plannedOrderCny = selectedOrder ? (selectedOrder.planned_order_cny ?? null) : sizer.active1RNotional;

	const selectedInstrumentIds = useMemo(() => (selectedSignal ? [selectedSignal.instrument_id] : []), [selectedSignal]);
	const plannedOrderCnyById = useMemo(
		() =>
			selectedSignal && plannedOrderCny !== null && plannedOrderCny > 0
				? { [String(selectedSignal.instrument_id)]: plannedOrderCny }
				: undefined,
		[selectedSignal, plannedOrderCny],
	);
	const sideById = useMemo(
		() => (selectedSignal ? { [String(selectedSignal.instrument_id)]: selectedSide } : undefined),
		[selectedSide, selectedSignal],
	);

	const liveMicro = useLiveMicrostructure({
		instrumentIds: selectedInstrumentIds,
		clockMode,
		asOfDate: clockMode === "historical" ? clockAsOfDate : null,
		plannedOrderCnyById,
		sideById,
		enabled: canReadDepth,
	});

	const depthKey = JSON.stringify([
		effectiveManualId,
		signalDate,
		selectedSignal?.signal_id,
		selectedSignal?.instrument_id,
		selectedSide,
		plannedOrderCny,
	]);
	const polledDepth =
		liveMicro.isActive && !liveMicro.query.isPlaceholderData
			? liveMicro.query.data?.items?.find((item) => item.instrument_id === selectedSignal?.instrument_id)
			: null;
	const activeMicroItem =
		canReadDepth && !isHistoricalReadOnly
			? (polledDepth ?? (precheck?.depthKey === depthKey ? precheck.depth : null))
			: null;

	const preOpenMutation = useMutation({
		onMutate: () => ++preOpenSeqRef.current,
		mutationFn: async () => {
			if (isHistoricalReadOnly) throw new Error("历史快照只读模式下不执行盘前实时预检");
			if (!canPreOpen) throw new Error("信号或计划尚未核实，请先核对后再预检。");
			const reqSeq = preOpenSeqRef.current;
			const items = requestedRows.map((row) => {
				const saved = getPlanForSignal(row);
				if (saved) return executableOrder(saved);
				const plan = sizer.getPlanForRow(row);
				const entryNum = Number(plan.entry);
				if (!Number.isFinite(entryNum) || entryNum <= 0) throw new Error(`${row.ticker} 缺少有效申报价，请先核对价格`);
				const stopNum = Number(plan.stop);
				const size = sizer.sizingForRow(row);
				const side = resolveSignalSide(row);
				return {
					instrument_id: row.instrument_id,
					side,
					...(size && size.notionalAmount > 0 ? { planned_order_cny: size.notionalAmount } : {}),
					...(Number.isFinite(stopNum) && stopNum > 0 ? { stop_loss_price: stopNum } : {}),
				};
			});
			const onlyOption = strategyFilterOptions.length === 1 ? strategyFilterOptions[0] : undefined;
			const singleStrategyId =
				strategyFilter && !strategyFilter.startsWith("portfolio:")
					? strategyFilter
					: onlyOption && !onlyOption.isPortfolio
						? onlyOption.id
						: undefined;
			const preOpenAsOfDate = clockMode === "live" ? shanghaiTodayIso() : signalDate;
			const request: PreOpenCheckRequest = {
				as_of_date: preOpenAsOfDate,
				clock_mode: clockMode,
				items,
				...(effectiveManualId ? { account_id: effectiveManualId } : {}),
				...(singleStrategyId ? { strategy_id: singleStrategyId } : {}),
			};
			const res = await runSignalsPreOpenCheck(request);
			const bySignal = matchPreOpenChecks(requestedRows, request, res);

			let microItem: LiveMicrostructureItemResponse | null = null;
			if (reqSeq === preOpenSeqRef.current && !res.short_circuited && canReadDepth && selectedSignal) {
				try {
					const microRes = await queryClient.fetchQuery(
						instrumentEntityQueries.microstructure({
							ids: [selectedSignal.instrument_id],
							clockMode,
							asOfDate: null,
							plannedOrderCnyById,
							sideById,
							isActive: true,
						}),
					);
					microItem = (microRes.items ?? []).find((it) => it.instrument_id === selectedSignal.instrument_id) ?? null;
				} catch {
					// Microstructure depth is best-effort enrichment
				}
			}
			return { res, bySignal, depthKey, microItem };
		},
		onSuccess: ({ res, bySignal, depthKey, microItem }, _, reqSeq) => {
			if (reqSeq !== preOpenSeqRef.current) return;
			const nextRestrictions = updateOrderRestrictions(restrictions, bySignal, res);
			setRestrictions(nextRestrictions);
			if (
				[...bySignal.values()].some(
					(item) => nextRestrictions[item.side].has(item.instrument_id) && item.verdict !== "halted_or_limit_blocked",
				)
			) {
				setPrecheck(null);
				setFeedback({
					source: "precheck",
					kind: "error",
					text: "本次预检未能解除已知停牌或涨跌停限制。请在行情和停牌名单完整时重新预检。",
				});
				return;
			}
			setPrecheck({ result: res, bySignal, depthKey, depth: microItem });
			setFeedback({
				kind: "ok",
				source: "precheck",
				text: res.short_circuited
					? `盘前预检已短路（${res.short_circuit_reason ?? res.market_session}），未发起盘中上游请求。`
					: `盘前竞价与 5 档预检完成：可执行 ${res.executable_count} · 追高警示 ${res.chase_warning_count} · 流动性偏紧 ${res.tight_liquidity_count} · 停牌拦截 ${res.blocked_count}。`,
			});
		},
		onError: (err, _, reqSeq) => {
			if (reqSeq !== preOpenSeqRef.current) return;
			setPrecheck(null);
			setFeedback({ source: "precheck", kind: "error", text: `盘前预检失败：${describeApiError(err)}` });
		},
	});

	const showMorningAuctionPill = useMemo(() => isMorningAuctionWindow(), []);

	return {
		clockAsOfDate,
		receiptStorage,
		planReceipt: { pending: pendingReceipt, update: updateReceipt },
		hasPendingReceipt,
		batchAwaitingReceipt: basket.awaitingReceipt,
		rowWriteBlocked,
		factsPaused,
		factsPending,
		factsError,
		retryFacts,
		effectiveSimAsOfDate,
		effectiveSimPhase,
		isHistoricalReadOnly,
		viewMode,
		setViewMode,
		signalDate,
		queueChanged,
		accountIssue: account.issue,
		conflict,
		originalForReview:
			conflict &&
			originalPlan &&
			receipt?.version &&
			originalPlan.plan_id === receipt.planId &&
			originalPlan.plan_version !== receipt.version &&
			!receiptConflict(
				{ ...receipt, version: originalPlan.plan_version },
				originalPlan,
				signalsQuery.data?.lake_generation_id,
			) &&
			!generationMismatch &&
			!account.issue
				? original
				: null,
		acceptLatest: () => setReceiptChecked(true),
		unresolved: planIndex.unresolved,
		useReceiptClock,
		followClock: () => setFollowClock(true),
		pendingOnly,
		showAllRows: () => setShowAll(true),
		setSignalDate: (rawDate: string) => {
			const clamped = isHistoricalReadOnly && clockAsOfDate && rawDate > clockAsOfDate ? clockAsOfDate : rawDate;
			if (clamped !== signalDate) setReviewGeneration(undefined);
			setSignalDateState(clamped);
			setFeedback(null);
			setSelectedSignalId(null);
			clearPreOpen();
			sizer.clearSizingDrafts();
			veto.clearVetoDraft();
			basket.clearBatchSimulation();
		},
		effectiveManualId,
		setManualAccountId: (id: string) => {
			if (id !== effectiveManualId) setReviewGeneration(undefined);
			account.select(id || null);
			setFeedback(null);
			clearPreOpen();
			sizer.clearSizingDrafts();
			veto.clearVetoDraft();
			basket.clearBatchSimulation();
		},
		manualAccounts: manualAccountsQuery.data ?? [],
		effectivePaperId,
		setPaperAccountId,
		paperAccounts: paperAccountsQuery.data ?? [],
		strategyFilter,
		setStrategyFilter,
		strategyFilterOptions,
		hasNettedPortfolioSignals,
		nettedPortfolioOnly,
		setNettedPortfolioOnly,
		auctionAnomalyOnly,
		setAuctionAnomalyOnly,
		showMorningAuctionPill,
		anomalyCount,
		signalsQuery,
		signals,
		baseSignals,
		selectedSignal,
		selectedSignalId,
		setSelectedSignalId,
		selectedPlan,
		selectedHasConfirmedPending,
		selectedSide,
		getPlanForSignal,
		liveQuotes,
		activeMicroItem,
		activePlan: sizer.activePlan,
		plannedOrderCny,
		activeSuggestedShares: sizer.activeSuggestedShares,
		effectiveCapitalStr: sizer.effectiveCapitalStr,
		effectiveCapitalNum: sizer.effectiveCapitalNum,
		setCapitalOverride: sizer.setCapitalOverride,
		riskPctStr: sizer.riskPctStr,
		setRiskPctStr: sizer.setRiskPctStr,
		standalonePlan: sizer.standalonePlan,
		standaloneCalcOpen: sizer.standaloneCalcOpen,
		setStandaloneCalcOpen: sizer.setStandaloneCalcOpen,
		updateActivePlanField: sizer.updateActivePlanField,
		serverSizeResult: sizer.serverSizeResult,
		setServerSizeResult: sizer.setServerSizeResult,
		clearServerSizeResult: sizer.clearServerSizeResult,
		sizeMutation: sizer.sizeMutation,
		preOpenResult,
		preOpenBySignalId,
		preOpenMutation,
		lotDiagnostics: sizer.lotDiagnostics,
		canPreOpen,
		reviewKey: basket.reviewKey,
		reviewError: basket.reviewError,
		saveReview: basket.saveReview,
		resetReview: () => {
			setReceiptChecked(true);
			setReviewGeneration(undefined);
			basket.resetReview();
			sizer.resetInputs();
		},
		activeProposal: basket.activeProposal,
		changeProposal: basket.changeProposal,
		staleProposal: basket.staleProposal,
		basketFormat: basket.basketFormat,
		setBasketFormat: basket.setBasketFormat,
		hypothetical: sizer.hypothetical,
		manualLedgerEvents:
			!factsPending && !factsError && manualLedgerQuery.data?.snapshot.account_id === effectiveManualId
				? manualLedgerQuery.data.events
				: undefined,
		ledgerCash:
			snapshot && availableCents !== null && availableCents >= 0n ? { day: snapshot.as_of, availableCents } : null,
		valuationComplete: manualLedgerQuery.data?.snapshot.valuation_complete === true,
		activeManualAccountName,
		availableCash: sizer.effectiveStartingCash,
		orderSummary: basket.orderSummary,
		orderIssues: basket.orderIssues,
		feePercent: basket.feePercent,
		setFeePercent: basket.setFeePercent,
		exportableBasketRows: basket.exportableBasketRows,
		handleDownloadBasketCsv: basket.handleDownloadBasketCsv,
		handleCopyBasketClipboard: basket.handleCopyBasketClipboard,
		batchSelectedIds: basket.batchSelectedIds,
		excludeRemainingSignalIds: basket.excludeRemainingSignalIds,
		toggleExcludeRemaining: basket.toggleExcludeRemaining,
		selectedBatchItems: basket.selectedBatchItems,
		batchLines: basket.batchLines,
		toggleBatchSelection: basket.toggleBatchSelection,
		buildBatchItemForRow: basket.buildBatchItemForRow,
		batchSimResult: basket.batchSimResult,
		comparisonPending: basket.comparisonPending,
		comparisonError: basket.comparisonError,
		runComparison: basket.runComparison,
		fillDraft: sizer.fillDraft,
		setFillDraft: sizer.setFillDraft,
		updateFillDraft: sizer.updateFillDraft,
		fillDeviation: sizer.fillDeviation,
		openFillDraftFromRow: sizer.openFillDraftFromRow,
		recordFillMutation: sizer.recordFillMutation,
		vetoDraft: veto.vetoDraft,
		setVetoDraft: veto.setVetoDraft,
		clearVetoDraft: veto.clearVetoDraft,
		vetoPreviewResult: veto.vetoPreviewResult,
		openVetoForRow: veto.openVetoForRow,
		vetoMutation: veto.vetoMutation,
		unvetoMutation: veto.unvetoMutation,
		locallyVetoedSignalIds: veto.locallyVetoedSignalIds,
		feedback,
		setFeedback,
		quickChartOpen,
		setQuickChartOpen,
		returnFocusEl,
		setReturnFocusEl,
	};
}
