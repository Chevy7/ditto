import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { lazy, Suspense, useMemo, useState } from "react";
import { listStudyDrafts, type ResearchStudyDraftResponse, researchWorkspaceKeys } from "@/api/research-workspace";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { HistoricalIndependentBanner } from "@/components/domain";
import { Button } from "@/components/ui/button";
import { useQueryClockStore } from "@/features/shell";
import {
	CLASSIC_STRATEGY_V3_RECIPES,
	cloneStrategyV3,
	createStrategyV3,
	listStrategiesV3,
	type StrategyLifecycleStateV3,
	type StrategySpecResponse,
	strategyV3Keys,
	updateStrategyV3,
} from "../api/strategy-v3";
import { STUDY_SCOPE_LABELS } from "./strategy-study-draft-panel";

const LazyStrategyPortfolioWorkspace = lazy(() =>
	import("./strategy-portfolio-workspace").then((module) => ({ default: module.StrategyPortfolioWorkspace })),
);

const STATE_TABS: readonly { readonly value: StrategyLifecycleStateV3 | "all"; readonly label: string }[] = [
	{ value: "all", label: "全部" },
	{ value: "draft", label: "草稿 Draft" },
	{ value: "active", label: "已激活 Active" },
	{ value: "archived", label: "已归档 Archived" },
];

const STATE_BADGE: Readonly<Record<StrategyLifecycleStateV3, { readonly label: string; readonly cls: string }>> = {
	draft: {
		label: "Draft",
		cls: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)",
	},
	active: {
		label: "Active",
		cls: "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)",
	},
	archived: {
		label: "Archived",
		cls: "border-(--color-border-subtle) bg-(--color-surface-1) text-(--color-foreground-secondary)",
	},
};

