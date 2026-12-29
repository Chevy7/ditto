import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
	type BatchSignalItemRequest,
	previewSignalVeto,
	type SignalPlanDetailResponse,
	type SignalQueueRow,
	signalPlanKeys,
	signalsKeys,
	unvetoSignalPlan,
	type VetoPreviewModeLiteral,
	type VetoPreviewResponse,
	vetoSignalPlan,
} from "@/entities/account";
import type { QueryClockPhase } from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";
import { deleteSignalVeto, recordSignalVeto } from "../../api/signals";
import { type SignalFeedback, VETO_REASONS, type VetoDraft, wholeVetoBlock } from "../model/signals-view-model";

// A veto cancels the proposed change in exposure. The server supplies a
// signed delta rounded to six decimal places.
function vetoTradeWeight(row: SignalQueueRow) {
	const delta = row.weight_delta_vs_manual;
	const change = row.target_weight - row.manual_current_weight;
	if (
		!Number.isFinite(change) ||
		!Number.isFinite(delta) ||
		Math.abs(change - delta) > 0.0000005 ||
		Math.abs(delta) > 1 ||
		(row.direction === "buy" ? delta <= 0 : delta >= 0)
	)
		throw new Error("否决缺少与买卖方向一致的调整权重，请核对账户持仓");
	return Math.abs(delta);
}

export interface UseSignalsVetoControllerOptions {
	readonly signals: readonly SignalQueueRow[];
	readonly generation: number | null;
	readonly signalDate: string;
	readonly effectiveClockAsOfDate?: string | undefined;
	readonly effectiveClockPhase?: QueryClockPhase | undefined;
	readonly isHistoricalReadOnly: boolean;
	readonly effectiveManualId: string;
	readonly effectiveStartingCash: number;
	readonly effectiveCapitalNum: number;
	readonly batchSelectedIds: readonly string[];
	readonly batchRevision: number;
	readonly selectedBatchItems: readonly BatchSignalItemRequest[];
	readonly getPlanForSignal: (row: SignalQueueRow) => SignalPlanDetailResponse | null;
	readonly buildBatchItemForRow: (row: SignalQueueRow) => BatchSignalItemRequest;
	readonly onBeforeOpenVeto: () => void;
	readonly onRemoveFromBatch: (signalId: string) => void;
	readonly onRestoreToBatch: (signalId: string) => void;
	readonly onFeedback: (feedback: SignalFeedback) => void;
}

/**
 * 信号否决（Veto）预演、提交与撤销控制器。
 * 维护 Veto 面板草稿、组合资金影响预演，以及撤销否决时的批量勾选状态无损回滚。
 */
