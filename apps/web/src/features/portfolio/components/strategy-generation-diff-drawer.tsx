import { useQuery } from "@tanstack/react-query";
import { DataLineageCapsule } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@/components/ui/drawer";
import { describeApiError } from "@/lib/api-error-text";
import {
	type GenerationDiffItemViewModel,
	mapStrategyGenerationDiffDtoToViewModel,
} from "../model/generation-diff-view-model";
import { signalsQueries } from "../queries/signals-queries";

export interface StrategyDiffOption {
	readonly id: string;
	readonly name: string;
}

export interface StrategyGenerationDiffDrawerProps {
	readonly open: boolean;
	readonly onOpenChange: (open: boolean) => void;
	readonly strategyId: string;
	readonly onStrategyIdChange: (id: string) => void;
	readonly strategyOptions: readonly StrategyDiffOption[];
	readonly signalDate: string;
}

function formatWeightPct(weight: number): string {
	return `${(weight * 100).toFixed(1)}%`;
}

function formatSignedWeightDelta(delta: number): string {
	const pct = (Math.abs(delta) * 100).toFixed(1);
	if (delta > 0) return `+${pct}%`;
	if (delta < 0) return `−${pct}%`;
	return "0.0%";
}

function DiffItemSection({
	title,
	toneClass,
	items,
	testId,
}: {
	readonly title: string;
	readonly toneClass: string;
	readonly items: readonly GenerationDiffItemViewModel[];
	readonly testId: string;
}) {
	if (items.length === 0) return null;
	return (
		<section data-testid={testId} className="space-y-1.5 border-t border-(--border-subtle) pt-3">
			<h3 className={`text-xs font-semibold ${toneClass}`}>
				{title} ({items.length})
			</h3>
			<div className="divide-y divide-(--border-subtle) border border-(--border-subtle)">
				{items.map((item) => (
					<div key={item.instrumentId} className="flex items-center justify-between gap-2 px-2.5 py-1.5 text-xs">
						<div className="min-w-0">
							<div className="truncate font-data font-medium text-(--text-primary)">
								{item.ticker} {item.name}
							</div>
							<div className="text-(--text-tertiary)">{item.industry || "未分类"}</div>
						</div>
						<div className="shrink-0 text-right font-tabular">
							<div className="text-(--text-primary)">
								{formatWeightPct(item.originalWeight)} → {formatWeightPct(item.recomputedWeight)}
							</div>
							<div className={item.weightDelta > 0 ? "text-(--market-up-fg)" : "text-(--market-down-fg)"}>
								{formatSignedWeightDelta(item.weightDelta)}
							</div>
						</div>
					</div>
				))}
			</div>
		</section>
	);
}

/**
 * Read-only, side-effect-free Active strategy generation recompute diff drawer (D5).
 * Compares persisted EOD signal package against latest lake generation at the exact
 * same QueryClock, attributing candidate changes strictly within AST Req(S_k).
 */
