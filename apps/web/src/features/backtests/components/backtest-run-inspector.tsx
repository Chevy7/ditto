import { useQuery } from "@tanstack/react-query";
import { Link, useRouter } from "@tanstack/react-router";
import { StatusBadge } from "@/components/status/status-badge/status-badge";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { useNavigationTrailStore } from "@/features/navigation";
import { describeApiError } from "@/lib/api-error-text";
import { type InlineComparison, useReportClock } from "../hooks/use-report-comparison";
import {
	backtestDisplayTitle,
	backtestShortId,
	backtestStatusLabel,
	backtestStatusVariant,
	backtestTrackLabel,
	formatDrawdownRatePct,
	formatRunTime,
	formatRunWindow,
	formatSharpe,
	formatSignedRatePct,
	formatTurnoverCost,
	runOutcome,
	runProgress,
} from "../lib/run-display";
import { backtestDivergenceHeadlineQueryOptions } from "../queries/backtest-queries";
import type { BacktestRun } from "../types";

export interface BacktestRunInspectorProps {
	readonly selected: BacktestRun | null;
	readonly caliber: InlineComparison;
	readonly compareRuns: readonly BacktestRun[];
	readonly directCompareHref: string | null;
	readonly pinnedDate: string | null;
}

export function BacktestRunInspector({
	caliber,
	selected,
	compareRuns,
	directCompareHref,
	pinnedDate,
}: BacktestRunInspectorProps) {
	const clock = useReportClock();
	const router = useRouter({ warn: false });
	const progress = selected ? runProgress(selected) : null;
	const baseline = compareRuns[0] ?? null;
	const variant = compareRuns[1] ?? null;

	const divergenceQuery = useQuery(
		backtestDivergenceHeadlineQueryOptions(
			baseline?.runId ?? "",
			variant?.runId ?? "",
			Boolean(caliber.state === "ready" && baseline && variant && baseline.runId !== variant.runId),
		),
	);

	return (
		<aside aria-label="回测运行详情" className="flex h-full min-h-0 flex-col bg-(--surface-canvas)">
			<div className="flex h-10 shrink-0 items-center justify-between border-b border-(--border-subtle) px-4">
				<p className="text-xs font-medium text-(--text-primary)">
					{compareRuns.length >= 2 ? "运行详情与首分歧归因" : "运行详情"}
				</p>
				{selected && (
					<StatusBadge
						label={backtestStatusLabel(selected.status)}
						variant={backtestStatusVariant(selected.status)}
						size="sm"
					/>
				)}
			</div>

			<div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 text-xs">
				{selected ? (
					<div className="space-y-3">
						<div className="space-y-1">
							<h2 className="text-sm font-semibold text-(--text-primary)">{backtestDisplayTitle(selected)}</h2>
							<p className="font-data text-(--text-secondary)">
								v{selected.strategyVersion || "—"} · {backtestTrackLabel(selected)} · 标识{" "}
								<span title={selected.runId}>{backtestShortId(selected.runId)}</span>
							</p>
						</div>

						{selected.status === "completed" && <p className="text-(--text-primary)">{runOutcome(selected)}</p>}

						<div className="grid grid-cols-3 gap-2 border-y border-(--border-subtle) py-2.5 font-data tabular-nums">
							<div>
								<p className="text-xs text-(--text-tertiary)">年化收益</p>
								<p
									className={`mt-0.5 text-sm font-semibold ${
										(selected.annualizedReturn ?? 0) > 0
											? "text-(--market-up-fg)"
											: (selected.annualizedReturn ?? 0) < 0
												? "text-(--market-down-fg)"
												: "text-(--text-primary)"
									}`}
								>
									{formatSignedRatePct(selected.annualizedReturn)}
								</p>
							</div>
							<div>
								<p className="text-xs text-(--text-tertiary)">夏普比率</p>
								<p className="mt-0.5 text-sm font-semibold text-(--text-primary)">
									{formatSharpe(selected.sharpeRatio)}
								</p>
							</div>
							<div>
								<p className="text-xs text-(--text-tertiary)">最大回撤</p>
								<p className="mt-0.5 text-sm font-semibold text-(--market-down-fg)">
									{formatDrawdownRatePct(selected.maxDrawdown)}
								</p>
							</div>
						</div>

						<dl className="grid grid-cols-[5.5rem_1fr] gap-x-3 gap-y-2 border-b border-(--border-subtle) pb-3">
							<dt className="text-(--text-secondary)">可比区间</dt>
							<dd className="font-data tabular-nums text-(--text-primary)">{formatRunWindow(selected)}</dd>
							<dt className="text-(--text-secondary)">换手 / 成本</dt>
							<dd className="font-data tabular-nums text-(--text-primary)">{formatTurnoverCost(selected)}</dd>
							<dt className="text-(--text-secondary)">基准收益</dt>
							<dd className="font-data tabular-nums text-(--text-primary)">
								{selected.benchmarkReturn === null ? "未发布" : `摘要 ${selected.benchmarkReturn}% · 待核轨迹`}
							</dd>
							{progress && (
								<>
									<dt className="text-(--text-secondary)">当前阶段</dt>
									<dd>{progress.stage}</dd>
									<dt className="text-(--text-secondary)">执行进度</dt>
									<dd className="font-data tabular-nums">
										{progress.percent !== null ? `${progress.percent}% · ` : ""}
										{progress.detail}
									</dd>
								</>
							)}
							<dt className="text-(--text-secondary)">启动时间</dt>
							<dd className="font-data tabular-nums">{formatRunTime(selected.startedAt)}</dd>
							{!progress && (
								<>
									<dt className="text-(--text-secondary)">
										{selected.status === "completed" ? "完成时间" : "结束时间"}
									</dt>
									<dd className="font-data tabular-nums">{formatRunTime(selected.completedAt)}</dd>
								</>
							)}
							{selected.parentRunId && (
								<>
									<dt className="text-(--text-secondary)">来源运行</dt>
									<dd className="break-all font-data">{selected.parentRunId}</dd>
								</>
							)}
						</dl>

						{selected.errorMessage && (
							<p className="border-l-2 border-(--status-danger-fg) pl-2.5 text-(--status-danger-fg)">
								{selected.errorMessage}
							</p>
						)}

						<div className="flex flex-wrap items-center gap-2">
							{router ? (
								<Link
									to="/research/backtests/$id"
									params={{ id: selected.runId }}
									onClick={() => {
										useNavigationTrailStore.getState().pushFrame({
											route: "/research/backtests",
											label: "回测目录",
											selectionKey: selected.runId,
										});
									}}
									className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-(--radius-sm) bg-(--action-primary-bg) px-3 py-2 text-center font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover)"
								>
									打开回测结果
									<DittoIcon name="arrow-right" size={13} />
								</Link>
							) : (
								<a
									href={`/research/backtests/${encodeURIComponent(selected.runId)}`}
									className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-(--radius-sm) bg-(--action-primary-bg) px-3 py-2 text-center font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover)"
								>
									打开回测结果
									<DittoIcon name="arrow-right" size={13} />
								</a>
							)}
							{directCompareHref &&
								(router && baseline && variant ? (
									<Link
										to="/research/backtests/$id"
										params={{ id: baseline.runId }}
										search={{
											...(!clock
												? {
														runs: compareRuns.map((r) => r.runId).join(","),
														baseline: baseline.runId,
														variant: variant.runId,
													}
												: {}),
											tab: "compare",
											...(!clock && pinnedDate ? { pinnedDate } : {}),
										}}
										onClick={() => {
											useNavigationTrailStore.getState().pushFrame({
												route: "/research/backtests",
												label: "回测目录",
												selectionKey: selected.runId,
											});
										}}
										className="inline-flex items-center justify-center rounded-(--radius-sm) border border-(--brand-accent) px-3 py-2 font-medium text-(--brand-accent) hover:bg-(--color-interaction-hover-subtle-bg)"
									>
										深度对比
									</Link>
								) : (
									<a
										href={directCompareHref}
										className="inline-flex items-center justify-center rounded-(--radius-sm) border border-(--brand-accent) px-3 py-2 font-medium text-(--brand-accent) hover:bg-(--color-interaction-hover-subtle-bg)"
									>
										深度对比
									</a>
								))}
						</div>
					</div>
				) : (
					<p className="text-(--text-secondary)">选择左侧任意回测记录以查看绩效明细与可比口径。</p>
				)}

				{baseline && variant && (
					<section
						aria-label="首分歧归因摘要"
						data-testid="backtest-inline-divergence"
						className="space-y-2 border-t border-(--border-subtle) pt-3"
					>
						<div className="flex items-center justify-between gap-2">
							<h3 className="font-semibold text-(--text-primary)">首分歧归因（基线 vs 变体）</h3>
							{pinnedDate && <span className="font-data text-xs text-(--brand-accent)">锚点 {pinnedDate}</span>}
						</div>
						<p className="text-(--text-secondary)">
							基线：{backtestDisplayTitle(baseline)} （修订 {baseline.strategyVersion || "—"}） · 变体：
							{backtestDisplayTitle(variant)} （修订 {variant.strategyVersion || "—"}）
						</p>
						{caliber.notice && <p className="text-(--text-secondary)">{caliber.notice}</p>}
						{caliber.state !== "ready" ? null : divergenceQuery.isLoading ? (
							<p className="text-(--text-tertiary)">正在计算首次收益与持仓分歧日…</p>
						) : divergenceQuery.isError ? (
							<p className="text-(--text-secondary)">分歧归因暂不可用（{describeApiError(divergenceQuery.error)}）</p>
						) : divergenceQuery.data ? (
							<dl className="grid grid-cols-[5.5rem_1fr] gap-x-2 gap-y-1.5 font-data tabular-nums">
								<dt className="text-(--text-secondary)">首次分歧日</dt>
								<dd className="text-(--text-primary)">
									{divergenceQuery.data.firstDivergenceDate ?? divergenceQuery.data.reading}
								</dd>
								<dt className="text-(--text-secondary)">分歧当日差</dt>
								<dd className="text-(--text-primary)">
									{divergenceQuery.data.sameDayDiffPp !== null
										? `${divergenceQuery.data.sameDayDiffPp >= 0 ? "+" : "−"}${Math.abs(divergenceQuery.data.sameDayDiffPp).toFixed(2)} pp`
										: "—"}
								</dd>
								<dt className="text-(--text-secondary)">后 5 日收益差</dt>
								<dd className="text-(--text-primary)">
									{divergenceQuery.data.post5dDiffPp !== null
										? `${divergenceQuery.data.post5dDiffPp >= 0 ? "+" : "−"}${Math.abs(divergenceQuery.data.post5dDiffPp).toFixed(2)} pp`
										: divergenceQuery.data.firstDivergenceDate
											? divergenceQuery.data.reading
											: "不适用"}
								</dd>
								<dt className="text-(--text-secondary)">首要归因</dt>
								<dd className="font-sans text-(--text-primary)">{divergenceQuery.data.summarySentence}</dd>
							</dl>
						) : null}
					</section>
				)}
			</div>
		</aside>
	);
}
