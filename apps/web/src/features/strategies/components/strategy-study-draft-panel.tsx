import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import {
	createStudyDraft,
	type ResearchStudyDraftResponse,
	researchWorkspaceKeys,
	type StudyValidationScopeLiteral,
	updateStudyDraft,
} from "@/entities/query-clock";
import { studyDraftsQueryOptions } from "../queries/strategy-queries";

export interface StrategyStudyDraftPanelProps {
	readonly strategyName: string;
	readonly formula: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly initialStudyId?: string | undefined;
	readonly initialMonth?: string | undefined;
}

export const STUDY_SCOPE_LABELS: Readonly<Record<StudyValidationScopeLiteral, string>> = {
	all_target_regime: "全部目标环境月",
	failed_only: "仅验证失效月",
	inversion_pair: "Q4 / Q5 倒挂对照",
	full: "全样本对照",
};

function formatSignedIc(value: number): string {
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	return `${sign}${Math.abs(value).toFixed(3)}`;
}

/**
 * Persisted Research Study Drafts & Dynamic Validation Scope Evaluator inside Strategy Studio (US 21):
 * - Toggling to `failed_only` keeps positive & zero-IC months in-place with explicit exclusion reasons
 * - Null `post_filter_ic` strictly renders `待对照` (NEVER `0`)
 * - Allows persisting distinct study draft identities in SQLite
 */
