import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useRef } from "react";
import { SharedZeroCashAxis, TriStateDecisionGlyph } from "@/components/data";
import { Button } from "@/components/ui/button";
import {
	type BatchSignalItemRequest,
	type BatchSimulateResponse,
	saveOrderDraftBatch,
	signalPlanKeys,
	signalPlanQueries,
} from "@/entities/account";
import { apiErrorDetail } from "@/lib/api-error-text";

export interface SignalBatchSimulationPanelProps {
	readonly accountId: string;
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
	const saveBatchMutation = useMutation({
		mutationFn: async () => {
			if (saveIssue) throw new Error(saveIssue);
			if (!batchItems.length || isSimulating) throw new Error("请勾选信号并等待试算完成");
			if (!accountId) throw new Error("请先选择手工账户");
			if (awaitingReceipt) throw new Error("原回执尚未核实，暂停保存批量草稿");
			if (isHistoricalReadOnly) throw new Error("历史快照只读模式下不可保存批量草稿");
			return saveOrderDraftBatch({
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
			});
		},
		onSuccess: (saved) => {
			onFeedback({
				kind: "ok",
				text: `已保存非账本批量待核对草稿回执 ${saved.batch_id}（${saved.items.length} 条标的）。仅存当下快照，不随计划更新，使用前请重核。`,
			});
			void queryClient.invalidateQueries({ queryKey: signalPlanKeys.all });
		},
		onError: (err) => {
			onFeedback({ kind: "error", text: `保存批量草稿未确认，请先核实回执。${apiErrorDetail(err)}` });
		},
	});

	return (
		<section
			aria-label="批量现金试算与逐笔留一比较"
			data-testid="signals-batch-panel"
			className="rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-3 text-sm space-y-2.5"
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
						aria-describedby={saveIssue ? reasonId : undefined}
						title={saveIssue ?? "保存当下草稿快照，不随计划更新，使用前请重核"}
						disabled={
							!!saveIssue ||
							!accountId ||
							selectedCount === 0 ||
							isHistoricalReadOnly ||
							awaitingReceipt ||
							isSimulating ||
							saveBatchMutation.isPending
						}
						onClick={() => saveBatchMutation.mutate()}
					>
						{saveBatchMutation.isPending ? "保存中…" : "保存批量草稿"}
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
					<div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-t border-(--border-subtle) pt-1.5">
						{main?.can_remove ? (
							<>
								<h2 className="text-xl font-semibold leading-tight whitespace-nowrap">
									当前范围 ¥{fmtCny(simulation.full_batch_cash)}
								</h2>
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
								<h2 data-testid="batch-headline" className="text-xl font-semibold leading-tight">
									当前范围 · {after < 0 ? "试算缺口" : "试算可用"} ¥{fmtCny(Math.abs(after))}
								</h2>
								<span className="text-(--text-secondary)">
									当前试算 · 勾选 {selectedCount} 笔 · {executionScope}
								</span>
							</>
						)}
					</div>
					<p>
						账本可用 ¥{fmtCny(simulation.starting_cash)}
						{simulation.cash_basis === "includes_booked" ? "（含已登记）" : ""}
						{main && main.fixed_confirmed_shares > 0 && (
							<>
								{" "}
								· 保留已确认 {main.fixed_confirmed_shares} 股，假设回笼 ¥{fmtCny(main.fixed_cash_delta)}
							</>
						)}
						{buys > 0 && sales.length > 0 && simulation.buys_first_cash < 0 && (
							<strong className="text-(--status-danger-fg)">
								{" "}
								· 先买缺口 ¥{fmtCny(Math.abs(simulation.buys_first_cash))}
							</strong>
						)}
					</p>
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
								return {
									id: line?.signalId ?? String(index),
									label: `${opt.name || opt.ticker || opt.instrument_id} · ${opt.side === "sell" ? "卖出" : "买入"}${(counts.get(opt.instrument_id) ?? 0) > 1 ? ` · ${line?.strategy}` : ""}`,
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
					{(savedBatchesQuery.data ?? []).map((b) => `${b.batch_id} (${b.items.length}项)`).join(" · ")}
				</div>
			)}
		</section>
	);
}
