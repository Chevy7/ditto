import { useMutation } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { computeLocalPreTrade1R } from "@/components/data";
import {
	type BatchSignalItemRequest,
	type BatchSimulateResponse,
	batchSimulateSignals,
	type SignalPlanDetailResponse,
} from "@/entities/account";
import type { QueryClockPhase } from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";
import { downloadTextBlob } from "../../accounts/lib/download";
import type { TodaySignalRowResponse } from "../../api/signals";
import {
	formatOrderBasketCsv,
	ORDER_BASKET_FORMAT_OPTIONS,
	type OrderBasketFormat,
	type OrderBasketRowInput,
} from "../lib/order-basket-export";
import {
	DEFAULT_1R_RISK_PCT,
	DEFAULT_1R_STOP_RATIO,
	resolveSignalSide,
	type SignalFeedback,
	type SignalPlanParams,
} from "../model/signals-view-model";

export interface UseSignalsBatchBasketOptions {
	readonly signalDate: string;
	readonly effectiveClockAsOfDate?: string | undefined;
	readonly effectiveClockPhase?: QueryClockPhase | undefined;
	readonly effectiveManualId: string;
	readonly effectiveStartingCash: number;
	readonly effectiveCapitalNum: number;
	readonly riskPctStr: string;
	readonly signals: readonly TodaySignalRowResponse[];
	readonly selectedSignal: TodaySignalRowResponse | null;
	readonly selectedPlan: SignalPlanDetailResponse | null;
	readonly getPlanForSignal: (row: TodaySignalRowResponse) => SignalPlanDetailResponse | null;
	readonly getPlanForRow: (row: TodaySignalRowResponse) => SignalPlanParams;
	readonly onFeedback: (feedback: SignalFeedback) => void;
}

/**
 * 批量勾选 What-If 模拟与离线指令篮子（QMT/PTrade/THS/EastMoney）导出控制器。
 */
