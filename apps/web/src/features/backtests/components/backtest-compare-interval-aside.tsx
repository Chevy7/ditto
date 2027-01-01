import { type RefObject, useId } from "react";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { stepSelect } from "@/components/ui/select-navigation";
import { formatNavPointDiff, formatSignedPct4, formatSignedPp } from "../lib/multi-run-mapping";
import { strategyRevision } from "../lib/run-display";
import type { BacktestRun } from "../types";

export interface BacktestCompareIntervalAsideProps {
	readonly memberRuns: readonly BacktestRun[];
	readonly effectiveBaselineId: string | null;
	readonly effectiveVariantId: string | null;
	readonly effectiveFromDate: string;
	readonly effectiveToDate: string;
	readonly pinnedDate: string | null;
	readonly pinnedNotice: string | null;
	readonly tradesDrawerOpen: boolean;
	readonly missingSelectRef: RefObject<HTMLSelectElement | null>;
	readonly tradesTriggerRef: RefObject<HTMLButtonElement | null>;
	readonly intervalComparison: {
		readonly diffPp: number | null;
		readonly missingReason: string | null;
		readonly baselineReturnPct: number | null;
		readonly variantReturnPct: number | null;
		readonly navPointDiff: number | null;
	};
	readonly onBaselineChange: (runId: string) => void;
	readonly onVariantChange: (runId: string) => void;
	readonly onPinnedDateChange: (date: string | null) => void;
	readonly onStepPinnedDate: (delta: -1 | 1) => void;
	readonly onToggleTradesDrawer: () => void;
	readonly onCloseTradesDrawer: () => void;
}

