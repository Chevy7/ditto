import { useQuery } from "@tanstack/react-query";
import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import { computeLocalPreTrade1R } from "@/components/data";
import type { BatchSignalItemRequest, SignalPlanDetailResponse, SignalQueueRow } from "@/entities/account";
import { formatTickPrice, resolvePricePrecision } from "@/entities/instrument";
import type { QueryClockPhase } from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";
import { QuantDecimal } from "@/lib/quant-decimal";
import { downloadTextBlob } from "../../accounts/lib/download";
import {
	formatOrderBasketCsv,
	ORDER_BASKET_FORMAT_OPTIONS,
	type OrderBasketFormat,
	type OrderBasketRowInput,
} from "../lib/order-basket-export";
import {
	type BasketReview,
	DEFAULT_FEE_PERCENT,
	isFeePercent,
	type ReviewLine,
	saveBasketReview,
} from "../model/basket-review";
import type { OrderRestrictions } from "../model/signal-precheck";
import type { SignalReceipt } from "../model/signal-receipt";
import {
	type OrderProposal,
	resolveSignalSide,
	type SignalFeedback,
	type SignalPlanParams,
} from "../model/signals-view-model";
import { signalsQueries } from "../queries/signals-queries";
export interface UseSignalsBatchBasketOptions {
	readonly savedReview?: BasketReview | null;
	readonly generationMismatch?: boolean;
	readonly capitalOverride?: string | null;
	readonly initialSelection?: readonly string[] | undefined;
	readonly signalDate: string;
	readonly effectiveClockAsOfDate?: string | undefined;
	readonly effectiveClockPhase?: QueryClockPhase | undefined;
	readonly ledgerHash: string | undefined;
	readonly generation: number | null | undefined;
	readonly factsPending: boolean;
	readonly factsFailed: boolean;
	readonly readOnly?: boolean;
	readonly scope?: string;
	readonly unresolved?: ReadonlySet<string>;
	readonly hasPendingReceipt: (signalId: string) => boolean;
	readonly restrictions?: OrderRestrictions;
	readonly retryFacts: () => void;
	readonly effectiveManualId: string;
	readonly effectiveStartingCash: number;
	readonly effectiveCapitalNum: number;
	readonly riskPctStr: string;
	readonly signals: readonly SignalQueueRow[];
	readonly selectedSignal: SignalQueueRow | null;
	readonly selectedPlan: SignalPlanDetailResponse | null;
	readonly getPlanForSignal: (row: SignalQueueRow) => SignalPlanDetailResponse | null;
	readonly getPlanForRow: (row: SignalQueueRow) => SignalPlanParams;
	readonly onFeedback: (feedback: SignalFeedback) => void;
}

/**
 * 批量勾选 What-If 模拟与离线指令篮子（QMT/PTrade/THS/EastMoney）导出控制器。
 */