export function useSignalsVetoController({
	signals,
	generation,
	signalDate,
	effectiveClockAsOfDate,
	effectiveClockPhase = "POST_CLOSE",
	isHistoricalReadOnly,
	effectiveManualId,
	effectiveStartingCash,
	effectiveCapitalNum,
	batchSelectedIds,
	batchRevision,
	selectedBatchItems,
	getPlanForSignal,
	buildBatchItemForRow,
	onBeforeOpenVeto,
	onRemoveFromBatch,
	onRestoreToBatch,
	onFeedback,
}: UseSignalsVetoControllerOptions) {
	const simAsOfDate = effectiveClockAsOfDate ?? signalDate;
	const simPhase: QueryClockPhase = effectiveClockPhase;
	const queryClient = useQueryClient();
	const vetoPreviewSeqRef = useRef(0);
	const [vetoDraft, setVetoDraft] = useState<VetoDraft | null>(null);
	const [vetoPreviewResult, setVetoPreviewResult] = useState<VetoPreviewResponse | null>(null);
	const [vetoRestoreMap, setVetoRestoreMap] = useState<
		Readonly<Record<string, { readonly wasInBatch: boolean; readonly revision: number }>>
	>({});
	const [locallyVetoedSignalIds, setLocallyVetoedSignalIds] = useState<readonly string[]>([]);

	const scope = useRef({ effectiveManualId, signalDate });
	const clearVetoDraft = useCallback(() => {
		vetoPreviewSeqRef.current += 1;
		setVetoDraft(null);
		setVetoPreviewResult(null);
	}, []);
	const refreshDecisions = () => {
		void queryClient.invalidateQueries({ queryKey: signalsKeys.all });
		void queryClient.invalidateQueries({ queryKey: signalPlanKeys.all });
	};

	useEffect(() => {
		void simAsOfDate;
		void simPhase;
		vetoPreviewSeqRef.current += 1;
		setVetoPreviewResult(null);
	}, [simAsOfDate, simPhase]);

	const vetoPreviewMutation = useMutation({
		onMutate: () => ({ reqSeq: ++vetoPreviewSeqRef.current }),
		mutationFn: async ({ row, mode }: { readonly row: SignalQueueRow; readonly mode: VetoPreviewModeLiteral }) =>
			previewSignalVeto({
				mode,
				account_id: effectiveManualId || null,
				as_of_date: simAsOfDate,
				phase: simPhase,
				...(effectiveManualId ? {} : { starting_cash: effectiveStartingCash, total_equity: effectiveCapitalNum }),
				target: buildBatchItemForRow(row),
				batch_items: selectedBatchItems.map((it) => ({ ...it })),
			}),
		onSuccess: (res, _vars, context) => {
			if (!context || context.reqSeq !== vetoPreviewSeqRef.current) return;
			setVetoPreviewResult(res);
		},
		onError: (_err, _vars, context) => {
			if (!context || context.reqSeq !== vetoPreviewSeqRef.current) return;
			setVetoPreviewResult(null);
		},
	});

	const openVetoForRow = useCallback(
		(row: SignalQueueRow) => {
			const plan = getPlanForSignal(row);
			if (isHistoricalReadOnly || wholeVetoBlock(plan)) return;
			onBeforeOpenVeto();
			vetoPreviewSeqRef.current += 1;
			setVetoPreviewResult(null);
			const mode: VetoPreviewModeLiteral =
				batchSelectedIds.length === 0
					? "single_view"
					: batchSelectedIds.includes(row.signal_id)
						? "in_batch"
						: "not_in_batch";
			setVetoDraft({
				planId: plan?.plan_id ?? null,
				planVersion: plan?.plan_version ?? null,
				generation,
				accountId: effectiveManualId,
				signalDate,
				row,
				reasonCode: VETO_REASONS[0].code,
				tags: ["ICT_LiquiditySweep"],
				note: "",
			});
			const targetItem = buildBatchItemForRow(row);
			if (targetItem.plan_id || (targetItem.planned_shares ?? 0) > 0) {
				vetoPreviewMutation.mutate({ row, mode });
			}
		},
		[
			batchSelectedIds,
			buildBatchItemForRow,
			effectiveManualId,
			isHistoricalReadOnly,
			getPlanForSignal,
			generation,
			onBeforeOpenVeto,
			signalDate,
			vetoPreviewMutation,
		],
	);

	const vetoMutation = useMutation({
		networkMode: "always",
		retry: false,
		onMutate: () => ({ scope: scope.current, preview: vetoPreviewSeqRef.current }),
		mutationFn: async (draft: VetoDraft) => {
			if (isHistoricalReadOnly) throw new Error("历史快照只读模式下不可记录信号否决");
			if (draft.accountId !== effectiveManualId || draft.signalDate !== signalDate)
				throw new Error("账户或信号日已切换，请重新核对否决对象");
			if (draft.row.direction === "hold") {
				throw new Error("持有信号（hold）无须否决，仅买入/卖出调仓信号可记录 Veto");
			}
			const plan = getPlanForSignal(draft.row);
			const current = signals.find((s) => s.signal_id === draft.row.signal_id);
			if (
				(plan?.plan_id ?? null) !== draft.planId ||
				(plan?.plan_version ?? null) !== draft.planVersion ||
				generation !== draft.generation ||
				!current ||
				current.instrument_id !== draft.row.instrument_id ||
				current.strategy_id !== draft.row.strategy_id ||
				current.direction !== draft.row.direction ||
				current.weight_delta_vs_manual !== draft.row.weight_delta_vs_manual ||
				current.reference_price !== draft.row.reference_price
			)
				throw new Error("否决依据或计划版本已变化，请重新核对");
			const weight = vetoTradeWeight(current);
			const blocked = wholeVetoBlock(plan);
			if (blocked) throw new Error(blocked);
			if (plan) {
				await vetoSignalPlan(plan.plan_id, {
					...(draft.accountId ? { account_id: draft.accountId } : {}),
					expected_plan_version: plan.plan_version,
					signal_id: draft.row.signal_id,
					strategy_id: draft.row.strategy_id,
					signal_weight: weight,
					veto_reason_code: draft.reasonCode,
					veto_tags: [...draft.tags],
					note: draft.note.trim(),
					ticker: draft.row.ticker,
				});
				return {
					saved: {
						ticker: draft.row.ticker,
						instrument_id: draft.row.instrument_id,
						veto_reason_code: draft.reasonCode,
					},
					signalId: draft.row.signal_id,
				};
			}
			if (!Number.isFinite(current.reference_price) || current.reference_price <= 0)
				throw new Error("否决缺少有效参考价格，请刷新后核对");
			const saved = await recordSignalVeto({
				signal_id: draft.row.signal_id,
				strategy_id: draft.row.strategy_id,
				signal_date: draft.row.signal_date,
				instrument_id: draft.row.instrument_id,
				ticker: draft.row.ticker,
				direction: draft.row.direction === "sell" ? "sell" : "buy",
				signal_weight: weight,
				reference_price: current.reference_price,
				veto_reason_code: draft.reasonCode,
				veto_tags: [...draft.tags],
				note: draft.note.trim(),
				...(draft.accountId ? { account_id: draft.accountId } : {}),
			});
			return { saved, signalId: draft.row.signal_id };
		},
		onSuccess: ({ saved, signalId }, _draft, submitted) => {
			refreshDecisions();
			if (submitted?.scope !== scope.current) return;
			const wasInBatch = batchSelectedIds.includes(signalId);
			setVetoRestoreMap((prev) => ({ ...prev, [signalId]: { wasInBatch, revision: batchRevision } }));
			if (wasInBatch) onRemoveFromBatch(signalId);
			setLocallyVetoedSignalIds((prev) => (prev.includes(signalId) ? prev : [...prev, signalId]));
			if (submitted.preview === vetoPreviewSeqRef.current) clearVetoDraft();
			onFeedback({
				kind: "ok",
				text: `已记录信号否决 ${saved.ticker || saved.instrument_id}（${VETO_REASONS.find((item) => item.code === saved.veto_reason_code)?.label ?? "已记录"}），将自动计入复盘否决归因。`,
			});
		},
		onError: (err, _draft, submitted) => {
			if (submitted?.scope !== scope.current) return;
			onFeedback({ kind: "error", text: `记录否决失败：${describeApiError(err)}` });
		},
	});

	const unvetoMutation = useMutation({
		networkMode: "always",
		retry: false,
		onMutate: () => scope.current,
		mutationFn: async (row: SignalQueueRow) => {
			if (isHistoricalReadOnly) throw new Error("历史快照只读模式下不可撤销否决");
			const plan = getPlanForSignal(row);
			if (plan) {
				await unvetoSignalPlan(plan.plan_id, {
					...(effectiveManualId ? { account_id: effectiveManualId } : {}),
					expected_plan_version: plan.plan_version,
				});
			} else {
				await deleteSignalVeto({
					signalDate: row.signal_date,
					instrumentId: row.instrument_id,
					accountId: effectiveManualId || undefined,
					signalId: row.signal_id,
					strategyId: row.strategy_id,
				});
			}
			return row;
		},
		onSuccess: (row, _variables, submitted) => {
			refreshDecisions();
			if (submitted !== scope.current) return;
			const restoreInfo = vetoRestoreMap[row.signal_id];
			if (restoreInfo?.wasInBatch && restoreInfo.revision === batchRevision) {
				onRestoreToBatch(row.signal_id);
			}
			setLocallyVetoedSignalIds((prev) => prev.filter((id) => id !== row.signal_id));
			onFeedback({
				kind: "ok",
				text:
					restoreInfo?.wasInBatch && restoreInfo.revision === batchRevision
						? `已撤销 ${row.ticker} 否决并自动恢复原批量勾选。`
						: `已撤销 ${row.ticker} 否决。`,
			});
		},
		onError: (err, _row, submitted) => {
			if (submitted !== scope.current) return;
			onFeedback({ kind: "error", text: `撤销否决失败：${describeApiError(err)}` });
		},
	});

	// Reopening the same account after a detour starts a new batch selection. An old
	// response still invalidates the server facts, but must not edit this session.
	const resetVeto = vetoMutation.reset;
	const resetUnveto = unvetoMutation.reset;
	useLayoutEffect(() => {
		if (scope.current.effectiveManualId === effectiveManualId && scope.current.signalDate === signalDate) return;
		scope.current = { effectiveManualId, signalDate };
		clearVetoDraft();
		setVetoRestoreMap({});
		setLocallyVetoedSignalIds([]);
		resetVeto();
		resetUnveto();
	}, [effectiveManualId, signalDate, clearVetoDraft, resetVeto, resetUnveto]);

	return {
		vetoDraft,
		setVetoDraft,
		vetoPreviewResult,
		openVetoForRow,
		vetoMutation,
		unvetoMutation,
		locallyVetoedSignalIds,
		clearVetoDraft,
	};
}
