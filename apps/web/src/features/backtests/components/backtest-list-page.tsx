import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useRouter } from "@tanstack/react-router";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { readFailure } from "@/api/operation-result";
import { StageProgressBar } from "@/components/data";
import { PageActionBar } from "@/components/domain/page-action-overlay";
import { WorkspaceSplitLayout } from "@/components/layout/workspace-split-layout";
import { Button } from "@/components/ui/button";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { IdentityText } from "@/components/ui/identity-text";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { ActionDiagnostic } from "@/lib/error-boundary";
import { shanghaiTodayIso } from "@/lib/format-market";
import { dateYearsBefore, isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { buildBacktestCompareHref, MAX_COMPARE_RUNS } from "@/lib/recent-research";
import { readScopedSessionDraft, writeScopedSessionDraft } from "@/lib/scoped-session-draft";
import { deleteBacktestRun } from "../api/backtests";
import { type FastScreenResult, runFastScreen } from "../api/dual-speed";
import { useBacktestRuns } from "../hooks";
import { useInlineComparison, useReportClock, useReportComparison } from "../hooks/use-report-comparison";
import { backtestStatusLabel } from "../lib/run-display";
import {
	backtestClassicRecipesQueryOptions,
	backtestRunDetailQueryOptions,
	backtestRunStatusCountsQueryOptions,
} from "../queries/backtest-queries";
import { comparisonLifetime, useBacktestComparison } from "../stores/backtest-comparison-store";
import { type BacktestRun, isBacktestInProgress } from "../types";
import { BacktestFastScreenResult } from "./backtest-fast-screen-result";
import { BacktestInlineCompare } from "./backtest-inline-compare";
import { BacktestLauncherDrawer } from "./backtest-launcher-drawer";
import { BacktestCompareOverlay } from "./backtest-overlays";
import { BacktestRunInspector } from "./backtest-run-inspector";
import { BacktestRunsTable } from "./backtest-runs-table";

const compareAction = [{ id: "compare", label: "回测对比" }] as const;

export interface BacktestListPageProps {
	readonly createForm?: ReactNode;
	readonly initialStatus?: "all" | "active" | undefined;
	readonly initialCompareRuns?: readonly string[] | undefined;
	readonly initialPinnedDate?: string | null | undefined;
	readonly onCompareSearchChange?:
		| ((next: { readonly runs: readonly string[]; readonly pinnedDate: string | null }) => void)
		| undefined;
}

export function BacktestListPage(props: BacktestListPageProps) {
	const clock = useReportClock();
	return <BacktestDirectory key={clock ?? "live"} {...props} clock={clock} />;
}

function BacktestDirectory({
	clock,
	createForm,
	initialStatus = "all",
	initialCompareRuns,
	initialPinnedDate = null,
	onCompareSearchChange,
}: BacktestListPageProps & { readonly clock: string | null }) {
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const queryClient = useQueryClient();
	const effectiveAsOf =
		clockMode === "historical" && clockAsOfDate && isValidIsoCalendarDate(clockAsOfDate) ? clockAsOfDate : null;

	const router = useRouter({ warn: false });
	const backtestListScope = useMemo(
		() => ({
			task: "backtest-list-view",
			accountId: "global",
			objectId: "backtests",
			clockKey: clock ?? "live:live",
			version: 1,
		}),
		[clock],
	);
	const PAGE_SIZE = 20;
	const [saved] = useState(
		() =>
			readScopedSessionDraft<{ search?: unknown; selectedRunId?: unknown; status?: unknown; pageOffset?: unknown }>(
				backtestListScope,
			).draft?.payload,
	);
	const [search, setSearch] = useState(typeof saved?.search === "string" ? saved.search : "");
	const [status, setStatus] = useState(
		initialStatus === "active"
			? "active"
			: typeof saved?.status === "string" &&
					["all", "active", "completed", "failed", "cancelled", "running", "pending"].includes(saved.status)
				? saved.status
				: "all",
	);
	const [pageOffset, setPageOffset] = useState(
		typeof saved?.pageOffset === "number" &&
			Number.isSafeInteger(saved.pageOffset) &&
			saved.pageOffset >= 0 &&
			saved.pageOffset % PAGE_SIZE === 0 &&
			(initialStatus !== "active" || saved.status === "active")
			? saved.pageOffset
			: 0,
	);
	const serverStatus = status !== "all" ? status : undefined;
	const query = useBacktestRuns({
		search: search.trim() || undefined,
		status: serverStatus,
		limit: PAGE_SIZE,
		offset: pageOffset,
	});
	const recipesQuery = useQuery(backtestClassicRecipesQueryOptions());
	const runs = query.data ?? [];
	const statusCountsQuery = useQuery(backtestRunStatusCountsQueryOptions({ search: search.trim() || undefined }));
	const [selectedRunId, setSelectedRunId] = useState<string | null>(
		typeof saved?.selectedRunId === "string" ? saved.selectedRunId : null,
	);
	useEffect(() => {
		writeScopedSessionDraft(backtestListScope, { search, selectedRunId, status, pageOffset }, "回测列表筛选与选中项");
	}, [backtestListScope, search, selectedRunId, status, pageOffset]);
	const [compareOpen, setCompareOpen] = useState(false);
	const [createOpen, setCreateOpen] = useState(false);
	const [trackMode, setTrackMode] = useState<"track1" | "track2">("track1");

	const [fastExpression, setFastExpression] = useState("ts_slope(etf.close, 20) * ts_r2(etf.close, 20)");
	const [fastFamily, setFastFamily] = useState("etf-slope-r2");
	const [fastAssetClass, setFastAssetClass] = useState<"stock" | "etf">("etf");
	const [fastRebalanceFreq, setFastRebalanceFreq] = useState<"daily" | "weekly" | "monthly">("weekly");
	const [fastPriceMode, setFastPriceMode] = useState<"next_open" | "next_vwap" | "close">("next_open");
	const [fastTopK, setFastTopK] = useState(3);
	const [fastImpactY, setFastImpactY] = useState(0.25);
	const [fastMaxAdv, setFastMaxAdv] = useState(0.05);
	const [fastStartDate, setFastStartDate] = useState("2021-01-01");
	const [fastEndDate, setFastEndDate] = useState(effectiveAsOf ?? shanghaiTodayIso());
	const [fastResult, setFastResult] = useState<FastScreenResult | null>(null);
	const [fastError, setFastError] = useState<string | null>(null);
	const [deleteError, setDeleteError] = useState<string | null>(null);
	const fastAbortRef = useRef<AbortController | null>(null);

	const { runIds: compareIds, pair, pinnedDate, selectPair, error: compareError, setIncluded } = useReportComparison();
	const missingPair = pair?.some((id) => !compareIds.includes(id));
	const comparisonOrder =
		pair && !missingPair ? [...pair, ...compareIds.filter((id) => !pair.includes(id))] : compareIds;
	const hydratedUrlRunsRef = useRef(false);

	useEffect(() => {
		if (clock || hydratedUrlRunsRef.current || !initialCompareRuns || initialCompareRuns.length === 0) return;
		hydratedUrlRunsRef.current = true;
		for (const id of initialCompareRuns.slice(0, MAX_COMPARE_RUNS)) {
			if (!setIncluded(id, true)) return;
		}
		const [baseline, variant] = initialCompareRuns;
		if (!compareIds.length && baseline && variant && initialPinnedDate)
			selectPair(baseline, variant, initialPinnedDate);
	}, [clock, compareIds.length, initialCompareRuns, initialPinnedDate, selectPair, setIncluded]);

	useEffect(() => {
		if (!effectiveAsOf) return;
		if (fastEndDate > effectiveAsOf) setFastEndDate(effectiveAsOf);
		if (fastStartDate > effectiveAsOf) setFastStartDate(dateYearsBefore(effectiveAsOf, 1));
	}, [effectiveAsOf, fastEndDate, fastStartDate]);

	useEffect(() => () => fastAbortRef.current?.abort(), []);

	const fastScreenMutation = useMutation({
		mutationFn: async (override?: {
			readonly expression?: string;
			readonly strategyFamily?: string;
			readonly assetClass?: "stock" | "etf";
			readonly rebalanceFreq?: "daily" | "weekly" | "monthly";
			readonly priceMode?: "next_open" | "next_vwap" | "close";
			readonly topK?: number;
			readonly impactY?: number;
			readonly maxAdvParticipation?: number;
		}) => {
			fastAbortRef.current?.abort();
			const controller = new AbortController();
			fastAbortRef.current = controller;
			setFastError(null);
			const clampedEnd = effectiveAsOf && fastEndDate > effectiveAsOf ? effectiveAsOf : fastEndDate;
			const clampedStart =
				fastStartDate > clampedEnd
					? isValidIsoCalendarDate(clampedEnd)
						? dateYearsBefore(clampedEnd, 1)
						: clampedEnd
					: fastStartDate;
			const data = await runFastScreen(
				{
					expression: (override?.expression ?? fastExpression).trim(),
					strategyFamily: override?.strategyFamily ?? fastFamily,
					assetClass: override?.assetClass ?? fastAssetClass,
					rebalanceFreq: override?.rebalanceFreq ?? fastRebalanceFreq,
					priceMode: override?.priceMode ?? fastPriceMode,
					topK: override?.topK ?? fastTopK,
					impactY: override?.impactY ?? fastImpactY,
					maxAdvParticipation: override?.maxAdvParticipation ?? fastMaxAdv,
					startDate: clampedStart,
					endDate: clampedEnd,
					asOfDate: effectiveAsOf,
				},
				controller.signal,
			);
			return { controller, data };
		},
		onSuccess: ({ controller, data }) => {
			if (fastAbortRef.current !== controller) return;
			setFastResult(data);
		},
		onError: (err) => {
			if (err instanceof DOMException && err.name === "AbortError") return;
			setFastError(describeApiError(err));
		},
	});

	const filtered = useMemo(() => {
		return runs.filter(
			(run) => status === "all" || run.status === status || (status === "active" && isBacktestInProgress(run.status)),
		);
	}, [runs, status]);

	const selected = filtered.find((run) => run.runId === selectedRunId) ?? filtered[0] ?? null;
	// Preserve the saved pair even if the page was restored in the middle of the catalog.
	const pageRuns = new Map(runs.map((run) => [run.runId, run]));
	const offPage = useQueries({
		queries: compareIds.filter((id) => !pageRuns.has(id)).map((id) => backtestRunDetailQueryOptions(id)),
	});
	for (const item of offPage) if (item.data && !item.isError) pageRuns.set(item.data.runId, item.data);
	const compareRuns: BacktestRun[] = [];
	for (const id of comparisonOrder) {
		const run = pageRuns.get(id);
		if (!run) break;
		compareRuns.push(run);
	}
	const result = useInlineComparison(missingPair ? [] : compareRuns);
	const caliber =
		pair && missingPair
			? {
					state: "blocked" as const,
					notice: (
						<>
							指定对照 <IdentityText value={pair[0]} /> → <IdentityText value={pair[1]} />{" "}
							尚不可用，请在回测对比中重新选择。
							{compareRuns.length >= 2 && (
								<Button
									type="button"
									size="xs"
									variant="outline"
									className="ml-2"
									onClick={() => {
										const [nextBase, nextVar] = compareRuns;
										if (nextBase && nextVar) selectPair(nextBase.runId, nextVar.runId, pinnedDate);
									}}
								>
									改用当前已选对比
								</Button>
							)}
						</>
					),
				}
			: result;
	const catalogCounts = statusCountsQuery.isSuccess ? statusCountsQuery.data : undefined;
	const catalogTotal = catalogCounts ? Object.values(catalogCounts).reduce((total, n) => total + n, 0) : null;
	const completedCount = catalogCounts ? (catalogCounts["completed"] ?? 0) : null;
	const activeCount = catalogCounts ? (catalogCounts["pending"] ?? 0) + (catalogCounts["running"] ?? 0) : null;
	const filteredCatalogCount = !catalogCounts
		? null
		: status === "all"
			? catalogTotal
			: status === "active"
				? activeCount
				: (catalogCounts[status] ?? 0);
	useEffect(() => {
		if (
			filteredCatalogCount !== null &&
			!statusCountsQuery.isFetching &&
			pageOffset > 0 &&
			pageOffset >= filteredCatalogCount
		) {
			setPageOffset(Math.max(0, Math.floor((filteredCatalogCount - 1) / PAGE_SIZE) * PAGE_SIZE));
		}
	}, [statusCountsQuery.isFetching, filteredCatalogCount, pageOffset]);
	const statuses = useMemo(
		() => [...new Set([...(catalogCounts ? Object.keys(catalogCounts) : []), ...runs.map((r) => r.status)])].sort(),
		[catalogCounts, runs],
	);
	const compareAtCapacity = compareIds.length >= MAX_COMPARE_RUNS;

	const [firstCompareId, secondCompareId] = comparisonOrder;
	const syncLiveSearch = useCallback(() => {
		if (clock || !onCompareSearchChange) return;
		const { runIds, pinnedDate } = useBacktestComparison.getState();
		onCompareSearchChange({ runs: runIds, pinnedDate });
	}, [clock, onCompareSearchChange]);
	const handleToggleCompare = useCallback(
		(runId: string, checked: boolean) => {
			if (setIncluded(runId, checked)) syncLiveSearch();
		},
		[setIncluded, syncLiveSearch],
	);

	const handlePinnedDateChange = useCallback(
		(nextDate: string | null) => {
			if (firstCompareId && secondCompareId && selectPair(firstCompareId, secondCompareId, nextDate)) syncLiveSearch();
		},
		[firstCompareId, secondCompareId, selectPair, syncLiveSearch],
	);

	const handleDeleteRun = useCallback(
		(runId: string) => {
			setDeleteError(null);
			void deleteBacktestRun(runId)
				.then(() => {
					void queryClient.invalidateQueries({ queryKey: ["backtests"] });
				})
				.catch((err: unknown) => {
					setDeleteError(describeApiError(err));
				});
		},
		[queryClient],
	);

	const compareSearch = {
		tab: "compare" as const,
		...(!clock && firstCompareId && secondCompareId
			? {
					comparison: "session" as const,
					baseline: firstCompareId,
					variant: secondCompareId,
					runs: compareIds.join(","),
					...(pinnedDate ? { pinnedDate } : {}),
				}
			: {}),
	};
	const directCompareHref =
		!missingPair && firstCompareId && secondCompareId
			? buildBacktestCompareHref({ ...compareSearch, primaryRunId: firstCompareId, runs: clock ? [] : compareIds })
			: null;
	return (
		<section aria-label="受控回测目录" className="flex h-full min-h-0 flex-col bg-(--surface-panel-base)">
			<header className="flex shrink-0 flex-wrap items-center gap-2 border-b border-(--border-subtle) px-4 py-2">
				<div className="min-w-0">
					<h1 className="ditto-page-title font-semibold text-(--text-primary)">回测记录与绩效对比</h1>
					{effectiveAsOf && (
						<p className="text-xs text-(--status-warn-fg)">独立报告目录 · 不计入 {effectiveAsOf} 当时可知信息</p>
					)}
					<p className="text-sm text-(--text-secondary)" data-testid="compare-selection-count">
						{compareIds.length}/{MAX_COMPARE_RUNS} 对比 ·{" "}
						{catalogCounts
							? `${search.trim() ? "搜索范围" : "目录"} ${catalogTotal} 条 · ${completedCount} 已完成 · ${activeCount} 进行中 · ${catalogCounts["failed"] ?? 0} 失败 · ${catalogCounts["cancelled"] ?? 0} 取消`
							: statusCountsQuery.isError
								? "计数待核实"
								: "正在读取计数"}
						{query.isSuccess && ` · 本页 ${filtered.length} 条`}
					</p>
					{statusCountsQuery.isError && (
						<div className="flex flex-wrap items-center gap-2 text-xs">
							<span role="alert">回测计数{readFailure(statusCountsQuery.error)}，目录与本地勾选仍可独立查看。</span>
							<Button
								type="button"
								size="xs"
								variant="outline"
								disabled={statusCountsQuery.isFetching}
								onClick={() => void statusCountsQuery.refetch()}
							>
								重试回测计数
							</Button>
							<ActionDiagnostic operation="jobs" error={statusCountsQuery.error} />
						</div>
					)}
				</div>
				<label className="min-w-40 flex-1 sm:ml-auto sm:max-w-60">
					<span className="sr-only">搜索回测运行</span>
					<input
						type="search"
						aria-label="搜索回测运行"
						value={search}
						onChange={(event) => {
							const next = event.currentTarget.value;
							setSearch(next);
							setPageOffset(0);
						}}
						placeholder="搜索策略名、运行标识或状态…"
						className="h-8 w-full rounded-(--radius-sm) border border-(--border-subtle) bg-(--surface-canvas) px-3 text-sm focus-visible:outline-2 focus-visible:outline-(--border-focus)"
					/>
				</label>
				<select
					aria-label="按状态筛选回测"
					value={status}
					onChange={(event) => {
						setStatus(event.currentTarget.value);
						setPageOffset(0);
					}}
					className="h-8 rounded-(--radius-sm) border border-(--border-subtle) bg-(--surface-canvas) px-2 text-sm"
				>
					<option value="all">全部状态</option>
					<option value="active">进行中</option>
					{statuses.map((value) => (
						<option key={value} value={value}>
							{backtestStatusLabel(value)}
						</option>
					))}
				</select>
				<div className="flex flex-wrap items-center gap-1.5">
					{directCompareHref &&
						(router && firstCompareId ? (
							<Link
								to="/research/backtests/$id"
								params={{ id: firstCompareId }}
								search={compareSearch}
								data-testid="enter-compare-tab-link"
								onClick={() => {
									useNavigationTrailStore.getState().pushFrame({
										route: "/research/backtests",
										label: "回测目录",
										selectionKey: selectedRunId ?? undefined,
									});
								}}
								className="inline-flex h-8 items-center gap-1 rounded-(--radius-sm) border border-(--brand-accent) bg-(--surface-panel-base) px-2.5 text-xs font-medium text-(--brand-accent) hover:bg-(--color-interaction-hover-subtle-bg)"
							>
								进入对比台 ({compareIds.length})
								<DittoIcon name="arrow-right" size={12} />
							</Link>
						) : (
							<a
								href={directCompareHref}
								data-testid="enter-compare-tab-link"
								className="inline-flex h-8 items-center gap-1 rounded-(--radius-sm) border border-(--brand-accent) bg-(--surface-panel-base) px-2.5 text-xs font-medium text-(--brand-accent) hover:bg-(--color-interaction-hover-subtle-bg)"
							>
								进入对比台 ({compareIds.length})
								<DittoIcon name="arrow-right" size={12} />
							</a>
						))}
					<PageActionBar ariaLabel="回测目录操作" actions={compareAction} onOpen={() => setCompareOpen(true)} />
					<Button
						size="sm"
						variant="outline"
						data-testid="open-dual-speed-launcher"
						onClick={() => {
							setTrackMode("track1");
							setCreateOpen(true);
						}}
					>
						极速初筛
					</Button>
					{createForm ? (
						<Button
							size="sm"
							data-testid="open-create-backtest"
							onClick={() => {
								setTrackMode("track2");
								setCreateOpen(true);
							}}
						>
							新建回测
						</Button>
					) : null}
				</div>
			</header>

			<WorkspaceSplitLayout
				className="min-h-0 flex-1"
				splitColumns="62fr 38fr"
				left={
					<div className="flex h-full min-h-0 flex-col gap-3 overflow-y-auto p-(--density-panel-padding)">
						{(recipesQuery.data ?? []).length > 0 && (
							<section
								aria-label="内置经典配方"
								data-testid="backtest-classic-recipes"
								className="flex flex-wrap items-center gap-2 border-b border-(--border-subtle) pb-2.5 text-sm"
							>
								<span className="font-medium text-(--text-secondary)">一键极速配方（Track 1）：</span>
								{(recipesQuery.data ?? []).map((recipe) => (
									<button
										key={recipe.recipeId}
										type="button"
										data-testid={`backtest-recipe-${recipe.recipeId}`}
										onClick={() => {
											setFastExpression(recipe.expression);
											setFastFamily(recipe.recipeId);
											setFastAssetClass(recipe.assetClass);
											setFastRebalanceFreq(recipe.rebalanceFreq);
											setFastPriceMode(recipe.priceMode);
											setFastTopK(recipe.topK);
											setFastImpactY(recipe.impactY);
											setFastMaxAdv(recipe.maxAdvParticipation);
											fastScreenMutation.mutate({
												expression: recipe.expression,
												strategyFamily: recipe.recipeId,
												assetClass: recipe.assetClass,
												rebalanceFreq: recipe.rebalanceFreq,
												priceMode: recipe.priceMode,
												topK: recipe.topK,
												impactY: recipe.impactY,
												maxAdvParticipation: recipe.maxAdvParticipation,
											});
										}}
										title={recipe.description}
										className="rounded-(--radius-xs) border border-(--border-subtle) px-2 py-0.5 text-xs text-(--text-primary) hover:border-(--brand-accent) hover:text-(--brand-accent)"
									>
										{recipe.title}
									</button>
								))}
							</section>
						)}

						{fastScreenMutation.isPending && (
							<StageProgressBar
								title="Track 1 向量化极速初筛运行中"
								currentStage="simulating_days"
								progressPct={null}
								cancellable
								onCancel={() => fastAbortRef.current?.abort()}
								testId="track1-progress-bar"
							/>
						)}

						{fastError && (
							<p
								role="alert"
								className="border-l-2 border-(--status-danger-fg) pl-2.5 text-xs text-(--status-danger-fg)"
							>
								Track 1 初筛失败：{fastError}
							</p>
						)}

						{deleteError && (
							<p
								role="alert"
								data-testid="backtest-delete-error"
								className="border-l-2 border-(--status-danger-fg) pl-2.5 text-xs text-(--status-danger-fg)"
							>
								删除回测失败：{deleteError}
							</p>
						)}

						{fastResult && <BacktestFastScreenResult result={fastResult} onClose={() => setFastResult(null)} />}

						<div className="space-y-2">
							<p className="text-xs text-(--text-tertiary)">{comparisonLifetime}</p>
							{compareError && (
								<p role="alert" className="text-xs text-(--status-danger-fg)">
									{compareError}
								</p>
							)}
							{query.isError && (
								<div className="flex flex-col items-start gap-2 py-2 text-xs text-(--status-danger-fg)">
									<p role="alert">
										回测目录{readFailure(query.error)}
										{query.dataUpdatedAt
											? `。上次读取于 ${new Date(query.dataUpdatedAt).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false })}，仅供核对。`
											: ""}
									</p>
									<ActionDiagnostic operation="jobs" error={query.error} />
									<Button size="sm" variant="outline" disabled={query.isFetching} onClick={() => void query.refetch()}>
										重试回测目录
									</Button>
								</div>
							)}
							{query.isError && filtered.length === 0 ? null : query.isLoading && runs.length === 0 ? (
								<p className="py-2 text-xs text-(--text-secondary)">正在加载回测记录…</p>
							) : (
								<BacktestRunsTable
									rows={filtered}
									selectedRunId={selected?.runId ?? null}
									compareIds={compareIds}
									compareAtCapacity={compareAtCapacity}
									status={status}
									search={search}
									onSelectRun={setSelectedRunId}
									onToggleCompare={handleToggleCompare}
									onDeleteRun={query.isSuccess ? handleDeleteRun : undefined}
								/>
							)}
							{filteredCatalogCount !== null && filteredCatalogCount > PAGE_SIZE && (
								<div className="flex items-center justify-between border-t border-(--border-subtle) pt-2 text-sm text-(--text-secondary)">
									<span className="font-tabular">
										第 {Math.floor(pageOffset / PAGE_SIZE) + 1} 页 · 共 {filteredCatalogCount} 条
									</span>
									<div className="flex items-center gap-1.5">
										<Button
											type="button"
											size="xs"
											variant="outline"
											disabled={pageOffset === 0}
											onClick={() => setPageOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
										>
											上一页
										</Button>
										<Button
											type="button"
											size="xs"
											variant="outline"
											disabled={pageOffset + PAGE_SIZE >= filteredCatalogCount}
											onClick={() => setPageOffset((prev) => prev + PAGE_SIZE)}
										>
											下一页
										</Button>
									</div>
								</div>
							)}
						</div>

						<BacktestInlineCompare
							slotOrder={compareIds}
							compareSearch={compareSearch}
							caliber={caliber}
							runs={compareRuns}
							pinnedDate={pinnedDate}
							onPinnedDateChange={handlePinnedDateChange}
							directCompareHref={directCompareHref}
						/>
					</div>
				}
				right={
					<BacktestRunInspector
						compareSearch={compareSearch}
						caliber={caliber}
						selected={selected}
						compareRuns={compareRuns}
						directCompareHref={directCompareHref}
						pinnedDate={pinnedDate}
					/>
				}
			/>

			<BacktestCompareOverlay
				onRemove={(id) => handleToggleCompare(id, false)}
				open={compareOpen}
				onClose={() => setCompareOpen(false)}
			/>
			<BacktestLauncherDrawer
				open={createOpen}
				onOpenChange={setCreateOpen}
				trackMode={trackMode}
				onTrackModeChange={setTrackMode}
				createForm={createForm}
				fastExpression={fastExpression}
				onFastExpressionChange={setFastExpression}
				fastStartDate={fastStartDate}
				onFastStartDateChange={setFastStartDate}
				fastEndDate={fastEndDate}
				onFastEndDateChange={setFastEndDate}
				maxEndDate={effectiveAsOf}
				fastPriceMode={fastPriceMode}
				onFastPriceModeChange={setFastPriceMode}
				fastAssetClass={fastAssetClass}
				onFastAssetClassChange={setFastAssetClass}
				fastRebalanceFreq={fastRebalanceFreq}
				onFastRebalanceFreqChange={setFastRebalanceFreq}
				fastImpactY={fastImpactY}
				onFastImpactYChange={setFastImpactY}
				fastMaxAdv={fastMaxAdv}
				onFastMaxAdvChange={setFastMaxAdv}
				isPending={fastScreenMutation.isPending}
				errorText={fastError}
				onSubmitFastScreen={() => fastScreenMutation.mutate(undefined, { onSuccess: () => setCreateOpen(false) })}
				onCancelFastScreen={() => fastAbortRef.current?.abort()}
			/>
		</section>
	);
}