export function BacktestCompareIntervalAside({
	memberRuns,
	effectiveBaselineId,
	effectiveVariantId,
	effectiveFromDate,
	effectiveToDate,
	pinnedDate,
	pinnedNotice,
	tradesDrawerOpen,
	missingSelectRef,
	tradesTriggerRef,
	intervalComparison,
	onBaselineChange,
	onVariantChange,
	onPinnedDateChange,
	onStepPinnedDate,
	onToggleTradesDrawer,
	onCloseTradesDrawer,
}: BacktestCompareIntervalAsideProps) {
	const noticeId = useId();
	return (
		<aside
			aria-label="区间差值与固定日检查"
			data-testid="multi-run-interval-panel"
			className="flex flex-col gap-3 border-l border-(--border-subtle) bg-(--surface-canvas) p-3 text-xs"
		>
			<div className="grid grid-cols-1 gap-2">
				<label className="space-y-1">
					<span className="text-(--text-secondary)">基线运行</span>
					<select
						aria-label="选择基线运行"
						ref={effectiveBaselineId ? null : missingSelectRef}
						data-testid="compare-baseline-select"
						value={effectiveBaselineId ?? ""}
						onChange={(e) => onBaselineChange(e.currentTarget.value)}
						onKeyDown={(event) => stepSelect(event, onBaselineChange)}
						className="h-7 w-full rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-1.5 font-data text-xs"
					>
						{!effectiveBaselineId && (
							<option value="" disabled>
								请选择基线
							</option>
						)}
						{memberRuns.map((run) => (
							<option key={run.runId} value={run.runId}>
								{run.runId} · {strategyRevision(run)}
							</option>
						))}
					</select>
				</label>
				<label className="space-y-1">
					<span className="text-(--text-secondary)">变体运行</span>
					<select
						aria-label="选择变体运行"
						ref={effectiveBaselineId && !effectiveVariantId ? missingSelectRef : null}
						data-testid="compare-variant-select"
						value={effectiveVariantId ?? ""}
						onChange={(e) => onVariantChange(e.currentTarget.value)}
						onKeyDown={(event) => stepSelect(event, onVariantChange)}
						className="h-7 w-full rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-1.5 font-data text-xs"
					>
						{!effectiveVariantId && (
							<option value="" disabled>
								请选择变体
							</option>
						)}
						{memberRuns
							.filter((run) => run.runId !== effectiveBaselineId)
							.map((run) => (
								<option key={run.runId} value={run.runId}>
									{run.runId} · {strategyRevision(run)}
								</option>
							))}
					</select>
				</label>
			</div>

			<div className="border-y border-(--border-subtle) py-2.5">
				<div className="text-(--text-secondary)">
					区间收益差值（变体 − 基线，{effectiveFromDate || "—"} 至 {effectiveToDate || "—"}）
				</div>
				<div
					data-testid="compare-interval-diff-pp"
					className="mt-1 font-data text-base font-semibold text-(--text-primary) tabular-nums"
				>
					{intervalComparison.diffPp !== null ? formatSignedPp(intervalComparison.diffPp) : "不可比较"}
				</div>
				{intervalComparison.missingReason ? (
					<p data-testid="compare-interval-missing" className="mt-1 text-xs text-(--status-warn-fg)">
						{intervalComparison.missingReason}（不填零）
					</p>
				) : (
					<dl className="mt-2 grid grid-cols-[1fr_auto] gap-y-1 font-data tabular-nums">
						<dt className="text-(--text-secondary)">基线区间收益</dt>
						<dd>
							{intervalComparison.baselineReturnPct !== null
								? formatSignedPct4(intervalComparison.baselineReturnPct)
								: "—"}
						</dd>
						<dt className="text-(--text-secondary)">变体区间收益</dt>
						<dd>
							{intervalComparison.variantReturnPct !== null
								? formatSignedPct4(intervalComparison.variantReturnPct)
								: "—"}
						</dd>
						<dt className="text-(--text-secondary)">归一净值点差</dt>
						<dd>
							{intervalComparison.navPointDiff !== null ? formatNavPointDiff(intervalComparison.navPointDiff) : "—"}
						</dd>
					</dl>
				)}
			</div>

			<section
				aria-label="固定交易日检查区"
				data-testid="pinned-date-inspector"
				// biome-ignore lint/a11y/noNoninteractiveTabindex: 日期检查区需承载左右方向键逐交易日步进
				tabIndex={0}
				onKeyDown={(e) => {
					if (e.key === "ArrowLeft") {
						e.preventDefault();
						onStepPinnedDate(-1);
					} else if (e.key === "ArrowRight") {
						e.preventDefault();
						onStepPinnedDate(1);
					} else if (e.key === "Escape" && tradesDrawerOpen) {
						e.preventDefault();
						onCloseTradesDrawer();
					}
				}}
				className="space-y-2 focus-visible:outline-2 focus-visible:outline-(--border-focus)"
			>
				<div className="flex items-center justify-between">
					<span className="font-medium text-(--text-primary)">固定交易日（方向键步进）</span>
					{pinnedDate && (
						<button
							type="button"
							onClick={() => onPinnedDateChange(null)}
							className="text-xs text-(--text-secondary) underline"
						>
							清除
						</button>
					)}
				</div>
				<div className="flex items-center gap-1.5">
					<Button
						type="button"
						size="xs"
						variant="outline"
						aria-label="上一交易日"
						data-testid="pinned-date-prev"
						onClick={() => onStepPinnedDate(-1)}
					>
						<DittoIcon name="caret-left" size={12} />
					</Button>
					<DittoDateInput
						ariaLabel="固定交易日"
						testId="pinned-date-input"
						value={pinnedDate ?? ""}
						onChange={(next) => onPinnedDateChange(next || null)}
						className="min-w-0 flex-1"
					/>
					<Button
						type="button"
						size="xs"
						variant="outline"
						aria-label="下一交易日"
						data-testid="pinned-date-next"
						onClick={() => onStepPinnedDate(1)}
					>
						<DittoIcon name="caret-right" size={12} />
					</Button>
				</div>
				{pinnedNotice && (
					<p role="status" id={noticeId} className="text-(--status-warn-fg)">
						{pinnedNotice}
					</p>
				)}
				<Button
					ref={tradesTriggerRef}
					type="button"
					size="xs"
					variant={tradesDrawerOpen ? "default" : "outline"}
					disabled={!pinnedDate || pinnedNotice !== null}
					aria-describedby={pinnedNotice ? noticeId : undefined}
					data-testid="toggle-pinned-day-trades"
					className="w-full"
					onClick={onToggleTradesDrawer}
				>
					{tradesDrawerOpen ? "收起逐笔成交与费用" : pinnedDate ? `看 ${pinnedDate} 逐笔成交` : "先固定交易日以查成交"}
				</Button>
			</section>
		</aside>
	);
}
