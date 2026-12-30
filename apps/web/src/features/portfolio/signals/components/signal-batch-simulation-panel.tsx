import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useRef } from "react";
import { isRejectedWrite } from "@/api/errors";
import { SharedZeroCashAxis, TriStateDecisionGlyph } from "@/components/data";
import { Button } from "@/components/ui/button";
import {
	type BatchSignalItemRequest,
	type BatchSimulateResponse,
	type OrderDraftBatchResponse,
	type SaveOrderDraftBatchRequest,
	saveOrderDraftBatch,
	signalPlanKeys,
	signalPlanQueries,
} from "@/entities/account";
import { apiErrorDetail } from "@/lib/api-error-text";

export interface SignalBatchSimulationPanelProps {
	readonly accountId: string;
	readonly accountName: string;
	readonly signalDate: string;
	readonly selectedCount: number;
	readonly simulation: BatchSimulateResponse | null;
	readonly isSimulating: boolean;
	readonly awaitingReceipt: boolean;
	readonly reviewError: string | null;
	readonly isHistoricalReadOnly: boolean;
	readonly batchItems: readonly BatchSignalItemRequest[];
	readonly batchLines: readonly {
		readonly signalId: string;
		readonly strategy: string;
		readonly availableShares: number;
	}[];
	readonly onRunCompare: () => void;
	readonly onExcludeFromBatch?: ((signalId: string) => void) | undefined;
	readonly onFeedback: (feedback: { readonly kind: "ok" | "error"; readonly text: string }) => void;
}

// OrderDraftBatchItem stores a snapshot, not the simulation overrides or a version lock.
function draftIssue(items: readonly BatchSignalItemRequest[]) {
	if (items.some((item) => item.exclude_unconfirmed_remaining)) return "草稿无法排除余量，请恢复或取消勾选";
	if (items.some((item) => (item.expected_stopped_shares ?? 0) > 0)) return "草稿无法标记已停止余量，请取消勾选";
	if (
		items.some(
			(item) =>
				(item.proposed_shares != null && item.proposed_shares !== item.remaining_unconfirmed_shares) ||
				(item.proposed_stop != null && Number(item.proposed_stop) !== item.stop_price),
		)
	)
		return "草稿仅存原股数和止损，请恢复原计划试算";
	return null;
}

function pendingDraft(slot: string) {
	try {
		return sessionStorage.getItem(slot);
	} catch {
		return undefined;
	}
}

function fmtCny(val: number): string {
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(val);
}

/**
 * V15 Batch What-If & Leave-One-Out Cash Comparison Panel (US 7):
 * - Fixed confirmed legs always remain counted in cash & industry exposure
 * - Leave-one-out comparison (`逐笔比较`) allows tentatively removing ONLY remaining_unconfirmed_shares
 * - Renders all comparison rows on a single pixel-locked SharedZeroCashAxis
 * - Explicitly marks `VaR：未重算` / `压力测试：未重算` on custom unsaved drafts
 */
