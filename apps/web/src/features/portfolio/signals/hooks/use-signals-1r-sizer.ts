import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type Dispatch, type SetStateAction, useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
	computeLocalPreTrade1R,
	type PreTrade1RApplyPayload,
	type PreTrade1RCalcInput,
	type PreTrade1RServerResult,
} from "@/components/data";
import { refreshManualAccount, type SignalQueueRow, signalsKeys } from "@/entities/account";
import type { QueryClockPhase } from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";
import { recordManualAccountEvent } from "../../api/manual-accounts";
import { sizePreTrade1R } from "../../api/signals";
import type { BasketReview } from "../model/basket-review";
import {
	DEFAULT_1R_CAPITAL,
	DEFAULT_1R_RISK_PCT,
	DEFAULT_1R_STOP_RATIO,
	DEFAULT_1R_TARGET_RATIO,
	defaultPlanForSignal,
	type ManualFillDraft,
	makeFillDraftKey,
	mintFillIdempotencyKey,
	resolveSignalSide,
	type SignalFeedback,
	type SignalPlanParams,
} from "../model/signals-view-model";
import { signalsQueries } from "../queries/signals-queries";

export interface UseSignals1RSizerOptions {
	readonly savedReview: BasketReview | null;
	readonly signalDate: string;
	readonly valuationDate: string;
	readonly clockPhase: QueryClockPhase;
	readonly isHistoricalReadOnly: boolean;
	readonly effectiveManualId: string;
	readonly activeManualAccountName: string;
	readonly manualLedgerTotalValue: number;
	readonly manualLedgerAvailableCash: number;
	readonly hasManualLedger?: boolean | undefined;
	readonly baseSignals: readonly SignalQueueRow[];
	readonly selectedSignal: SignalQueueRow | null;
	readonly manualFillStatus: (row: SignalQueueRow) => "checking" | "unplanned" | "changed" | "planned";
	readonly onSelectSignalId: (signalId: string) => void;
	readonly onBeforeOpenFillDraft: () => void;
	readonly onFeedback: Dispatch<SetStateAction<SignalFeedback | null>>;
}

/**
 * 事前 1R 仓位试算、整手可买性诊断与实盘成交录单控制器。
 * 统一 PreTrade1RCalculator 与行内「记入实盘成交」的单一资金/风险/止损口径，
 * 并维护按 (manualAccountId, signalDate) 隔离的录单草稿与幂等键。
 */