export function StrategyGenerationDiffDrawer({
	open,
	onOpenChange,
	strategyId,
	onStrategyIdChange,
	strategyOptions,
	signalDate,
}: StrategyGenerationDiffDrawerProps) {
	const diffQuery = useQuery({
		...signalsQueries.generationDiff({
			strategyId,
			signalDate,
			enabled: open && Boolean(strategyId),
		}),
		select: mapStrategyGenerationDiffDtoToViewModel,
	});

	const data = diffQuery.data;

	return (
		<Drawer open={open} onOpenChange={onOpenChange}>
			<DrawerContent side="right" className="w-full max-w-lg overflow-y-auto bg-(--surface-panel-base) p-4">
				<DrawerHeader className="border-b border-(--border-subtle) px-0 pb-3">
					<DrawerTitle className="text-base font-semibold text-(--text-primary)">策略代际修正重算 Diff</DrawerTitle>
					<DrawerDescription className="text-xs text-(--text-secondary)">
						在原信号包完全相同的 QueryClock 下用最新数据湖代际内存重算，绝不覆写已发信号或账本。
					</DrawerDescription>
				</DrawerHeader>

				<div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs">
					<select
						aria-label="选择重算对比策略"
						data-testid="generation-diff-strategy-select"
						value={strategyId}
						onChange={(e) => onStrategyIdChange(e.currentTarget.value)}
						className="h-7 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) px-2 font-data text-xs text-(--text-primary)"
					>
						{strategyOptions.map((opt) => (
							<option key={opt.id} value={opt.id}>
								{opt.name}
							</option>
						))}
					</select>
					<Button
						type="button"
						size="xs"
						variant="outline"
						disabled={diffQuery.isFetching || !strategyId}
						onClick={() => void diffQuery.refetch()}
					>
						<DittoIcon name="arrows-clockwise" size={12} />
						<span>{diffQuery.isFetching ? "重算中…" : "重新对比"}</span>
					</Button>
				</div>

				{diffQuery.isLoading ? (
					<div className="mt-4">
						<LoadingSkeleton variant="panel" rows={4} />
					</div>
				) : diffQuery.isError ? (
					<div
						role="alert"
						data-testid="generation-diff-error"
						className="mt-4 border border-(--risk-critical-fg)/40 bg-(--risk-critical-bg) p-3 text-xs text-(--risk-critical-fg)"
					>
						{describeApiError(diffQuery.error)}
					</div>
				) : data ? (
					<div data-testid="generation-diff-body" className="mt-4 space-y-3 text-xs">
						<div
							data-testid="generation-diff-semantics-note"
							className="border-l-2 border-(--brand-accent) bg-(--surface-canvas) px-3 py-2 text-(--text-secondary)"
						>
							{data.recomputeSemanticsNote}
						</div>

						<div className="flex flex-wrap items-center justify-between gap-2">
							<span className="font-tabular text-(--text-secondary)">
								时钟 {data.clockAsOfDate} · {data.clockPhase} · 代际 #{data.originalMaxLakeGenerationId} → #
								{data.currentMaxLakeGenerationId}
							</span>
							<DataLineageCapsule summary={data.dataLineageSummary} scopeLabel={data.strategyName} />
						</div>

						<div className="space-y-1.5 border-t border-(--border-subtle) pt-3">
							<div className="font-medium text-(--text-primary)">
								AST 依赖域内候选变化数据集（依赖 {data.referencedDatasets.length} 张表）
							</div>
							{data.changedCandidateDatasets.length > 0 ? (
								<div data-testid="generation-diff-changed-datasets" className="flex flex-wrap gap-1.5">
									{data.changedCandidateDatasets.map((ds) => (
										<span
											key={ds}
											className="rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-1.5 py-0.5 font-data text-(--status-warn-fg)"
										>
											{ds}
										</span>
									))}
								</div>
							) : (
								<p data-testid="generation-diff-no-dataset-change" className="text-(--text-tertiary)">
									本策略 AST 依赖表自原快照生成以来无代际推进。
								</p>
							)}
						</div>

						{!data.hasMaterialDiff ? (
							<div
								data-testid="generation-diff-identical"
								className="border border-(--status-ok-fg)/30 bg-(--status-ok-bg) px-3 py-2 text-(--status-ok-fg)"
							>
								同决策时钟最新代际重算与原信号快照一致（最大权重差 {(data.maxAbsWeightDelta * 100).toFixed(2)}%）。
							</div>
						) : (
							<>
								<DiffItemSection
									title="新增标的"
									toneClass="text-(--market-up-fg)"
									items={data.addedItems}
									testId="generation-diff-added"
								/>
								<DiffItemSection
									title="移除标的"
									toneClass="text-(--market-down-fg)"
									items={data.removedItems}
									testId="generation-diff-removed"
								/>
								<DiffItemSection
									title="权重变动 > 1%"
									toneClass="text-(--status-warn-fg)"
									items={data.reweightedItems}
									testId="generation-diff-reweighted"
								/>
							</>
						)}
					</div>
				) : null}
			</DrawerContent>
		</Drawer>
	);
}