export function useSignalsBatchBasket({
	signalDate,
	effectiveClockAsOfDate,
	effectiveClockPhase = "POST_CLOSE",
	effectiveManualId,
	effectiveStartingCash,
	effectiveCapitalNum,
	riskPctStr,
	signals,
	selectedSignal,
	selectedPlan,
	getPlanForSignal,
	getPlanForRow,
	onFeedback,
}: UseSignalsBatchBasketOptions) {
	const simAsOfDate = effectiveClockAsOfDate ?? signalDate;
	const simPhase: QueryClockPhase = effectiveClockPhase;
	const batchSimSeqRef = useRef(0);
	const effectiveManualIdRef = useRef(effectiveManualId);
	effectiveManualIdRef.current = effectiveManualId;
	const signalDateRef = useRef(signalDate);
	signalDateRef.current = signalDate;
	const simClockRef = useRef(`${simAsOfDate}:${simPhase}`);
	simClockRef.current = `${simAsOfDate}:${simPhase}`;
	const [basketFormat, setBasketFormat] = useState<OrderBasketFormat>("qmt");
	const [batchSelectedIds, setBatchSelectedIds] = useState<readonly string[]>([]);
	const [excludeRemainingInstrumentIds, setExcludeRemainingInstrumentIds] = useState<readonly number[]>([]);
	const [batchRevision, setBatchRevision] = useState(0);
	const batchRevisionRef = useRef(batchRevision);
	batchRevisionRef.current = batchRevision;
	const [batchSimResult, setBatchSimResult] = useState<BatchSimulateResponse | null>(null);

	// Invalidate stale batch simulation whenever active Manual account hydrates/switches or date/clock changes
	useEffect(() => {
		void effectiveManualId;
		void signalDate;
		void simAsOfDate;
		void simPhase;
		batchSimSeqRef.current += 1;
		setBatchSimResult(null);
	}, [effectiveManualId, signalDate, simAsOfDate, simPhase]);

	const buildBatchItemForRow = useCallback(
		(row: TodaySignalRowResponse): BatchSignalItemRequest => {
			const plan = getPlanForSignal(row);
			const localParams = getPlanForRow(row);
			const entryNum = Number(localParams.entry) || row.reference_price || 10;
			const stopNum = Number(localParams.stop) || Number((entryNum * DEFAULT_1R_STOP_RATIO).toFixed(2));
			const side: "buy" | "sell" = plan?.side ?? resolveSignalSide(row);
			if (plan) {
				const excludeRemaining = excludeRemainingInstrumentIds.includes(row.instrument_id);
				return {
					plan_id: plan.plan_id,
					instrument_id: row.instrument_id,
					ticker: row.ticker,
					name: row.name,
					industry: row.industry || "未分类",
					side,
					planned_shares: plan.progress.planned_shares,
					booked_shares: plan.progress.booked_shares,
					confirmed_pending_shares: plan.progress.confirmed_pending_shares,
					confirmed_pending_price: plan.confirmed_pending ? Number(plan.confirmed_pending.price) : null,
					remaining_unconfirmed_shares: plan.progress.remaining_shares,
					exclude_unconfirmed_remaining: excludeRemaining,
					plan_price: Number(plan.plan_price),
					stop_price: plan.stop_price != null ? Number(plan.stop_price) : stopNum,
				};
			}
			const local1r = computeLocalPreTrade1R({
				totalCapital: effectiveCapitalNum,
				riskPct: (Number(riskPctStr) || DEFAULT_1R_RISK_PCT) / 100,
				entryPrice: entryNum,
				stopPrice: stopNum,
				instrumentCode: row.ticker,
			});
			// C1.5: Never pad 0-share/truncated sizing up to lotStep!
			const plannedShares = local1r.valid && local1r.suggestedShares > 0 ? local1r.suggestedShares : 0;
			const excludeRemaining = excludeRemainingInstrumentIds.includes(row.instrument_id);
			return {
				instrument_id: row.instrument_id,
				ticker: row.ticker,
				name: row.name,
				industry: row.industry || "未分类",
				side,
				planned_shares: plannedShares,
				booked_shares: 0,
				confirmed_pending_shares: 0,
				remaining_unconfirmed_shares: plannedShares,
				exclude_unconfirmed_remaining: excludeRemaining,
				plan_price: entryNum,
				stop_price: stopNum,
			};
		},
		[effectiveCapitalNum, excludeRemainingInstrumentIds, getPlanForRow, getPlanForSignal, riskPctStr],
	);

	const selectedBatchItems = useMemo(
		() => signals.filter((row) => batchSelectedIds.includes(row.signal_id)).map(buildBatchItemForRow),
		[batchSelectedIds, buildBatchItemForRow, signals],
	);

	const toggleBatchSelection = useCallback((signalId: string) => {
		batchSimSeqRef.current += 1;
		setBatchSimResult(null);
		setBatchRevision((rev) => rev + 1);
		setBatchSelectedIds((prev) =>
			prev.includes(signalId) ? prev.filter((id) => id !== signalId) : [...prev, signalId],
		);
	}, []);

	const removeFromBatch = useCallback((signalId: string) => {
		batchSimSeqRef.current += 1;
		setBatchSimResult(null);
		setBatchSelectedIds((prev) => prev.filter((id) => id !== signalId));
	}, []);

	const restoreToBatch = useCallback((signalId: string) => {
		batchSimSeqRef.current += 1;
		setBatchSimResult(null);
		setBatchSelectedIds((prev) => (prev.includes(signalId) ? prev : [...prev, signalId]));
	}, []);

	const batchSimulateMutation = useMutation({
		onMutate: () => ({
			reqSeq: ++batchSimSeqRef.current,
			reqAccountId: effectiveManualId,
			reqSignalDate: signalDate,
			reqClock: `${simAsOfDate}:${simPhase}`,
			reqRevision: batchRevision,
		}),
		mutationFn: async (items: readonly BatchSignalItemRequest[]) =>
			batchSimulateSignals({
				account_id: effectiveManualId || null,
				as_of_date: simAsOfDate,
				phase: simPhase,
				...(effectiveManualId ? {} : { starting_cash: effectiveStartingCash, total_equity: effectiveCapitalNum }),
				items: [...items],
				focus_plan_id: selectedPlan?.plan_id ?? null,
				focus_instrument_id: selectedSignal?.instrument_id ?? null,
			}),
		onSuccess: (res, _items, context) => {
			if (
				!context ||
				context.reqSeq !== batchSimSeqRef.current ||
				context.reqAccountId !== effectiveManualIdRef.current ||
				context.reqSignalDate !== signalDateRef.current ||
				context.reqClock !== simClockRef.current ||
				context.reqRevision !== batchRevisionRef.current
			) {
				return;
			}
			setBatchSimResult(res);
		},
		onError: (err, _items, context) => {
			if (
				!context ||
				context.reqSeq !== batchSimSeqRef.current ||
				context.reqAccountId !== effectiveManualIdRef.current ||
				context.reqSignalDate !== signalDateRef.current ||
				context.reqClock !== simClockRef.current
			) {
				return;
			}
			onFeedback({ kind: "error", text: `批量试算失败：${describeApiError(err)}` });
		},
	});

	const clearBatchSimulation = useCallback(() => {
		batchSimSeqRef.current += 1;
		setBatchSimResult(null);
	}, []);

	const { exportableBasketRows, excludedBasketRows } = useMemo(() => {
		const actionableRows = signals.filter((row) => row.direction !== "hold" && !row.is_vetoed);
		const targetRows =
			batchSelectedIds.length > 0
				? actionableRows.filter((row) => batchSelectedIds.includes(row.signal_id))
				: actionableRows;
		const executable: OrderBasketRowInput[] = [];
		const excluded: { readonly ticker: string; readonly reason: string }[] = [];
		for (const row of targetRows) {
			const plan = getPlanForSignal(row);
			if (excludeRemainingInstrumentIds.includes(row.instrument_id)) {
				excluded.push({ ticker: row.ticker, reason: "已暂不执行未确认余量" });
				continue;
			}
			const planPrice = plan ? Number(plan.plan_price) : Number(getPlanForRow(row).entry);
			const price = Number.isFinite(planPrice) && planPrice > 0 ? planPrice : row.reference_price;
			const shares = plan
				? (plan.progress.actionable_remaining_shares ?? plan.progress.remaining_shares)
				: (buildBatchItemForRow(row).planned_shares ?? 0);
			if (!Number.isFinite(price) || price <= 0) {
				excluded.push({ ticker: row.ticker, reason: "缺少有效价格" });
				continue;
			}
			if (!Number.isFinite(shares) || shares <= 0) {
				excluded.push({
					ticker: row.ticker,
					reason: plan ? "无可继续操作余量（已登记或已停止执行余量）" : "可买股数为 0（不足一手或受风控排除）",
				});
				continue;
			}
			const side = resolveSignalSide(row);
			executable.push({
				tsCode: row.ticker,
				name: row.name,
				side,
				quantity: shares,
				price,
				strategyName: row.strategy_name,
			});
		}
		return { exportableBasketRows: executable, excludedBasketRows: excluded };
	}, [batchSelectedIds, buildBatchItemForRow, excludeRemainingInstrumentIds, getPlanForRow, getPlanForSignal, signals]);

	const handleDownloadBasketCsv = useCallback(() => {
		if (exportableBasketRows.length === 0) return;
		const csv = formatOrderBasketCsv(basketFormat, exportableBasketRows, { includeBom: true });
		const meta = ORDER_BASKET_FORMAT_OPTIONS.find((opt) => opt.id === basketFormat);
		const filename = `ditto-order-basket-${meta?.fileSuffix ?? basketFormat}-${signalDate}.csv`;
		downloadTextBlob(csv, filename);
		const excludedSuffix =
			excludedBasketRows.length > 0 ? `，已自动排除 ${excludedBasketRows.length} 条不可执行标的` : "";
		onFeedback({
			kind: "ok",
			text: `已导出 ${meta?.label ?? basketFormat} 指令篮子（${exportableBasketRows.length} 条${excludedSuffix}，纯离线文件，不触发自动下单）。`,
		});
	}, [basketFormat, excludedBasketRows.length, exportableBasketRows, onFeedback, signalDate]);

	const handleCopyBasketClipboard = useCallback(async () => {
		if (exportableBasketRows.length === 0) return;
		const text = formatOrderBasketCsv(basketFormat, exportableBasketRows, { includeBom: false });
		try {
			if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
			const meta = ORDER_BASKET_FORMAT_OPTIONS.find((opt) => opt.id === basketFormat);
			onFeedback({
				kind: "ok",
				text: `已复制 ${meta?.label ?? basketFormat} 指令篮子（${exportableBasketRows.length} 条）至剪贴板，请至券商终端核对后手动导入。`,
			});
		} catch (err) {
			onFeedback({ kind: "error", text: `复制指令篮子失败：${describeApiError(err)}` });
		}
	}, [basketFormat, exportableBasketRows, onFeedback]);

	const toggleExcludeRemaining = useCallback((instrumentId: number) => {
		batchSimSeqRef.current += 1;
		setBatchSimResult(null);
		setBatchRevision((rev) => rev + 1);
		setExcludeRemainingInstrumentIds((prev) =>
			prev.includes(instrumentId) ? prev.filter((id) => id !== instrumentId) : [...prev, instrumentId],
		);
	}, []);

	return {
		basketFormat,
		setBasketFormat,
		batchSelectedIds,
		excludeRemainingInstrumentIds,
		toggleExcludeRemaining,
		excludedBasketRows,
		batchRevision,
		selectedBatchItems,
		toggleBatchSelection,
		removeFromBatch,
		restoreToBatch,
		buildBatchItemForRow,
		batchSimResult,
		batchSimulateMutation,
		clearBatchSimulation,
		exportableBasketRows,
		handleDownloadBasketCsv,
		handleCopyBasketClipboard,
	};
}
