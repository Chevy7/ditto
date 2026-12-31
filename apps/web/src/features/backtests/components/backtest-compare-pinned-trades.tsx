import { fsum } from "d3-array";
import { type RefObject, useLayoutEffect, useMemo } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { Button } from "@/components/ui/button";
import { billedFeeDifference, comparisonFee, comparisonFeeDelta } from "../lib/comparison-fees";
import type { PinnedDaySecurityDiffRow } from "../lib/multi-run-mapping";

export interface BacktestComparePinnedTradesProps {
	readonly result: RefObject<HTMLElement | null>;
	readonly pinnedDate: string;
	readonly effectiveBaselineId: string | null;
	readonly effectiveVariantId: string | null;
	readonly rows: readonly PinnedDaySecurityDiffRow[] | null;
	readonly baselineLoading: boolean;
	readonly variantLoading: boolean;
	readonly baselineError: boolean;
	readonly variantError: boolean;
	readonly onRetry: () => void;
	readonly onClose: () => void;
}

export function BacktestComparePinnedTrades({
	result,
	pinnedDate,
	effectiveBaselineId,
	effectiveVariantId,
	rows: verifiedRows,
	baselineLoading,
	variantLoading,
	baselineError,
	variantError,
	onRetry,
	onClose,
}: BacktestComparePinnedTradesProps) {
	useLayoutEffect(() => {
		result.current?.focus();
	}, [result]);
	const rows = verifiedRows ?? [];
	const totalBaseFee = fsum(rows, (r) => r.baseline.billedFee);
	const totalVarFee = fsum(rows, (r) => r.variant.billedFee);
	const totalFeeDiff = billedFeeDifference(totalVarFee, totalBaseFee);
	const totalBaseCount = rows.reduce((acc, r) => acc + r.baseline.count, 0);
	const totalVarCount = rows.reduce((acc, r) => acc + r.variant.count, 0);
	const totalCountDiff = totalVarCount - totalBaseCount;

	const columns = useMemo<readonly DittoTableColumn<PinnedDaySecurityDiffRow>[]>(
		() => [
			{
				id: "symbol",
				header: "证券",
				alwaysVisible: true,
				sortable: true,
				sortKey: "symbol",
				render: (r) => (
					<span className="font-data font-medium text-(--text-primary)">
						{r.symbol}
						{r.hasDifference && (
							<span className="ml-1.5 rounded-(--radius-xs) border border-(--brand-accent) px-1 py-0.5 text-xs text-(--brand-accent)">
								差异
							</span>
						)}
					</span>
				),
			},
			{
				id: "diffSummary",
				header: "分歧摘要（差异优先）",
				alwaysVisible: true,
				render: (r) => <span className="text-(--text-secondary)">{r.diffSummary}</span>,
			},
			{
				id: "baseline",
				header: `基线 (${effectiveBaselineId ?? "—"})`,
				numeric: true,
				render: (r) => (
					<span className="font-data tabular-nums">
						{r.baseline.count} 笔 · {r.baseline.directionLabel} · {comparisonFee(r.baseline.billedFee)} 元
						{r.baseline.avgFillPrice !== null ? (
							<span className="block text-(--text-tertiary)">
								{r.baseline.quantity} 股 @ ¥{r.baseline.avgFillPrice.toFixed(2)}
							</span>
						) : null}
					</span>
				),
			},
			{
				id: "variant",
				header: `变体 (${effectiveVariantId ?? "—"})`,
				numeric: true,
				render: (r) => (
					<span className="font-data tabular-nums">
						{r.variant.count} 笔 · {r.variant.directionLabel} · {comparisonFee(r.variant.billedFee)} 元
						{r.variant.avgFillPrice !== null ? (
							<span className="block text-(--text-tertiary)">
								{r.variant.quantity} 股 @ ¥{r.variant.avgFillPrice.toFixed(2)}
							</span>
						) : null}
					</span>
				),
			},
			{
				id: "feeDiff",
				header: "费用差（变体−基线）",
				numeric: true,
				alwaysVisible: true,
				sortable: true,
				sortKey: "feeDiff",
				render: (r) => (
					<span className="font-data font-medium tabular-nums">{comparisonFeeDelta(r.feeDiff, "元")}</span>
				),
			},
		],
		[effectiveBaselineId, effectiveVariantId],
	);

	return (
		<section
			ref={result}
			tabIndex={-1}
			onKeyDown={(event) => {
				if (event.key !== "Escape" || event.nativeEvent.isComposing || event.defaultPrevented) return;
				event.preventDefault();
				event.stopPropagation();
				onClose();
			}}
			aria-label="固定日逐笔成交与费用对比"
			data-testid="pinned-day-trades-panel"
			className="space-y-2 border-t-2 border-(--brand-accent) bg-(--surface-canvas) p-3 text-xs"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div className="flex flex-wrap items-center gap-3">
					<h4 className="font-semibold text-(--text-primary)">
						固定日 {pinnedDate} 逐笔成交与实际入账费用对比（差异优先）
					</h4>
					{verifiedRows && !baselineError && !variantError && !baselineLoading && !variantLoading && (
						<span data-testid="pinned-day-fee-summary" className="font-data tabular-nums">
							合计按分显示 · 基线 {comparisonFee(totalBaseFee, "cents")} 元（{totalBaseCount} 笔） vs 变体{" "}
							{comparisonFee(totalVarFee, "cents")} 元（
							{totalVarCount} 笔） · 费用差 <strong>{comparisonFeeDelta(totalFeeDiff, "元", "cents")}</strong> · 笔数差{" "}
							<strong>
								{totalCountDiff > 0 ? "+" : totalCountDiff < 0 ? "−" : ""}
								{Math.abs(totalCountDiff)} 笔
							</strong>
						</span>
					)}
				</div>
				<Button type="button" size="xs" variant="outline" data-testid="collapse-pinned-day-trades" onClick={onClose}>
					收起（还焦原按钮）
				</Button>
			</div>
			<p className="text-(--text-secondary)">
				费用口径：实际入账费用含佣金、卖出印花税与过户费，滑点另计；单侧无成交显示 0
				笔，取数失败显示「未取得」并支持原地重试。
			</p>

			{baselineError || variantError ? (
				<div
					role="alert"
					data-testid="pinned-day-trades-error"
					className="flex flex-wrap items-center justify-between gap-2 border-l-2 border-(--status-danger-fg) pl-3 py-1"
				>
					<span className="text-(--status-danger-fg)">
						未取得当日逐笔成交：
						{baselineError ? "基线读取失败；" : ""}
						{variantError ? "变体读取失败；" : ""}
						不以 0 笔冒充。
					</span>
					<Button type="button" size="xs" variant="outline" onClick={onRetry}>
						原地重试
					</Button>
				</div>
			) : baselineLoading || variantLoading ? (
				<p className="py-4 text-center text-(--text-secondary)">正在读取 {pinnedDate} 逐笔成交…</p>
			) : verifiedRows === null ? (
				<p role="status" data-testid="pinned-day-bills-missing" className="py-3 text-(--status-warn-fg)">
					缺少完整的逐笔费用依据，无法核对当日笔数和费用差。请查看两份报告的费用账单。
				</p>
			) : rows.length === 0 ? (
				<p data-testid="pinned-day-trades-zero" className="py-3 text-(--text-secondary)">
					当日基线 0 笔、变体 0 笔（真实零成交）。
				</p>
			) : (
				<DittoTable
					tableId="pinned-day-security-diff"
					tableTestId="pinned-day-security-diff-table"
					caption={`${pinnedDate} 按证券并排成交与费用差异`}
					rows={rows}
					columns={columns}
					getRowKey={(r) => r.key}
					renderExpandedRow={(row) => (
						<div className="grid grid-cols-1 gap-2 text-xs md:grid-cols-2">
							<div className="border-l-2 border-(--chart-run-1) pl-2.5 font-data tabular-nums">
								<div className="font-semibold">
									基线明细 ({row.baseline.count} 笔
									{row.baseline.avgFillPrice !== null
										? ` · ${row.baseline.quantity} 股 @ ¥${row.baseline.avgFillPrice.toFixed(2)}`
										: ""}
									)
								</div>
								<div>
									佣金 {comparisonFee(row.baseline.commission)} · 印花税 {comparisonFee(row.baseline.stampDuty)} ·
									过户费 {comparisonFee(row.baseline.transferFee)} · 滑点(另计) {comparisonFee(row.baseline.slippage)}
								</div>
							</div>
							<div className="border-l-2 border-(--chart-run-2) pl-2.5 font-data tabular-nums">
								<div className="font-semibold">
									变体明细 ({row.variant.count} 笔
									{row.variant.avgFillPrice !== null
										? ` · ${row.variant.quantity} 股 @ ¥${row.variant.avgFillPrice.toFixed(2)}`
										: ""}
									)
								</div>
								<div>
									佣金 {comparisonFee(row.variant.commission)} · 印花税 {comparisonFee(row.variant.stampDuty)} · 过户费{" "}
									{comparisonFee(row.variant.transferFee)} · 滑点(另计) {comparisonFee(row.variant.slippage)}
								</div>
							</div>
						</div>
					)}
				/>
			)}
		</section>
	);
}
