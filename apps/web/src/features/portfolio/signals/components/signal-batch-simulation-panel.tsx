import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { SharedZeroCashAxis, TriStateDecisionGlyph } from "@/components/data";
import { Button } from "@/components/ui/button";
import {
	type BatchSignalItemRequest,
	type BatchSimulateResponse,
	saveOrderDraftBatch,
	signalPlanKeys,
	signalPlanQueries,
} from "@/entities/account";
import { describeApiError } from "@/lib/api-error-text";

export interface SignalBatchSimulationPanelProps {
	readonly accountId: string;
	readonly signalDate: string;
	readonly selectedCount: number;
	readonly simulation: BatchSimulateResponse | null;
	readonly isSimulating: boolean;
	readonly isHistoricalReadOnly: boolean;
	readonly batchItems: readonly BatchSignalItemRequest[];
	readonly onRunCompare: () => void;
	readonly onExcludeFromBatch?: ((instrumentId: number) => void) | undefined;
	readonly onFeedback: (feedback: { readonly kind: "ok" | "error"; readonly text: string }) => void;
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
	isHistoricalReadOnly,
	batchItems,
	onRunCompare,
	onExcludeFromBatch,
	onFeedback,
}: SignalBatchSimulationPanelProps) {
	const queryClient = useQueryClient();
	const [compareExpanded, setCompareExpanded] = useState(false);
	const sales = simulation?.leave_one_out_cash_options.filter((o) => o.side === "sell") ?? [];
	const main = sales.length === 1 ? sales[0] : undefined;
	const buys = batchItems.filter(
		(i) =>
			i.side === "buy" &&
			((i.confirmed_pending_shares ?? 0) > 0 ||
				(!i.exclude_unconfirmed_remaining && (i.remaining_unconfirmed_shares ?? 0) > 0)),
	).length;
	const removed = batchItems.filter((i) => i.exclude_unconfirmed_remaining && i.instrument_id != null);
	const executionScope = removed.length ? "按当前范围执行后" : "全选执行后";
	const after = main?.can_remove ? main.cash_after_removing : simulation?.full_batch_cash;
	const scope = batchItems.map((i) => `${i.name || i.ticker}${i.side === "sell" ? "卖出" : "买入"}`).join("、");

	const savedBatchesQuery = useQuery(
		signalPlanQueries.batches(
			{ accountId: accountId || undefined, signalDate, limit: 5 },
			{ enabled: Boolean(signalDate) },
		),
	);

	const saveBatchMutation = useMutation({
		mutationFn: async () => {
			if (!accountId) throw new Error("请先选择手工账户");
			if (isHistoricalReadOnly) throw new Error("历史快照只读模式下不可保存批量草稿");
			return saveOrderDraftBatch({
				account_id: accountId,
				signal_date: signalDate,
				items: batchItems.map((it) => ({ ...it })),
				cash_summary: simulation
					? {
							starting_cash: simulation.starting_cash,
							baseline_confirmed_cash: simulation.baseline_confirmed_cash,
							full_batch_cash: simulation.full_batch_cash,
							conflict_count: simulation.conflict_count,
						}
					: {},
			});
		},
		onSuccess: (saved) => {
			onFeedback({
				kind: "ok",
				text: `已保存非账本批量待核对草稿回执 ${saved.batch_id}（${saved.items.length} 条标的）。`,
			});
			void queryClient.invalidateQueries({ queryKey: signalPlanKeys.all });
		},
		onError: (err) => {
			onFeedback({ kind: "error", text: `保存批量草稿失败：${describeApiError(err)}` });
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
						disabled={selectedCount === 0 || isSimulating}
						onClick={() => {
							setCompareExpanded(true);
							onRunCompare();
						}}
					>
						{isSimulating ? "试算中…" : "逐笔比较"}
					</Button>
					<Button
						type="button"
						size="sm"
						variant="outline"
						data-testid="signals-save-batch-draft-btn"
						disabled={
							!accountId || selectedCount === 0 || isHistoricalReadOnly || isSimulating || saveBatchMutation.isPending
						}
						onClick={() => saveBatchMutation.mutate()}
					>
						{saveBatchMutation.isPending ? "保存中…" : "保存批量草稿"}
					</Button>
				</div>
			</div>

			<p data-testid="batch-scope" className="text-sm text-(--text-secondary)">
				{selectedCount > 0 ? `勾选范围 · ${scope}` : "请勾选要一起比较的信号"}
			</p>
			{removed.map((i) => (
				<button
					key={i.instrument_id}
					type="button"
					className="text-sm text-(--text-link) underline"
					onClick={() => {
						if (i.instrument_id != null) onExcludeFromBatch?.(i.instrument_id);
					}}
				>
					{i.name}已暂不计入 {i.remaining_unconfirmed_shares} 股 · 恢复{i.name}未确认余量
				</button>
			))}
			{simulation && after != null && compareExpanded && (
				<div className="space-y-1.5 text-sm font-tabular">
					<div className="flex flex-wrap items-baseline justify-between gap-1 border-t border-(--border-subtle) pt-1.5">
						<span className="text-base font-semibold">
							{main?.can_remove
								? `${main.name} · 暂不计入余 ${main.removable_shares} 股`
								: `勾选 ${selectedCount} 笔 · ${executionScope}`}
						</span>
						<strong
							data-testid="batch-headline"
							className={`text-3xl font-semibold leading-tight ${after < 0 ? "text-(--status-danger-fg)" : "text-(--text-primary)"}`}
						>
							{after < 0 ? "缺口" : "可用"} ¥{fmtCny(Math.abs(after))}
						</strong>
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
					</p>
					<SharedZeroCashAxis
						rows={[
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
							...simulation.leave_one_out_cash_options.map((opt) => ({
								id: `${opt.plan_id ?? opt.instrument_id}`,
								label: `${opt.name || opt.ticker || opt.instrument_id} · ${opt.side === "sell" ? "卖出" : "买入"}`,
								cashAfter: opt.cash_after_removing,
								canRemove: opt.can_remove,
								fixedConfirmedShares: opt.fixed_confirmed_shares,
								removableShares: opt.removable_shares,
								actionLabel: opt.can_remove && onExcludeFromBatch ? "暂不执行余量" : undefined,
								onAction:
									opt.can_remove && onExcludeFromBatch ? () => onExcludeFromBatch(opt.instrument_id) : undefined,
							})),
						]}
					/>
					<p className="text-(--text-secondary)">
						各行独立比较 · 不含费用 · 现金与风险冲突 {simulation.conflict_count} 项
						{simulation.industry_exposures
							.filter((ind) => ind.exceeds_limit)
							.map((ind) => ` · ${ind.industry}超限 ${(100 * ind.excess_weight).toFixed(2)} 个百分点`)}
						{simulation.single_position_risks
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
