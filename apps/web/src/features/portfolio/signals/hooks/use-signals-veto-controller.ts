import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import {
	type BatchSignalItemRequest,
	previewSignalVeto,
	type SignalPlanDetailResponse,
	signalPlanKeys,
	signalsKeys,
	unvetoSignalPlan,
	type VetoPreviewModeLiteral,
	type VetoPreviewResponse,
	vetoSignalPlan,
} from "@/entities/account";
import type { QueryClockPhase } from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";
import { deleteSignalVeto, recordSignalVeto, type TodaySignalRowResponse } from "../../api/signals";
import { type SignalFeedback, VETO_REASONS, type VetoDraft, wholeVetoBlock } from "../model/signals-view-model";

export interface UseSignalsVetoControllerOptions {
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
	readonly getPlanForSignal: (row: TodaySignalRowResponse) => SignalPlanDetailResponse | null;
	readonly buildBatchItemForRow: (row: TodaySignalRowResponse) => BatchSignalItemRequest;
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

	// Fail-closed isolation when account or signal date changes inside the same QueryClock session
	useEffect(() => {
		if (vetoDraft && (vetoDraft.accountId !== effectiveManualId || vetoDraft.signalDate !== signalDate)) {
			vetoPreviewSeqRef.current += 1;
			setVetoDraft(null);
			setVetoPreviewResult(null);
		}
	}, [effectiveManualId, signalDate, vetoDraft]);

	useEffect(() => {
		void simAsOfDate;
		void simPhase;
		vetoPreviewSeqRef.current += 1;
		setVetoPreviewResult(null);
	}, [simAsOfDate, simPhase]);

	const vetoPreviewMutation = useMutation({
		onMutate: () => ({ reqSeq: ++vetoPreviewSeqRef.current }),
		mutationFn: async ({
			row,
			mode,
		}: {
			readonly row: TodaySignalRowResponse;
			readonly mode: VetoPreviewModeLiteral;
		}) =>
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
		(row: TodaySignalRowResponse) => {
			if (isHistoricalReadOnly || wholeVetoBlock(getPlanForSignal(row))) return;
			onBeforeOpenVeto();
			setVetoPreviewResult(null);
			const mode: VetoPreviewModeLiteral =
				batchSelectedIds.length === 0
					? "single_view"
					: batchSelectedIds.includes(row.signal_id)
						? "in_batch"
						: "not_in_batch";
			setVetoDraft({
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
			onBeforeOpenVeto,
			signalDate,
			vetoPreviewMutation,
		],
	);

	const vetoMutation = useMutation({
		mutationFn: async (draft: VetoDraft) => {
			if (isHistoricalReadOnly) throw new Error("历史快照只读模式下不可记录信号否决");
			if (draft.row.direction === "hold") {
				throw new Error("持有信号（hold）无须否决，仅买入/卖出调仓信号可记录 Veto");
			}
			const plan = getPlanForSignal(draft.row);
			const blocked = wholeVetoBlock(plan);
			if (blocked) throw new Error(blocked);
			if (plan) {
				await vetoSignalPlan(plan.plan_id, {
					...(draft.accountId ? { account_id: draft.accountId } : {}),
					expected_plan_version: plan.plan_version,
					signal_id: draft.row.signal_id,
					strategy_id: draft.row.strategy_id,
					signal_weight: Math.max(draft.row.target_weight, 0.0001),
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
			const saved = await recordSignalVeto({
				signal_id: draft.row.signal_id,
				strategy_id: draft.row.strategy_id,
				signal_date: draft.row.signal_date,
				instrument_id: draft.row.instrument_id,
				ticker: draft.row.ticker,
				direction: draft.row.direction === "sell" ? "sell" : "buy",
				signal_weight: Math.max(draft.row.target_weight, 0.0001),
				reference_price: Math.max(draft.row.reference_price, 0.0001),
				veto_reason_code: draft.reasonCode,
				veto_tags: [...draft.tags],
				note: draft.note.trim(),
				...(draft.accountId ? { account_id: draft.accountId } : {}),
			});
			return { saved, signalId: draft.row.signal_id };
		},
		onSuccess: ({ saved, signalId }) => {
			const wasInBatch = batchSelectedIds.includes(signalId);
			setVetoRestoreMap((prev) => ({ ...prev, [signalId]: { wasInBatch, revision: batchRevision } }));
			if (wasInBatch) onRemoveFromBatch(signalId);
			setLocallyVetoedSignalIds((prev) => (prev.includes(signalId) ? prev : [...prev, signalId]));
			vetoPreviewSeqRef.current += 1;
			setVetoDraft(null);
			setVetoPreviewResult(null);
			onFeedback({
				kind: "ok",
				text: `已记录信号否决 ${saved.ticker || saved.instrument_id}（${VETO_REASONS.find((item) => item.code === saved.veto_reason_code)?.label ?? "已记录"}），将自动计入复盘否决归因。`,
			});
			void queryClient.invalidateQueries({ queryKey: signalsKeys.all });
			void queryClient.invalidateQueries({ queryKey: signalPlanKeys.all });
		},
		onError: (err) => {
			onFeedback({ kind: "error", text: `记录否决失败：${describeApiError(err)}` });
		},
	});

	const unvetoMutation = useMutation({
		mutationFn: async (row: TodaySignalRowResponse) => {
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
		onSuccess: (row) => {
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
			void queryClient.invalidateQueries({ queryKey: signalsKeys.all });
			void queryClient.invalidateQueries({ queryKey: signalPlanKeys.all });
		},
		onError: (err) => {
			onFeedback({ kind: "error", text: `撤销否决失败：${describeApiError(err)}` });
		},
	});

	const clearVetoDraft = useCallback(() => {
		vetoPreviewSeqRef.current += 1;
		setVetoDraft(null);
		setVetoPreviewResult(null);
	}, []);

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