export function StrategyListV3Page() {
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const [workspaceTab, setWorkspaceTab] = useState<"catalog" | "portfolios">("catalog");
	const [stateFilter, setStateFilter] = useState<StrategyLifecycleStateV3 | "all">("all");
	const [errorMsg, setErrorMsg] = useState<string | null>(null);

	const strategiesQuery = useQuery({
		queryKey: strategyV3Keys.list(stateFilter === "all" ? undefined : stateFilter),
		queryFn: () => listStrategiesV3(stateFilter === "all" ? undefined : stateFilter),
	});

	const studyDraftsQuery = useQuery({
		queryKey: researchWorkspaceKeys.studyDrafts(),
		queryFn: ({ signal }) => listStudyDrafts(undefined, signal),
	});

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
			const recipe = CLASSIC_STRATEGY_V3_RECIPES.find((r) => r.id === recipeId);
			if (!recipe) throw new Error("未知策略配方");
			const suffix = Date.now().toString(36).slice(-5);
			return createStrategyV3(recipe.buildPayload(suffix));
		},
		onSuccess: (created) => {
			setErrorMsg(null);
			void queryClient.invalidateQueries({ queryKey: strategyV3Keys.all });
			void navigate({ to: "/research/strategies/$id", params: { id: created.strategy_id } });
		},
		onError: (err) => {
			setErrorMsg(err instanceof Error ? err.message : String(err));
		},
	});

	const cloneMutation = useMutation({
		mutationFn: (strategyId: string) => cloneStrategyV3(strategyId, {}),
		onSuccess: (cloned) => {
			setErrorMsg(null);
			void queryClient.invalidateQueries({ queryKey: strategyV3Keys.all });
			void navigate({ to: "/research/strategies/$id", params: { id: cloned.strategy_id } });
		},
		onError: (err) => {
			setErrorMsg(err instanceof Error ? err.message : String(err));
		},
	});

	const togglePaperFollowMutation = useMutation({
		mutationFn: (row: StrategySpecResponse) =>
			updateStrategyV3(row.strategy_id, { auto_follow_paper: !row.auto_follow_paper }),
		onSuccess: () => {
			setErrorMsg(null);
			void queryClient.invalidateQueries({ queryKey: strategyV3Keys.all });
		},
		onError: (err) => {
			setErrorMsg(err instanceof Error ? err.message : String(err));
		},
	});

	const rows = strategiesQuery.data ?? [];

	const columns = useMemo<readonly DittoTableColumn<StrategySpecResponse>[]>(
		() => [
			{
				id: "name",
				header: "策略名称 / ID",
				sticky: true,
				alwaysVisible: true,
				sortable: true,
				accessor: (row) => row.name,
				render: (row) => (
					<div className="flex flex-col">
						<Link
							to="/research/strategies/$id"
							params={{ id: row.strategy_id }}
							className="font-medium text-(--color-accent) underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-(--border-focus)"
						>
							{row.name}
						</Link>
						<span className="font-data text-xs text-(--color-foreground-secondary)">
							{row.strategy_id} · v{row.version}
						</span>
					</div>
				),
			},
			{
				id: "state",
				header: "3 态状态",
				alwaysVisible: true,
				sortable: true,
				accessor: (row) => row.state,
				render: (row) => {
					const badge = STATE_BADGE[row.state];
					return (
						<span className={`inline-block rounded-(--radius-sm) border px-2 py-0.5 text-xs font-medium ${badge.cls}`}>
							{badge.label}
						</span>
					);
				},
			},
			{
				id: "universe",
				header: "资产池 & 排雷",
				render: (row) => (
					<span className="text-xs text-(--color-foreground-secondary)">
						{row.universe.asset_class === "etf" ? "ETF" : "A股"} · Top {row.alpha.top_k}
						{row.universe.exclude_recent_unlock_30d ? " · 解禁排雷" : ""}
					</span>
				),
			},
			{
				id: "buffer",
				header: "权重 & Buffer",
				render: (row) => (
					<span className="font-data text-xs text-(--color-foreground-secondary)">
						{row.allocation.allocation_method} · K1={row.allocation.enter_rank} / K2={row.allocation.exit_rank}
					</span>
				),
			},
			{
				id: "paper",
				header: "Paper 自动跟跑",
				render: (row) =>
					row.state === "draft" ? (
						<button
							type="button"
							role="switch"
							aria-checked={row.auto_follow_paper}
							aria-label={`切换 ${row.name} Paper 自动跟跑`}
							disabled={togglePaperFollowMutation.isPending}
							onClick={() => togglePaperFollowMutation.mutate(row)}
							className={`rounded-(--radius-sm) border px-2 py-0.5 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
								row.auto_follow_paper
									? "border-(--chart-combo-paper)/50 bg-(--color-surface-strip) text-(--chart-combo-paper)"
									: "border-(--color-border-subtle) text-(--color-foreground-secondary) hover:text-(--color-foreground)"
							}`}
						>
							{row.auto_follow_paper ? `已开启 (${row.paper_price_mode})` : "未开启 · 点击开启"}
						</button>
					) : (
						<Link
							to="/portfolio/accounts"
							search={{
								tab: "paper",
								account_id: undefined,
								session_id: undefined,
								return_to: undefined,
								review_start: undefined,
								review_end: undefined,
								review_account_id: undefined,
								review_account_kind: undefined,
								review_plan_id: undefined,
							}}
							className={`inline-block rounded-(--radius-sm) border px-1.5 py-0.5 text-xs underline-offset-2 hover:underline ${
								row.auto_follow_paper
									? "border-(--chart-combo-paper)/50 bg-(--color-surface-strip) text-(--chart-combo-paper)"
									: "border-(--color-border-subtle) text-(--color-foreground-secondary)"
							}`}
						>
							{row.auto_follow_paper ? `已开启 (${row.paper_price_mode})` : "未开启"}
						</Link>
					),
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
							className="text-xs font-medium text-(--color-accent) underline-offset-2 hover:underline"
						>
							进入 5 积木 Studio
						</Link>
						<button
							type="button"
							disabled={cloneMutation.isPending}
							onClick={() => cloneMutation.mutate(row.strategy_id)}
							className="text-xs text-(--color-foreground-secondary) underline-offset-2 hover:text-(--color-foreground) hover:underline"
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
		<div data-testid="strategy-list-v3-page" className="grid gap-(--density-gutter) p-(--density-panel-padding)">
			<header className="flex flex-wrap items-center justify-between gap-3 border-b border-(--color-border-subtle) pb-3">
				<div>
					<h1 className="text-lg font-semibold text-(--color-foreground)">策略库 · 统一 5 积木 Strategy Studio</h1>
					<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
						极简 Draft / Active / Archived 3 态治理；点击任意策略直入 5 积木编辑、极速初筛、写实终验与 Paper 自动跟跑。
					</p>
				</div>
				<div className="flex flex-wrap items-center gap-2">
					<div
						role="tablist"
						aria-label="策略工作台视角"
						className="inline-flex overflow-hidden rounded-(--radius-sm) border border-(--color-border-subtle)"
					>
						<button
							type="button"
							role="tab"
							aria-selected={workspaceTab === "catalog"}
							data-testid="strategy-workspace-tab-catalog"
							onClick={() => setWorkspaceTab("catalog")}
							className={`px-3 py-1.5 text-xs font-medium ${
								workspaceTab === "catalog"
									? "bg-(--brand-accent) text-(--brand-accent-fg)"
									: "bg-(--color-surface-1) text-(--color-foreground-secondary)"
							}`}
						>
							单策略目录
						</button>
						<button
							type="button"
							role="tab"
							aria-selected={workspaceTab === "portfolios"}
							data-testid="strategy-workspace-tab-portfolios"
							onClick={() => setWorkspaceTab("portfolios")}
							className={`px-3 py-1.5 text-xs font-medium ${
								workspaceTab === "portfolios"
									? "bg-(--brand-accent) text-(--brand-accent-fg)"
									: "bg-(--color-surface-1) text-(--color-foreground-secondary)"
							}`}
						>
							多策略组合 &amp; 净额轧差
						</button>
					</div>
					{workspaceTab === "catalog" && (
						<div className="inline-flex overflow-hidden rounded-(--radius-sm) border border-(--color-border-subtle)">
							{STATE_TABS.map((tab) => (
								<button
									key={tab.value}
									type="button"
									aria-pressed={stateFilter === tab.value}
									onClick={() => setStateFilter(tab.value)}
									className={`px-3 py-1.5 text-xs font-medium ${
										stateFilter === tab.value
											? "bg-(--color-interaction-active-bg) text-(--color-foreground)"
											: "bg-(--color-surface-1) text-(--color-foreground-secondary)"
									}`}
								>
									{tab.label}
								</button>
							))}
						</div>
					)}
				</div>
			</header>

			<HistoricalIndependentBanner isHistorical={clockMode === "historical"} asOfDate={clockAsOfDate} />

			{workspaceTab === "portfolios" ? (
				<Suspense
					fallback={
						<div className="rounded-(--radius-md) border border-(--color-border-subtle) p-6 text-center text-xs text-(--color-foreground-secondary)">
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
							className="rounded-(--radius-sm) border border-(--risk-critical-fg) bg-(--risk-critical-bg) px-3 py-2 text-xs text-(--risk-critical-fg)"
						>
							操作失败：{errorMsg}
						</div>
					)}

					<section aria-label="内置经典策略配方" className="grid gap-3 md:grid-cols-3">
						{CLASSIC_STRATEGY_V3_RECIPES.map((recipe) => (
							<div
								key={recipe.id}
								data-testid={`strategy-recipe-${recipe.id}`}
								className="flex flex-col justify-between rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
							>
								<div>
									<h2 className="text-sm font-semibold text-(--color-foreground)">{recipe.title}</h2>
									<p className="mt-1 text-xs text-(--color-foreground-secondary)">{recipe.summary}</p>
								</div>
								<div className="mt-3">
									<Button
										size="sm"
										variant="secondary"
										disabled={createRecipeMutation.isPending}
										onClick={() => createRecipeMutation.mutate(recipe.id)}
									>
										一键新建草稿
									</Button>
								</div>
							</div>
						))}
					</section>

					{/* Stage N3C: Persisted Factor Study Drafts grouped by original factor topic (US 22) */}
					{groupedStudyTopics.length > 0 && (
						<section
							aria-label="因子课题研究草稿（按原因子课题聚合）"
							data-testid="strategy-library-study-topics"
							className="space-y-3 rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-3 text-xs"
						>
							<header className="flex flex-wrap items-baseline justify-between gap-2 border-b border-(--border-subtle) pb-2">
								<div>
									<h2 className="text-sm font-semibold text-(--text-primary)">因子课题研究草稿（按原因子课题聚合）</h2>
									<p className="mt-0.5 text-(--text-secondary)">
										同课题存在多份研究草稿时显式标注验证纳入范围、剔除条件与全部观察月书签；亦可在 ⌘K 直接输入月份直达。
									</p>
								</div>
								<span className="font-data text-(--text-tertiary)">
									共 {groupedStudyTopics.length} 课题 · {studyDraftsQuery.data?.drafts.length ?? 0} 份草稿
								</span>
							</header>

							<div className="space-y-2.5">
								{groupedStudyTopics.map(([topicKey, topicDrafts]) => (
									<article
										key={topicKey}
										data-testid={`strategy-library-topic-${topicKey}`}
										className="space-y-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5"
									>
										<div className="flex flex-wrap items-center justify-between gap-2">
											<h3 className="font-data text-sm font-semibold text-(--text-primary)">{topicKey}</h3>
											<span className="text-(--text-tertiary)">{topicDrafts.length} 份研究草稿</span>
										</div>
										<ul className="space-y-2">
											{topicDrafts.map((draft) => {
												const exclusionNote =
													draft.validation_scope === "failed_only_2of3"
														? "剔除正例月（原读数为正不计入均值）"
														: "全量纳入无剔除";
												const primaryStrategyId = rows[0]?.strategy_id;
												return (
													<li
														key={draft.study_id}
														data-testid={`strategy-library-draft-${draft.study_id}`}
														className="space-y-1.5 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) p-2"
													>
														<div className="flex flex-wrap items-center justify-between gap-2">
															<div className="flex flex-wrap items-center gap-2">
																<span className="font-data font-semibold text-(--text-primary)">{draft.study_id}</span>
																<span className="rounded-(--radius-2) border border-(--brand-accent) bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs font-medium text-(--brand-accent)">
																	{draft.scope_evaluation?.scope_ratio_label ??
																		STUDY_SCOPE_LABELS[draft.validation_scope]}
																</span>
																<span className="text-(--text-secondary)">剔除条件：{exclusionNote}</span>
																{draft.ablated_months.length > 0 && (
																	<span className="font-data text-(--status-warn-fg)">
																		Top-2 消融：{draft.ablated_months.join("、")}
																	</span>
																)}
															</div>
															{primaryStrategyId && (
																<Link
																	to="/research/strategies/$id"
																	params={{ id: primaryStrategyId }}
																	search={{ studyId: draft.study_id, month: draft.active_month ?? undefined }}
																	className="font-medium text-(--brand-accent) hover:underline"
																>
																	在 Studio 续研 →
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
																	className={`rounded-(--radius-2) border px-1.5 py-0.5 font-data text-xs tabular-nums hover:underline ${
																		draft.active_month === month
																			? "border-(--brand-accent) bg-(--brand-accent-subtle) font-semibold text-(--brand-accent)"
																			: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary)"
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

					<section aria-label="策略目录">
						{strategiesQuery.isLoading ? (
							<div className="rounded-(--radius-md) border border-(--color-border-subtle) p-6 text-center text-xs text-(--color-foreground-secondary)">
								正在加载 5 积木策略库…
							</div>
						) : strategiesQuery.isError ? (
							<div
								role="alert"
								className="rounded-(--radius-md) border border-(--risk-critical-fg) p-4 text-xs text-(--risk-critical-fg)"
							>
								加载策略列表失败：{String(strategiesQuery.error)}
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
								emptyMessage="当前状态下暂无 5 积木策略；可点击上方经典配方或从选股器 v2 一键转为策略草稿。"
							/>
						)}
					</section>
				</>
			)}
		</div>
	);
}