export function SignalBatchSimulationPanel({
	accountId,
	accountName,
	signalDate,
	selectedCount,
	simulation,
	isSimulating,
	awaitingReceipt,
	reviewError,
	isHistoricalReadOnly,
	batchItems,
	batchLines,
	onRunCompare,
	onExcludeFromBatch,
	onFeedback,
}: SignalBatchSimulationPanelProps) {
	const queryClient = useQueryClient();
	// The comparison unmounts while recalculating. Keep focus in this scope
	// only until the opposite action for the same signal becomes available.
	const scopeRef = useRef<HTMLParagraphElement>(null);
	const pendingFocus = useRef<string | null>(null);
	function toggleRemaining(signalId: string) {
		scopeRef.current?.focus({ preventScroll: true });
		pendingFocus.current = signalId;
		onExcludeFromBatch?.(signalId);
	}
	function focusAction(signalId: string, button: HTMLButtonElement | null) {
		if (button && pendingFocus.current === signalId && document.activeElement === scopeRef.current) {
			button.focus();
		}
	}

	const sales = simulation?.leave_one_out_cash_options.filter((o) => o.side === "sell") ?? [];
	const main = sales.length === 1 ? sales[0] : undefined;
	const buys =
		simulation?.leave_one_out_cash_options.filter(
			(o) => o.side === "buy" && (o.fixed_confirmed_shares > 0 || o.removable_shares > 0),
		).length ?? 0;
	const removed = batchLines.flatMap((line, i) => {
		const item = batchItems[i];
		return item?.exclude_unconfirmed_remaining ? [{ line, item }] : [];
	});
	const comparison = simulation?.same_origin_comparison;
	const options = simulation?.leave_one_out_cash_options ?? [];
	const counts = new Map<number, number>();
	for (const opt of options) counts.set(opt.instrument_id, (counts.get(opt.instrument_id) ?? 0) + 1);
	const focus = options.find((o) =>
		comparison?.plan_id ? o.plan_id === comparison.plan_id : o.instrument_id === comparison?.instrument_id,
	);
	const focusRows = () => {
		if (!comparison || !focus) return [];
		const leg = comparison.this_leg_scenario;
		const whole = comparison.whole_plan_scenario;
		const name = `${focus.name || focus.ticker}${(counts.get(focus.instrument_id) ?? 0) > 1 ? ` · ${batchLines[options.indexOf(focus)]?.strategy}` : ""} · ${focus.side === "sell" ? "卖出" : "买入"}`;
		return [
			...(leg.shares !== whole.shares
				? [{ id: "focus-leg", label: `${name} · 仅本笔 ${leg.shares} 股`, cashAfter: leg.ending_cash }]
				: []),
			{
				id: "focus-whole",
				label: `${name} · ${whole.shares > 0 ? `仅此计划 ${whole.shares} 股` : "本次不再执行 · 0 股"}`,
				cashAfter: whole.ending_cash,
			},
		];
	};
	const cashOrigin = simulation?.account_id ? accountName : "假设资金";
	const executionScope = removed.length ? "按当前范围执行后" : "全选执行后";
	const after = main?.can_remove ? main.cash_after_removing : simulation?.full_batch_cash;
	const scope = batchItems.map((i) => `${i.name || i.ticker}${i.side === "sell" ? "卖出" : "买入"}`).join("、");

	const savedBatchesQuery = useQuery(
		signalPlanQueries.batches(
			{ accountId: accountId || undefined, signalDate, limit: 5 },
			{ enabled: Boolean(signalDate) },
		),
	);

	const reasonId = useId();
	const saveIssue = reviewError ? "请清除旧试算并重选后再保存" : draftIssue(batchItems);
	const slot = `ditto.pending-batch:${JSON.stringify([accountId, signalDate])}`;
	const pendingId = pendingDraft(slot);
	const writeBlocked =
		!!saveIssue ||
		!accountId ||
		!batchItems.length ||
		!selectedCount ||
		isHistoricalReadOnly ||
		awaitingReceipt ||
		isSimulating;
	const saveBatchMutation = useMutation({
		networkMode: "always",
		retry: false,
		mutationFn: async ({
			source,
			batchId,
			request,
		}: {
			source: string;
			batchId: string;
			request: SaveOrderDraftBatchRequest | null;
		}) => {
			if (source !== slot) throw new Error("账户或信号日已变化，请核对原批次");
			const matches = (draft: OrderDraftBatchResponse) =>
				draft.batch_id === batchId && draft.account_id === accountId && draft.signal_date === signalDate;
			let saved: OrderDraftBatchResponse | undefined;
			if (request) {
				if (writeBlocked || pendingDraft(source) !== null) throw new Error("草稿状态已变化，请重核");
				sessionStorage.setItem(source, batchId);
				try {
					saved = await saveOrderDraftBatch(request);
				} catch (err) {
					if (isRejectedWrite(err)) {
						sessionStorage.removeItem(source);
						throw err;
					}
				}
			}
			const recovered = !saved || !matches(saved);
			if (!saved || recovered) {
				const query = signalPlanQueries.batchReceipts({ accountId, signalDate, limit: 200 });
				await queryClient.cancelQueries({ queryKey: query.queryKey, exact: true });
				const receipts = await queryClient.fetchQuery(query);
				saved = receipts.find(matches);
				if (!saved) throw new Error("最近 200 份中未核到原草稿");
			}
			if (pendingDraft(source) === batchId) sessionStorage.removeItem(source);
			return { saved, recovered };
		},
		onSuccess: ({ saved }, { source }) => {
			if (source === slot)
				onFeedback({
					kind: "ok",
					text: `已保存非账本批量待核对草稿回执 ${saved.batch_id}（${saved.items.length} 条标的）。仅存当下快照，不随计划更新，使用前请重核。`,
				});
			void queryClient.invalidateQueries({ queryKey: signalPlanKeys.all });
		},
		onError: (err, { source, batchId }) => {
			if (source !== slot) return;
			const id = pendingDraft(source);
			onFeedback({
				kind: "error",
				text:
					id !== null
						? `非账本草稿 ${id ?? batchId} 未确认，请核对草稿回执，未重发。${apiErrorDetail(err)}`
						: `草稿未保存。${apiErrorDetail(err)}`,
			});
		},
	});

	function submitDraft() {
		const id = pendingDraft(slot);
		if (id === undefined || id !== pendingId) {
			onFeedback({ kind: "error", text: "草稿回执不可读或已变化，请先重新核对，未重发。" });
			return;
		}
		// A batch ID is an upsert key. Pending receipts only permit a read.
		if (id !== null) {
			saveBatchMutation.mutate({ source: slot, batchId: id, request: null });
			return;
		}
		if (writeBlocked) return;
		const batchId = `draft-batch-${crypto.randomUUID()}`;
		saveBatchMutation.mutate({
			source: slot,
			batchId,
			request: {
				batch_id: batchId,
				account_id: accountId,
				signal_date: signalDate,
				items: batchItems.map(
					({
						expected_plan_version: _version,
						expected_stopped_shares: _stopped,
						exclude_unconfirmed_remaining: _excluded,
						proposed_shares: _shares,
						proposed_stop: _stop,
						...snapshot
					}) => snapshot,
				),
				cash_summary: simulation
					? {
							starting_cash: simulation.starting_cash,
							baseline_confirmed_cash: simulation.baseline_confirmed_cash,
							full_batch_cash: simulation.full_batch_cash,
							...(simulation.is_valuation_complete ? { conflict_count: simulation.conflict_count } : {}),
						}
					: {},
			},
		});
	}
	const verified = saveBatchMutation.variables?.source === slot && saveBatchMutation.data?.recovered;
	return (
		<section
			aria-label="批量现金试算与逐笔留一比较"
			data-testid="signals-batch-panel"
			className="rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) px-3 py-2 text-sm space-y-1.5"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div className="flex flex-wrap items-center gap-2">
					<TriStateDecisionGlyph state="simulated" label="批量试算" />
					<span className="font-data text-(--text-secondary)">已勾选 {selectedCount} 笔</span>
					<span
						data-testid="batch-var-uncomputed-badge"
						className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 py-0.5 text-sm text-(--text-tertiary)"
					>
						VaR：未重算 · 压力测试：未重算
					</span>
				</div>
				<div className="flex flex-wrap items-center gap-1.5">
					<Button
						type="button"
						size="sm"
						variant="default"
						data-testid="signals-batch-compare-btn"
						disabled={selectedCount === 0 || isSimulating || awaitingReceipt || !!reviewError}
						onClick={onRunCompare}
					>
						{isSimulating ? "试算中…" : "逐笔比较"}
					</Button>
					<Button
						type="button"
						size="sm"
						variant="outline"
						data-testid="signals-save-batch-draft-btn"
						aria-describedby={!pendingId && saveIssue ? reasonId : undefined}
						title={
							pendingId
								? `只核对非账本草稿 ${pendingId}，不会重新提交`
								: (saveIssue ?? "保存当下草稿快照，不随计划更新，使用前请重核")
						}
						disabled={(!pendingId && writeBlocked) || saveBatchMutation.isPending}
						onClick={submitDraft}
					>
						{saveBatchMutation.isPending
							? "处理中…"
							: pendingId
								? "核对草稿回执"
								: verified
									? "另存新草稿"
									: "保存批量草稿"}
					</Button>
				</div>
			</div>

			<div>
				<p
					key={JSON.stringify([accountId, signalDate])}
					ref={scopeRef}
					tabIndex={-1}
					onBlur={() => {
						pendingFocus.current = null;
					}}
					data-testid="batch-scope"
					className="inline text-sm text-(--text-secondary)"
				>
					{reviewError ? "本批范围待核" : selectedCount > 0 ? `勾选范围 · ${scope}` : "请勾选要一起比较的信号"}
				</p>
				{saveIssue && (
					<span id={reasonId} className="text-(--status-warn-fg)">
						{" "}
						· {saveIssue}
					</span>
				)}
			</div>
			{removed.map(({ line, item: i }) => {
				return (
					<button
						key={line.signalId}
						type="button"
						className="text-sm text-(--text-link) underline"
						ref={(button) => focusAction(line.signalId, button)}
						onClick={() => toggleRemaining(line.signalId)}
					>
						{i.name}已暂不计入 {line.availableShares} 股 · 恢复{i.name}未确认余量 · {line.strategy}
					</button>
				);
			})}
			{simulation && after != null && (
				<div className="space-y-1.5 text-sm font-tabular">
					<p className="flex flex-wrap items-baseline gap-x-3 border-t border-(--border-subtle) pt-1.5 font-semibold">
						<span>
							{cashOrigin} ·{" "}
							{simulation.as_of_date &&
								`${simulation.as_of_date} ${simulation.phase === "PRE_OPEN" ? "盘前" : "盘后"} · `}
							{simulation.account_id ? "账本可用" : "试算起点"} ¥{fmtCny(simulation.starting_cash)}
							{simulation.cash_basis === "includes_booked" ? "（含已登记）" : ""}
						</span>
						{buys > 0 && (
							<strong className={simulation.buys_first_cash < 0 ? "text-base text-(--status-danger-fg)" : "text-base"}>
								{simulation.buys_first_cash < 0 ? "先买缺口" : "先买后余"} ¥
								{fmtCny(Math.abs(simulation.buys_first_cash))}
							</strong>
						)}
						<span className="font-normal text-(--text-secondary)">
							{buys > 0 && sales.length > 0 && "不计未登卖款 · "}未计费
						</span>
					</p>
					<div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
						{main && main.fixed_confirmed_shares > 0 ? (
							<span className="text-(--text-secondary)">
								保留已确认 {main.fixed_confirmed_shares} 股，待登记 · 假设回笼 ¥{fmtCny(main.fixed_cash_delta)}
							</span>
						) : null}
						{main?.can_remove ? (
							<>
								<h2 className="text-base font-semibold leading-tight whitespace-nowrap">
									当前范围 ¥{fmtCny(simulation.full_batch_cash)}
								</h2>
								<span className="text-(--text-secondary)">含假设卖款</span>
								<span className="text-(--text-secondary)">
									{main.name || main.ticker} · 预览暂不计入余 {main.removable_shares} 股 （
									{after > simulation.full_batch_cash ? "多" : after < simulation.full_batch_cash ? "少" : "差额"} ¥
									{fmtCny(Math.abs(simulation.full_batch_cash - after))}）
								</span>
								<span data-testid="batch-headline" className="font-medium text-(--text-secondary)">
									未应用预览 · {after < 0 ? "试算缺口" : "试算可用"} ¥{fmtCny(Math.abs(after))}
								</span>
							</>
						) : (
							<>
								<h2 data-testid="batch-headline" className="text-base font-semibold leading-tight">
									当前范围 · {after < 0 ? "试算缺口" : "试算可用"} ¥{fmtCny(Math.abs(after))}
									{sales.length > 0 && (
										<span className="text-sm font-normal text-(--text-secondary)">
											{after > simulation.buys_first_cash ? " · 含假设卖款" : " · 不含假设卖款"}
										</span>
									)}
								</h2>
								<span className="text-(--text-secondary)">当前试算 · {executionScope}</span>
							</>
						)}
					</div>
					<SharedZeroCashAxis
						rows={[
							...focusRows(),
							...(simulation.leave_one_out_cash_options.some((o) => o.fixed_confirmed_shares > 0)
								? [
										{
											id: "only-fixed",
											label: "仅计待登记 · 固定已确认",
											cashAfter: simulation.baseline_confirmed_cash,
										},
									]
								: []),
							...(buys > 0 && sales.length > 0
								? [
										{
											id: "buys-first",
											label: `先付 ${buys} 笔买款 · 不计未登卖款`,
											cashAfter: simulation.buys_first_cash,
										},
									]
								: []),
							{
								id: "full-batch",
								label: `${executionScope} · ${selectedCount} 笔`,
								cashAfter: simulation.full_batch_cash,
							},
							...simulation.leave_one_out_cash_options.map((opt, index) => {
								const line = batchLines[index];
								const item = batchItems[index];
								const name = opt.name || opt.ticker || opt.instrument_id;
								const version = item?.expected_plan_version ? ` v${item.expected_plan_version}` : "";
								const strategy = (counts.get(opt.instrument_id) ?? 0) > 1 ? ` · ${line?.strategy}` : "";
								const booked = item?.booked_shares ? ` · 已登记 ${item.booked_shares} 股` : "";
								return {
									id: line?.signalId ?? String(index),
									label: `${name}${version} · ${opt.side === "sell" ? "卖出" : "买入"}${strategy}${booked}`,
									cashAfter: opt.cash_after_removing,
									canRemove: opt.can_remove,
									fixedConfirmedShares: opt.fixed_confirmed_shares,
									removableShares: opt.removable_shares,
									actionLabel: opt.can_remove && onExcludeFromBatch ? "暂不执行余量" : undefined,
									actionRef: line
										? (button: HTMLButtonElement | null) => focusAction(line.signalId, button)
										: undefined,
									onAction:
										opt.can_remove && onExcludeFromBatch && line ? () => toggleRemaining(line.signalId) : undefined,
								};
							}),
						]}
					/>
					<p className="text-(--text-secondary)">
						各行独立比较 · 不含费用 ·{" "}
						{simulation.is_valuation_complete
							? `现金与风险冲突 ${simulation.conflict_count} 项`
							: "持仓估值不全，行业与风险比例待核"}
						{simulation.is_valuation_complete &&
							simulation.industry_exposures
								.filter((ind) => ind.exceeds_limit)
								.map((ind) => ` · ${ind.industry}超限 ${(100 * ind.excess_weight).toFixed(2)} 个百分点`)}
						{simulation.is_valuation_complete &&
							simulation.single_position_risks
								.filter((i) => i.exceeds_1r_budget)
								.map((i) => ` · ${i.ticker} 超 1R ¥${fmtCny(Number(i.risk_1r_excess_cny))}`)}
					</p>
				</div>
			)}

			{(savedBatchesQuery.data?.length ?? 0) > 0 && (
				<div className="border-t border-(--border-subtle) pt-2 text-sm text-(--text-tertiary)">
					最近已存批量草稿回执：
					{(savedBatchesQuery.data ?? [])
						.filter((b) => b.account_id === accountId && b.signal_date === signalDate)
						.slice(0, 5)
						.map((b) => `${b.batch_id} (${b.items.length}项)`)
						.join(" · ")}
				</div>
			)}
		</section>
	);
}
