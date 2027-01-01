import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, useRouter } from "@tanstack/react-router";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ApiError, isRejectedWrite } from "@/api/errors";
import { ShareConservationScale, TriStateDecisionGlyph } from "@/components/data";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { DittoIcon } from "@/components/ui/ditto-icon";
import {
	bookSignalPlanLeg,
	confirmSignalPlanLeg,
	deleteSignalPlan,
	formatPlanProgressShort,
	ledgerCashCents,
	type ManualAccountEvent,
	matchesPostingAmounts,
	type SignalPlanDetailResponse,
	signalPlanKeys,
	signalsKeys,
	stopSignalPlanRemaining,
	type SignalQueueRow as TodaySignalRowResponse,
	tradeCashChangeCents,
	undoLastSignalPlanLeg,
	upsertSignalPlan,
	withdrawSignalPlanConfirm,
} from "@/entities/account";
import { useQueryClockStore } from "@/entities/query-clock";
import { useNavigationTrailStore } from "@/features/navigation";
import { describeApiError } from "@/lib/api-error-text";
import { floorSharesToLot, resolveBoardLotRules, simulatePreTrade1R } from "@/lib/quant-decimal";
import {
	clearScopedSessionDraftIfMatching,
	readScopedSessionDraft,
	writeScopedSessionDraft,
} from "@/lib/scoped-session-draft";
import { tradingKeys } from "../../api/query-keys";
import { riskKeys } from "../../api/risk";
import { usePendingBookingDraft } from "../hooks/use-pending-booking-draft";
import {
	type FillReceipt,
	isTradeCharge,
	type LedgerReceipt,
	matchesFillReceipt,
	matchLedgerReceipt,
	type PendingPlanReceipt,
	type PlanReceiptBinding,
} from "../model/pending-plan-receipt";
import { type SignalReceipt, signalHref, signalSearch } from "../model/signal-receipt";
import { buildPlanComparisonMatrix, type OrderProposal, wholeVetoBlock } from "../model/signals-view-model";
import { comparisonKey } from "../queries/signals-queries";

const DEFAULT_EXECUTED_AT = "10:15:00";

export interface SignalPlanExecutionPanelProps {
	readonly verification?: PlanReceiptBinding;
	readonly batchLine?: { readonly excluded: boolean; readonly availableShares: number } | undefined;
	readonly onShowBatch?: (() => void) | undefined;
	readonly onSaveReview?: (source: SignalReceipt) => void;
	readonly origin?: SignalReceipt | undefined;
	readonly signal: TodaySignalRowResponse;
	readonly plan: SignalPlanDetailResponse | null;
	readonly accountId: string;
	readonly accountName?: string | undefined;
	readonly totalEquity: number;
	readonly valuationDate?: string | undefined;
	readonly valuationPhase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
	readonly generation?: number | null | undefined;
	readonly defaultPlannedShares: number;
	readonly proposal?: OrderProposal | undefined;
	readonly staleProposal?: boolean;
	readonly onProposalChange?: (proposal: OrderProposal | null) => void;
	readonly defaultStopPrice: number | null;
	readonly defaultTargetPrice: number | null;
	readonly existingIndustryWeightPct?: number | undefined;
	readonly writesUnavailable: boolean;
	readonly awaitingFacts?: boolean;
	readonly manualLedgerEvents?: readonly ManualAccountEvent[] | undefined;
	readonly ledgerCash?: { readonly day: string; readonly availableCents: bigint } | null;
	readonly onDraftSharesChange?: ((shares: number | null) => void) | undefined;
	readonly onOpenVeto: () => void;
	readonly onOpen1RResize: () => void;
	readonly onFeedback: (feedback: { readonly kind: "ok" | "error"; readonly text: string }) => void;
}

const INPUT_CLASS =
	"w-full rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 py-1 font-data text-sm text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

function fmtMoney(val: number): string {
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(val);
}

function formatCash(cents: bigint, signed = false) {
	const magnitude = cents < 0n ? -cents : cents;
	const sign = cents < 0n ? "−" : signed && cents > 0n ? "+" : "";
	return `${sign}¥${(magnitude / 100n).toLocaleString("zh-CN")}.${String(magnitude % 100n).padStart(2, "0")}`;
}

/**
 * V15 Multi-Fill Execution Plan Panel (US 1–4 & US 8):
 * - Enforces `planned = booked + confirmed_pending + remaining` with ShareConservationScale
 * - Checking "已成交" hides whole-plan veto & 1R resize and preserves exact keyboard Tab flow:
 *   confirmed checkbox -> 1x Tab executed_at -> 1x Tab primary "登记本笔..." button
 * - Strictly separates "撤回本笔确认" (draft-only) vs "撤销第 N 笔登记" (immutable reversal returning restored draft)
 * - Displays 4dp 1R risk ratio (e.g. `1.0012%`) in a fixed-height slot below price input (0px jump)
 */
