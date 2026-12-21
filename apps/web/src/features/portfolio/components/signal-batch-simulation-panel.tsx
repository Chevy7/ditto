import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { SharedZeroCashAxis, TriStateDecisionGlyph } from "@/components/data";
import { Button } from "@/components/ui/button";
import {
	type BatchSignalItemRequest,
	type BatchSimulateResponse,
	listOrderDraftBatches,
	saveOrderDraftBatch,
	signalPlanKeys,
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

	const savedBatchesQuery = useQuery({
		queryKey: signalPlanKeys.batches({ accountId: accountId || undefined, signalDate }),
		queryFn: () => listOrderDraftBatches({ accountId: accountId || undefined, signalDate, limit: 5 }),
		enabled: Boolean(signalDate),
	});

	const saveBatchMutation = useMutation({
		mutationFn: async () => {
			if (isHistoricalReadOnly) throw new Error("历史快照只读模式下不可保存批量草稿");
			return saveOrderDraftBatch({
				account_id: accountId || "manual-a",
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
			className="rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-3 text-xs space-y-2.5"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div className="flex flex-wrap items-center gap-2">
					<TriStateDecisionGlyph state="simulated" label="批量试算" />
					<span className="font-data text-(--text-secondary)">已勾选 {selectedCount} 笔信号</span>
					<span
						data-testid="batch-var-uncomputed-badge"
						className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 py-0.5 text-xs text-(--text-tertiary)"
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
						disabled={selectedCount === 0 || isHistoricalReadOnly || saveBatchMutation.isPending}
						onClick={() => saveBatchMutation.mutate()}
					>
						{saveBatchMutation.isPending ? "保存中…" : "保存批量草稿"}
					</Button>
				</div>
			</div>

			{simulation && (
				<div className="grid gap-2 sm:grid-cols-4 font-data tabular-nums">
					<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2">
						<div className="text-(--text-tertiary)">
							起点现金（{simulation.cash_basis === "includes_booked" ? "含已登记" : "登记前"}）
						</div>
						<div className="mt-0.5 text-sm font-semibold text-(--text-primary)">
							¥{fmtCny(simulation.starting_cash)}
						</div>
					</div>
					<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2">
						<div className="text-(--text-tertiary)">固定已确认后现金</div>
						<div className="mt-0.5 text-sm font-semibold text-(--brand-accent)">
							¥{fmtCny(simulation.baseline_confirmed_cash)}
						</div>
					</div>
					<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2">
						<div className="text-(--text-tertiary)">整批执行后现金</div>
						<div
							className={`mt-0.5 text-sm font-semibold ${
								simulation.full_batch_is_shortfall ? "text-(--status-danger-fg)" : "text-(--text-primary)"
							}`}
						>
							{simulation.full_batch_is_shortfall
								? `缺口 ¥${fmtCny(simulation.full_batch_shortfall_amount)}`
								: `可用 ¥${fmtCny(simulation.full_batch_cash)}`}
						</div>
					</div>
					<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2">
						<div className="text-(--text-tertiary)">1R / 行业冲突数</div>
						<div className="mt-0.5 text-sm font-semibold text-(--text-primary)">{simulation.conflict_count} 项</div>
					</div>
				</div>
			)}

			{compareExpanded && simulation && (
				<div className="space-y-1.5">
					<p className="text-xs text-(--text-secondary)">
						逐笔留一现金对比（所有已确认成交腿始终固定计入；仅允许试算移除未确认余量，全部行共用同一零点标尺）：
					</p>
					<SharedZeroCashAxis
						baselineCash={simulation.full_batch_cash}
						rows={simulation.leave_one_out_cash_options.map((opt) => ({
							id: `${opt.plan_id ?? opt.instrument_id}`,
							label: `${opt.ticker || opt.instrument_id} ${opt.name}（${opt.side === "sell" ? "卖" : "买"}）`,
							cashAfter: opt.cash_after_removing,
							cashDelta: opt.cash_delta_if_removed,
							isShortfall: opt.is_shortfall,
							canRemove: opt.can_remove,
							fixedConfirmedShares: opt.fixed_confirmed_shares,
							removableShares: opt.removable_shares,
							actionLabel: opt.can_remove && onExcludeFromBatch ? "暂不执行余量" : undefined,
							onAction: opt.can_remove && onExcludeFromBatch ? () => onExcludeFromBatch(opt.instrument_id) : undefined,
						}))}
					/>
				</div>
			)}

			{(savedBatchesQuery.data?.length ?? 0) > 0 && (
				<div className="border-t border-(--border-subtle) pt-2 text-xs text-(--text-tertiary)">
					最近已存批量草稿回执：
					{(savedBatchesQuery.data ?? []).map((b) => `${b.batch_id} (${b.items.length}项)`).join(" · ")}
				</div>
			)}
		</section>
	);
}
