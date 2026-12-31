import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { describeApiError } from "@/lib/api-error-text";
import { buildBacktestCompareHref } from "@/lib/recent-research";
import { type ResearchJudgmentSummary, recordResearchJudgment } from "../api/research-judgments";
import { backtestResearchJudgmentsQueryOptions, RESEARCH_JUDGMENTS_KEY } from "../queries/backtest-queries";
import type { BacktestRun } from "../types";

/**
 * 比较视图的「研究判断」区（12-03 任务 04 + Phase 2 升级）：
 *
 * - 完整持久化有序 run_ids + baseline_run_id + variant_run_id + selected_start_date
 *   + selected_end_date + pinned_date + 理由（append-only 内容寻址）；
 * - 相同运行集合在不同对比区间可分别保存并「原样重开此比较」；
 * - 默认关联当前基线与变体，保存前允许勾选扩展至其他已选变体。
 */

const JUDGMENTS_KEY = RESEARCH_JUDGMENTS_KEY;
const JUDGMENTS_LIMIT = 20;

const FIELD_CLASS =
	"w-full rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-app) px-3 text-xs focus-visible:outline-2 focus-visible:outline-(--border-focus) focus-visible:outline-offset-2";
const TEXTAREA_CLASS = `${FIELD_CLASS} resize-none py-2`;

type Props = {
	/** 会话比较集合（判断绑定的明确运行身份，选择序原样冻结）。 */
	readonly runIds: readonly string[];
	readonly selectionBlocked: boolean;
	/** 已读取的比较成员 run（后续验证策略选项来源）。 */
	readonly runs: readonly BacktestRun[];
	/** 当前选中的基线 run ID */
	readonly baselineRunId: string | null;
	/** 当前选中的对比变体 run ID */
	readonly variantRunId: string | null;
	/** 显式选中的对比区间起始日 */
	readonly selectedStartDate?: string | null;
	/** 显式选中的对比区间截止日 */
	readonly selectedEndDate?: string | null;
	/** 当前固定交易日 */
	readonly pinnedDate?: string | null;
};

export function BacktestJudgmentSection({
	runIds,
	selectionBlocked,
	runs,
	baselineRunId,
	variantRunId,
	selectedStartDate = null,
	selectedEndDate = null,
	pinnedDate = null,
}: Props) {
	const queryClient = useQueryClient();
	const [judgmentText, setJudgmentText] = useState("");
	const [strategyKey, setStrategyKey] = useState("");
	const [includeAllRuns, setIncludeAllRuns] = useState(false);

	const strategyOptions = useMemo(() => {
		const byKey = new Map<string, { strategyId: string; version: number }>();
		for (const run of runs) {
			const version = Number.parseInt(run.strategyVersion, 10);
			if (!Number.isInteger(version) || version < 1) continue;
			const key = `${run.strategyId}@${version}`;
			if (!byKey.has(key)) byKey.set(key, { strategyId: run.strategyId, version });
		}
		return [...byKey.entries()];
	}, [runs]);

	const targetRunIds = useMemo(() => {
		if (selectionBlocked || runIds.length < 2 || runs.length !== runIds.length) return [];
		if (!baselineRunId || !variantRunId || baselineRunId === variantRunId) return [];
		if (!runIds.includes(baselineRunId) || !runIds.includes(variantRunId)) return [];
		return includeAllRuns ? runIds : runIds.filter((id) => id === baselineRunId || id === variantRunId);
	}, [baselineRunId, includeAllRuns, runIds, runs.length, selectionBlocked, variantRunId]);

	const selected = strategyOptions.find(([key]) => key === strategyKey);
	const save = useMutation({
		mutationFn: () =>
			recordResearchJudgment({
				runIds: targetRunIds,
				judgment: judgmentText.trim(),
				...(selected ? { strategyId: selected[1].strategyId, strategyVersion: selected[1].version } : {}),
				...(baselineRunId ? { baselineRunId } : {}),
				...(variantRunId ? { variantRunId } : {}),
				...(selectedStartDate ? { selectedStartDate } : {}),
				...(selectedEndDate ? { selectedEndDate } : {}),
				...(pinnedDate ? { pinnedDate } : {}),
			}),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: JUDGMENTS_KEY });
		},
	});
	const judgments = useQuery(backtestResearchJudgmentsQueryOptions(JUDGMENTS_LIMIT));
	const bound = targetRunIds.length >= 2;
	const canSave = bound && judgmentText.trim().length > 0 && !save.isPending;

	return (
		<section
			aria-label="研究判断"
			data-testid="research-judgment-section"
			className="flex flex-col gap-2 border-t border-(--color-border-subtle) pt-3"
		>
			<h4 className="text-xs font-semibold uppercase tracking-[0.08em] text-(--color-foreground-secondary)">
				研究判断（绑定有序运行、所选对比区间与固定日，保存后可原样重开）
			</h4>
			<div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-(--color-foreground-secondary)">
				<span className="min-w-0 break-all">
					{bound
						? `勾选顺序 ${targetRunIds.join(" · ")}`
						: runIds.length === 0
							? "尚未选择运行"
							: runIds.length === 1
								? `已选 1 份（${runIds[0]}），再选一份才能保存对比判断。`
								: `已选 ${runIds.length} 份，当前对照尚不可用，暂不能保存判断。`}
				</span>
				{bound && (
					<span className="min-w-0 break-all font-medium text-(--text-primary)">
						基线 {baselineRunId} → 变体 {variantRunId}
					</span>
				)}
				{bound && selectedStartDate && selectedEndDate && (
					<span data-testid="judgment-bound-interval" className="font-data tabular-nums">
						区间：{selectedStartDate} → {selectedEndDate}
					</span>
				)}
				{bound && pinnedDate && (
					<span data-testid="judgment-bound-pinned" className="font-data tabular-nums">
						固定日：{pinnedDate}
					</span>
				)}
			</div>
			{bound && runIds.length > 2 && baselineRunId && variantRunId && (
				<DittoCheckbox
					checked={includeAllRuns}
					onCheckedChange={setIncludeAllRuns}
					label={`包含全部 ${runIds.length} 个已选运行（取消则仅绑定当前基线与变体）`}
				/>
			)}
			<label className="block text-xs">
				判断结论{" "}
				<textarea
					aria-label="判断结论"
					data-testid="judgment-text"
					rows={2}
					className={TEXTAREA_CLASS}
					value={judgmentText}
					onChange={(event) => setJudgmentText(event.target.value)}
					placeholder="这次比较的结论：为什么、下一步验证什么"
				/>
			</label>
			<label className="block text-xs">
				后续验证策略版本（可选）{" "}
				<select
					aria-label="后续验证策略版本"
					data-testid="judgment-strategy"
					className={FIELD_CLASS}
					value={strategyKey}
					onChange={(event) => setStrategyKey(event.target.value)}
				>
					<option value="">暂不指定</option>
					{strategyOptions.map(([key]) => (
						<option key={key} value={key}>
							{key}
						</option>
					))}
				</select>
			</label>
			<Button type="button" size="xs" variant="outline" disabled={!canSave} onClick={() => save.mutate()}>
				{save.isPending ? "保存中…" : "保存研究判断"}
			</Button>
			{save.isError && (
				<p role="alert" className="text-xs text-(--color-risk-critical-fg)">
					保存失败：{describeApiError(save.error)}；草稿已保留，可重试。
				</p>
			)}
			{save.isSuccess && (
				<p className="break-all text-xs">
					已保存 <span className="font-mono">{save.data.judgmentId}</span>
				</p>
			)}
			<section aria-label="已保存研究判断" className="flex flex-col gap-2">
				{judgments.isError && (
					<button type="button" className="text-xs" onClick={() => void judgments.refetch()}>
						判断列表读取失败，重试
					</button>
				)}
				{!judgments.isError && (judgments.data ?? []).length === 0 && (
					<p className="text-xs text-(--color-foreground-secondary)">还没有保存过的研究判断。</p>
				)}
				{(judgments.data ?? []).length >= JUDGMENTS_LIMIT && (
					<p data-testid="judgment-list-truncated" className="text-xs text-(--color-foreground-secondary)">
						仅显示最近 {JUDGMENTS_LIMIT} 条
					</p>
				)}
				{(judgments.data ?? []).map((item) => (
					<JudgmentEntry key={item.judgmentId} summary={item} />
				))}
			</section>
		</section>
	);
}