export function SignalPlanExecutionPanel({
	verification,
	batchLine,
	onShowBatch,
	origin,
	onSaveReview,
	signal,
	plan,
	accountId,
	accountName,
	totalEquity,
	valuationDate,
	valuationPhase,
	generation,
	proposal,
	staleProposal,
	onProposalChange,
	defaultPlannedShares,
	defaultStopPrice,
	defaultTargetPrice,
	existingIndustryWeightPct,
	writesUnavailable,
	awaitingFacts = false,
	manualLedgerEvents,
	ledgerCash,
	onOpenVeto,
	onOpen1RResize,
	onDraftSharesChange,
	onFeedback: publishFeedback,
}: SignalPlanExecutionPanelProps) {
	// The page keys this panel by account, signal and date. Mutation callbacks can outlive it.
	const activePanel = useRef(false);
	useLayoutEffect(() => {
		activePanel.current = true;
		return () => {
			activePanel.current = false;
		};
	}, []);
	const onFeedback = useCallback(
		(feedback: Parameters<SignalPlanExecutionPanelProps["onFeedback"]>[0]) => {
			if (activePanel.current) publishFeedback(feedback);
		},
		[publishFeedback],
	);
	const queryClient = useQueryClient();
	const router = useRouter({ warn: false });
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockPhase = useQueryClockStore((s) => s.phase);
	const draftScope = useMemo(
		() => ({
			task: "signal-plan-draft",
			accountId: accountId || "none",
			objectId: plan?.plan_id ? JSON.stringify([signal.signal_id, plan.plan_id]) : signal.signal_id,
			clockKey: `${signal.signal_date}:${clockPhase}`,
			version: plan?.plan_version ?? 0,
		}),
		[accountId, clockPhase, plan?.plan_id, plan?.plan_version, signal.signal_date, signal.signal_id],
	);
	const draftOrigin = `${accountName || accountId} · ${signal.ticker} · ${signal.signal_date} · v${draftScope.version}`;
	const valuationClock = {
		as_of_date: valuationDate ?? signal.signal_date,
		phase: valuationPhase ?? clockPhase,
		lake_generation_id: generation ?? undefined,
	};
	const historical = origin?.historical ?? clockMode === "historical";
	// A prior signal can be reopened against another ledger date or a read-only receipt.
	const bookingScope = useMemo(
		() => ({
			...draftScope,
			clockKey: JSON.stringify([draftScope.clockKey, valuationClock.as_of_date, valuationClock.phase, historical]),
		}),
		[draftScope, valuationClock.as_of_date, valuationClock.phase, historical],
	);
	const booking = usePendingBookingDraft(bookingScope, draftOrigin);
	const restoredDraftRef = useRef<{
		readonly planId: string;
		readonly signalId: string;
		readonly version: number;
		readonly shares: string;
		readonly price: string;
		readonly executedAt: string;
	} | null>(null);
	const [localReceipt, setLocalReceipt] = useState<PendingPlanReceipt | null>(null);
	const unverified = verification ? verification.pending : localReceipt;
	const setUnverified = verification?.update ?? setLocalReceipt;
	const ledgerIntent = useRef<LedgerReceipt | null>(null);

	const side: "buy" | "sell" =
		plan?.side ??
		(signal.direction === "sell"
			? "sell"
			: signal.direction === "buy"
				? "buy"
				: signal.weight_delta_vs_manual < 0
					? "sell"
					: "buy");
	const sideLabel = side === "sell" ? "卖出" : "买入";

	const fallbackLot = resolveBoardLotRules(signal.ticker);
	const minBuyQty = signal.min_buy_qty ?? fallbackLot.minBuyQty;
	const buyStepQty = signal.buy_step_qty ?? fallbackLot.buyStepQty;
	const priceIncrement = signal.price_increment ?? "any";
	const plannedShares = plan?.progress.planned_shares ?? defaultPlannedShares;
	const recordingWithoutAllocation = !plan && plannedShares === 0;
	const bookedShares = plan?.progress.booked_shares ?? 0;
	const confirmedPending = plan?.confirmed_pending ?? null;
	const confirmedPendingShares = plan?.progress.confirmed_pending_shares ?? 0;

	const remainingAfterConfirm =
		plan?.progress.actionable_remaining_shares ??
		Math.max(0, plannedShares - bookedShares - confirmedPendingShares - (plan?.stopped_remaining_shares ?? 0));
	const remainingBeforeConfirm = remainingAfterConfirm + confirmedPendingShares;
	const activeLegs = useMemo(() => (plan?.legs ?? []).filter((leg) => leg.status === "active"), [plan?.legs]);
	const lastActiveLeg = activeLegs.at(-1);
	const lastBooking = useMemo(() => {
		if (!plan || !lastActiveLeg || !manualLedgerEvents || plan.account_id !== accountId) return null;
		const entries = manualLedgerEvents.filter((entry) => entry.event_id === lastActiveLeg.manual_entry_id);
		const entry = entries.length === 1 ? entries[0] : null;
		if (
			!entry ||
			entry.account_id !== accountId ||
			entry.account_kind !== "manual" ||
			entry.signal_id !== signal.signal_id ||
			entry.instrument_id !== plan.instrument_id ||
			entry.event_type !== plan.side ||
			entry.currency !== "CNY" ||
			entry.trade_date !== plan.earliest_executable_date ||
			entry.settlement_date !== plan.earliest_executable_date ||
			entry.executed_at !== lastActiveLeg.executed_at ||
			!matchesPostingAmounts(entry, {
				event_type: plan.side,
				quantity: lastActiveLeg.shares,
				price: lastActiveLeg.price,
				gross_amount: 0,
				fees: entry.fees,
				tax: entry.tax,
			})
		)
			return null;
		return entry;
	}, [accountId, lastActiveLeg, manualLedgerEvents, plan, signal.signal_id]);
	const hasConfirmedPending = confirmedPending !== null;

	const planPriceNum = plan ? Number(plan.plan_price) : signal.reference_price;
	const theoreticalStop = !plan ? defaultStopPrice : plan.stop_price == null ? null : Number(plan.stop_price);
	const [alternateStop, setAlternateStop] = useState("");
	const stopPriceNum = proposal?.stop ? Number(proposal.stop) : theoreticalStop;
	const precision = priceIncrement === 0.001 ? 3 : 2;
	const validStop =
		priceIncrement !== "any" &&
		Number(alternateStop) > 0 &&
		Number(alternateStop) < planPriceNum &&
		Number(Number(alternateStop).toFixed(precision)) === Number(alternateStop);
	const targetPriceNum = !plan ? defaultTargetPrice : plan.target_price == null ? null : Number(plan.target_price);

	const initialDraftReadRef = useRef<ReturnType<
		typeof readScopedSessionDraft<{ shares: string; price: string; executedAt: string }>
	> | null>(null);
	if (initialDraftReadRef.current === null) {
		initialDraftReadRef.current = readScopedSessionDraft<{ shares: string; price: string; executedAt: string }>(
			draftScope,
		);
	}
	const initialDraftRead = initialDraftReadRef.current;
	const [draftSharesStr, setDraftSharesStr] = useState<string>(() => {
		if (!confirmedPending && initialDraftRead.draft?.payload.shares) return initialDraftRead.draft.payload.shares;
		return String(confirmedPending?.shares ?? (remainingBeforeConfirm > 0 ? remainingBeforeConfirm : plannedShares));
	});
	const [draftPriceStr, setDraftPriceStr] = useState<string>(() => {
		if (!confirmedPending && initialDraftRead.draft?.payload.price) return initialDraftRead.draft.payload.price;
		return String(
			confirmedPending?.price ??
				(Number.isFinite(planPriceNum) && planPriceNum > 0 ? planPriceNum : signal.reference_price),
		);
	});
	const confirmAnchor = useRef<HTMLDivElement>(null);
	const restoreConfirm = useRef<string | null>(null);
	const timeInputRef = useRef<HTMLInputElement>(null);
	const [timeInvalid, setTimeInvalid] = useState(false);
	const [unconfirmedTime, setExecutedAtStr] = useState<string>(() => {
		if (!confirmedPending && initialDraftRead.draft?.payload.executedAt)
			return initialDraftRead.draft.payload.executedAt;
		return confirmedPending?.executed_at ?? DEFAULT_EXECUTED_AT;
	});
	const executedAtStr = confirmedPending ? (booking.executedAt ?? confirmedPending.executed_at) : unconfirmedTime;
	const [draftWarning, setDraftWarning] = useState<string | null>(() => {
		if (initialDraftRead.storageUnprotected) return "当前浏览器存储不可用 · 未提交草稿未受保护";
		return initialDraftRead.staleOriginNotice;
	});

	// Persist unconfirmed draft inputs only on explicit user edits so async hydration never overwrites sessionStorage.
	const persistDraft = (nextShares: string, nextPrice: string, nextExecutedAt: string) => {
		if (hasConfirmedPending || writesUnavailable) return;
		const res = writeScopedSessionDraft(
			draftScope,
			{ shares: nextShares, price: nextPrice, executedAt: nextExecutedAt },
			draftOrigin,
		);
		if (res.storageUnprotected) {
			setDraftWarning("当前浏览器存储不可用 · 未提交草稿未受保护");
		}
	};

	// Reset local draft inputs cleanly when switching signal or when server booked/confirmed totals change,
	// while preserving explicitly restored drafts from "撤回本笔确认" or "撤销第 N 笔登记" across the refetch.
	const planSyncKey = `${accountId}|${signal.signal_id}|${plan?.plan_id ?? "none"}|${bookedShares}|${confirmedPending?.shares ?? 0}|${confirmedPending?.executed_at ?? ""}`;
	useEffect(() => {
		void planSyncKey;
		if (awaitingFacts || unverified) return;
		setTimeInvalid(false);
		if (confirmedPending) {
			restoredDraftRef.current = null;
			setDraftSharesStr(String(confirmedPending.shares));
			setDraftPriceStr(String(confirmedPending.price));

			return;
		}
		if (
			restoredDraftRef.current &&
			restoredDraftRef.current.signalId === signal.signal_id &&
			restoredDraftRef.current.planId === plan?.plan_id &&
			restoredDraftRef.current.version === plan?.plan_version
		) {
			const restored = restoredDraftRef.current;
			const save = writeScopedSessionDraft(
				draftScope,
				{ shares: restored.shares, price: restored.price, executedAt: restored.executedAt },
				draftOrigin,
			);
			if (!save.storageUnprotected) restoredDraftRef.current = null;
			setDraftSharesStr(restored.shares);
			setDraftPriceStr(restored.price);
			setExecutedAtStr(restored.executedAt);
			return;
		}
		const saved = readScopedSessionDraft<{ shares: string; price: string; executedAt: string }>(draftScope);
		if (saved.draft) {
			setDraftSharesStr(saved.draft.payload.shares);
			setDraftPriceStr(saved.draft.payload.price);
			setExecutedAtStr(saved.draft.payload.executedAt);
			setDraftWarning(null);
			return;
		}
		if (saved.storageUnprotected) {
			setDraftWarning("当前浏览器存储不可用 · 未提交草稿未受保护");
		} else {
			setDraftWarning(saved.staleOriginNotice);
		}
		restoredDraftRef.current = null;
		setExecutedAtStr(DEFAULT_EXECUTED_AT);
		setDraftSharesStr(String(Math.max(0, plannedShares - bookedShares)));
		setDraftPriceStr(String(Number.isFinite(planPriceNum) && planPriceNum > 0 ? planPriceNum : signal.reference_price));
	}, [
		bookedShares,
		confirmedPending,
		draftScope,
		planPriceNum,
		planSyncKey,
		unverified,
		awaitingFacts,
		plan?.plan_id,
		plan?.plan_version,
		plannedShares,
		signal.reference_price,
		draftOrigin,
		signal.signal_id,
	]);

	const draftSharesNum = Number(draftSharesStr);
	const draftPriceNum = Number(draftPriceStr) || 0;
	const canEnterFill = recordingWithoutAllocation || remainingBeforeConfirm > 0;
	const quantityError =
		!hasConfirmedPending &&
		canEnterFill &&
		(!/^\d+$/.test(draftSharesStr) ||
			!Number.isSafeInteger(draftSharesNum) ||
			draftSharesNum < 1 ||
			(!recordingWithoutAllocation && draftSharesNum > remainingBeforeConfirm))
			? recordingWithoutAllocation
				? "请填写真实成交的正整数股数"
				: `请填 1 至 ${remainingBeforeConfirm} 股的整数`
			: null;
	const trialShares = hasConfirmedPending
		? confirmedPendingShares
		: quantityError
			? null
			: canEnterFill
				? draftSharesNum
				: 0;
	useEffect(() => {
		onDraftSharesChange?.(
			!hasConfirmedPending && !quantityError && trialShares !== null && trialShares > 0 ? trialShares : null,
		);
	}, [onDraftSharesChange, hasConfirmedPending, quantityError, trialShares]);
	const validNewBuy =
		trialShares !== null && trialShares > 0 && floorSharesToLot(trialShares, minBuyQty, buyStepQty) === trialShares;

	// 4dp 1R calculation (US 8: prevents 1.0012% from rounding to 1.00%)
	const riskEval = useMemo(() => {
		if (trialShares === null) return null;
		const sharesFor1R = trialShares;
		const orderWeightPct = totalEquity > 0 ? ((sharesFor1R * Math.max(draftPriceNum, 0)) / totalEquity) * 100 : 0;
		const projectedIndustryWeightPct = Number(
			Math.max(
				0,
				side === "sell"
					? (existingIndustryWeightPct ?? 0) - orderWeightPct
					: (existingIndustryWeightPct ?? 0) + orderWeightPct,
			).toFixed(2),
		);
		if (
			totalEquity <= 0 ||
			stopPriceNum === null ||
			!Number.isFinite(stopPriceNum) ||
			draftPriceNum <= stopPriceNum ||
			sharesFor1R <= 0
		) {
			return {
				risk1rCny: null as number | null,
				riskPct4dp: null as number | null,
				exceedsBudget: false,
				excessCny: 0,
				industryWeightPct: projectedIndustryWeightPct,
			};
		}
		const trial = simulatePreTrade1R({
			entryPrice: draftPriceNum,
			stopPrice: stopPriceNum,
			shares: sharesFor1R,
			navCny: totalEquity,
			instrumentCode: signal.ticker,
		});
		return {
			risk1rCny: trial.stopLossRisk.toNumber(),
			riskPct4dp: trial.riskPct.toNumber(),
			exceedsBudget: trial.isOverBudget,
			excessCny: trial.excessRiskCny.toNumber(),
			industryWeightPct: projectedIndustryWeightPct,
		};
	}, [trialShares, draftPriceNum, existingIndustryWeightPct, signal.ticker, side, stopPriceNum, totalEquity]);

	useEffect(() => {
		if (
			!unverified ||
			unverified.kind === "submitting" ||
			awaitingFacts ||
			!plan ||
			!manualLedgerEvents ||
			plan.account_id !== accountId ||
			plan.signal_date !== signal.signal_date ||
			plan.plan_id !== unverified.planId ||
			plan.plan_version < unverified.version
		)
			return;
		if (unverified.kind !== "ledger") {
			if (!matchesFillReceipt(unverified, plan, signal.signal_id)) return;
			if (unverified.kind === "create") {
				restoredDraftRef.current = {
					planId: plan.plan_id,
					signalId: signal.signal_id,
					version: plan.plan_version,
					shares: String(unverified.shares),
					price: String(unverified.price),
					executedAt: unverified.executedAt,
				};
				onFeedback({ kind: "ok", text: "已核对创建回执，尚未确认成交。请核对原输入后手动确认。" });
			} else {
				clearScopedSessionDraftIfMatching({
					...draftScope,
					objectId: unverified.draftVersion === 0 ? signal.signal_id : draftScope.objectId,
					version: unverified.draftVersion,
				});
				onFeedback({
					kind: "ok",
					text: `已确认本笔成交待登记（${unverified.shares} 股 @ ¥${unverified.price}），尚未入账。核对费用、税额和时刻后登记。`,
				});
			}
			setUnverified(null);
			return;
		}
		const match = matchLedgerReceipt(unverified, plan, signal.signal_id, manualLedgerEvents);
		if (!match) return;
		const { event, leg } = match;
		if (unverified.targetLegId === null) {
			clearScopedSessionDraftIfMatching({ ...booking.scope, version: unverified.version - 1 });
		}
		// A later edit or a new leg must never inherit this older draft.
		if (unverified.targetLegId && plan.plan_version === unverified.version && !plan.confirmed_pending) {
			const restored = { shares: String(leg.shares), price: String(leg.price), executedAt: leg.executed_at };
			const saved = writeScopedSessionDraft(draftScope, restored, draftOrigin);
			if (saved.storageUnprotected) setDraftWarning("当前浏览器存储不可用 · 未提交草稿未受保护");
			setDraftSharesStr(restored.shares);
			setDraftPriceStr(restored.price);
			setExecutedAtStr(restored.executedAt);
		}
		setUnverified(null);
		onFeedback({
			kind: "ok",
			text: `已核对${unverified.targetLegId ? "冲正" : "登记"}回执 ${event.event_id}${unverified.targetLegId === null ? ` · 费用 ¥${event.fees} · 税额 ¥${event.tax} · 净额 ¥${event.net_cash}` : ""} · ${formatPlanProgressShort(plan.progress)}。`,
		});
	}, [
		unverified,
		setUnverified,
		signal.signal_date,
		awaitingFacts,
		plan,
		accountId,
		signal.signal_id,
		draftOrigin,
		manualLedgerEvents,
		booking.scope,
		onFeedback,
		draftScope,
	]);

	const [conflict, setConflict] = useState<{ signalId: string; account: string; input: string } | null>(null);
	const blocked = conflict?.signalId === signal.signal_id && conflict.account === accountId;
	const nextDraft = !blocked && !unverified && bookedShares > 0 && !hasConfirmedPending && canEnterFill;
	const netCents =
		confirmedPending && booking.valid && confirmedPending.shares === confirmedPendingShares
			? tradeCashChangeCents({
					event_type: side,
					quantity: confirmedPending.shares,
					price: confirmedPending.price,
					fees: booking.fees,
					tax: booking.tax,
				})
			: null;
	const lastNetCents = lastBooking ? ledgerCashCents(lastBooking.net_cash) : null;
	const showBooking = plan && hasConfirmedPending && !blocked && !unverified && !writesUnavailable;
	const projectedCash =
		showBooking && ledgerCash && netCents !== null && plan.earliest_executable_date <= ledgerCash.day
			? ledgerCash.availableCents + netCents
			: null;
	const preserveOnConflict = (error: unknown) => {
		if (error instanceof ApiError && error.status === 409) {
			setConflict({
				signalId: signal.signal_id,
				account: accountId,
				input: `${draftSharesStr} 股 × ${draftPriceStr} 元 · ${executedAtStr}${confirmedPending ? ` · 费用 ¥${booking.fees} · 税额 ¥${booking.tax}` : ""}`,
			});
		}
	};
	const invalidateAll = async () => {
		await Promise.all([
			queryClient.invalidateQueries({ queryKey: signalPlanKeys.all }),
			queryClient.invalidateQueries({ queryKey: signalsKeys.all }),
			queryClient.invalidateQueries({ queryKey: tradingKeys.all }),
			queryClient.invalidateQueries({ queryKey: riskKeys.all }),
		]);
	};

	const newPlanInput = (planId: string) => {
		const cleanAccountId = accountId.trim();
		if (!cleanAccountId) {
			throw new Error("请先选择或创建实盘账户后再创建执行计划");
		}
		const basis =
			signal.basis_close_date ?? (signal.intended_trade_date > signal.signal_date ? signal.signal_date : null);
		if (!basis) throw new Error("缺少信号依据日，请核对原始回执");
		return {
			plan_id: planId,
			account_id: cleanAccountId,
			signal_id: signal.signal_id,
			strategy_id: signal.strategy_id,
			signal_date: signal.signal_date,
			basis_close_date: basis,
			earliest_executable_date: signal.intended_trade_date || signal.signal_date,
			instrument_id: signal.instrument_id,
			side,
			planned_shares: recordingWithoutAllocation ? draftSharesNum : plannedShares,
			plan_price: draftPriceNum,
			stop_price: stopPriceNum,
			target_price: targetPriceNum,
			risk_1r: riskEval?.risk1rCny ?? null,
		};
	};

	const checkedTime = (): string => {
		if (!/^(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$/.test(executedAtStr)) {
			setTimeInvalid(true);
			timeInputRef.current?.focus();
			throw new Error("请按 HH:MM:SS 填写有效成交时刻，例如 10:10:00");
		}
		return executedAtStr;
	};

	const confirmMutation = useMutation({
		networkMode: "always",
		retry: false,
		onMutate: () => queryClient.cancelQueries({ queryKey: comparisonKey }),
		mutationFn: async () => {
			if (writesUnavailable) throw new Error("当前只读，无法确认成交");
			if (quantityError || !canEnterFill) throw new Error(quantityError ?? "无未确认余量");
			if (!Number.isFinite(draftPriceNum) || draftPriceNum <= 0) {
				throw new Error("本笔成交价必须大于 0");
			}
			const executedAt = checkedTime();
			const planId = plan?.plan_id ?? `plan-${crypto.randomUUID()}`;
			const creation = plan ? null : newPlanInput(planId);
			const request: FillReceipt = {
				kind: "create",
				planId,
				version: 1,
				draftVersion: plan?.plan_version ?? 0,
				shares: draftSharesNum,
				price: draftPriceNum,
				executedAt,
			};
			let attempt = request;
			try {
				if (creation) setUnverified({ kind: "submitting", intent: request });
				const target = creation ? await upsertSignalPlan(creation) : plan;
				if (
					!target ||
					target.account_id !== accountId ||
					target.instrument_id !== signal.instrument_id ||
					target.signal_date !== signal.signal_date ||
					target.side !== side ||
					(creation && !matchesFillReceipt(request, target, signal.signal_id))
				) {
					throw new Error("创建回执与原计划身份不符");
				}
				if (!activePanel.current) return { receipt: creation ? request : null, unknown: false };
				attempt = { ...request, kind: "confirm", version: target.plan_version + 1 };
				setUnverified({ kind: "submitting", intent: attempt });
				const updated = await confirmSignalPlanLeg(planId, {
					account_id: accountId,
					expected_plan_version: target.plan_version,
					shares: draftSharesNum,
					price: draftPriceNum,
					executed_at: executedAt,
				});
				return { receipt: { ...attempt, version: updated.plan_version }, unknown: false };
			} catch (err) {
				if (!isRejectedWrite(err)) return { receipt: attempt, unknown: true };
				// Creation may have succeeded even when the second POST was explicitly rejected.
				const created = creation && attempt.kind === "confirm" ? request : null;
				setUnverified(created);
				if (created) await queryClient.invalidateQueries({ queryKey: signalPlanKeys.all });
				throw err;
			}
		},
		onSuccess: ({ receipt, unknown }) => {
			setUnverified(receipt);
			if (unknown)
				onFeedback({
					kind: "error",
					text: `${receipt?.kind === "create" ? "创建计划" : "确认成交"}结果未知，正在核对原计划，未重发。`,
				});
			return queryClient.invalidateQueries({ queryKey: signalPlanKeys.all });
		},
		onError: (err) => {
			preserveOnConflict(err);
			onFeedback({ kind: "error", text: `确认本笔成交失败：${describeApiError(err)}` });
		},
	});

	useLayoutEffect(() => {
		if (!restoreConfirm.current || awaitingFacts || confirmMutation.isPending || unverified) return;
		if (restoreConfirm.current === signal.signal_id && document.activeElement === document.body) {
			confirmAnchor.current?.querySelector<HTMLElement>('[role="checkbox"]')?.focus({ preventScroll: true });
		}
		restoreConfirm.current = null;
	}, [signal.signal_id, awaitingFacts, confirmMutation.isPending, unverified]);

	const withdrawMutation = useMutation({
		networkMode: "always",
		retry: false,
		onMutate: () => queryClient.cancelQueries({ queryKey: comparisonKey }),
		mutationFn: async () => {
			if (!plan) throw new Error("当前无已确认草稿");
			return withdrawSignalPlanConfirm(plan.plan_id, {
				account_id: accountId,
				expected_plan_version: plan.plan_version,
			});
		},
		onSuccess: (res) => {
			clearScopedSessionDraftIfMatching(booking.scope);
			restoredDraftRef.current = {
				planId: res.plan.plan_id,
				signalId: signal.signal_id,
				version: res.plan.plan_version,
				shares: String(res.cleared_shares),
				price: String(res.cleared_price),
				executedAt: res.cleared_executed_at,
			};
			onFeedback({
				kind: "ok",
				text: `已撤回本笔确认（${res.cleared_shares} 股退回草稿，零账本写入）。`,
			});
			return queryClient.invalidateQueries({ queryKey: signalPlanKeys.all });
		},
		onError: (err) => {
			preserveOnConflict(err);
			onFeedback({ kind: "error", text: `撤回确认失败：${describeApiError(err)}` });
		},
	});

	const verifyLedgerWrite = (operation: "登记" | "冲正", result?: { eventId: string }) => {
		const intent = ledgerIntent.current;
		if (!intent) return;
		ledgerIntent.current = null;
		setUnverified(result ? { ...intent, eventId: result.eventId } : intent);
		onFeedback(
			result
				? { kind: "ok", text: `已收到${operation}回执 ${result.eventId}，账户和计划待核。` }
				: { kind: "error", text: `${operation}结果未知，正在核对原回执，未重发。` },
		);
		return invalidateAll();
	};
	const rejectLedgerWrite = (err: unknown, operation: "登记" | "冲正") => {
		if (ledgerIntent.current && !isRejectedWrite(err)) return verifyLedgerWrite(operation);
		if (ledgerIntent.current) {
			ledgerIntent.current = null;
			setUnverified(null);
		}
		preserveOnConflict(err);
		onFeedback({
			kind: "error",
			text: `${operation === "登记" ? "登记分笔" : "撤销末笔登记"}失败：${describeApiError(err)}`,
		});
	};

	const bookMutation = useMutation({
		networkMode: "always",
		retry: false,
		onMutate: () => queryClient.cancelQueries({ queryKey: comparisonKey }),
		mutationFn: async () => {
			if (writesUnavailable) throw new Error("当前只读，无法登记成交");
			if (!plan?.confirmed_pending) throw new Error("请先勾选「已成交」确认本笔后再登记");
			if (!booking.valid) throw new Error("本笔费用与税额须为非负金额，最多两位小数");
			// Pass edited executed_at directly into /book so backend atomically overrides confirmed_pending without 409
			const normalizedTime = checkedTime();
			const editedExecutedAt = normalizedTime !== plan.confirmed_pending.executed_at ? normalizedTime : undefined;
			ledgerIntent.current = {
				kind: "ledger",
				key: `signal-book:${plan.plan_id}:v${plan.plan_version}:${crypto.randomUUID()}`,
				planId: plan.plan_id,
				version: plan.plan_version + 1,
				targetLegId: null,
				legSequence: plan.legs.reduce((last, leg) => Math.max(last, leg.leg_seq), 0) + 1,
				shares: plan.confirmed_pending.shares,
				price: plan.confirmed_pending.price,
				fees: booking.fees,
				tax: booking.tax,
				executedAt: normalizedTime,
			};
			setUnverified({ kind: "submitting", intent: ledgerIntent.current });
			return bookSignalPlanLeg(plan.plan_id, {
				actor: "trader",
				signal_id: signal.signal_id,
				trade_date: plan.earliest_executable_date,
				settlement_date: plan.earliest_executable_date,
				fees: booking.fees,
				tax: booking.tax,
				...(editedExecutedAt ? { executed_at: editedExecutedAt } : {}),
				note: `分批执行 ${signal.ticker} ${sideLabel}`,
				...(accountId ? { account_id: accountId } : {}),
				expected_plan_version: plan.plan_version,
				idempotency_key: ledgerIntent.current.key,
			});
		},
		onSuccess: (res) => verifyLedgerWrite("登记", { eventId: res.booked_leg.manual_entry_id }),
		onError: (err) => rejectLedgerWrite(err, "登记"),
	});

	const undoLastLegMutation = useMutation({
		networkMode: "always",
		retry: false,
		onMutate: () => queryClient.cancelQueries({ queryKey: comparisonKey }),
		mutationFn: async () => {
			if (writesUnavailable) throw new Error("当前只读，无法撤销登记");
			if (!plan) throw new Error("当前无可撤销记录");
			const targetLeg = activeLegs[activeLegs.length - 1];
			if (!targetLeg) throw new Error("当前无可撤销的有效已登记成交");
			ledgerIntent.current = {
				kind: "ledger",
				key: `signal-undo:${plan.plan_id}:${targetLeg.leg_id}:v${plan.plan_version}:${crypto.randomUUID()}`,
				planId: plan.plan_id,
				version: plan.plan_version + 1,
				targetLegId: targetLeg.leg_id,
			};
			setUnverified({ kind: "submitting", intent: ledgerIntent.current });
			return undoLastSignalPlanLeg(plan.plan_id, {
				actor: "trader",
				note: "撤销末笔分批登记（追加不可变 reversal 冲正）",
				...(accountId ? { account_id: accountId } : {}),
				expected_plan_version: plan.plan_version,
				target_leg_id: targetLeg.leg_id,
				idempotency_key: ledgerIntent.current.key,
			});
		},
		onSuccess: (res) => verifyLedgerWrite("冲正", { eventId: res.restored_draft.reversal_entry_id }),
		onError: (err) => rejectLedgerWrite(err, "冲正"),
	});

	const stopRemainingMutation = useMutation({
		networkMode: "always",
		retry: false,
		onMutate: () => queryClient.cancelQueries({ queryKey: comparisonKey }),
		mutationFn: async () => {
			if (writesUnavailable) throw new Error("当前只读，无法停止执行余量");
			if (!plan) throw new Error("当前无已保存执行计划");
			return stopSignalPlanRemaining(plan.plan_id, {
				reason: "用户主动停止执行剩余未确认数量",
				...(accountId ? { account_id: accountId } : {}),
				expected_plan_version: plan.plan_version,
			});
		},
		onSuccess: (updated) => {
			onFeedback({
				kind: "ok",
				text: `已停止执行余量 ${updated.stopped_remaining_shares} 股（原计划 ${updated.planned_shares} 股保留不变）。`,
			});
			return invalidateAll();
		},
		onError: (err) => {
			preserveOnConflict(err);
			onFeedback({ kind: "error", text: `停止执行余量失败：${describeApiError(err)}` });
		},
	});

	const [deleteTarget, setDeleteTarget] = useState<SignalPlanDetailResponse | null>(null);
	const deletePlanMutation = useMutation({
		networkMode: "always",
		retry: false,
		onMutate: () => queryClient.cancelQueries({ queryKey: comparisonKey }),
		mutationFn: async (target: SignalPlanDetailResponse) => {
			if (writesUnavailable) throw new Error("当前只读，无法删除计划");
			if (target !== plan || target.account_id !== accountId || target.confirmed_pending || target.legs.length)
				throw new Error("计划已变化，请重新核对");
			return deleteSignalPlan(target.plan_id, { account_id: accountId, expected_plan_version: target.plan_version });
		},
		onSuccess: () => {
			onFeedback({ kind: "ok", text: `已删除未入账执行计划 ${plan?.plan_id ?? ""}` });
			return invalidateAll();
		},
		onError: (err) => {
			preserveOnConflict(err);
			onFeedback({ kind: "error", text: `删除计划失败：${describeApiError(err)}` });
		},
	});

	const glyphState =
		bookedShares >= plannedShares && plannedShares > 0
			? "booked"
			: hasConfirmedPending
				? "simulated"
				: bookedShares > 0
					? "booked"
					: "planned";

	const progressText = plan
		? formatPlanProgressShort(plan.progress)
		: `计划 ${plannedShares} 股 · 余 ${remainingBeforeConfirm} 股`;

	const busy =
		!!unverified ||
		blocked ||
		deletePlanMutation.isPending ||
		(confirmMutation.isPending && !hasConfirmedPending) ||
		withdrawMutation.isPending ||
		bookMutation.isPending ||
		undoLastLegMutation.isPending;

	const comparisonMatrix = useMemo(
		() =>
			trialShares === null
				? null
				: buildPlanComparisonMatrix({
						lot: { minBuyQty, buyStepQty },
						instrumentCode: signal.ticker,
						side,
						plannedShares,
						draftShares: trialShares,
						planPrice: Number.isFinite(planPriceNum) && planPriceNum > 0 ? planPriceNum : signal.reference_price,
						draftPrice: draftPriceNum > 0 ? draftPriceNum : signal.reference_price,
						stopPrice: stopPriceNum,
						originalStop: theoreticalStop,
						totalEquity,
					}),
		[
			minBuyQty,
			buyStepQty,
			trialShares,
			draftPriceNum,
			planPriceNum,
			plannedShares,
			signal.ticker,
			side,
			signal.reference_price,
			stopPriceNum,
			theoreticalStop,
			totalEquity,
		],
	);

	const applyProposal = (shares: number, stop: string | null) => {
		if (!plan || !onProposalChange) return;
		onProposalChange({ planId: plan.plan_id, version: plan.plan_version, shares, stop });
		const next = String(shares);
		setDraftSharesStr(next);
		persistDraft(next, draftPriceStr, executedAtStr);
	};
	const source = signalSearch({
		...origin,
		mode: origin?.mode ?? "verify",
		signalId: signal.signal_id,
		accountId,
		signalDate: signal.signal_date,
		planId: plan?.plan_id,
		version: plan?.plan_version,
		date: valuationClock.as_of_date,
		phase: valuationClock.phase,
		generation: valuationClock.lake_generation_id,
		historical,
	});
	const riskSearch = {
		...valuationClock,
		plan_id: plan?.plan_id,
		account_id: accountId || undefined,
		signal_date: signal.signal_date,
		basis_close_date: plan?.basis_close_date ?? signal.basis_close_date ?? undefined,
		earliest_executable_date: plan?.earliest_executable_date ?? signal.intended_trade_date,
		plan_version: plan?.plan_version,
		shares: trialShares ?? undefined,
		price: draftPriceNum,
		returnTo: signalHref(source),
	};
	const riskLabel = plan ? "组合风险同一起点对比" : "独立风险试算（无计划）";
	const linkStyle =
		"col-start-2 row-start-1 inline-flex items-center gap-1 text-sm text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)";
	return (
		<section
			aria-label="分批执行计划与守恒控制"
			data-testid="signal-plan-execution-panel"
			className="space-y-1 bg-(--surface-canvas) px-4 py-1 text-sm"
		>
			<div className="grid grid-cols-[1fr_auto] items-start gap-x-2 gap-y-1 border-b border-(--border-subtle) pb-1">
				<h2 className="contents">
					<span className="flex items-center gap-2 text-sm font-medium text-(--text-primary)">
						<TriStateDecisionGlyph state={glyphState} label="单笔核对" />
						<strong className="text-base">
							{signal.name} · {sideLabel}
						</strong>
						<span className="font-tabular text-(--text-secondary)">{signal.ticker}</span>
					</span>
					<strong
						data-testid="signal-quantity-headline"
						className="col-span-2 row-start-2 font-tabular text-3xl leading-tight font-semibold text-(--text-primary)"
					>
						{blocked
							? "旧版计划 · 请重新核对"
							: unverified && unverified.kind !== "submitting"
								? "回执待核 · 暂停本笔操作"
								: hasConfirmedPending
									? `已成交 ${confirmedPendingShares} 股，待登记`
									: plan?.status === "vetoed" || signal.is_vetoed
										? "已否决，暂停执行"
										: plan?.stopped_remaining_shares && remainingBeforeConfirm === 0
											? `已登记 ${bookedShares} 股，余量已停止`
											: bookedShares > 0
												? remainingBeforeConfirm === 0
													? `已全部登记 ${bookedShares} 股`
													: `当前剩余 ${remainingBeforeConfirm} 股未确认，已登记 ${bookedShares} 股`
												: !plan
													? "待建计划"
													: `当前剩余 ${remainingBeforeConfirm} 股`}
					</strong>
				</h2>
				<p className="col-span-2 row-start-3 text-sm text-(--text-secondary)">
					{plan && `依据 ${plan.basis_close_date} 收盘 · `}信号 {signal.signal_date} · 最早执行{" "}
					{plan?.earliest_executable_date ?? signal.intended_trade_date}
				</p>
				{!accountId ? (
					<span className="col-start-2 row-start-1 text-sm text-(--text-secondary)">选择手工账户后可查看组合风险</span>
				) : quantityError ? null : router ? (
					<Link
						to="/portfolio/risk"
						search={riskSearch}
						className={linkStyle}
						data-testid="signal-risk-link"
						onClick={(event: React.MouseEvent<HTMLAnchorElement>) => {
							if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
							event.preventDefault();
							if (origin) onSaveReview?.(origin);
							useNavigationTrailStore.getState().pushFrame({
								route: "/portfolio/signals",
								destination: "/portfolio/risk",
								search: source,
								label: "次日信号",
								selectionKey: signal.signal_id,
								focusSelector: '[data-testid="signal-risk-link"]',
								clockSnapshot: { mode: clockMode, asOfDate: valuationClock.as_of_date, phase: valuationClock.phase },
								accountId: accountId || undefined,
								planId: plan?.plan_id,
								planVersion: plan?.plan_version,
							});
							void router
								.navigate({ to: "/portfolio/signals", search: source, replace: true, resetScroll: false })
								.then(() => router.navigate({ to: "/portfolio/risk", search: riskSearch }));
						}}
					>
						<span>{riskLabel}</span>
						<DittoIcon name="arrow-right" size={12} />
					</Link>
				) : (
					<a
						className={linkStyle}
						href={`/portfolio/risk?${new URLSearchParams(Object.entries(riskSearch).flatMap(([key, value]) => (value == null ? [] : [[key, String(value)]])))}`}
					>
						{riskLabel}
						<DittoIcon name="arrow-right" size={12} />
					</a>
				)}
			</div>

			{unverified && unverified.kind !== "submitting" && (
				<div role="alert" className="text-sm text-(--status-danger-fg)">
					原回执尚未核实，暂停本笔操作。
					{unverified.kind === "ledger"
						? `请重读计划 ${unverified.planId} 的${unverified.targetLegId ? "冲正" : "登记"}记录与账户流水，核实前请勿重交。`
						: `请核对计划 ${unverified.planId}，原输入 ${unverified.shares} 股 × ${unverified.price} 元 · ${unverified.executedAt}。`}
					<Button
						type="button"
						size="xs"
						variant="secondary"
						onClick={
							unverified.kind === "ledger"
								? invalidateAll
								: () => queryClient.invalidateQueries({ queryKey: signalPlanKeys.all })
						}
					>
						核对回执
					</Button>
				</div>
			)}
			{blocked && (
				<div
					role="alert"
					data-testid="signal-plan-ledger-conflict"
					className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--status-danger-fg)/40 bg-(--status-danger-bg) px-2.5 py-1.5 text-sm text-(--status-danger-fg)"
				>
					<span>
						账本或计划已冲突（{accountName || accountId} ·{" "}
						{plan ? `${plan.plan_id} v${plan.plan_version}` : signal.signal_id}
						），未写入动作。本页输入：{conflict.input}。
					</span>
					<span className="flex flex-wrap items-center gap-2">
						{accountId &&
							(router ? (
								<Link
									to="/portfolio/accounts"
									search={{ tab: "manual", account_id: accountId, session_id: undefined }}
									className="text-(--text-link) underline underline-offset-2"
								>
									查看新账
								</Link>
							) : (
								<a
									href={`/portfolio/accounts?tab=manual&account_id=${encodeURIComponent(accountId)}`}
									className="text-(--text-link) underline underline-offset-2"
								>
									查看新账
								</a>
							))}
						<Button
							type="button"
							size="xs"
							variant="secondary"
							onClick={async () => {
								try {
									await invalidateAll();
									setConflict(null);
									onFeedback({ kind: "ok", text: "已重读账本、计划与风险数据。请先核对并生成新预览，原操作未重发。" });
								} catch (err: unknown) {
									onFeedback({ kind: "error", text: `重读失败，${describeApiError(err)}` });
								}
							}}
						>
							重新核对计划
						</Button>
					</span>
				</div>
			)}
			{draftWarning && (
				<div
					role="status"
					data-testid="signal-plan-draft-warning"
					className="rounded-(--radius-3) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-2.5 py-1.5 text-xs text-(--status-warn-fg)"
				>
					{draftWarning}
				</div>
			)}

			{/* Share conservation 100-share segmented scale */}
			<ShareConservationScale
				plannedShares={plannedShares}
				bookedShares={bookedShares}
				confirmedPendingShares={confirmedPendingShares}
				draftShares={
					!hasConfirmedPending && !quantityError && trialShares !== null && trialShares > 0 ? trialShares : 0
				}
				locked={signal.is_vetoed || plan?.status === "vetoed"}
				stoppedShares={plan?.stopped_remaining_shares ?? 0}
			/>

			{batchLine && !blocked && !staleProposal && !unverified && (
				<div className="flex flex-wrap items-baseline gap-x-3 font-tabular text-sm" data-testid="plan-batch-scope">
					<strong className="whitespace-nowrap">
						本批计入 {confirmedPendingShares + (batchLine.excluded ? 0 : batchLine.availableShares)} 股
					</strong>
					{batchLine.excluded ? (
						<span>暂不计入 {batchLine.availableShares} 股 · 只影响本批试算</span>
					) : hasConfirmedPending && batchLine.availableShares > 0 ? (
						<span>
							待登记 {confirmedPendingShares} 股 + 试算 {batchLine.availableShares} 股
						</span>
					) : null}
					{!hasConfirmedPending && !nextDraft && canEnterFill && trialShares !== null && (
						<span className="text-(--text-secondary)">本笔草稿 {trialShares} 股，未确认</span>
					)}
					{onShowBatch && (
						<button type="button" onClick={onShowBatch} className="ml-auto min-h-6 text-(--text-link) underline">
							查看批量范围
						</button>
					)}
				</div>
			)}
			{recordingWithoutAllocation && (
				<p role="status" className="text-(--status-warn-fg)">
					无可新报数量。如已实际成交，请按成交回执填写，仅供登记。
				</p>
			)}
			{lastActiveLeg && !blocked && !unverified && (
				<fieldset
					aria-label="上一笔登记回执"
					className="flex min-w-0 flex-wrap items-baseline gap-x-3 border-b border-(--border-subtle) pb-1 font-tabular"
				>
					<strong>上笔已登记 {lastActiveLeg.shares} 股</strong>
					<span className="wrap-anywhere">
						{accountName || accountId} · 当前计划 v{plan?.plan_version}
					</span>
					{lastBooking && lastNetCents !== null ? (
						<>
							<span>
								{lastBooking.trade_date} {lastBooking.executed_at}
							</span>
							<strong>净额 {formatCash(lastNetCents)}</strong>
							{ledgerCash && (
								<span>
									{ledgerCash.day} 账本可用 {formatCash(ledgerCash.availableCents)}
								</span>
							)}
						</>
					) : (
						<span>{lastActiveLeg.executed_at} · 账本净额待核</span>
					)}
				</fieldset>
			)}
			{/* Quantity & Price inputs (fixed geometry: 0px jump when crossing 1.00% 1R line) */}
			<div className="grid gap-2 sm:grid-cols-2">
				<label className="grid gap-1 text-(--text-secondary)">
					<span>
						本笔成交股数
						{nextDraft && (
							<strong id="next-fill-draft" className="ml-2 text-(--text-primary)">
								下一笔草稿 · 未确认
							</strong>
						)}
					</span>
					<input
						aria-label="本笔成交股数"
						data-testid="plan-draft-shares-input"
						type="number"
						step="1"
						min="1"
						aria-invalid={Boolean(quantityError)}
						aria-describedby={nextDraft ? "next-fill-draft plan-fill-quantity-hint" : "plan-fill-quantity-hint"}
						max={recordingWithoutAllocation ? undefined : remainingBeforeConfirm}
						disabled={
							hasConfirmedPending ||
							!!unverified ||
							writesUnavailable ||
							(!recordingWithoutAllocation && remainingBeforeConfirm <= 0)
						}
						value={draftSharesStr}
						onChange={(e) => {
							const next = e.currentTarget.value;
							setDraftSharesStr(next);
							persistDraft(next, draftPriceStr, executedAtStr);
						}}
						className={INPUT_CLASS}
					/>
					<span
						id="plan-fill-quantity-hint"
						data-testid="plan-remaining-after-book-hint"
						className={
							quantityError
								? "min-h-4 text-xs text-(--status-danger-fg)"
								: "min-h-4 font-data text-xs text-(--text-tertiary)"
						}
					>
						{quantityError ??
							(hasConfirmedPending
								? `本笔确认 ${confirmedPendingShares} 股 · 尚未入账`
								: remainingBeforeConfirm === 0
									? "无未确认余量"
									: `仅预览 · 若登记本笔草稿后余 ${remainingBeforeConfirm - draftSharesNum} 股`)}
					</span>
				</label>

				<label className="grid gap-1 text-(--text-secondary)">
					本笔成交价
					<input
						aria-label="本笔成交价"
						aria-describedby={nextDraft ? "next-fill-draft" : undefined}
						data-testid="plan-draft-price-input"
						type="number"
						step={priceIncrement}
						disabled={
							hasConfirmedPending ||
							!!unverified ||
							writesUnavailable ||
							(!recordingWithoutAllocation && remainingBeforeConfirm <= 0)
						}
						value={draftPriceStr}
						onChange={(e) => {
							const next = e.currentTarget.value;
							setDraftPriceStr(next);
							persistDraft(draftSharesStr, next, executedAtStr);
						}}
						className={INPUT_CLASS}
					/>
					<span className="min-h-4 font-data text-xs text-(--text-tertiary)">
						理论止损 {theoreticalStop !== null ? `¥${theoreticalStop}` : "未设"} · 目标{" "}
						{targetPriceNum !== null ? `¥${targetPriceNum}` : "未设"}
					</span>
				</label>
			</div>

			{/* Fixed-height 4dp 1R + SW L1 industry verdict strip BELOW price input (guarantees 0px input jump) */}
			<div
				data-testid="plan-1r-ratio-4dp"
				className="grid h-12 grid-cols-2 items-center gap-2 border-y border-(--border-subtle) bg-(--surface-panel-base) px-2.5 py-1 font-data tabular-nums"
			>
				<div className="min-w-0">
					<div className="truncate">
						<span className="text-(--text-tertiary)">单票 1R：</span>
						<span
							className={
								riskEval?.exceedsBudget
									? "font-semibold text-(--status-danger-fg)"
									: "font-medium text-(--text-primary)"
							}
						>
							{riskEval?.riskPct4dp != null
								? `${riskEval.riskPct4dp.toFixed(4)}% / 1% ${riskEval?.exceedsBudget ? "超限" : "限内"}`
								: "—"}
						</span>
					</div>
					<div className="h-4 truncate text-xs text-(--status-danger-fg)">
						{riskEval?.exceedsBudget ? `超预算 +¥${fmtMoney(riskEval.excessCny)}` : "\u00a0"}
					</div>
				</div>
				<div className="min-w-0 text-right">
					{!riskEval ? (
						<span>股数待修正，暂停试算</span>
					) : signal.asset_class && signal.asset_class !== "stock" ? (
						<span>申万行业限额不适用</span>
					) : existingIndustryWeightPct == null ? (
						<span>行业权重待核 · 缺完整持仓或行业资料</span>
					) : (
						<>
							<div className="truncate">
								<span className="text-(--text-secondary)">
									{signal.industry || "未分类"} {riskEval.industryWeightPct.toFixed(1)}% / 30%
								</span>{" "}
								<span
									className={
										riskEval.industryWeightPct > 30
											? "font-semibold text-(--status-danger-fg)"
											: "text-(--status-ok-fg)"
									}
								>
									{riskEval.industryWeightPct > 30 ? `超 ${(riskEval.industryWeightPct - 30).toFixed(1)} pp` : "限内"}
								</span>
							</div>
							<div className="h-4 truncate text-xs text-(--text-tertiary)">申万一级行业限额</div>
						</>
					)}
				</div>
			</div>

			{/* Show only the independent comparison columns. */}
			{plan && !hasConfirmedPending && side === "buy" && theoreticalStop != null && (
				<div className="flex flex-wrap items-center gap-2 text-xs">
					<label>
						替代止损申报价{" "}
						<input
							aria-label="替代止损申报价"
							type="number"
							min="0"
							step={priceIncrement}
							className="h-7 w-24 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-2 font-data"
							value={alternateStop}
							onChange={(e) => setAlternateStop(e.currentTarget.value)}
						/>
					</label>
					<Button
						size="xs"
						variant="outline"
						type="button"
						disabled={!validStop || writesUnavailable || busy || draftPriceNum !== planPriceNum || !validNewBuy}
						onClick={() => applyProposal(draftSharesNum, Number(alternateStop).toFixed(precision))}
					>
						按替代止损复算
					</Button>
					{!quantityError && canEnterFill && !validNewBuy && (
						<span>
							新买入须从 {minBuyQty} 股起，每次递增 {buyStepQty} 股。实际成交可按回执登记。
						</span>
					)}
					{alternateStop && !validStop && <span>需低于入场并符合最小价位 {signal.price_increment ?? "待核"}</span>}
				</div>
			)}
			{(proposal || staleProposal) && (
				<div className="flex flex-wrap items-center gap-2 text-sm" role="status">
					{proposal
						? `本次申报试算 ${proposal.shares} 股 × ${planPriceNum}${proposal.stop ? ` · 替代止损 ¥${proposal.stop}` : ""} · 原计划不变`
						: "计划已更新，请清除旧试算"}
					<Button
						type="button"
						size="xs"
						variant="outline"
						onClick={() => {
							onProposalChange?.(null);
							setAlternateStop("");
							const next = String(remainingAfterConfirm);
							setDraftSharesStr(next);
							persistDraft(next, draftPriceStr, executedAtStr);
						}}
					>
						恢复原计划试算
					</Button>
				</div>
			)}
			{comparisonMatrix && (
				<div className="space-y-0.5 border-b border-(--border-subtle) pb-0.5">
					<p
						className="truncate text-xs text-(--text-secondary)"
						title={
							ledgerCash
								? `共同起点现金 ${formatCash(ledgerCash.availableCents)}（${ledgerCash.day} 账本可用）· 仅本笔与整笔互斥，不可相加`
								: "仅本笔与整笔采用同一现金起点，互斥且不可相加"
						}
					>
						{ledgerCash
							? `起点现金 ${formatCash(ledgerCash.availableCents)}（${ledgerCash.day}）· 单笔与整笔互斥`
							: "单笔与整笔共用现金起点，互斥不可相加"}
					</p>
					<div className="overflow-x-auto">
						<table className="w-full border-collapse font-tabular text-sm [&_td]:py-0.5 [&_th]:py-0.5">
							<thead>
								<tr className="border-b border-(--border-subtle) text-right text-(--text-tertiary)">
									<th className="pr-2 text-left font-normal">核对项</th>
									<th className="px-1.5 font-normal">原计划</th>

									<th className="px-1.5 font-medium text-(--text-primary)">
										{hasConfirmedPending ? "成交待登记" : "当前试算"}
									</th>
									<th className="px-1.5 font-normal">{hasConfirmedPending ? "与整笔之差" : "较原计划"}</th>
								</tr>
							</thead>
							<tbody className="divide-y divide-(--border-subtle)/60">
								{comparisonMatrix.rows.map((row) => (
									<tr key={row.label} className="text-right">
										<td className="pr-2 text-left text-(--text-secondary)">{row.label}</td>
										<td className="px-1.5 text-(--text-tertiary)">{row.original}</td>

										<td className="px-1.5 font-medium text-(--text-primary)">{row.currentTrial}</td>
										<td className="px-1.5 text-(--text-secondary)">{row.vsOriginal}</td>
									</tr>
								))}
							</tbody>
						</table>
					</div>
					{(planPriceNum !== draftPriceNum || stopPriceNum !== theoreticalStop) && (
						<details className="text-xs text-(--text-secondary)">
							<summary>拆分成交价与数量影响</summary>
							{comparisonMatrix.rows.map((row) => (
								<p key={row.label}>
									{row.label} · 现价与当前止损按原量 {row.sameQty} · 仅调数量 {row.thisAdjustment}
								</p>
							))}
						</details>
					)}
					{!hasConfirmedPending && comparisonMatrix.shrink !== null && (
						<div className="flex flex-wrap items-center justify-between gap-1 pt-1">
							<span data-testid="plan-shrink-limit">
								预算上限 {comparisonMatrix.shrink.ceiling.toFixed(2)} 股 · 起报 {minBuyQty} 股，递增 {buyStepQty} 股 ·
								可新报 {comparisonMatrix.shrink.shares} 股
							</span>
							<Button
								type="button"
								size="xs"
								variant="default"
								data-testid="plan-shrink-1r-btn"
								disabled={
									writesUnavailable ||
									busy ||
									comparisonMatrix.shrink.shares === 0 ||
									draftPriceNum !== planPriceNum ||
									comparisonMatrix.shrink.shares > remainingAfterConfirm
								}
								onClick={() => {
									const amount = comparisonMatrix.shrink?.shares;
									if (amount === undefined || amount <= 0) return;
									if (plan) applyProposal(amount, proposal?.stop ?? null);
									else {
										setDraftSharesStr(String(amount));
										persistDraft(String(amount), draftPriceStr, executedAtStr);
									}
								}}
							>
								{comparisonMatrix.shrink.shares === 0 ? "不足起报量" : `试算缩至 ${comparisonMatrix.shrink.shares} 股`}
							</Button>
						</div>
					)}
				</div>
			)}

			{/* Muscle-Memory Keyboard Flow Strip:
			    [1. 已成交 checkbox] --1x Tab--> [2. 成交时刻 executed_at] --1x Tab--> [3. Primary "登记本笔..." button]
			    Zero stray focusable elements inserted between these three controls! */}
			<div className="rounded-(--radius-3) border border-(--border-default) bg-(--surface-strip) px-2 py-1.5 space-y-1">
				{showBooking && (
					<div id="booking-target" className="flex flex-wrap items-baseline justify-between gap-x-2 font-tabular">
						<strong className="wrap-anywhere">
							{accountName || accountId} · {signal.name} {signal.ticker} · 成交日 {plan.earliest_executable_date} · v
							{plan.plan_version}
						</strong>{" "}
						{ledgerCash && <span>账本日 {ledgerCash.day}</span>}
					</div>
				)}
				{hasConfirmedPending && (
					<div className="grid grid-cols-2 gap-2 text-(--text-secondary)">
						{(["fees", "tax"] as const).map((field) => (
							<label key={field} className="flex min-w-0 flex-wrap items-center gap-x-1 gap-y-0.5">
								<span>{field === "fees" ? "本笔费用（元）" : "本笔税额（元）"}</span>
								<input
									className={`${INPUT_CLASS} min-w-0 grow basis-28`}
									inputMode="decimal"
									value={booking[field]}
									disabled={busy || writesUnavailable}
									aria-invalid={!isTradeCharge(booking[field])}
									aria-describedby={!isTradeCharge(booking[field]) ? "booking-charge-error" : undefined}
									onChange={(event) => booking.update(field, event.currentTarget.value)}
								/>
							</label>
						))}
						{!booking.valid && (
							<p role="alert" id="booking-charge-error" className="col-span-2 text-(--status-danger-fg)">
								费用与税额须为非负金额，整数最多 12 位，小数最多 2 位。没有费用或税额请填 0。
							</p>
						)}
						{booking.notice && (
							<p role="alert" className="col-span-2">
								{booking.notice}
							</p>
						)}
						{booking.storageUnprotected && (
							<p role="alert" className="col-span-2">
								本笔时刻和费税未受保护，刷新后请重新核对。
							</p>
						)}
					</div>
				)}
				{showBooking && (
					<div id="booking-impact" className="flex flex-wrap justify-between gap-x-2 font-tabular">
						<span>{ledgerCash ? `账本可用 ${formatCash(ledgerCash.availableCents)}` : "账本可用现金待核"}</span>{" "}
						{netCents === null ? (
							"本笔净额待核"
						) : (
							<>
								<span>本笔净额 {formatCash(netCents, true)}</span>{" "}
								{projectedCash !== null &&
									(projectedCash < 0n ? (
										<strong className="text-(--status-danger-fg)">本笔缺口 {formatCash(-projectedCash)}</strong>
									) : (
										<strong>若登记后 {formatCash(projectedCash)}</strong>
									))}
							</>
						)}
					</div>
				)}
				<div className="grid grid-cols-1 items-end gap-2 sm:grid-cols-[auto_1fr_auto]">
					<div ref={confirmAnchor} className="inline-flex h-8 items-center font-medium text-(--text-primary)">
						<DittoCheckbox
							testId="plan-confirm-checkbox"
							ariaLabel="已成交"
							label="已成交"
							checked={hasConfirmedPending}
							disabled={busy || writesUnavailable || (!hasConfirmedPending && (!canEnterFill || !!quantityError))}
							onCheckedChange={(checked) => {
								if (busy) return;
								if (checked) {
									restoreConfirm.current = signal.signal_id;
									confirmMutation.mutate();
								} else {
									withdrawMutation.mutate();
								}
							}}
						/>
					</div>

					<label className="flex min-w-0 items-center gap-2 text-(--text-secondary)">
						<span className="shrink-0">{nextDraft ? "下一笔草稿时刻" : "成交时刻"}</span>
						<input
							aria-label="分笔成交时刻"
							ref={timeInputRef}
							aria-invalid={timeInvalid}
							aria-describedby={
								timeInvalid
									? "execution-time-error"
									: nextDraft
										? "next-fill-draft"
										: showBooking
											? "booking-target booking-impact"
											: undefined
							}
							onKeyDown={(event) => {
								if (
									event.key !== "Enter" ||
									event.nativeEvent.isComposing ||
									event.nativeEvent.keyCode === 229 ||
									event.repeat ||
									event.ctrlKey ||
									event.metaKey ||
									event.altKey ||
									event.shiftKey
								)
									return;
								event.preventDefault();
								event.stopPropagation();
								if (!busy && hasConfirmedPending && booking.valid) bookMutation.mutate();
							}}
							data-testid="plan-executed-at-input"
							type="text"
							placeholder="10:15:00"
							disabled={writesUnavailable || blocked || !!unverified}
							value={executedAtStr}
							onChange={(e) => {
								const next = e.currentTarget.value;
								setTimeInvalid(false);
								if (confirmedPending) {
									booking.update("executedAt", next);
									return;
								}
								setExecutedAtStr(next);
								persistDraft(draftSharesStr, draftPriceStr, next);
							}}
							className={`${INPUT_CLASS} min-w-0`}
						/>
					</label>

					<Button
						type="button"
						size="sm"
						variant="default"
						data-testid="plan-book-leg-btn"
						aria-describedby={showBooking ? "booking-target booking-impact" : undefined}
						disabled={!hasConfirmedPending || writesUnavailable || busy || !booking.valid}
						onClick={() => bookMutation.mutate()}
					>
						{bookMutation.isPending ? "登记中…" : `登记${signal.name.slice(0, 2)}${sideLabel} ${trialShares ?? "—"} 股`}
					</Button>
				</div>

				{timeInvalid && (
					<p role="alert" id="execution-time-error" className="text-sm text-(--status-danger-fg)">
						请按 HH:MM:SS 填写有效成交时刻，例如 10:10:00
					</p>
				)}

				{/* Secondary actions: strictly separated draft withdraw vs immutable reversal undo */}
				<div className="flex flex-wrap items-center justify-between gap-2 border-t border-(--border-subtle) pt-1">
					<div className="flex flex-wrap items-center gap-1.5">
						{hasConfirmedPending ? (
							<Button
								type="button"
								size="sm"
								variant="secondary"
								data-testid="plan-withdraw-confirm-btn"
								disabled={writesUnavailable || busy}
								onClick={() => withdrawMutation.mutate()}
							>
								撤回本笔确认 · {signal.name.slice(0, 2)} {confirmedPendingShares} 股回到草稿，不改账本
							</Button>
						) : (
							<>
								{!wholeVetoBlock(plan) && (
									<Button
										type="button"
										size="sm"
										variant="secondary"
										data-testid="plan-whole-veto-btn"
										disabled={writesUnavailable || busy || plan?.status === "vetoed"}
										onClick={onOpenVeto}
									>
										整笔否决
									</Button>
								)}
								<Button
									type="button"
									size="sm"
									variant="outline"
									data-testid="plan-1r-resize-btn"
									disabled={writesUnavailable || busy}
									onClick={onOpen1RResize}
								>
									{plan ? "1R 试算" : "1R 改量"}
								</Button>
								{plan && plan.legs.length === 0 && (
									<Button
										type="button"
										size="sm"
										variant="destructive"
										data-testid="plan-delete-pending-btn"
										disabled={writesUnavailable || busy}
										onClick={() => setDeleteTarget(plan)}
									>
										{deletePlanMutation.isPending ? "删除中…" : "删除待执行计划"}
									</Button>
								)}
								{deleteTarget && deleteTarget === plan && !writesUnavailable && !busy && (
									<Dialog open onOpenChange={(open) => !open && setDeleteTarget(null)}>
										<DialogContent role="alertdialog">
											<DialogTitle>删除待执行计划？</DialogTitle>
											<DialogDescription>
												账户 {accountId} · {signal.name}（{signal.ticker}）{sideLabel} {deleteTarget.planned_shares} 股
												· 版本 {deleteTarget.plan_version}。删除后无法恢复，账户流水不变。
											</DialogDescription>
											<DialogFooter>
												<Button type="button" variant="outline" onClick={() => setDeleteTarget(null)}>
													取消
												</Button>
												<Button
													type="button"
													variant="destructive"
													onClick={() => {
														setDeleteTarget(null);
														deletePlanMutation.mutate(deleteTarget);
													}}
												>
													确认删除
												</Button>
											</DialogFooter>
										</DialogContent>
									</Dialog>
								)}
							</>
						)}
					</div>

					{plan && (plan.stopped_remaining_shares ?? 0) > 0 && (
						<span className="text-xs text-(--text-secondary)" data-testid="plan-stopped-remaining-badge">
							已停止执行余量 {plan.stopped_remaining_shares} 股
							{plan.stopped_remaining_reason ? `（${plan.stopped_remaining_reason}）` : ""}
						</span>
					)}
					{plan && bookedShares > 0 && remainingAfterConfirm > 0 && !hasConfirmedPending && (
						<Button
							type="button"
							size="sm"
							variant="outline"
							data-testid="plan-stop-remaining-btn"
							disabled={writesUnavailable || busy || stopRemainingMutation.isPending}
							onClick={() => stopRemainingMutation.mutate()}
						>
							{stopRemainingMutation.isPending ? "处理中…" : "停止执行余量"}
						</Button>
					)}
					{activeLegs.length > 0 && (
						<Button
							type="button"
							size="sm"
							variant="outline"
							data-testid="plan-undo-last-leg-btn"
							disabled={hasConfirmedPending || writesUnavailable || busy}
							title={hasConfirmedPending ? "存在待登记确认腿，已锁定撤销旧笔" : undefined}
							onClick={() => undoLastLegMutation.mutate()}
						>
							撤销第 {activeLegs.at(-1)?.leg_seq} 笔登记 · 冲正{signal.name.slice(0, 2)}
							{sideLabel} {activeLegs.at(-1)?.shares} 股
						</Button>
					)}
				</div>
				{hasConfirmedPending && activeLegs.length > 0 && (
					<p className="text-xs text-(--status-warn-fg)">
						当前存在待登记成交，已锁定「撤销第 {activeLegs.at(-1)?.leg_seq}{" "}
						笔登记」以防误撤历史分笔；如需撤销旧笔请先「撤回本笔确认」。
					</p>
				)}
			</div>

			{/* Active & Reversed Booked Legs Audit Trail (target-fill reversal sits inline next to last active leg) */}
			{plan && plan.legs.length > 0 && (
				<details className="space-y-1 border-t border-(--border-subtle)">
					<summary className="min-h-6 cursor-pointer font-medium text-(--text-secondary)">
						分笔流水 · {progressText}
						{plan.legs.length > activeLegs.length && ` · 已冲正 ${plan.legs.length - activeLegs.length} 笔`}
					</summary>
					<ul className="divide-y divide-(--border-subtle) rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas)">
						{plan.legs.map((leg) => {
							const isLastActive = lastActiveLeg?.leg_id === leg.leg_id;
							const cumAfterUndo = Math.max(0, bookedShares - leg.shares);
							return (
								<li
									key={leg.leg_id}
									className={`flex flex-wrap items-center justify-between gap-2 px-2.5 py-1.5 font-data text-xs ${
										leg.status === "reversed" ? "line-through text-(--text-tertiary)" : "text-(--text-primary)"
									}`}
								>
									<span>
										#{leg.leg_seq} · {leg.shares} 股 @ ¥{leg.price} · {leg.executed_at}
									</span>
									<span className="inline-flex items-center gap-2 text-(--text-tertiary)">
										<span>
											{leg.status === "reversed"
												? `已冲正 (${leg.reversal_entry_id ?? "reversal"})`
												: `入账 ${leg.manual_entry_id}`}
										</span>
										{isLastActive && (
											<Button
												type="button"
												size="xs"
												variant="outline"
												disabled={hasConfirmedPending || writesUnavailable || busy}
												title={`撤后累计 ${cumAfterUndo} 股`}
												onClick={() => undoLastLegMutation.mutate()}
											>
												撤销第 {leg.leg_seq} 笔 · {leg.shares} 股（撤后 {cumAfterUndo}）
											</Button>
										)}
									</span>
								</li>
							);
						})}
					</ul>
				</details>
			)}
		</section>
	);
}
