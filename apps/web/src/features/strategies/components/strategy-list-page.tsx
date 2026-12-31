import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { lazy, Suspense, useMemo, useState } from "react";
import { readFailure } from "@/api/operation-result";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { HistoricalIndependentBanner } from "@/components/domain";
import { Button } from "@/components/ui/button";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { stepSelect } from "@/components/ui/select-navigation";
import {
	type ResearchStudyDraftResponse,
	STUDY_SCOPE_LABELS,
	studyContext,
	studyQuestion,
	studyTopic,
} from "@/entities/query-clock";
import { useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { ActionDiagnostic } from "@/lib/error-boundary";
import {
	CLASSIC_STRATEGY_RECIPES,
	cloneStrategy,
	createStrategy,
	draftRevision,
	type StrategyLifecycleState,
	type StrategySpecResponse,
	strategyKeys,
	updateStrategy,
} from "../api/strategy";
import { paperFollowView, STRATEGY_STATE_NAMES } from "../model/strategy-identity";
import { draftWriteMessage } from "../model/studio-draft";
import { strategiesListQueryOptions, studyDraftsQueryOptions } from "../queries/strategy-queries";

const LazyStrategyPortfolioWorkspace = lazy(() =>
	import("./strategy-portfolio-workspace").then((module) => ({ default: module.StrategyPortfolioWorkspace })),
);

const STATE_TABS = [
	{ value: "all", label: "全部" },
	{ value: "draft", label: STRATEGY_STATE_NAMES.draft },
	{ value: "active", label: STRATEGY_STATE_NAMES.active },
	{ value: "archived", label: STRATEGY_STATE_NAMES.archived },
] as const;

const STATE_BADGE: Readonly<Record<StrategyLifecycleState, { readonly label: string; readonly cls: string }>> = {
	draft: {
		label: STRATEGY_STATE_NAMES.draft,
		cls: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary)",
	},
	active: {
		label: STRATEGY_STATE_NAMES.active,
		cls: "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)",
	},
	archived: {
		label: STRATEGY_STATE_NAMES.archived,
		cls: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-tertiary)",
	},
};