export function useSignalsBatchBasket({
	savedReview = { lines: [], feePercent: DEFAULT_FEE_PERCENT },
	capitalOverride = null,
	generationMismatch = false,
	initialSelection,
	signalDate,
	effectiveClockAsOfDate,
	effectiveClockPhase = "POST_CLOSE",
	ledgerHash,
	generation,
	factsPending,
	factsFailed,
	readOnly = false,
	unresolved,
	hasPendingReceipt,
	restrictions,
	scope,
	retryFacts,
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
	const [snapshotId] = useState(() => crypto.randomUUID());

	const [restored, setRestored] = useState(() => savedReview?.lines ?? null);
	const [feePercent, setFeePercent] = useState(() => savedReview?.feePercent ?? DEFAULT_FEE_PERCENT);
	const [basketFormat, setBasketFormat] = useState<OrderBasketFormat>("qmt");

	const rowsById = useMemo(() => new Map(signals.map((row) => [row.signal_id, row])), [signals]);
	// A confirmed or booked leg changes progress and version, not the order that was checked.
	const selectionFor = useCallback(
		(signalId: string) => {
			const row = rowsById.get(signalId);
			if (!row) return { signalId, binding: undefined };
			const plan = getPlanForSignal(row);
			return {
				signalId,
				binding: JSON.stringify([
					row.instrument_id,
					generation,
					plan?.plan_id,
					plan?.side,
					plan?.progress.planned_shares,
					plan?.plan_price,
					plan?.stop_price,
				]),
			};
		},
		[rowsById, getPlanForSignal, generation],
	);
	// Manual clicks bind to what is visible, even during a background refresh.
	const [selection, setSelection] = useState(() =>
		(initialSelection ?? []).map((signalId) =>
			factsPending || factsFailed ? { signalId, binding: undefined } : selectionFor(signalId),
		),
	);
	const batchSelectedIds = useMemo(() => selection.map((item) => item.signalId), [selection]);
	// Initial receipt IDs can precede their first successful directory and plan read.
	useLayoutEffect(() => {
		if (factsPending || factsFailed) return;
		if (!selection.some((item) => item.binding === undefined && selectionFor(item.signalId).binding !== undefined))
			return;
		setSelection((prev) => prev.map((item) => (item.binding === undefined ? selectionFor(item.signalId) : item)));
	}, [selection, selectionFor, factsPending, factsFailed]);
	type Exclusion = Pick<ReviewLine, "signalId" | "instrumentId" | "planId" | "version">;
	const [exclusions, setExclusions] = useState<readonly Exclusion[]>(
		() => restored?.filter((row) => row.excluded) ?? [],
	);
	const matchesPlan = useCallback(
		(saved: Exclusion) => {
			const row = rowsById.get(saved.signalId);
			const plan = row ? getPlanForSignal(row) : null;
			return (
				row?.instrument_id === saved.instrumentId &&
				saved.planId === (plan?.plan_id ?? null) &&
				saved.version === (plan?.plan_version ?? null)
			);
		},
		[rowsById, getPlanForSignal],
	);
	const excludeRemainingSignalIds = useMemo(
		() => exclusions.filter(matchesPlan).map((row) => row.signalId),
		[exclusions, matchesPlan],
	);
	const [batchRevision, setBatchRevision] = useState(0);
	const [comparing, setComparing] = useState(false);

	const [proposals, setProposals] = useState<ReadonlyMap<string, OrderProposal>>(
		() => new Map(restored?.flatMap((row) => (row.proposal ? [[row.signalId, row.proposal] as const] : [])) ?? []),
	);
	const currentProposal = selectedSignal ? proposals.get(selectedSignal.signal_id) : undefined;
	const activeProposal =
		currentProposal &&
		currentProposal.planId === selectedPlan?.plan_id &&
		currentProposal.version === selectedPlan.plan_version
			? currentProposal
			: undefined;
	const changeProposal = (proposal: OrderProposal | null) => {
		if (!selectedSignal) return;
		setProposals((prev) => {
			const next = new Map(prev);
			if (proposal) next.set(selectedSignal.signal_id, proposal);
			else next.delete(selectedSignal.signal_id);
			return next;
		});
	};
	const buildBatchItemForRow = useCallback(
		(row: SignalQueueRow): BatchSignalItemRequest => {
			const plan = getPlanForSignal(row);
			const localParams = getPlanForRow(row);
			const entryNum = Number(localParams.entry);
			const stopNum = Number(localParams.stop);
			const side: "buy" | "sell" = plan?.side ?? resolveSignalSide(row);
			if (plan) {
				const proposed = proposals.get(row.signal_id);
				const adopted = proposed?.planId === plan.plan_id && proposed?.version === plan.plan_version ? proposed : null;
				const excludeRemaining = excludeRemainingSignalIds.includes(row.signal_id);
				return {
					plan_id: plan.plan_id,
					expected_plan_version: plan.plan_version,
					...(adopted ? { proposed_shares: adopted.shares, proposed_stop: adopted.stop } : {}),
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
					expected_stopped_shares: plan.progress.stopped_remaining_shares,
					exclude_unconfirmed_remaining: excludeRemaining,
					plan_price: Number(plan.plan_price),
					stop_price: plan.stop_price != null ? Number(plan.stop_price) : null,
				};
			}
			const local1r = computeLocalPreTrade1R({
				totalCapital: effectiveCapitalNum,
				riskPct: Number(riskPctStr) / 100,
				maxPositionWeight: 0.25,
				entryPrice: entryNum,
				stopPrice: stopNum,
				instrumentCode: row.ticker,
			});
			// C1.5: Never pad 0-share/truncated sizing up to lotStep!
			const plannedShares = local1r.valid && local1r.suggestedShares > 0 ? local1r.suggestedShares : 0;
			const excludeRemaining = excludeRemainingSignalIds.includes(row.signal_id);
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
		[effectiveCapitalNum, excludeRemainingSignalIds, getPlanForRow, getPlanForSignal, riskPctStr, proposals],
	);

	const orderSignals = useMemo(
		() => batchSelectedIds.flatMap((id) => rowsById.get(id) ?? []),
		[batchSelectedIds, rowsById],
	);
	const selectedBatchItems = useMemo(
		() => orderSignals.map(buildBatchItemForRow),
		[orderSignals, buildBatchItemForRow],
	);
	const batchLines = orderSignals.map((row, i) => {
		const item = selectedBatchItems[i];
		const progress = getPlanForSignal(row)?.progress;
		return {
			signalId: row.signal_id,
			excluded: !!item?.exclude_unconfirmed_remaining,
			strategy: row.strategy_name || row.strategy_id,
			availableShares:
				item?.proposed_shares ?? progress?.actionable_remaining_shares ?? item?.remaining_unconfirmed_shares ?? 0,
		};
	});
	const focusItem = selectedBatchItems[orderSignals.findIndex((row) => row.signal_id === selectedSignal?.signal_id)];
	const [removed, setRemoved] = useState<readonly string[]>([]);
	const selectionBasis = JSON.stringify([signalDate, effectiveManualId, simPhase, simAsOfDate]);
	const previousBasis = useRef(selectionBasis);
	useLayoutEffect(() => {
		if (previousBasis.current === selectionBasis) return;
		previousBasis.current = selectionBasis;
		setFeePercent(DEFAULT_FEE_PERCENT);
		setRestored([]);
		setSelection([]);
		setProposals(new Map());
		setRemoved([]);
		setExclusions([]);
		setComparing(false);
	}, [selectionBasis]);
	const toggleBatchSelection = useCallback(
		(signalId: string) => {
			const deselect = batchSelectedIds.includes(signalId);
			if (!deselect && (!rowsById.has(signalId) || hasPendingReceipt(signalId))) return;
			setBatchRevision((rev) => rev + 1);
			setRemoved((prev) => (deselect ? [...prev, signalId] : prev.filter((id) => id !== signalId)));
			setSelection((prev) =>
				deselect ? prev.filter((item) => item.signalId !== signalId) : [...prev, selectionFor(signalId)],
			);
		},
		[batchSelectedIds, hasPendingReceipt, selectionFor, rowsById],
	);

	const removeFromBatch = useCallback((signalId: string) => {
		setSelection((prev) => prev.filter((item) => item.signalId !== signalId));
	}, []);

	const restoreToBatch = useCallback(
		(signalId: string) => {
			if (!rowsById.has(signalId) || hasPendingReceipt(signalId)) return;
			setSelection((prev) =>
				prev.some((item) => item.signalId === signalId) ? prev : [...prev, selectionFor(signalId)],
			);
		},
		[hasPendingReceipt, selectionFor, rowsById],
	);

	const lost = orderSignals.length !== batchSelectedIds.length;
	const awaitingReceipt = batchSelectedIds.some(hasPendingReceipt);
	const droppedProposal = orderSignals.some(
		(row, index) => proposals.has(row.signal_id) && selectedBatchItems[index]?.proposed_shares == null,
	);
	const staleReview =
		generationMismatch ||
		(!factsPending &&
			!factsFailed &&
			selection.some((item) => item.binding !== undefined && item.binding !== selectionFor(item.signalId).binding)) ||
		droppedProposal ||
		restored === null ||
		!restored.every(matchesPlan) ||
		exclusions.length !== excludeRemainingSignalIds.length;
	const invalidPriceIndex = selectedBatchItems.findIndex(
		(item) => item.plan_price == null || !Number.isFinite(item.plan_price) || item.plan_price <= 0,
	);
	const missingPrice = selectedBatchItems[invalidPriceIndex];
	const priceIssue = missingPrice ? `第 ${invalidPriceIndex + 1} 行 ${missingPrice.ticker} 缺少有效申报价` : null;
	const ambiguous = orderSignals.find((row) => unresolved?.has(row.signal_id));
	const reviewError = ambiguous
		? `${ambiguous.ticker} 计划归属或方向不明`
		: !factsPending && (staleReview || lost)
			? "原勾选、计划版本或试算条件已变化，请重新核对整组选区"
			: priceIssue;
	const reviewKey =
		batchSelectedIds.length || proposals.size || excludeRemainingSignalIds.length ? snapshotId : undefined;
	const saveReview = useCallback(
		(source: SignalReceipt) => {
			if (!source.reviewKey) return;
			if (awaitingReceipt || staleReview || lost || factsPending || factsFailed) return;
			const lines: ReviewLine[] = [];
			for (const row of signals) {
				const proposal = proposals.get(row.signal_id) ?? null;
				const excluded = excludeRemainingSignalIds.includes(row.signal_id);
				if (!proposal && !excluded && !batchSelectedIds.includes(row.signal_id)) continue;
				const plan = getPlanForSignal(row);
				lines.push({
					signalId: row.signal_id,
					instrumentId: row.instrument_id,
					planId: plan?.plan_id ?? null,
					version: plan?.plan_version ?? null,
					proposal,
					excluded,
					...(plan ? {} : { localPlan: getPlanForRow(row) }),
				});
			}
			if (!saveBasketReview(source, lines, feePercent, { riskPct: riskPctStr, capitalOverride }))
				onFeedback({ kind: "error", text: "未能保存试算条件，返回时需重新勾选" });
		},
		[
			awaitingReceipt,
			batchSelectedIds,
			excludeRemainingSignalIds,
			feePercent,
			getPlanForRow,
			riskPctStr,
			capitalOverride,
			factsFailed,
			factsPending,
			getPlanForSignal,
			lost,
			onFeedback,
			proposals,
			signals,
			staleReview,
		],
	);
	const resetReview = useCallback(() => {
		setFeePercent(DEFAULT_FEE_PERCENT);
		setRestored([]);
		setSelection([]);
		setProposals(new Map());
		setExclusions([]);
		setRemoved([]);
		setComparing(false);
	}, []);
	const ready =
		!awaitingReceipt &&
		!reviewError &&
		comparing &&
		selectedBatchItems.length > 0 &&
		selectedBatchItems.every((item) => !!item.planned_shares) &&
		!factsPending &&
		!factsFailed;
	const comparison = useQuery(
		signalsQueries.batchComparison(
			{
				account_id: effectiveManualId || null,
				as_of_date: simAsOfDate,
				phase: simPhase,
				lake_generation_id: generation ?? null,
				...(effectiveManualId ? {} : { starting_cash: effectiveStartingCash, total_equity: effectiveCapitalNum }),
				items: selectedBatchItems,
				focus_plan_id: focusItem?.plan_id ?? null,
				focus_instrument_id:
					focusItem && selectedBatchItems.filter((i) => i.instrument_id === focusItem.instrument_id).length === 1
						? (focusItem.instrument_id ?? null)
						: null,
			},
			ledgerHash,
			ready,
		),
	);
	const runComparison = () => {
		if (awaitingReceipt) return;
		if (factsFailed || comparison.isError) retryFacts();
		if (ready) void comparison.refetch();
		setComparing(true);
	};
	const clearBatchSimulation = useCallback(() => setComparing(false), []);

	const excludedBasketRows: { readonly ticker: string; readonly reason: string }[] = [];
	for (const row of batchSelectedIds.length ? orderSignals : signals) {
		const plan = getPlanForSignal(row);
		let reason = "";
		const adopted = proposals.get(row.signal_id);
		if (hasPendingReceipt(row.signal_id)) reason = "原回执尚未核实，请先核对回执或移出该行";
		else if (unresolved?.has(row.signal_id)) reason = "计划归属或方向不明";
		else if (adopted && (adopted.planId !== plan?.plan_id || adopted.version !== plan.plan_version))
			reason = "原计划已变化，请清除旧试算";
		else if (row.is_vetoed || plan?.status === "vetoed" || row.direction === "hold") reason = "已否决或持有";
		else if (
			restrictions?.[plan?.side ?? resolveSignalSide(row)].has(row.instrument_id) ||
			row.is_suspended ||
			row.is_one_word_limit ||
			plan?.status === "blocked"
		)
			reason = "暂停执行";
		else if (excludeRemainingSignalIds.includes(row.signal_id)) reason = "已暂不执行未确认余量";
		else if (plan && (plan.progress.actionable_remaining_shares ?? plan.progress.remaining_shares) <= 0)
			reason = "无可继续操作余量";
		if (reason) excludedBasketRows.push({ ticker: row.ticker, reason });
	}
	const invalidFee = !isFeePercent(feePercent);
	const feeRate = invalidFee ? "" : QuantDecimal.from(feePercent.trim()).div(100).toFixed(6);
	const empty = !batchSelectedIds.length;
	const missing = lost || staleReview;
	const ineligible = !effectiveManualId || !ledgerHash || generation == null || readOnly;
	const zero = selectedBatchItems.find((item) => !item.planned_shares);
	const blocked =
		priceIssue ??
		(empty
			? "请先勾选指令"
			: missing
				? "勾选对象已离开当前范围，请重选"
				: ineligible
					? "仅允许已核对的当前 Manual 账户"
					: invalidFee
						? "请填写 0–100% 的预估费率，最多 4 位小数"
						: excludedBasketRows.length
							? excludedBasketRows.map(({ ticker, reason }) => `${ticker} ${reason}`).join(" · ")
							: zero
								? `${zero.ticker} 可新报 0 股`
								: null);
	const eligibleForCheck = !blocked && !factsPending && !factsFailed;
	const checkBody = {
		account_id: effectiveManualId,
		as_of_date: simAsOfDate,
		phase: simPhase,
		lake_generation_id: generation ?? null,
		items: selectedBatchItems.map((item, i) => ({
			...item,
			signal_id: orderSignals[i]?.signal_id ?? null,
			strategy_id: orderSignals[i]?.strategy_id ?? null,
		})),
		order_check: { signal_date: signalDate, fee_rate: feeRate },
	};
	const check = useQuery(signalsQueries.batchComparison(checkBody, ledgerHash, eligibleForCheck));
	const receipt = eligibleForCheck && !check.isError && check.fetchStatus === "idle" ? check.data?.order_check : null;
	const exportableBasketRows = receipt && !receipt.reasons.length ? receipt.rows : [];
	const removedLabels = removed.map((id) => rowsById.get(id)?.ticker).filter(Boolean);
	const requiredCash = receipt ? `含费共需 ¥${QuantDecimal.from(receipt.required_cash).toFixed(2)}` : "";
	const orderIssues = receipt && receipt.reasons.length > 1 ? receipt.reasons : [];
	const orderSummary =
		(removedLabels.length ? `已移出 ${removedLabels.join("、")} · ` : "") +
		(blocked
			? empty
				? blocked
				: `本地限制 · ${blocked} · 本次尚未核验`
			: factsFailed || check.isError
				? describeApiError(check.error, "账户或计划有变化，请重新核对")
				: !receipt
					? "正在核对申报条件…"
					: receipt.reasons.length
						? `本次核验未通过 · ${receipt.reasons[0]}${Number(receipt.shortfall) > 0 ? ` · ${requiredCash}${orderIssues.length ? ` · 可用现金缺 ${QuantDecimal.from(receipt.shortfall).toFixed(2)} 元，未登记卖款不计入` : ""}` : ""}`
						: `预留待登记 ¥${QuantDecimal.from(receipt.pending_buy_reserve).toFixed(2)} · ${requiredCash} · ${receipt.rows
								.map((row) => {
									const price = formatTickPrice(
										Number(row.price),
										resolvePricePrecision({ priceIncrement: Number(row.price_increment) }),
									);
									const fee = QuantDecimal.from(row.estimated_fee);
									return `${row.ticker} ${row.side === "buy" ? "买" : "卖"} ${row.quantity} × ${price}${fee.gt(0) ? `，预估费用 ¥${fee.toFixed(2)}` : ""}`;
								})
								.join(" · ")}`);
	// A pending receipt revokes eligibility even if the server still reports the same plan version.
	// Include eligibility so that leaving and returning to the same inputs cancels an in-flight export.
	const identity = JSON.stringify([checkBody, ledgerHash, basketFormat, batchSelectedIds, eligibleForCheck, scope]);
	const revision = useMemo(() => ({ identity }), [identity]);
	const activeRevision = useRef<typeof revision | null>(null);
	useLayoutEffect(() => {
		activeRevision.current = revision;
		return () => {
			activeRevision.current = null;
		};
	}, [revision]);
	const issuing = useRef(false);
	const issueOrder = async (action: "copy" | "download") => {
		if (activeRevision.current !== revision || !receipt || !exportableBasketRows.length || issuing.current) return;
		issuing.current = true;
		try {
			const fresh = await check.refetch({ throwOnError: true });
			if (activeRevision.current !== revision) return;
			const order = fresh.data?.order_check;
			if (!order || order.reasons.length || JSON.stringify(order) !== JSON.stringify(receipt)) {
				onFeedback({ kind: "error", text: "指令条件已变化，请核对最新结果后重试" });
				return;
			}
			const rows: OrderBasketRowInput[] = order.rows.map((row, index) => ({
				tsCode: row.ticker,
				name: row.name,
				price: Number(row.price),
				side: row.side,
				quantity: row.quantity,
				priceIncrement: Number(row.price_increment),
				strategyName: orderSignals[index]?.strategy_name,
			}));
			const csv = formatOrderBasketCsv(basketFormat, rows, { includeBom: action === "download" });
			const meta = ORDER_BASKET_FORMAT_OPTIONS.find((opt) => opt.id === basketFormat);
			if (action === "copy") {
				if (!navigator.clipboard?.writeText) throw new Error("剪贴板不可用");
				await navigator.clipboard.writeText(csv);
			} else {
				downloadTextBlob(csv, `ditto-order-basket-${meta?.fileSuffix ?? basketFormat}-${signalDate}.csv`);
			}
			if (activeRevision.current === revision)
				onFeedback({
					kind: "ok",
					text: `已${action === "copy" ? "复制" : "导出"} ${meta?.label ?? basketFormat} 指令篮子（${rows.length} 条，仅离线核对）。`,
				});
		} catch (error) {
			if (activeRevision.current !== revision) return;
			onFeedback({ kind: "error", text: `未能输出指令，请重新核对。 ${describeApiError(error)}` });
			retryFacts();
		} finally {
			issuing.current = false;
		}
	};

	const toggleExcludeRemaining = useCallback(
		(signalId: string) => {
			const row = rowsById.get(signalId);
			if (!row) return;
			const plan = getPlanForSignal(row);
			setBatchRevision((rev) => rev + 1);
			setExclusions((prev) =>
				prev.some((line) => line.signalId === signalId)
					? prev.filter((line) => line.signalId !== signalId)
					: [
							...prev,
							{
								signalId,
								instrumentId: row.instrument_id,
								planId: plan?.plan_id ?? null,
								version: plan?.plan_version ?? null,
							},
						],
			);
		},
		[rowsById, getPlanForSignal],
	);

	return {
		awaitingReceipt,
		reviewError,
		reviewKey,
		saveReview,
		resetReview,
		activeProposal,
		changeProposal,
		staleProposal: !!currentProposal && !activeProposal,
		basketFormat,
		setBasketFormat,
		batchSelectedIds,
		excludeRemainingSignalIds,
		toggleExcludeRemaining,
		excludedBasketRows,
		batchRevision,
		selectedBatchItems,
		batchLines,
		toggleBatchSelection,
		removeFromBatch,
		restoreToBatch,
		buildBatchItemForRow,
		batchSimResult:
			ready && comparison.fetchStatus === "idle" && !comparison.isError ? (comparison.data ?? null) : null,
		comparisonPending: comparing && (factsPending || comparison.isFetching),
		comparisonError:
			comparing && (factsFailed || comparison.isError)
				? describeApiError(comparison.error, "计划或账本未能更新")
				: null,
		runComparison,
		clearBatchSimulation,
		exportableBasketRows,
		orderSummary,
		orderIssues,
		feePercent,
		setFeePercent,
		handleDownloadBasketCsv: () => issueOrder("download"),
		handleCopyBasketClipboard: () => issueOrder("copy"),
	};
}
