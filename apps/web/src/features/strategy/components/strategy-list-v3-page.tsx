import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useMemo, useState } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { Button } from "@/components/ui/button";
import {
	CLASSIC_STRATEGY_V3_RECIPES,
	cloneStrategyV3,
	createStrategyV3,
	listStrategiesV3,
	type StrategyLifecycleStateV3,
	type StrategyV3Response,
	strategyV3Keys,
	updateStrategyV3,
} from "../api/strategy-v3";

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
	const [stateFilter, setStateFilter] = useState<StrategyLifecycleStateV3 | "all">("all");
	const [errorMsg, setErrorMsg] = useState<string | null>(null);

	const strategiesQuery = useQuery({
		queryKey: strategyV3Keys.list(stateFilter === "all" ? undefined : stateFilter),
		queryFn: () => listStrategiesV3(stateFilter === "all" ? undefined : stateFilter),
	});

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
		mutationFn: (row: StrategyV3Response) =>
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

	const columns = useMemo<readonly DittoTableColumn<StrategyV3Response>[]>(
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
			</header>

			{errorMsg && (
				<div
					role="alert"
					className="rounded-(--radius-sm) border border-(--risk-critical-fg) bg-(--risk-critical-bg) px-3 py-2 text-xs text-(--risk-critical-fg)"
				>
					操作失败：{errorMsg}
				</div>
			)}

			<section aria-label="经典配方冷启动模板" className="grid gap-3 md:grid-cols-3">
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
		</div>
	);
}
