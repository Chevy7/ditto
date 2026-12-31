import { useQueries } from "@tanstack/react-query";
import { useState } from "react";
import { OverlayFactList, PageActionOverlay } from "@/components/domain/page-action-overlay";
import { Button } from "@/components/ui/button";
import { useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { useReportComparison } from "../hooks/use-report-comparison";
import { backtestRunDetailQueryOptions } from "../queries/backtest-queries";
import { comparisonLifetime } from "../stores/backtest-comparison-store";
import type { BacktestRun } from "../types";
import { BacktestJudgmentSection } from "./backtest-judgment-section";
import { type BacktestCompareContextState, BacktestMultiRunCompare } from "./backtest-multi-run-compare";
import { ComparisonReportLink } from "./comparison-report-link";

export type BacktestOverlayId = "export" | "handoff" | "compare";

export const backtestActions = [
	{ id: "export", label: "导出报告" },
	{ id: "handoff", label: "送往策略/Paper" },
	{ id: "compare-toggle", label: "加入对比" },
	{ id: "compare", label: "对比视图" },
] as const;

const copy = {
	export: { title: "导出回测报告", description: "导出本次运行、已发布报告、逐日规则与状态、冻结来源。", kind: "sheet" },
	handoff: {
		title: "推送至策略库 / Paper",
		description: "带当前运行身份前往策略详情或模拟交易工作面，不在此自动发布或下单。",
		kind: "sheet",
	},
} as const;

export function BacktestOverlays({
	active,
	exportError,
	exportPending,
	onClose,
	onExport,
	period,
	runId,
	strategyId,
	strategyIdentity,
}: {
	readonly active: BacktestOverlayId | null;
	readonly exportError: string;
	readonly exportPending: boolean;
	readonly onClose: () => void;
	readonly onExport: () => void;
	readonly period: string;
	readonly runId: string;
	readonly strategyId?: string;
	readonly strategyIdentity: string;
}) {
	if (!active) return null;
	if (active === "compare") return <BacktestCompareOverlay open onClose={onClose} />;
	const details = copy[active];
	const strategyHref = strategyId ? `/research/strategies/${encodeURIComponent(strategyId)}` : "/research/strategies";
	const actions =
		active === "export" ? (
			<Button type="button" onClick={onExport} disabled={exportPending}>
				{exportPending ? "正在读取导出证据…" : "下载 JSON"}
			</Button>
		) : active === "handoff" ? (
			<div className="flex flex-wrap gap-2">
				<a
					className="rounded-(--radius-sm) bg-(--action-primary-bg) px-3 py-2 text-xs font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover)"
					href={strategyHref}
				>
					前往策略详情
				</a>
				<a
					className="rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-3 py-2 text-xs font-medium text-(--color-foreground)"
					href="/portfolio/accounts?tab=paper"
				>
					前往 Paper 模拟账户
				</a>
			</div>
		) : undefined;

	return (
		<PageActionOverlay {...details} open onClose={onClose} actions={actions}>
			{active === "export" && exportError ? <p role="alert">导出失败：{exportError} 请重试下载。</p> : null}
			<OverlayFactList
				facts={[
					["Run", runId],
					["Strategy", strategyIdentity],
					["Period", period],
					["Evidence mode", "published resources only"],
				]}
			/>
			{active === "handoff" && (
				<p className="rounded-(--radius-md) border border-(--color-risk-warning)/40 bg-(--color-risk-warning)/5 p-3 text-xs text-(--color-risk-warning-fg)">
					回测结论仅作研究交接，不会从此面板自动发布策略、修改权重或创建 Paper 订单。
				</p>
			)}
		</PageActionOverlay>
	);
}

export function BacktestCompareOverlay({
	onClose,
	open,
	onRemove,
}: {
	readonly onRemove?: (id: string) => void;
	readonly onClose: () => void;
	readonly open: boolean;
}) {
	const { runIds, pair, pinnedDate, interval, selectPair, error, setIncluded } = useReportComparison();
	const historicalDate = useQueryClockStore((state) => (state.mode === "historical" ? state.asOfDate : null));
	const [ctx, setCtx] = useState<BacktestCompareContextState>({
		selectionBlocked: true,
		baselineRunId: null,
		variantRunId: null,
		fromDate: "",
		toDate: "",
		pinnedDate: null,
	});
	const queries = useQueries({
		queries: runIds.map((runId) => backtestRunDetailQueryOptions(runId, { enabled: open, retry: "inherit" })),
	});
	const runs = queries.flatMap((query): BacktestRun[] => (query.data && !query.isError ? [query.data] : []));
	return (
		<PageActionOverlay
			open={open}
			kind="drawer"
			title="回测对比"
			description={
				historicalDate
					? `独立报告对比 · 不计入 ${historicalDate} 当时可知信息。仅展示已发布结果，不重算绩效。`
					: "按运行标识对比已发布的净值与关键指标，不重算绩效。"
			}
			onClose={onClose}
			contentClassName="sm:w-[min(78rem,calc(100vw-2rem))] sm:max-w-[min(78rem,calc(100vw-2rem))]"
		>
			<div className="flex flex-col gap-3 rounded-(--radius-md) bg-(--color-surface-0) p-3">
				<OverlayFactList
					facts={[
						["已选择 run 数", String(runIds.length)],
						["Run identities", runIds.join(" · ") || "尚未选择"],
					]}
				/>
				<p className="text-xs text-(--color-foreground-secondary)">
					对比口径：先核对资产池 / 币种 / 时间样本 / 收益定义 / 费用；同口径才做共同起点归一叠加。
				</p>
				<p className="text-xs text-(--color-foreground-secondary)">{comparisonLifetime}</p>
				{error && <p role="alert">{error}</p>}
				<ul aria-label="对比集合" className="space-y-2">
					{runIds.map((runId, index) => {
						const query = queries[index];
						return (
							<li key={runId} className="flex flex-wrap items-center gap-2 text-xs">
								<ComparisonReportLink
									runId={runId}
									runIds={runIds}
									origin="catalog"
									baseline={ctx.baselineRunId}
									variant={ctx.variantRunId}
									from={ctx.fromDate}
									to={ctx.toDate}
									pinnedDate={ctx.pinnedDate}
								/>
								{query?.isError ? (
									<>
										<span role="alert">读取失败：{describeApiError(query.error)}；保留在集合中。</span>
										<Button
											size="xs"
											variant="outline"
											onClick={() => void query.refetch()}
											aria-label={`重试 ${runId}`}
										>
											重试
										</Button>
									</>
								) : query?.isPending ? (
									<span>正在加载…</span>
								) : query?.isFetching ? (
									<span>正在刷新…</span>
								) : null}
								<Button
									size="xs"
									variant="outline"
									aria-label={`移出对比 ${runId}`}
									onClick={() => (onRemove ? onRemove(runId) : setIncluded(runId, false))}
								>
									移出
								</Button>
							</li>
						);
					})}
				</ul>
				{runIds.length < 2 ? (
					<p className="text-xs text-(--color-foreground-secondary)">
						至少需要两个真实 run 才能形成对比；可在目录或详情页加入运行。
					</p>
				) : runs.length !== runIds.length ? (
					<p className="text-xs">等待所选运行全部读取成功后展示对比；失败项可重试或移出。</p>
				) : (
					<BacktestMultiRunCompare
						runs={runs}
						initialBaselineId={pair?.[0] ?? null}
						initialVariantId={pair?.[1] ?? null}
						initialPinnedDate={pinnedDate}
						initialFromDate={interval?.from ?? null}
						initialToDate={interval?.to ?? null}
						onSelectPair={selectPair}
						startWithFirstPair
						onContextChange={setCtx}
					/>
				)}
				<BacktestJudgmentSection
					runIds={runIds}
					selectionBlocked={ctx.selectionBlocked}
					runs={runs}
					baselineRunId={ctx.baselineRunId}
					variantRunId={ctx.variantRunId}
					selectedStartDate={ctx.fromDate || null}
					selectedEndDate={ctx.toDate || null}
					pinnedDate={ctx.pinnedDate}
				/>
			</div>
		</PageActionOverlay>
	);
}
