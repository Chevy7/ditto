import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import {
	createStudyDraft,
	type ResearchStudyDraftResponse,
	researchWorkspaceKeys,
	STUDY_SCOPE_LABELS,
	type StudyValidationScopeLiteral,
	soleStudyPair,
	studyContext,
	studyMemberSnapshot,
	studyPinLabel,
	studyQuestion,
	studyStrategy,
	studyTopic,
	toDisplayRegime,
	updateStudyDraft,
	useStudyMembers,
} from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type { StrategySpecResponse } from "../api/strategy";
import { studyDraftsQueryOptions } from "../queries/strategy-queries";

export interface StrategyStudyDraftPanelProps {
	readonly strategy: StrategySpecResponse;
	readonly edited: boolean;
	readonly startDate: string;
	readonly endDate: string;
	readonly anchorDate: string;
	readonly onApplyDates: ((start: string, end: string) => void) | null;
	readonly initialStudyId?: string | undefined;
	readonly initialMonth?: string | undefined;
}

function StudyWindow({
	draft,
	strategy,
	startDate,
	endDate,
	anchorDate,
	onApplyDates,
}: StrategyStudyDraftPanelProps & { readonly draft: ResearchStudyDraftResponse }) {
	const saved = studyMemberSnapshot(draft.origin_snapshot);
	const ids = strategy.universe.instrument_ids;
	const { comparison } = useStudyMembers(ids, saved);
	const sameDates = startDate === draft.start_date && endDate === draft.end_date;
	const withinClock =
		isValidIsoCalendarDate(draft.start_date) &&
		isValidIsoCalendarDate(draft.end_date) &&
		draft.start_date <= draft.end_date &&
		draft.end_date <= anchorDate;
	function membership() {
		if (ids == null) return "策略未限定成员名单，终验按策略独立取样";
		return {
			missing: "缺少可核对的成员摘要",
			unavailable: "缺少可核对的成员摘要",
			pending: "正在核对指定名单",
			different: "指定名单与原池截止日成员不同",
			countMismatch: "原池成员数与摘要不符，请核对原研究",
			matched: "指定名单与原池截止日成员一致，仍需核对逐日样本",
		}[comparison];
	}
	return (
		<div className="space-y-1 text-(--text-secondary)">
			<p className="break-words">
				原池 {draft.universe_scope} · 截止日 {saved?.count != null ? `${saved.count} 只` : "数量待核"} · {membership()}
			</p>
			<div className="flex flex-wrap items-center gap-1">
				研究 {draft.start_date} 至 {draft.end_date} · {sameDates ? "回测日期一致" : "回测日期不同"}
				{!sameDates && (
					<Button
						size="xs"
						variant="outline"
						disabled={!withinClock || !onApplyDates}
						onClick={() => onApplyDates?.(draft.start_date, draft.end_date)}
					>
						仅套用研究日期
					</Button>
				)}
				{!withinClock && <span>请核对研究日期和业务时钟</span>}
			</div>
		</div>
	);
}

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
export function StrategyStudyDraftPanel(props: StrategyStudyDraftPanelProps) {
	const { strategy, edited, startDate, endDate, initialStudyId, initialMonth } = props;
	const queryClient = useQueryClient();
	const [selectedStudyId, setSelectedStudyId] = useState<string>(initialStudyId ?? "");
	const [activeMonth, setActiveMonth] = useState<string | null>(initialMonth ?? null);

	const draftsQuery = useQuery(studyDraftsQueryOptions());

	const drafts = draftsQuery.data?.drafts ?? [];
	const draftOptions = useMemo(() => {
		const counts = new Map<string, number>();
		const choices = drafts.map((draft) => {
			const label = [
				studyTopic(draft.preset_key),
				studyQuestion(draft),
				STUDY_SCOPE_LABELS[draft.validation_scope],
				studyContext(draft),
			].join(" · ");
			counts.set(label, (counts.get(label) ?? 0) + 1);
			return { id: draft.study_id, label };
		});
		return choices.map(({ id, label }) => ({
			id,
			label: counts.get(label) === 1 ? label : `${id} · ${label}`,
		}));
	}, [drafts]);

	useEffect(() => {
		if (initialStudyId) {
			setSelectedStudyId(initialStudyId);
			setActiveMonth(initialMonth ?? null);
		}
	}, [initialStudyId, initialMonth]);

	const activeDraft: ResearchStudyDraftResponse | null = useMemo(() => {
		if (drafts.length === 0) return null;
		if (selectedStudyId) {
			const exact = drafts.find((d) => d.study_id === selectedStudyId);
			return exact ?? null;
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

	const { universe, alpha } = strategy;
	const strategyPool = universe.instrument_ids?.length
		? "策略指定标的"
		: (universe.universe_id ?? (universe.asset_class === "etf" ? "all_etf" : "all_stock"));
	const saveAsDistinctDraftMutation = useMutation({
		mutationFn: (scope: StudyValidationScopeLiteral) =>
			createStudyDraft({
				preset_key: activeDraft?.preset_key ?? (strategy.name.slice(0, 48) || "strategy-study"),
				formula: activeDraft?.formula ?? alpha.composite_expression ?? alpha.factors[0]?.expression ?? "",
				universe_scope: activeDraft?.universe_scope ?? strategyPool,
				start_date: activeDraft?.start_date ?? startDate,
				end_date: activeDraft?.end_date ?? endDate,
				cost_bps: activeDraft?.cost_bps ?? 0,
				question_type: activeDraft?.question_type ?? "crash_breadth",
				regime_highlight: activeDraft?.regime_highlight ?? null,
				validation_scope: scope,
				ablated_months: activeDraft ? [...activeDraft.ablated_months] : [],
				observation_months:
					activeDraft && activeDraft.observation_months.length <= 60 ? [...activeDraft.observation_months] : [],
				active_month: activeMonth ?? activeDraft?.active_month ?? null,
				origin_snapshot: activeDraft?.origin_snapshot ?? {
					strategy_id: strategy.strategy_id,
					strategy_version: strategy.version,
					strategy_spec_hash: strategy.spec_hash,
					strategy_unsaved: edited,
					holding_period: alpha.holding_period,
					asset_class: universe.asset_class,
				},
			}),
		onSuccess: (created) => {
			setSelectedStudyId(created.study_id);
			void queryClient.invalidateQueries({ queryKey: researchWorkspaceKeys.all });
		},
	});

	const scopeEval = activeDraft?.scope_evaluation ?? null;
	const missing =
		scopeEval?.rows.filter((row) => row.included && (row.raw_ic == null || row.post_filter_ic == null)) ?? [];
	const selectedMonth = activeMonth ?? activeDraft?.active_month;
	const target =
		scopeEval && (scopeEval.validation_scope === "all_target_regime" || scopeEval.validation_scope === "failed_only")
			? toDisplayRegime(scopeEval.target_regime)
			: null;
	// Use the target (including its counterexamples), never the highlight or inclusion flag.
	const months = scopeEval?.rows ?? [];
	const pairedRow = useRef<HTMLTableRowElement>(null);
	const timelineDisclosureRef = useRef<HTMLDetailsElement>(null);
	const onlyPair = soleStudyPair(scopeEval);
	const savedMonth = activeDraft?.active_month;
	const source = activeDraft?.origin_snapshot;
	const binding = activeDraft && studyStrategy(activeDraft);
	const differentStrategy =
		binding?.kind === "bound" &&
		(binding.id !== strategy.strategy_id ||
			binding.version !== strategy.version ||
			(source?.["strategy_spec_hash"] != null && source["strategy_spec_hash"] !== strategy.spec_hash) ||
			source?.["strategy_unsaved"] === true ||
			edited);
	const targeted = target ? months.filter((row) => toDisplayRegime(row.regime) === target) : [];
	const byTarget = targeted.length > 0 && targeted.length < months.length;
	const monthRows = byTarget
		? [...targeted, ...months.filter((row) => toDisplayRegime(row.regime) !== target)]
		: months;
	const upfrontTargetRows = targeted.length > 0 ? targeted.slice(0, 3) : monthRows.slice(0, 3);
	const missingMonthsText = missing.map((row) => row.month).join("、");
	const pairedVerdict = scopeEval
		? scopeEval.paired_post_filter_month_count === 0
			? `${scopeEval.paired_post_filter_month_count}/${scopeEval.included_count} 可配对，无法计算同月改善差值`
			: scopeEval.paired_post_filter_month_count < scopeEval.included_count
				? `仅 ${scopeEval.paired_post_filter_month_count}/${scopeEval.included_count} 可配对，${missing.length > 0 ? `缺 ${missingMonthsText}，` : ""}不能判断整体改善`
				: `已全部配对 ${scopeEval.paired_post_filter_month_count}/${scopeEval.included_count}`
		: null;
	const question = activeDraft ? studyQuestion(activeDraft) : "研究草稿";

	return (
		<section
			aria-label="因子课题研究草稿与验证范围对照"
			data-testid="strategy-study-draft-panel"
			className="space-y-3 rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-3 text-xs"
		>
			<header className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2">
				<div className="space-y-1">
					<div className="flex flex-wrap items-center gap-2">
						<h2 className="text-sm font-semibold text-(--text-primary)">
							{question} · {activeDraft ? STUDY_SCOPE_LABELS[activeDraft.validation_scope] : "验证范围"}
						</h2>
						{binding && (
							<span
								data-testid="study-binding-partition-badge"
								className={`rounded-(--radius-2) border px-2 py-0.5 text-xs font-medium ${
									binding.kind === "bound" && !differentStrategy
										? "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)"
										: "border-dashed border-(--border-default) bg-(--surface-canvas) text-(--text-secondary)"
								}`}
							>
								{binding.kind === "bound"
									? differentStrategy
										? "已绑定历史版本"
										: "已绑定 / 已激活版本"
									: "未绑定研究"}
							</span>
						)}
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
								验证条件待核 · 只读
							</span>
						)}
					</div>

					{/* Lead upfront with the paired verdict BEFORE secondary context details */}
					{scopeEval && pairedVerdict && (
						<p
							data-testid="study-paired-verdict"
							className={`rounded-(--radius-2) border px-2.5 py-1 font-medium ${
								scopeEval.paired_post_filter_month_count < scopeEval.included_count
									? "border-(--status-warn-fg)/40 bg-(--status-warn-bg) text-(--status-warn-fg)"
									: "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)"
							}`}
						>
							{pairedVerdict}
							{scopeEval.paired_post_filter_month_count > 0 && scopeEval.mean_ic_delta != null
								? ` · 同月配对 IC 变化 ${formatSignedIc(scopeEval.mean_ic_delta)}`
								: " · 缺同月有效对照，无法判断改善"}
							{onlyPair && onlyPair.raw_ic != null && onlyPair.post_filter_ic != null && (
								<>
									{" · "}
									<button
										className="text-(--text-link) underline"
										type="button"
										onClick={() => {
											if (timelineDisclosureRef.current) timelineDisclosureRef.current.open = true;
											pairedRow.current?.focus();
										}}
									>
										定位配对月 {onlyPair.month}
									</button>{" "}
									<span className="font-data tabular-nums">
										{formatSignedIc(onlyPair.raw_ic)} → {formatSignedIc(onlyPair.post_filter_ic)}
									</span>
								</>
							)}
							{missing.length > 0 && <span className="font-normal"> · 缺同月对照 {missingMonthsText}</span>}
						</p>
					)}

					{activeDraft && (
						<div className="flex flex-wrap items-center gap-1.5">
							{savedMonth && (
								<span
									data-testid="study-saved-month-badge"
									className="rounded-(--radius-2) border border-(--brand-accent) bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs font-medium text-(--brand-accent)"
								>
									保存时 {savedMonth}
								</span>
							)}
							{selectedMonth && (
								<span
									data-testid="study-preview-month-badge"
									className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 py-0.5 font-data text-xs text-(--text-secondary)"
								>
									{selectedMonth !== savedMonth ? `预览 ${selectedMonth}` : `观察 ${selectedMonth}`}
								</span>
							)}
							<span className="text-(--text-secondary)">
								保存时 {savedMonth ?? "未选"} · 当前观察 {selectedMonth ?? "—"} · {studyPinLabel(source)}
							</span>
						</div>
					)}

					{activeDraft && <StudyWindow {...props} draft={activeDraft} />}
					{binding && binding.kind !== "bound" && (
						<p role="status" className="text-(--text-secondary)">
							{binding.label}，原研究未应用到当前策略。
						</p>
					)}
					{differentStrategy && (
						<p role="status" className="text-(--text-warning)">
							工作室版本与保存时不同，原研究未应用到当前策略。
						</p>
					)}
					{activeDraft && activeDraft.ablated_months.length > 0 && (
						<p className="text-(--text-secondary)">
							原压力试算 · 收益置零 {activeDraft.ablated_months.join("、")} · 验证范围不变
						</p>
					)}
				</div>

				<div className="flex flex-wrap items-center gap-2">
					{drafts.length > 0 && (
						<select
							aria-label="选择已保存研究草稿"
							data-testid="study-draft-select"
							value={activeDraft?.study_id ?? ""}
							onChange={(e) => {
								setSelectedStudyId(e.currentTarget.value);
								setActiveMonth(null);
							}}
							disabled={updateScopeMutation.isPending || saveAsDistinctDraftMutation.isPending}
							className="h-7 max-w-full min-w-0 truncate rounded-(--radius-2) border border-(--border-default) bg-(--surface-canvas) px-2 font-data text-xs text-(--text-primary)"
						>
							{!activeDraft && (
								<option value="" disabled>
									重新选择草稿
								</option>
							)}
							{draftOptions.map(({ id, label }) => (
								<option key={id} value={id}>
									{label}
								</option>
							))}
						</select>
					)}
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="study-draft-save-new"
						disabled={
							saveAsDistinctDraftMutation.isPending || activeDraft?.requires_reevaluation === true || !activeDraft
						}
						onClick={() => saveAsDistinctDraftMutation.mutate(activeDraft?.validation_scope ?? "all_target_regime")}
					>
						{saveAsDistinctDraftMutation.isPending ? "另存中…" : "另存独立草稿身份"}
					</Button>
				</div>
			</header>

			{updateScopeMutation.isError && (
				<p role="alert">范围未保存。{describeApiError(updateScopeMutation.error)} 请重试。</p>
			)}
			{saveAsDistinctDraftMutation.isError && (
				<p role="alert">另存失败。{describeApiError(saveAsDistinctDraftMutation.error)} 请重试。</p>
			)}
			{draftsQuery.isError ? (
				<p role="alert">
					草稿暂时无法读取。{describeApiError(draftsQuery.error)}
					<Button type="button" onClick={() => void draftsQuery.refetch()}>
						重试
					</Button>
				</p>
			) : draftsQuery.isLoading ? (
				<p className="text-(--text-tertiary)">正在读取持久化研究草稿…</p>
			) : selectedStudyId && !activeDraft ? (
				<p role="alert">找不到指定研究草稿，请在列表中重新选择。</p>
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
								const isFocused = selectedMonth === month;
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

					{target && (
						<p className="text-sm text-(--text-secondary)">
							{byTarget && `${target}月在前 · ${months.length} 个月均保留 · `}
							{activeDraft.validation_scope === "failed_only" ? (
								<span data-testid="study-scope-narrowed-note" className="font-medium text-(--status-warn-fg)">
									仅纳入{target}失效月，方向校正后非负的月份保留读数。
								</span>
							) : (
								`验证全部${target}月，正例也计入范围。`
							)}
							{scopeEval &&
								scopeEval.paired_post_filter_month_count < scopeEval.included_count &&
								" 缺少同月对照，无法判断整体改善。"}
						</p>
					)}
					{activeDraft.requires_reevaluation && (
						<p
							data-testid="study-draft-readonly-notice"
							className="rounded-(--radius-3) border border-(--border-default) bg-(--surface-canvas) px-2.5 py-1.5 text-xs text-(--text-secondary)"
						>
							该草稿缺少验证目标或规则依据。原件只读，须重新评估后另存。
						</p>
					)}

					{scopeEval && scopeEval.rows.length > 0 && (
						<div className="space-y-2">
							{/* Upfront summary strip showing up to 3 target/highlighted months */}
							<div data-testid="study-target-months-summary" className="grid grid-cols-1 gap-2 sm:grid-cols-3">
								{upfrontTargetRows.map((row) => (
									<div
										key={row.month}
										data-testid={`study-target-month-${row.month}`}
										className={`rounded-(--radius-3) border px-2.5 py-2 font-data text-xs tabular-nums ${
											selectedMonth === row.month
												? "border-(--brand-accent) bg-(--interaction-selected-bg)"
												: "border-(--border-subtle) bg-(--surface-canvas)"
										}`}
									>
										<div className="flex items-center justify-between gap-1">
											<span className="font-semibold text-(--text-primary)">{row.month}</span>
											<span className="font-sans text-(--text-tertiary)">{toDisplayRegime(row.regime)}</span>
										</div>
										<div className="mt-1 flex items-center justify-between gap-2 text-(--text-secondary)">
											<span>原 {row.raw_ic === null ? "—" : formatSignedIc(row.raw_ic)}</span>
											<span>滤 {row.post_filter_ic === null ? "待对照" : formatSignedIc(row.post_filter_ic)}</span>
										</div>
									</div>
								))}
							</div>

							<details
								ref={timelineDisclosureRef}
								open={monthRows.length <= 6}
								data-testid="study-full-timeline-disclosure"
								className="rounded-(--radius-3) border border-(--border-subtle)"
							>
								<summary className="cursor-pointer select-none bg-(--surface-canvas) px-2.5 py-1.5 text-xs font-medium text-(--text-secondary) hover:text-(--text-primary)">
									展开全部 {monthRows.length} 个月时间轴
								</summary>
								<div className="overflow-x-auto border-t border-(--border-subtle)">
									<table className="w-full table-fixed border-collapse text-xs">
										<thead>
											<tr className="border-b border-(--border-subtle) bg-(--surface-canvas) text-(--text-tertiary)">
												<th className="w-32 px-2.5 py-1.5 text-left font-medium">观察月</th>
												<th className="w-20 px-2 py-1.5 text-left font-medium">环境</th>
												<th className="w-28 px-2 py-1.5 text-right font-medium">原始 Rank IC</th>
												<th className="w-24 px-2 py-1.5 text-right font-medium">过滤后 IC</th>
												<th className="px-2.5 py-1.5 text-left font-medium">纳入状态与口径说明</th>
											</tr>
										</thead>
										<tbody className="divide-y divide-(--border-subtle) font-data tabular-nums">
											{monthRows.map((row) => (
												<tr
													key={row.month}
													ref={row === onlyPair ? pairedRow : undefined}
													tabIndex={row === onlyPair ? -1 : undefined}
													data-testid={`study-scope-row-${row.month}`}
													aria-selected={selectedMonth === row.month}
													data-included={row.included ? "true" : "false"}
													className={`h-8 ${
														selectedMonth === row.month
															? "bg-(--interaction-selected-bg)"
															: row.included
																? "bg-(--surface-panel-base)"
																: "bg-(--surface-canvas) text-(--text-primary)"
													}`}
												>
													<td className="truncate px-2.5 py-1.5 font-medium text-(--text-primary)">
														{row.month}
														{selectedMonth === row.month ? " · 观察" : ""}
													</td>
													<td className="truncate px-2 py-1.5 font-sans">{toDisplayRegime(row.regime)}</td>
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
													<td className="truncate px-2.5 py-1.5 font-sans">
														{row.included ? (
															<span className="text-(--text-secondary)">已纳入验证范围</span>
														) : (
															<span className="rounded-(--radius-2) border border-(--border-default) bg-(--surface-panel-base) px-1.5 py-0.5 text-xs text-(--text-secondary)">
																{row.exclusion_reason || "未纳入，原因待核"}
															</span>
														)}
													</td>
												</tr>
											))}
										</tbody>
									</table>
								</div>
							</details>
						</div>
					)}
				</div>
			)}
		</section>
	);
}