export function StrategyListPage() {
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const [workspaceTab, setWorkspaceTab] = useState<"catalog" | "portfolios">("catalog");
	const [stateFilter, setStateFilter] = useState<StrategyLifecycleState | "all">("all");
	const [errorMsg, setErrorMsg] = useState<string | null>(null);

	const strategiesQuery = useQuery(strategiesListQueryOptions(stateFilter === "all" ? undefined : stateFilter));
	const studyDraftsQuery = useQuery(studyDraftsQueryOptions());

	const groupedStudyTopics = useMemo(() => {
		const byTopic = new Map<string, ResearchStudyDraftResponse[]>();
		for (const draft of studyDraftsQuery.data?.drafts ?? []) {
			const list = byTopic.get(draft.preset_key) ?? [];
			list.push(draft);
			byTopic.set(draft.preset_key, list);
		}
		return [...byTopic.entries()];
	}, [studyDraftsQuery.data?.drafts]);

	const createRecipeMutation = useMutation({
		mutationFn: async (recipeId: string) => {
			const recipe = CLASSIC_STRATEGY_RECIPES.find((r) => r.id === recipeId);
			if (!recipe) throw new Error("未知策略配方");
			const suffix = Date.now().toString(36).slice(-5);
			return createStrategy(recipe.buildPayload(suffix));
		},
		onSuccess: (created) => {
			setErrorMsg(null);
			void queryClient.invalidateQueries({ queryKey: strategyKeys.all });
			void navigate({ to: "/research/strategies/$id", params: { id: created.strategy_id } });
		},
		onError: (err) => setErrorMsg(describeApiError(err)),
	});

	const cloneMutation = useMutation({
		mutationFn: (strategyId: string) => cloneStrategy(strategyId, {}),
		onSuccess: (cloned) => {
			setErrorMsg(null);
			void queryClient.invalidateQueries({ queryKey: strategyKeys.all });
			void navigate({ to: "/research/strategies/$id", params: { id: cloned.strategy_id } });
		},
		onError: (err) => setErrorMsg(describeApiError(err)),
	});

	const togglePaperFollowMutation = useMutation({
		mutationFn: (row: StrategySpecResponse) =>
			updateStrategy(row.strategy_id, { ...draftRevision(row), auto_follow_paper: !row.auto_follow_paper }),
		onSuccess: () => {
			setErrorMsg(null);
			void queryClient.invalidateQueries({ queryKey: strategyKeys.all });
		},
		onError: (err) => {
			void queryClient.invalidateQueries({ queryKey: strategyKeys.all });
			setErrorMsg(draftWriteMessage(err));
		},
	});

	const rows = strategiesQuery.data ?? [];
	const firstStrategy = strategiesQuery.isSuccess && stateFilter === "all" && rows.length === 0;
	const [workspaceStrategyId, setWorkspaceStrategyId] = useState("");
	const selectedStrategy = rows.find((row) => row.strategy_id === workspaceStrategyId);

	const columns = useMemo<readonly DittoTableColumn<StrategySpecResponse>[]>(
		() => [
			{
				id: "name",
				header: "策略与版本",
				sticky: true,
				alwaysVisible: true,
				sortable: true,
				accessor: (row) => row.name,
				render: (row) => (
					<div className="flex flex-col">
						<Link
							to="/research/strategies/$id"
							params={{ id: row.strategy_id }}
							className="font-medium text-(--brand-accent) underline-offset-2 hover:underline"
						>
							{row.name}
						</Link>
						<span className="font-data text-xs text-(--text-tertiary)">
							v{row.version} · 前 {row.alpha.top_k} 名
						</span>
					</div>
				),
			},
			{
				id: "state",
				header: "状态",
				alwaysVisible: true,
				sortable: true,
				accessor: (row) => row.state,
				render: (row) => {
					const badge = STATE_BADGE[row.state];
					return (
						<span
							className={`inline-block rounded-(--radius-xs) border px-1.5 py-0.5 text-xs font-medium ${badge.cls}`}
						>
							{badge.label}
						</span>
					);
				},
			},
			{
				id: "universe",
				header: "资产池 & 排雷",
				render: (row) => (
					<span className="text-xs text-(--text-secondary)">
						{row.universe.asset_class === "etf" ? "ETF" : "A股"}
						{row.universe.exclude_recent_unlock_30d ? " · 解禁排雷" : ""}
					</span>
				),
			},
			{
				id: "buffer",
				header: "权重 & Buffer",
				render: (row) => (
					<span className="font-data text-xs text-(--text-secondary)">
						{row.allocation.allocation_method === "equal_weight"
							? "等权分配"
							: row.allocation.allocation_method === "inverse_vol"
								? "逆波动率"
								: row.allocation.allocation_method === "risk_parity" ||
										row.allocation.allocation_method === "cvxpy_risk_parity"
									? "风险平价"
									: row.allocation.allocation_method === "score_weight"
										? "打分加权"
										: "优化分配"}{" "}
						· K1={row.allocation.enter_rank} / K2={row.allocation.exit_rank}
					</span>
				),
			},
			{
				id: "paper",
				header: "Paper 自动跟跑",
				render: (row) => {
					const { binding, label } = paperFollowView(row);
					if (row.state === "draft")
						return (
							<button
								type="button"
								role="switch"
								aria-checked={row.auto_follow_paper}
								aria-label={`切换 ${row.name} Paper 自动跟跑`}
								disabled={togglePaperFollowMutation.isPending}
								onClick={() => togglePaperFollowMutation.mutate(row)}
								className={`rounded-(--radius-xs) border px-2 py-0.5 text-xs transition-colors ${
									row.auto_follow_paper
										? "border-(--chart-combo-paper)/50 bg-(--surface-canvas) text-(--chart-combo-paper)"
										: "border-(--border-subtle) text-(--text-secondary) hover:text-(--text-primary)"
								}`}
							>
								{label}
							</button>
						);
					if (!binding) return <span>{label}</span>;
					return (
						<Link
							to="/portfolio/accounts"
							search={{
								tab: "paper",
								account_id: binding.accountId,
								session_id: undefined,
								return_to: undefined,
								review_start: undefined,
								review_end: undefined,
								review_account_id: undefined,
								review_account_kind: undefined,
								review_plan_id: undefined,
							}}
							className={`inline-block rounded-(--radius-xs) border px-1.5 py-0.5 text-xs underline-offset-2 hover:underline ${
								binding.autoFollow
									? "border-(--chart-combo-paper)/50 bg-(--surface-canvas) text-(--chart-combo-paper)"
									: "border-(--border-subtle) text-(--text-secondary)"
							}`}
						>
							{label}
						</Link>
					);
				},
			},
			{
				id: "actions",
				header: "操作",
				alwaysVisible: true,
				render: (row) => (
					<div className="flex items-center gap-2">
						<Link
							to="/research/strategies/$id"
							params={{ id: row.strategy_id }}
							className="text-xs font-medium text-(--brand-accent) underline-offset-2 hover:underline"
						>
							进入 5 积木 Studio
						</Link>
						<button
							type="button"
							disabled={cloneMutation.isPending}
							onClick={() => cloneMutation.mutate(row.strategy_id)}
							className="text-xs text-(--text-secondary) underline-offset-2 hover:text-(--text-primary) hover:underline"
						>
							克隆
						</button>
					</div>
				),
			},
		],
		[cloneMutation, togglePaperFollowMutation],
	);

	return (
		<div data-testid="strategy-list-v3-page" className="flex h-full min-h-0 flex-col bg-(--surface-panel-base)">
			<header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-(--border-subtle) px-4 py-2.5">
				<div>
					<h1 className="ditto-page-title font-semibold text-(--text-primary)">策略库 · 5 积木 Strategy Studio</h1>
					<p className="mt-0.5 text-xs text-(--text-secondary)">
						Draft / Active / Archived 3 态治理；点击任意策略直入 5 积木编辑、双速回测与 Paper 自动跟跑。
					</p>
				</div>
				<div className="flex flex-wrap items-center gap-2">
					<SegmentedControl
						ariaLabel="策略工作台视角"
						value={workspaceTab}
						onValueChange={(next) => setWorkspaceTab(next as "catalog" | "portfolios")}
						options={[
							{ value: "catalog", label: "单策略目录", testId: "strategy-workspace-tab-catalog" },
							{ value: "portfolios", label: "多策略组合 & 净额轧差", testId: "strategy-workspace-tab-portfolios" },
						]}
					/>
					{workspaceTab === "catalog" && (
						<SegmentedControl
							ariaLabel="按策略状态筛选"
							value={stateFilter}
							onValueChange={(next) => setStateFilter(next as StrategyLifecycleState | "all")}
							options={STATE_TABS}
						/>
					)}
				</div>
			</header>

			<div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-(--density-panel-padding)">
				<HistoricalIndependentBanner isHistorical={clockMode === "historical"} asOfDate={clockAsOfDate} />

				{workspaceTab === "portfolios" ? (
					<Suspense
						fallback={
							<div className="py-8 text-center text-xs text-(--text-secondary)">
								正在加载多策略组合与净额轧差工作台…
							</div>
						}
					>
						<LazyStrategyPortfolioWorkspace />
					</Suspense>
				) : (
					<>
						{errorMsg && (
							<div
								role="alert"
								className="border-l-2 border-(--status-danger-fg) pl-3 py-1.5 text-xs text-(--status-danger-fg)"
							>
								{errorMsg}
							</div>
						)}

						<details
							open={firstStrategy}
							data-testid="strategy-recipes-disclosure"
							className="border-y border-(--border-subtle)"
						>
							<summary className="cursor-pointer list-none py-2 text-xs font-medium text-(--text-secondary) select-none hover:text-(--text-primary)">
								{firstStrategy ? "入门经典策略配方" : `新建参考：经典策略配方 (${CLASSIC_STRATEGY_RECIPES.length})`}
							</summary>
							<section
								aria-label="内置经典策略配方"
								className="grid divide-y divide-(--border-subtle) border-t border-(--border-subtle) md:grid-cols-3 md:divide-x md:divide-y-0"
							>
								{CLASSIC_STRATEGY_RECIPES.map((recipe) => (
									<div
										key={recipe.id}
										data-testid={`strategy-recipe-${recipe.id}`}
										className="flex flex-col justify-between gap-2.5 px-3 py-3 first:md:pl-0 last:md:pr-0"
									>
										<div>
											<h2 className="text-sm font-semibold text-(--text-primary)">{recipe.title}</h2>
											<p className="mt-1 text-xs text-(--text-secondary)">{recipe.summary}</p>
										</div>
										<div>
											<Button
												size="xs"
												variant="outline"
												disabled={createRecipeMutation.isPending}
												onClick={() => createRecipeMutation.mutate(recipe.id)}
											>
												一键新建草稿
											</Button>
										</div>
									</div>
								))}
							</section>
						</details>

						{groupedStudyTopics.length > 0 && (
							<section
								aria-label="按课题继续研究"
								data-testid="strategy-library-study-topics"
								className="space-y-2.5 border-b border-(--border-subtle) pb-3 text-xs"
							>
								<header className="flex flex-wrap items-baseline justify-between gap-2">
									<div>
										<div className="flex flex-wrap items-center gap-2">
											<h2 className="text-sm font-semibold text-(--text-primary)">按课题继续研究</h2>
											<span className="rounded-(--radius-2) border border-dashed border-(--border-default) bg-(--surface-canvas) px-1.5 py-0.5 text-xs text-(--text-secondary)">
												未绑定研究
											</span>
										</div>
										<p className="mt-0.5 text-(--text-secondary)">
											<label>
												续研策略{" "}
												<select
													className="h-7 max-w-full rounded-(--radius-2) border border-(--border-default) bg-(--surface-canvas) px-2"
													value={selectedStrategy?.strategy_id ?? ""}
													onChange={(event) => setWorkspaceStrategyId(event.currentTarget.value)}
													onKeyDown={(event) => stepSelect(event, setWorkspaceStrategyId)}
												>
													<option value="">↑↓ 选择工作室 · 也可从月份回看</option>
													{rows.map((row) => (
														<option key={row.strategy_id} value={row.strategy_id}>
															{row.name} v{row.version} · 前 {row.alpha.top_k} 名 · 进 {row.allocation.enter_rank} 退{" "}
															{row.allocation.exit_rank}
														</option>
													))}
												</select>
											</label>
										</p>
									</div>
									<span className="font-data text-(--text-tertiary)">
										共 {groupedStudyTopics.length} 课题 · {studyDraftsQuery.data?.drafts.length ?? 0} 份草稿
									</span>
								</header>

								<div className="divide-y divide-(--border-subtle) border-t border-(--border-subtle)">
									{groupedStudyTopics.map(([topicKey, topicDrafts]) => (
										<article
											key={topicKey}
											data-testid={`strategy-library-topic-${topicKey}`}
											className="space-y-2 py-2.5"
										>
											<div className="flex flex-wrap items-center justify-between gap-2">
												<h3 className="font-data text-sm font-semibold text-(--text-primary)">
													{studyTopic(topicKey)}
												</h3>
												<span className="text-(--text-tertiary)">{topicDrafts.length} 份研究草稿</span>
											</div>
											<ul className="space-y-1.5 border-l border-(--border-subtle) pl-3">
												{topicDrafts.map((draft) => {
													const manual = draft.origin_snapshot["validation_excluded_months"];
													const exclusionNote = draft.requires_reevaluation
														? "旧规则草稿 · 只读待重评"
														: [
																draft.validation_scope === "failed_only"
																	? "仅纳入方向校正后失效月（正例与零值不计入均值）"
																	: STUDY_SCOPE_LABELS[draft.validation_scope],
																Array.isArray(manual) && manual.length ? `手动排除 ${manual.join("、")}` : null,
															]
																.filter(Boolean)
																.join(" · ");

													return (
														<li
															key={draft.study_id}
															data-testid={`strategy-library-draft-${draft.study_id}`}
															className="space-y-1 py-1"
														>
															<div className="flex flex-wrap items-center justify-between gap-2">
																<div className="flex flex-wrap items-center gap-2">
																	<span className="font-data font-semibold text-(--text-primary)">
																		{studyQuestion(draft)} {studyContext(draft)}
																	</span>
																	<span className="rounded-(--radius-xs) bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs font-medium text-(--brand-accent)">
																		{draft.scope_evaluation?.scope_ratio_label ??
																			STUDY_SCOPE_LABELS[draft.validation_scope]}
																	</span>
																	<span className="text-(--text-secondary)">{exclusionNote}</span>
																	<details className="max-w-full break-all text-(--text-secondary)">
																		<summary className="cursor-pointer">来源与编号</summary>
																		{draft.formula} · {draft.start_date} 至 {draft.end_date} · {draft.preset_key} ·{" "}
																		<code>{draft.study_id}</code>
																	</details>
																	{draft.ablated_months.length > 0 && (
																		<span className="font-data text-(--status-warn-fg)">
																			Top-2 消融：{draft.ablated_months.join("、")}
																		</span>
																	)}
																</div>
																{selectedStrategy && (
																	<Link
																		to="/research/strategies/$id"
																		params={{ id: selectedStrategy.strategy_id }}
																		search={{ studyId: draft.study_id, month: draft.active_month ?? undefined }}
																		className="inline-flex items-center gap-1 font-medium text-(--brand-accent) hover:underline"
																	>
																		在 {selectedStrategy.name} v{selectedStrategy.version} 续研
																		<DittoIcon name="arrow-right" size={12} />
																	</Link>
																)}
															</div>

															<div className="flex flex-wrap items-center gap-1.5">
																<span className="text-(--text-tertiary)">观察月书签：</span>
																{draft.observation_months.map((month) => (
																	<Link
																		key={month}
																		to="/research/factors"
																		search={{ month, studyId: draft.study_id }}
																		data-testid={`study-bookmark-${draft.study_id}-${month}`}
																		className={`rounded-(--radius-xs) border px-1.5 py-0.5 font-data text-xs tabular-nums hover:underline ${
																			draft.active_month === month
																				? "border-(--brand-accent) bg-(--brand-accent-subtle) font-semibold text-(--brand-accent)"
																				: "border-(--border-subtle) text-(--text-secondary)"
																		}`}
																	>
																		{month}
																	</Link>
																))}
															</div>
														</li>
													);
												})}
											</ul>
										</article>
									))}
								</div>
							</section>
						)}

						<section aria-label="策略目录" className="space-y-2">
							<header className="flex flex-wrap items-center gap-2">
								<h2 className="text-sm font-semibold text-(--text-primary)">策略版本目录</h2>
								<span className="rounded-(--radius-2) border border-(--model-stable-fg)/40 bg-(--model-stable-bg) px-1.5 py-0.5 text-xs text-(--model-stable-fg)">
									已绑定 / 已激活版本
								</span>
							</header>
							{strategiesQuery.isLoading ? (
								<div className="py-6 text-center text-xs text-(--text-secondary)">正在加载 5 积木策略库…</div>
							) : strategiesQuery.isError ? (
								<div
									role="alert"
									className="border-l-2 border-(--status-danger-fg) pl-3 py-2 text-xs text-(--status-danger-fg)"
								>
									策略目录{readFailure(strategiesQuery.error)}{" "}
									<Button
										size="xs"
										variant="outline"
										disabled={strategiesQuery.isFetching}
										onClick={() => void strategiesQuery.refetch()}
									>
										重试策略目录
									</Button>{" "}
									<ActionDiagnostic operation="strategy" error={strategiesQuery.error} />
								</div>
							) : (
								<DittoTable
									tableId="strategy-v3-catalog"
									caption="策略目录"
									tableAriaLabel="策略目录"
									rows={rows}
									columns={columns}
									getRowKey={(row) => row.strategy_id}
									showPresetBar={false}
									enableGlobalKeys
									emptyMessage="当前状态下暂无 5 积木策略；可点击上方经典配方或从选股器一键转为策略草稿。"
								/>
							)}
						</section>
					</>
				)}
			</div>
		</div>
	);
}