export function useSignals1RSizer({
	savedReview,
	valuationDate,
	signalDate,
	clockPhase,
	isHistoricalReadOnly,
	effectiveManualId,
	activeManualAccountName,
	manualLedgerTotalValue,
	manualLedgerAvailableCash,
	hasManualLedger = false,
	baseSignals,
	selectedSignal,
	manualFillStatus,
	onSelectSignalId,
	onBeforeOpenFillDraft,
	onFeedback,
}: UseSignals1RSizerOptions) {
	const queryClient = useQueryClient();
	const [serverSizeResult, setServerSizeResult] = useState<PreTrade1RServerResult | null>(null);
	const sizeRequestSeqRef = useRef(0);
	const selectedSignalIdRef = useRef<string | null>(null);
	selectedSignalIdRef.current = selectedSignal?.signal_id ?? null;
	const effectiveManualIdRef = useRef(effectiveManualId);
	effectiveManualIdRef.current = effectiveManualId;
	const [fillDraft, setFillDraft] = useState<ManualFillDraft | null>(null);
	const [capitalOverride, setCapitalOverride] = useState<{
		readonly accountId: string;
		readonly value: string;
	} | null>(() =>
		savedReview?.sizing?.capitalOverride
			? { accountId: effectiveManualId, value: savedReview.sizing.capitalOverride }
			: null,
	);
	const [riskPctStr, setRiskPctStr] = useState(savedReview?.sizing?.riskPct ?? String(DEFAULT_1R_RISK_PCT));
	const [signalPlanEdits, setSignalPlanEdits] = useState<Record<string, SignalPlanParams>>(() => {
		const edits: Record<string, SignalPlanParams> = {};
		for (const row of savedReview?.lines ?? []) {
			if (row.localPlan)
				edits[makeFillDraftKey(effectiveManualId, signalDate, row.instrumentId, row.signalId)] = row.localPlan;
		}
		return edits;
	});
	const [standalonePlan, setStandalonePlan] = useState<SignalPlanParams>({
		entry: "10",
		stop: "9.2",
		target: "11.8",
	});
	const [standaloneCalcOpen, setStandaloneCalcOpen] = useState(false);

	const resetInputs = useCallback(() => {
		setCapitalOverride(null);
		setRiskPctStr(String(DEFAULT_1R_RISK_PCT));
		setSignalPlanEdits({});
	}, []);
	const scope = JSON.stringify([effectiveManualId, signalDate]);
	const lastScope = useRef(scope);
	useLayoutEffect(() => {
		if (lastScope.current === scope) return;
		lastScope.current = scope;
		resetInputs();
	}, [scope, resetInputs]);

	const override = capitalOverride?.accountId === effectiveManualId ? capitalOverride : null;
	const hypothetical = !effectiveManualId || override !== null;
	const ledgerEquity =
		hasManualLedger && Number.isFinite(manualLedgerTotalValue) ? Number(manualLedgerTotalValue.toFixed(2)) : "";
	const effectiveCapitalStr = override?.value ?? String(effectiveManualId ? ledgerEquity : DEFAULT_1R_CAPITAL);
	const amount = Number(effectiveCapitalStr);
	const effectiveCapitalNum = Number.isFinite(amount) && amount > 0 ? amount : 0;
	const effectiveStartingCash = hypothetical
		? effectiveCapitalNum
		: hasManualLedger && Number.isFinite(manualLedgerAvailableCash)
			? manualLedgerAvailableCash
			: 0;

	// A manual ledger event cannot advance a saved plan's fill progress.
	const draftRow = fillDraft?.row;
	const draftStatus = useMemo(() => draftRow && manualFillStatus(draftRow), [draftRow, manualFillStatus]);
	useLayoutEffect(() => {
		if (!fillDraft) return;
		if (fillDraft.accountId !== effectiveManualId || fillDraft.signalDate !== signalDate) {
			setFillDraft(null);
			onFeedback({ kind: "ok", text: "目标 Manual 账户或信号日已变更，原录单草稿已自动清空隔离。" });
		} else if (draftStatus === "planned" || draftStatus === "changed") {
			setFillDraft(null);
			onFeedback({
				kind: "ok",
				text:
					draftStatus === "planned"
						? `${fillDraft.row.ticker} 已有计划，已关闭独立录单。请核对原计划后登记。`
						: `${fillDraft.row.ticker} 原信号或计划归属已变化，已关闭独立录单。请重新核对。`,
			});
		}
	}, [effectiveManualId, fillDraft, draftStatus, onFeedback, signalDate]);

	const getPlanForRow = useCallback(
		(row: SignalQueueRow): SignalPlanParams => {
			const planKey = makeFillDraftKey(effectiveManualId, signalDate, row.instrument_id, row.signal_id);
			return signalPlanEdits[planKey] ?? defaultPlanForSignal(row);
		},
		[effectiveManualId, signalDate, signalPlanEdits],
	);

	const activePlan = useMemo<SignalPlanParams>(
		() => (selectedSignal ? getPlanForRow(selectedSignal) : standalonePlan),
		[getPlanForRow, selectedSignal, standalonePlan],
	);

	const valuationKey = JSON.stringify([
		signalDate,
		valuationDate,
		clockPhase,
		selectedSignal?.signal_id,
		effectiveManualId,
		hypothetical,
		effectiveCapitalStr,
		effectiveStartingCash,
		riskPctStr,
		activePlan,
	]);
	const valuationRef = useRef(valuationKey);
	useLayoutEffect(() => {
		if (valuationRef.current !== valuationKey) {
			valuationRef.current = valuationKey;
			sizeRequestSeqRef.current += 1;
			setServerSizeResult(null);
			onFeedback((current) => (current?.source === "sizing" ? null : current));
		}
	}, [valuationKey, onFeedback]);
	// Local sizing is also used for unselected rows in the pre-open check.
	const sizedSignalId = serverSizeResult && valuationRef.current === valuationKey ? selectedSignal?.signal_id : null;
	const sizingForRow = useCallback(
		(row: SignalQueueRow) => {
			if (serverSizeResult && row.signal_id === sizedSignalId) return serverSizeResult;
			const plan = getPlanForRow(row);
			const target = plan.target.trim() ? Number(plan.target) : null;
			const local = computeLocalPreTrade1R({
				totalCapital: effectiveCapitalNum,
				availableCash: effectiveStartingCash,
				maxPositionWeight: 0.25,
				riskPct: Number(riskPctStr) / 100,
				entryPrice: Number(plan.entry),
				stopPrice: Number(plan.stop),
				targetPrice: target !== null && Number.isFinite(target) ? target : null,
				instrumentCode: row.ticker,
			});
			return local.valid ? local : null;
		},
		[effectiveCapitalNum, effectiveStartingCash, getPlanForRow, riskPctStr, serverSizeResult, sizedSignalId],
	);
	const activeSizing = useMemo(() => selectedSignal && sizingForRow(selectedSignal), [selectedSignal, sizingForRow]);

	const updateActivePlanField = useCallback(
		(field: keyof SignalPlanParams, value: string) => {
			if (selectedSignal) {
				const planKey = makeFillDraftKey(
					effectiveManualId,
					signalDate,
					selectedSignal.instrument_id,
					selectedSignal.signal_id,
				);
				setSignalPlanEdits((prev) => {
					const base = prev[planKey] ?? defaultPlanForSignal(selectedSignal);
					return { ...prev, [planKey]: { ...base, [field]: value } };
				});
			} else {
				setStandalonePlan((prev) => ({ ...prev, [field]: value }));
			}
		},
		[effectiveManualId, selectedSignal, signalDate],
	);

	const updateFillDraft = useCallback(
		(
			patch: Partial<
				Omit<
					ManualFillDraft,
					| "draftKey"
					| "accountId"
					| "accountName"
					| "signalDate"
					| "row"
					| "idempotencyKey"
					| "plannedQuantity"
					| "plannedEntrySnapshot"
					| "plannedRisk1rSnapshot"
				>
			>,
		) => {
			setFillDraft((prev) =>
				prev ? { ...prev, ...patch, idempotencyKey: mintFillIdempotencyKey(prev.row.signal_id) } : null,
			);
		},
		[],
	);

	const sizeMutation = useMutation({
		onMutate: () => ({
			reqSeq: ++sizeRequestSeqRef.current,
			reqSignalId: selectedSignal?.signal_id ?? null,
			reqAccountId: effectiveManualId,
			reqValuation: valuationKey,
		}),
		mutationFn: async (input: PreTrade1RCalcInput) => {
			const payload: Parameters<typeof sizePreTrade1R>[0] = {
				total_capital: input.totalCapital,
				risk_rate: input.riskPct,
				entry_price: input.entryPrice,
				stop_price: input.stopPrice,
				max_position_weight: 0.25,
				ticker: selectedSignal?.ticker ?? "",
				as_of_date: valuationDate,
				phase: clockPhase,
			};
			if (selectedSignal) payload.instrument_id = selectedSignal.instrument_id;
			if (input.targetPrice) payload.target_price = input.targetPrice;
			if (!hypothetical) payload.account_id = effectiveManualId;
			const res = await sizePreTrade1R(payload);
			const mapped: PreTrade1RServerResult = {
				lotStep: res.lot_step,
				minBuyQty: res.min_buy_qty,
				buyStepQty: res.buy_step_qty,
				priceIncrement: Number(res.price_increment),
				isStarBoard: res.is_star_board,
				suggestedShares: res.suggested_shares,
				notionalAmount: Number(res.notional_amount),
				positionWeightPct: Number(res.position_weight) * 100,
				risk1r: Number(res.risk_1r),
				actualRiskPct: Number(res.actual_risk_rate) * 100,
				rewardRiskRatio: res.reward_risk_ratio !== null ? Number(res.reward_risk_ratio) : null,
				instrumentIndustry: res.instrument_industry,
				preBuyIndustryWeightPct: Number(res.pre_buy_industry_weight) * 100,
				postBuyIndustryWeightPct: Number(res.post_buy_industry_weight) * 100,
				postBuyIndustryBreakdown: res.post_buy_industry_breakdown.map((b) => ({
					industry: b.industry,
					preBuyWeightPct: Number(b.pre_buy_weight) * 100,
					postBuyWeightPct: Number(b.post_buy_weight) * 100,
				})),
			};
			return mapped;
		},
		onSuccess: (mapped, _input, context) => {
			if (
				!context ||
				context.reqSeq !== sizeRequestSeqRef.current ||
				context.reqSignalId !== selectedSignalIdRef.current ||
				context.reqAccountId !== effectiveManualIdRef.current ||
				context.reqValuation !== valuationRef.current
			) {
				return;
			}
			setServerSizeResult(mapped);
			onFeedback({
				kind: "ok",
				source: "sizing",
				text: `1R 服务端试算完成：建议 ${mapped.suggestedShares} 股，${mapped.instrumentIndustry} 买入后占比 ${mapped.postBuyIndustryWeightPct.toFixed(1)}%。`,
			});
		},
		onError: (err, _input, context) => {
			if (
				!context ||
				context.reqSeq !== sizeRequestSeqRef.current ||
				context.reqSignalId !== selectedSignalIdRef.current ||
				context.reqAccountId !== effectiveManualIdRef.current ||
				context.reqValuation !== valuationRef.current
			) {
				return;
			}
			onFeedback({ source: "sizing", kind: "error", text: `1R 试算失败：${describeApiError(err)}` });
		},
	});

	const activeFillKey = useRef(fillDraft?.idempotencyKey);
	useLayoutEffect(() => {
		activeFillKey.current = fillDraft?.idempotencyKey;
	}, [fillDraft?.idempotencyKey]);

	const recordFillMutation = useMutation({
		networkMode: "always",
		retry: false,
		mutationFn: async (draft: ManualFillDraft) => {
			if (isHistoricalReadOnly || hypothetical) throw new Error("请先恢复当前实盘账户权益再登记成交");
			if (!draft.accountId || draft.accountId !== effectiveManualId) {
				throw new Error("目标 Manual 账户已变更或未选择，请重新核对账户后再录单");
			}
			if (manualFillStatus(draft.row) !== "unplanned") throw new Error("请重新核对原信号和计划后登记");
			const qty = Number(draft.quantity);
			const price = Number(draft.price);
			const feesNum = Number(draft.fees);
			if (!Number.isFinite(qty) || qty <= 0 || !Number.isFinite(price) || price <= 0) {
				throw new Error("股数与成交价必须大于 0");
			}
			if (!Number.isFinite(feesNum) || feesNum < 0) {
				throw new Error("手续费须为非负数字");
			}
			const eventType = draft.side;
			const gross = qty * price;
			const effectiveTradeDate = draft.tradeDate || draft.row.intended_trade_date || draft.signalDate;
			const rawExecutedAt = draft.executedAt.trim();
			let normalizedExecutedAt: string | undefined;
			if (rawExecutedAt) {
				if (!/^\d{2}:\d{2}(:\d{2})?$/.test(rawExecutedAt)) {
					throw new Error("成交时刻须为 HH:MM:SS（或 HH:MM）格式，例如 10:15:20");
				}
				normalizedExecutedAt = rawExecutedAt.length === 5 ? `${rawExecutedAt}:00` : rawExecutedAt;
			}
			return recordManualAccountEvent(draft.accountId, {
				event_type: eventType,
				trade_date: effectiveTradeDate,
				settlement_date: effectiveTradeDate,
				idempotency_key: draft.idempotencyKey,
				actor: "manual-trader",
				instrument_id: draft.row.instrument_id,
				quantity: qty,
				price,
				gross_amount: gross.toFixed(2),
				fees: feesNum.toFixed(2),
				tax: eventType === "sell" ? (gross * 0.0005).toFixed(2) : "0",
				note: draft.note.trim() || `执行信号 ${draft.row.strategy_name}`,
				attachment_refs: [],
				planned_entry: draft.plannedEntry ? Number(draft.plannedEntry) : null,
				planned_stop: draft.plannedStop ? Number(draft.plannedStop) : null,
				planned_target: draft.plannedTarget ? Number(draft.plannedTarget) : null,
				risk_1r: draft.risk1r ? Number(draft.risk1r) : null,
				tags: [...draft.tags],
				signal_id: draft.row.signal_id,
				...(normalizedExecutedAt ? { executed_at: normalizedExecutedAt } : {}),
			});
		},
		onSuccess: (receipt, draft) => {
			void queryClient.invalidateQueries({ queryKey: signalsKeys.all });
			void refreshManualAccount(queryClient, receipt.account.account_id);
			if (draft.idempotencyKey !== activeFillKey.current) return;
			setFillDraft(null);
			onFeedback({
				kind: "ok",
				text: `已记入 Manual 实盘账本（${draft.accountName}）：${draft.row.ticker} ${draft.quantity} 股（含 1R 参数与 signal_id 追踪）。`,
			});
		},
		onError: (err, draft) => {
			if (draft.idempotencyKey !== activeFillKey.current) return;
			onFeedback({ kind: "error", text: `记入实盘成交失败：${describeApiError(err)}` });
		},
	});

	const openFillDraftFromRow = useCallback(
		(row: SignalQueueRow, prefill?: PreTrade1RApplyPayload) => {
			if (isHistoricalReadOnly || hypothetical || manualFillStatus(row) !== "unplanned") return;
			onBeforeOpenFillDraft();
			onSelectSignalId(row.signal_id);
			if (selectedSignalIdRef.current !== row.signal_id) {
				sizeRequestSeqRef.current += 1;
				setServerSizeResult(null);
			}
			const plan = getPlanForRow(row);
			const planEntryNum = Number(plan.entry);
			const planStopNum = Number(plan.stop);
			const planTargetNum = plan.target.trim() ? Number(plan.target) : null;
			const refPrice = prefill?.entryPrice ?? planEntryNum;
			if (!Number.isFinite(refPrice) || refPrice <= 0) {
				onFeedback({ kind: "error", text: `${row.ticker} 缺少有效申报价，请先核对价格` });
				return;
			}
			const defaultStop =
				Number.isFinite(planStopNum) && planStopNum > 0
					? planStopNum
					: Number((refPrice * DEFAULT_1R_STOP_RATIO).toFixed(2));
			const defaultTarget =
				planTargetNum !== null && Number.isFinite(planTargetNum) && planTargetNum > 0
					? planTargetNum
					: Number((refPrice * DEFAULT_1R_TARGET_RATIO).toFixed(2));

			const sharedRiskPct = Number(riskPctStr) / 100;
			const auto1r = prefill
				? null
				: computeLocalPreTrade1R({
						totalCapital: effectiveCapitalNum,
						availableCash: effectiveStartingCash,
						maxPositionWeight: 0.25,
						riskPct: Number.isFinite(sharedRiskPct) && sharedRiskPct > 0 ? sharedRiskPct : DEFAULT_1R_RISK_PCT / 100,
						entryPrice: refPrice,
						stopPrice: defaultStop,
						targetPrice: defaultTarget,
						instrumentCode: row.ticker,
					});
			const defaultQty = prefill ? prefill.suggestedShares : auto1r?.valid ? auto1r.suggestedShares : 0;
			const defaultEntry = refPrice;
			const defaultStopPrice = prefill ? prefill.stopPrice : defaultStop;
			const defaultTargetPrice = prefill ? (prefill.targetPrice ?? defaultTarget) : defaultTarget;
			const estimatedRisk = prefill?.risk1r ?? (auto1r?.valid ? auto1r.risk1r : null);
			const defaultRisk1r = estimatedRisk && estimatedRisk > 0 ? estimatedRisk : null;
			const side = resolveSignalSide(row);
			const estimatedFees = (defaultQty * defaultEntry * 0.0003).toFixed(2);
			const defaultTradeDate = row.intended_trade_date || signalDate;

			setFillDraft({
				draftKey: makeFillDraftKey(effectiveManualId, signalDate, row.instrument_id, row.signal_id),
				accountId: effectiveManualId,
				accountName: activeManualAccountName,
				signalDate,
				row,
				side,
				idempotencyKey: mintFillIdempotencyKey(row.signal_id),
				plannedQuantity: defaultQty,
				plannedEntrySnapshot: defaultEntry,
				plannedRisk1rSnapshot: defaultRisk1r,
				quantity: String(defaultQty),
				price: String(defaultEntry),
				fees: estimatedFees,
				tradeDate: defaultTradeDate,
				executedAt: "",
				plannedEntry: String(defaultEntry),
				plannedStop: String(defaultStopPrice),
				plannedTarget: String(defaultTargetPrice),
				risk1r: defaultRisk1r?.toFixed(2) ?? "",
				tags: [],
				note: "",
			});
		},
		[
			activeManualAccountName,
			hypothetical,
			effectiveStartingCash,
			effectiveCapitalNum,
			effectiveManualId,
			getPlanForRow,
			manualFillStatus,
			isHistoricalReadOnly,
			onBeforeOpenFillDraft,
			onFeedback,
			onSelectSignalId,
			riskPctStr,
			signalDate,
		],
	);

	const fillDeviation = useMemo(() => {
		if (!fillDraft) return null;
		const actualQty = Number(fillDraft.quantity);
		const actualPrice = Number(fillDraft.price);
		const qtyDelta = Number.isFinite(actualQty) ? actualQty - fillDraft.plannedQuantity : null;
		const priceDelta =
			Number.isFinite(actualPrice) && fillDraft.plannedEntrySnapshot > 0
				? actualPrice - fillDraft.plannedEntrySnapshot
				: null;
		const priceDeltaPct =
			priceDelta !== null && fillDraft.plannedEntrySnapshot > 0
				? (priceDelta / fillDraft.plannedEntrySnapshot) * 100
				: null;
		return { qtyDelta, priceDelta, priceDeltaPct };
	}, [fillDraft]);

	const lotBasketItems = useMemo(
		() =>
			baseSignals
				.filter((row) => !row.is_vetoed && row.target_weight > 0 && row.reference_price > 0)
				.slice(0, 100)
				.map((row) => ({
					instrument_id: row.instrument_id,
					target_weight: row.target_weight,
					price: row.reference_price,
				})),
		[baseSignals],
	);

	// Both server diagnostics replay the current journal by date. Only the local calculator
	// can use historical equity without bringing a later posting into the result.
	const lotDiagnosticsQuery = useQuery(
		signalsQueries.lotDiagnostics({
			signalDate: valuationDate,
			clockPhase,
			effectiveManualId: hypothetical ? "" : effectiveManualId,
			effectiveCapitalNum,
			lotBasketItems: !isHistoricalReadOnly && effectiveCapitalNum > 0 ? lotBasketItems : [],
		}),
	);

	const clearServerSizeResult = useCallback(() => {
		sizeRequestSeqRef.current += 1;
		setServerSizeResult(null);
	}, []);

	const clearSizingDrafts = useCallback(() => {
		sizeRequestSeqRef.current += 1;
		setFillDraft(null);
		setServerSizeResult(null);
	}, []);

	return {
		hypothetical,
		capitalOverride: override?.value ?? null,
		resetInputs,
		effectiveCapitalStr,
		effectiveCapitalNum,
		effectiveStartingCash,
		setCapitalOverride,
		riskPctStr,
		setRiskPctStr,
		getPlanForRow,
		activePlan,
		sizingForRow,
		active1RNotional: activeSizing?.notionalAmount ?? null,
		activeSuggestedShares: activeSizing?.suggestedShares ?? 0,
		standalonePlan,
		standaloneCalcOpen,
		setStandaloneCalcOpen,
		updateActivePlanField,
		serverSizeResult,
		setServerSizeResult,
		clearServerSizeResult,
		sizeMutation: isHistoricalReadOnly ? null : sizeMutation,
		lotDiagnostics: isHistoricalReadOnly ? null : (lotDiagnosticsQuery.data ?? null),
		fillDraft,
		setFillDraft,
		updateFillDraft,
		fillDeviation,
		openFillDraftFromRow,
		recordFillMutation,
		clearSizingDrafts,
	};
}