export function StrategyStudyDraftPanel({
	strategyName,
	formula,
	startDate,
	endDate,
	initialStudyId,
	initialMonth,
}: StrategyStudyDraftPanelProps) {
	const queryClient = useQueryClient();
	const [selectedStudyId, setSelectedStudyId] = useState<string>(initialStudyId ?? "");
	const [activeMonth, setActiveMonth] = useState<string | null>(initialMonth ?? null);

	const draftsQuery = useQuery(studyDraftsQueryOptions());

	const drafts = draftsQuery.data?.drafts ?? [];

	useEffect(() => {
		if (initialStudyId) {
			setSelectedStudyId(initialStudyId);
		}
	}, [initialStudyId]);

	const activeDraft: ResearchStudyDraftResponse | null = useMemo(() => {
		if (drafts.length === 0) return null;
		if (selectedStudyId) {
			const exact = drafts.find((d) => d.study_id === selectedStudyId);
			if (exact) return exact;
		}
		return drafts[0] ?? null;
	}, [drafts, selectedStudyId]);

	const updateScopeMutation = useMutation({
		mutationFn: ({ studyId, scope }: { readonly studyId: string; readonly scope: StudyValidationScopeLiteral }) =>
			updateStudyDraft(studyId, { validation_scope: scope }),
		onSuccess: (updated) => {
			setSelectedStudyId(updated.study_id);
			void queryClient.invalidateQueries({ queryKey: researchWorkspaceKeys.all });
		},
	});

	const saveAsDistinctDraftMutation = useMutation({
		mutationFn: (scope: StudyValidationScopeLiteral) =>
			createStudyDraft({
				preset_key: activeDraft?.preset_key ?? (strategyName.slice(0, 48) || "strategy-study"),
				formula: activeDraft?.formula ?? formula,
				universe_scope: activeDraft?.universe_scope ?? "csi800",
				start_date: activeDraft?.start_date ?? startDate,
				end_date: activeDraft?.end_date ?? endDate,
				cost_bps: activeDraft?.cost_bps ?? 0,
				question_type: activeDraft?.question_type ?? "crash_breadth",
				regime_highlight: activeDraft?.regime_highlight ?? "急跌",
				validation_scope: scope,
				ablated_months: activeDraft ? [...activeDraft.ablated_months] : [],
				observation_months: activeDraft ? [...activeDraft.observation_months] : [],
				active_month: activeMonth ?? activeDraft?.active_month ?? null,
				...(activeDraft?.origin_snapshot ? { origin_snapshot: activeDraft.origin_snapshot } : {}),
			}),
		onSuccess: (created) => {
			setSelectedStudyId(created.study_id);
			void queryClient.invalidateQueries({ queryKey: researchWorkspaceKeys.all });
		},
	});

	const scopeEval = activeDraft?.scope_evaluation ?? null;

	return (
		<section
			aria-label="因子课题研究草稿与 3/3 vs 2/3 验证范围对照"
			data-testid="strategy-study-draft-panel"
			className="space-y-3 rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-3 text-xs"
		>
			<header className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2">
				<div className="space-y-0.5">
					<div className="flex flex-wrap items-center gap-2">
						<h2 className="text-sm font-semibold text-(--text-primary)">研究草稿验证范围对照（3 / 3 vs 2 / 3）</h2>
						{activeDraft && (
							<span
								data-testid="study-scope-ratio-badge"
								className="rounded-(--radius-2) border border-(--brand-accent) bg-(--brand-accent-subtle) px-2 py-0.5 font-data text-xs font-medium text-(--brand-accent)"
							>
								{scopeEval?.scope_ratio_label ?? STUDY_SCOPE_LABELS[activeDraft.validation_scope]}
							</span>
						)}
						{scopeEval && (
							<>
								<span
									data-testid="study-scope-coverage-badge"
									className="rounded-(--radius-2) border border-(--border-subtle) px-2 py-0.5 font-data text-xs text-(--text-secondary)"
								>
									环境覆盖 {scopeEval.coverage_ratio_label}
								</span>
								<span
									data-testid="study-scope-paired-badge"
									className="rounded-(--radius-2) border border-(--border-subtle) px-2 py-0.5 font-data text-xs text-(--text-secondary)"
								>
									配对对照 {scopeEval.paired_ratio_label}
								</span>
								{scopeEval.is_empty_scope && (
									<span
										data-testid="study-scope-empty-badge"
										className="rounded-(--radius-2) border border-dashed border-(--border-default) px-2 py-0.5 text-xs text-(--text-tertiary)"
									>
										已知空集
									</span>
								)}
							</>
						)}
						{activeDraft?.requires_reevaluation && (
							<span
								data-testid="study-draft-reevaluation-badge"
								className="rounded-(--radius-2) border border-(--border-warning) bg-(--feedback-banner-warning-bg) px-2 py-0.5 text-xs text-(--text-warning)"
							>
								旧规则无来源 · 只读待重评
							</span>
						)}
					</div>
					<p className="text-(--text-secondary)">
						切为「仅验证失效月 2 / 3」时正例月保留在原行并标明「本次未纳入 · 原读数为正」；缺过滤后 IC
						缺对照时显示「待对照」，不以零替代。
					</p>
				</div>

				<div className="flex flex-wrap items-center gap-2">
					{drafts.length > 0 && (
						<select
							aria-label="选择已保存研究草稿"
							data-testid="study-draft-select"
							value={activeDraft?.study_id ?? ""}
							onChange={(e) => setSelectedStudyId(e.currentTarget.value)}
							className="h-7 rounded-(--radius-2) border border-(--border-default) bg-(--surface-canvas) px-2 font-data text-xs text-(--text-primary)"
						>
							{drafts.map((d) => (
								<option key={d.study_id} value={d.study_id}>
									{d.preset_key} · {STUDY_SCOPE_LABELS[d.validation_scope]} ({d.study_id})
								</option>
							))}
						</select>
					)}
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="study-draft-save-new"
						disabled={saveAsDistinctDraftMutation.isPending}
						onClick={() =>
							saveAsDistinctDraftMutation.mutate(
								activeDraft?.validation_scope === "all_target_regime" ? "failed_only" : "all_target_regime",
							)
						}
					>
						{saveAsDistinctDraftMutation.isPending ? "另存中…" : "另存独立草稿身份"}
					</Button>
				</div>
			</header>

			{draftsQuery.isLoading ? (
				<p className="text-(--text-tertiary)">正在读取持久化研究草稿…</p>
			) : !activeDraft ? (
				<div className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-3">
					<span className="text-(--text-secondary)">
						当前暂无持久化研究草稿；可从因子实验室转入或立即新建对照草稿。
					</span>
					<Button
						type="button"
						size="xs"
						data-testid="study-draft-create-initial"
						onClick={() => saveAsDistinctDraftMutation.mutate("all_target_regime")}
					>
						新建研究草稿
					</Button>
				</div>
			) : (
				<div className="space-y-3">
					<div className="flex flex-wrap items-center justify-between gap-2">
						<div className="inline-flex overflow-hidden rounded-(--radius-3) border border-(--border-default)">
							{(
								[
									{ id: "all_target_regime", label: "全部目标环境月" },
									{ id: "failed_only", label: "仅验证失效月" },
								] as const
							).map((opt) => {
								const isSelected = activeDraft.validation_scope === opt.id;
								return (
									<button
										key={opt.id}
										type="button"
										aria-pressed={isSelected}
										data-testid={`study-scope-toggle-${opt.id}`}
										disabled={updateScopeMutation.isPending || activeDraft.requires_reevaluation}
										onClick={() => updateScopeMutation.mutate({ studyId: activeDraft.study_id, scope: opt.id })}
										className={`px-2.5 py-1 text-xs font-medium transition-colors ${
											isSelected
												? "bg-(--action-primary-bg) text-(--action-primary-fg)"
												: "bg-(--surface-canvas) text-(--text-secondary) hover:text-(--text-primary)"
										}`}
									>
										{opt.label}
									</button>
								);
							})}
						</div>

						<div className="flex flex-wrap items-center gap-1.5">
							<span className="text-(--text-tertiary)">观察月书签：</span>
							{activeDraft.observation_months.map((month) => {
								const isFocused = (activeMonth ?? activeDraft.active_month) === month;
								return (
									<Link
										key={month}
										to="/research/factors"
										search={{ month, studyId: activeDraft.study_id }}
										onClick={() => setActiveMonth(month)}
										className={`rounded-(--radius-2) border px-1.5 py-0.5 font-data text-xs tabular-nums hover:underline ${
											isFocused
												? "border-(--brand-accent) bg-(--brand-accent-subtle) font-semibold text-(--brand-accent)"
												: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary)"
										}`}
									>
										{month}
									</Link>
								);
							})}
						</div>
					</div>

					{activeDraft.validation_scope === "failed_only" && (
						<p
							data-testid="study-scope-narrowed-note"
							className="rounded-(--radius-3) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-2.5 py-1.5 text-xs text-(--status-warn-fg)"
						>
							结论适用范围已收窄：仅基于失效目标环境月评估（
							{scopeEval?.scope_ratio_label ?? "—"}），原正例与零值月保留在表内作诚实对照而不计入均值。
						</p>
					)}
					{activeDraft.requires_reevaluation && (
						<p
							data-testid="study-draft-readonly-notice"
							className="rounded-(--radius-3) border border-(--border-default) bg-(--surface-canvas) px-2.5 py-1.5 text-xs text-(--text-secondary)"
						>
							该草稿源自旧规则且缺基准判定依据，当前仅支持只读查看；请重新评估生成带规则版本的新草稿。
						</p>
					)}

					{scopeEval && scopeEval.rows.length > 0 && (
						<div className="overflow-x-auto rounded-(--radius-3) border border-(--border-subtle)">
							<table className="w-full border-collapse text-xs">
								<thead>
									<tr className="border-b border-(--border-subtle) bg-(--surface-canvas) text-(--text-tertiary)">
										<th className="px-2.5 py-1.5 text-left font-medium">观察月</th>
										<th className="px-2 py-1.5 text-left font-medium">环境</th>
										<th className="px-2 py-1.5 text-right font-medium">原始 Rank IC</th>
										<th className="px-2 py-1.5 text-right font-medium">过滤后 IC</th>
										<th className="px-2.5 py-1.5 text-left font-medium">纳入状态与口径说明</th>
									</tr>
								</thead>
								<tbody className="divide-y divide-(--border-subtle) font-data tabular-nums">
									{scopeEval.rows.map((row) => (
										<tr
											key={row.month}
											data-testid={`study-scope-row-${row.month}`}
											data-included={row.included ? "true" : "false"}
											className={
												row.included ? "bg-(--surface-panel-base)" : "bg-(--surface-canvas) text-(--text-tertiary)"
											}
										>
											<td className="px-2.5 py-1.5 font-medium text-(--text-primary)">{row.month}</td>
											<td className="px-2 py-1.5 font-sans">{row.regime ?? "—"}</td>
											<td className="px-2 py-1.5 text-right">
												{row.raw_ic === null ? "—" : formatSignedIc(row.raw_ic)}
											</td>
											<td className="px-2 py-1.5 text-right">
												{row.post_filter_ic === null ? (
													<span className="font-sans text-(--text-tertiary)">待对照</span>
												) : (
													formatSignedIc(row.post_filter_ic)
												)}
											</td>
											<td className="px-2.5 py-1.5 font-sans">
												{row.included ? (
													<span className="text-(--text-secondary)">已纳入验证范围</span>
												) : (
													<span className="rounded-(--radius-2) border border-(--border-default) bg-(--surface-panel-base) px-1.5 py-0.5 text-xs text-(--text-secondary)">
														{row.exclusion_reason || "本次未纳入 · 原读数为正"}
													</span>
												)}
											</td>
										</tr>
									))}
								</tbody>
							</table>
						</div>
					)}
				</div>
			)}
		</section>
	);
}