function JudgmentEntry({ summary }: { readonly summary: ResearchJudgmentSummary }) {
	const primaryRunId = summary.baselineRunId ?? summary.runIds[0] ?? null;
	const reopenHref = primaryRunId
		? buildBacktestCompareHref({
				primaryRunId,
				tab: "compare",
				runs: summary.runIds,
				baseline: summary.baselineRunId,
				variant: summary.variantRunId,
				from: summary.selectedStartDate,
				to: summary.selectedEndDate,
				pinnedDate: summary.pinnedDate,
				judgmentId: summary.judgmentId,
			})
		: null;

	return (
		<div data-testid="research-judgment-entry" className="rounded border border-(--color-border-subtle) p-2 text-xs">
			<div className="flex flex-wrap items-center justify-between gap-2">
				<p className="break-all font-mono text-(--color-foreground-secondary)">{summary.judgmentId}</p>
				{reopenHref && (
					<a
						href={reopenHref}
						data-testid="judgment-reopen-compare"
						className="font-medium text-(--brand-accent) underline underline-offset-2"
					>
						原样重开此比较 →
					</a>
				)}
			</div>
			<p className="mt-1 text-(--color-foreground)">{summary.judgment}</p>
			{(summary.selectedStartDate || summary.pinnedDate) && (
				<p className="mt-1 font-data text-(--color-foreground-secondary) tabular-nums">
					{summary.selectedStartDate && summary.selectedEndDate
						? `区间 ${summary.selectedStartDate} → ${summary.selectedEndDate}`
						: ""}
					{summary.pinnedDate ? ` · 固定日 ${summary.pinnedDate}` : ""}
				</p>
			)}
			<p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-(--color-foreground-secondary)">
				{summary.runIds.map((runId) => (
					<a
						key={runId}
						href={`/research/backtests/${encodeURIComponent(runId)}`}
						className="break-all font-data text-(--color-accent) underline underline-offset-2"
					>
						{runId}
					</a>
				))}
				{summary.strategyId !== null && summary.strategyVersion !== null && (
					<a
						href={`/research/strategies/${encodeURIComponent(summary.strategyId)}?fromJudgment=${encodeURIComponent(summary.judgmentId)}`}
						className="font-medium text-(--color-accent) underline underline-offset-2"
					>
						进入验证 {summary.strategyId}@v{summary.strategyVersion}
					</a>
				)}
				<a
					href={`/markets/watchlist?judgment=${encodeURIComponent(summary.judgmentId)}`}
					className="font-medium text-(--color-accent) underline underline-offset-2"
				>
					转入次日计划
				</a>
			</p>
		</div>
	);
}
