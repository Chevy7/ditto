import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { listStudyDrafts, researchWorkspaceKeys } from "@/api/research-workspace";
import { formatPlanProgressShort } from "@/api/signal-plans";
import { DittoTable, type DittoTableColumn, LiveMarketPulseBar } from "@/components/data";
import { FlowBar } from "@/components/data/flow-bar";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore, useUIPreferences } from "@/features/shell";
import { useLiveQuotes, useTodayLivePulse } from "@/hooks/use-live-quotes";
import { useSignalPlansProgress } from "@/hooks/use-signal-plans-progress";
import { ErrorState } from "@/lib/error-boundary";
import { formatSignedPct, pctDirectionClass } from "@/lib/format-market";
import { instrumentFallbackLabels } from "@/lib/instrument-label";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import type { RecentResearchSnapshot } from "@/lib/recent-research";
import { type HomeAccountOption, resolveHomeAccountSelection, type WatchlistAlertResponse } from "../api/today-summary";
import { useTodaySummary } from "../hooks";
import { TodayAccountSection } from "./today-account-section";
import { TodayContinueRail } from "./today-continue-rail";
import { TodayMacroStrip } from "./today-macro-strip";

export interface TodayQuickChartTarget {
	readonly instrumentId: number;
	readonly ticker: string;
	readonly name: string;
	readonly observeDate?: string | null;
}

export interface TodayQuickChartSlotProps {
	readonly children: ReactNode;
	readonly open: boolean;
	readonly target: TodayQuickChartTarget | null;
	readonly onClose: () => void;
	readonly returnFocusEl?: HTMLElement | null;
}

export interface HomePageProps {
	readonly availableAccounts?: readonly HomeAccountOption[];
	readonly accountsDegraded?: boolean;
	readonly recentResearch?: RecentResearchSnapshot | null;
	readonly renderQuickChartSplit?: (props: TodayQuickChartSlotProps) => ReactNode;
}

const ALERT_FLAG_LABELS: Readonly<Record<string, string>> = {
	LIMIT_UP: "涨停",
	LIMIT_DOWN: "跌停",
	LARGE_MOVE_UP: "涨幅 ≥5%",
	LARGE_MOVE_DOWN: "跌幅 ≥5%",
	SUSPENDED: "停牌",
	ADJ_QUARANTINED: "复权隔离",
	SHARE_UNLOCK: "近30日解禁",
	UNLOCK_30D: "近30日解禁",
	INSIDER_REDUCTION: "大股东减持",
	INSIDER_SELL_30D: "大股东减持",
	NO_QUOTE: "行情缺值",
	DQ_ANOMALY: "DQ 异常",
};

const PAGE_TITLE = <h1 className="text-sm font-semibold text-(--color-foreground)">今日工作台</h1>;

export function HomePage({
	availableAccounts = [],
	accountsDegraded = false,
	recentResearch,
	renderQuickChartSplit,
}: HomePageProps) {
	const defaultHomeAccount = useUIPreferences((state) => state.defaultHomeAccount);
	const accountSelection = useMemo(
		() => resolveHomeAccountSelection(defaultHomeAccount, availableAccounts),
		[availableAccounts, defaultHomeAccount],
	);
	const summaryQuery = useTodaySummary(defaultHomeAccount, availableAccounts);
	const clockMode = useQueryClockStore((state) => state.mode);
	const clockAsOfDate = useQueryClockStore((state) => state.asOfDate);
	const livePulse = useTodayLivePulse({ clockMode, asOfDate: clockAsOfDate });
	const navigate = useNavigate();

	const [activeInstrumentId, setActiveInstrumentId] = useState<number | null>(null);
	const [quickChartOpen, setQuickChartOpen] = useState(false);
	const [quickChartTarget, setQuickChartTarget] = useState<TodayQuickChartTarget | null>(null);
	const returnFocusRef = useRef<HTMLElement | null>(null);

	const openInstrumentFullScreen = useCallback(
		(instrumentId: number, observeDate?: string | null) => {
			useNavigationTrailStore.getState().pushFrame({
				route: "/",
				label: "今日驾驶舱",
				selectionKey: String(instrumentId),
				focusSelector: `[data-trail-selection-key="today-instrument-${instrumentId}"]`,
			});
			void navigate({
				to: "/instruments/$id",
				params: { id: String(instrumentId) },
				search: {
					tab: "chart",
					...(observeDate ? { observeDate } : {}),
				},
			});
		},
		[navigate],
	);

	const summary = summaryQuery.data;
	const holdingInstrumentIds = useMemo(
		() => (summary?.account_pnl?.contributions ?? []).map((item) => item.instrument_id),
		[summary?.account_pnl?.contributions],
	);
	const liveQuotes = useLiveQuotes({
		instrumentIds: holdingInstrumentIds,
		clockMode,
		asOfDate: clockAsOfDate,
	});
	const signalPlansProgress = useSignalPlansProgress();
	const studyDraftsQuery = useQuery({
		queryKey: researchWorkspaceKeys.studyDrafts(),
		queryFn: ({ signal }) => listStudyDrafts(undefined, signal),
		retry: false,
	});

	const navigableTargets = useMemo<readonly TodayQuickChartTarget[]>(() => {
		if (!summary) return [];
		const seen = new Set<number>();
		const list: TodayQuickChartTarget[] = [];
		for (const item of summary.account_pnl?.contributions ?? []) {
			if (seen.has(item.instrument_id)) continue;
			seen.add(item.instrument_id);
			const labels = instrumentFallbackLabels(item.instrument_id, item.ticker);
			list.push({
				instrumentId: item.instrument_id,
				ticker: labels.tsCode,
				name: item.name ?? labels.name,
				observeDate: summary.account_pnl?.as_of ?? summary.market_breadth.trade_date ?? null,
			});
		}
		for (const alert of summary.watchlist_alerts ?? []) {
			if (seen.has(alert.instrument_id)) continue;
			seen.add(alert.instrument_id);
			list.push({
				instrumentId: alert.instrument_id,
				ticker: alert.ticker,
				name: alert.name,
				observeDate: alert.trade_date ?? summary.market_breadth.trade_date ?? null,
			});
		}
		return list;
	}, [summary]);

	const openQuickChartFor = useCallback(
		(target: TodayQuickChartTarget, el: HTMLElement | null) => {
			returnFocusRef.current = el;
			setActiveInstrumentId(target.instrumentId);
			if (quickChartOpen && quickChartTarget?.instrumentId === target.instrumentId) {
				setQuickChartOpen(false);
				return;
			}
			setQuickChartTarget(target);
			setQuickChartOpen(true);
		},
		[quickChartOpen, quickChartTarget],
	);

	useEffect(() => {
		if (navigableTargets.length === 0) return;
		return attachGlobalShortcuts({
			onListKey: (key) => {
				if (key !== "j" && key !== "k" && key !== "space" && key !== "enter") return;
				const currentIdx = navigableTargets.findIndex((item) => item.instrumentId === activeInstrumentId);
				if (key === "j") {
					const nextIdx = currentIdx < 0 ? 0 : Math.min(navigableTargets.length - 1, currentIdx + 1);
					const next = navigableTargets[nextIdx];
					if (next) {
						setActiveInstrumentId(next.instrumentId);
						if (quickChartOpen) setQuickChartTarget(next);
					}
					return;
				}
				if (key === "k") {
					const prevIdx = currentIdx <= 0 ? 0 : currentIdx - 1;
					const prev = navigableTargets[prevIdx];
					if (prev) {
						setActiveInstrumentId(prev.instrumentId);
						if (quickChartOpen) setQuickChartTarget(prev);
					}
					return;
				}
				if (key === "space") {
					const current = navigableTargets[currentIdx >= 0 ? currentIdx : 0];
					if (current) {
						openQuickChartFor(current, document.activeElement as HTMLElement | null);
					}
					return;
				}
				if (key === "enter") {
					const current = navigableTargets[currentIdx >= 0 ? currentIdx : 0];
					if (current) {
						openInstrumentFullScreen(current.instrumentId, current.observeDate ?? null);
					}
				}
			},
		});
	}, [navigableTargets, activeInstrumentId, quickChartOpen, openQuickChartFor, openInstrumentFullScreen]);

	const watchlistAlerts = summary?.watchlist_alerts ?? [];
	const activeStrategySignals = summary?.active_strategy_signals ?? [];
	const triggerCount = watchlistAlerts.length + activeStrategySignals.length;
	const breadth = summary?.market_breadth;
	const coreIndices = breadth?.core_indices ?? [];
	const upPctText =
		breadth?.up_ratio !== null && breadth?.up_ratio !== undefined ? `${(breadth.up_ratio * 100).toFixed(1)}%` : "—";

	const mainCanvas = (
		<div className="flex min-h-full flex-col">
			<div
				className={
					quickChartOpen
						? "grid min-h-0 flex-1 grid-cols-1"
						: "grid min-h-0 flex-1 grid-cols-1 min-[900px]:grid-cols-[minmax(0,1fr)_clamp(244px,23vw,308px)]"
				}
			>
				{/* Today A Continuous Canvas (.day-sheet) */}
				<div
					data-testid="today-canvas"
					className="day-sheet order-2 flex min-w-0 flex-col bg-(--color-surface-1) min-[900px]:order-1"
				>
					{summaryQuery.isLoading ? (
						<div className="space-y-4 p-(--density-panel-padding)">
							{/* Loading and failure keep the page title: every state has exactly one h1. */}
							{PAGE_TITLE}
							<LoadingSkeleton variant="panel" rows={4} />
							<LoadingSkeleton variant="table" rows={5} />
						</div>
					) : summaryQuery.isError ? (
						<div className="space-y-3 p-(--density-panel-padding)">
							{PAGE_TITLE}
							<ErrorState
								title="今日驾驶舱数据加载失败"
								description={summaryQuery.error instanceof Error ? summaryQuery.error.message : "未知错误"}
								onRetry={() => void summaryQuery.refetch()}
							/>
						</div>
					) : summary && breadth ? (
						<>
							<TodayMacroStrip
								tradeDate={summary.clock?.as_of_date ?? breadth.trade_date ?? null}
								phase={summary.clock?.phase === "PRE_OPEN" ? "PRE_OPEN" : "POST_CLOSE"}
								pulse={summary.macro_pulse}
							/>

							<LiveMarketPulseBar
								pulse={livePulse.query.data ?? null}
								isActive={livePulse.isActive}
								isFetching={livePulse.query.isFetching}
							/>

							{!summary.data_available && (
								<div
									role="status"
									data-testid="today-data-unavailable"
									className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) bg-(--feedback-banner-warning-bg) px-(--density-gutter) py-2 text-xs text-(--color-foreground)"
								>
									<span>当前业务时点黄金湖暂无完整日线快照，以下指标按实际可得范围如实展示。</span>
									<Button asChild size="xs" variant="outline">
										<Link to="/system">前往数据湖运维</Link>
									</Button>
								</div>
							)}

							{/* Section 1: Market Breadth + Core Indices */}
							<section
								data-info-level="l1"
								data-info-unit="today-market-breadth"
								className="hairline-band grid grid-cols-1 gap-x-6 gap-y-4 px-(--density-gutter) py-4 sm:grid-cols-[clamp(156px,16vw,216px)_minmax(0,1fr)]"
							>
								<div className="flex flex-col gap-1.5">
									<div className="flex items-center gap-1.5 text-sm font-medium text-(--color-foreground)">
										<svg
											width={16}
											height={16}
											viewBox="0 0 20 20"
											fill="none"
											stroke="currentColor"
											strokeWidth={2}
											aria-hidden="true"
											className="shrink-0 text-(--icon-primary)"
										>
											<path d="M3 14.5L7.5 10l3.5 3 6-7" strokeLinecap="round" strokeLinejoin="round" />
										</svg>
										<h2>市场广度</h2>
									</div>
									<div
										data-testid="today-breadth-primary"
										className="font-data text-2xl font-medium text-(--color-foreground) max-[600px]:text-xl"
									>
										{upPctText}
									</div>
									<p className="font-data text-xs text-(--color-foreground-secondary)">
										上涨 {breadth.up_count} / 有效 {breadth.valid_count}
									</p>
									<Link
										to="/markets"
										search={{ view: "industry" }}
										data-trail-selection-key="today-breadth-markets"
										onClick={() =>
											useNavigationTrailStore.getState().pushFrame({
												route: "/",
												label: "今日驾驶舱",
												selectionKey: "today-breadth-markets",
												focusSelector: '[data-trail-selection-key="today-breadth-markets"]',
											})
										}
										className="pt-0.5 text-xs text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
									>
										申万行业热力图 →
									</Link>
								</div>

								<div className="min-w-0 space-y-3">
									<div className="space-y-1.5">
										<FlowBar
											height={8}
											segments={[
												{
													id: "up",
													value: breadth.up_count,
													label: `上涨 ${breadth.up_count} 家`,
													color: "var(--chart-series-up)",
												},
												{
													id: "flat",
													value: breadth.flat_count,
													label: `平盘 ${breadth.flat_count} 家`,
													color: "var(--chart-series-neutral)",
												},
												{
													id: "down",
													value: breadth.down_count,
													label: `下跌 ${breadth.down_count} 家`,
													color: "var(--chart-series-down)",
												},
											]}
										/>
										<div className="flex flex-wrap items-center gap-x-4 gap-y-1 font-data text-xs text-(--color-foreground-tertiary)">
											<span className="text-(--color-market-up)">▲ 涨 {breadth.up_count}</span>
											<span>— 平 {breadth.flat_count}</span>
											<span className="text-(--color-market-down)">▼ 跌 {breadth.down_count}</span>
											<span>停牌 {breadth.suspended_count}</span>
											<span>炸板 {breadth.broken_limit_count}</span>
										</div>
									</div>

									{coreIndices.length > 0 && (
										<div className="hairline-divider grid grid-cols-2 gap-x-4 gap-y-2 border-t pt-2.5 lg:grid-cols-4">
											{coreIndices.map((idx) => (
												<div key={idx.index_code} className="min-w-0">
													<p className="truncate text-xs text-(--color-foreground-tertiary)">{idx.name}</p>
													<div className="mt-0.5 flex items-baseline gap-2 font-data">
														<span className="text-sm font-medium text-(--color-foreground)">
															{idx.close !== null && idx.close !== undefined ? idx.close.toFixed(2) : "—"}
														</span>
														<span className={`text-xs font-medium ${pctDirectionClass(idx.change_rate)}`}>
															{formatSignedPct(idx.change_rate)}
														</span>
													</div>
												</div>
											))}
										</div>
									)}
								</div>
							</section>

							{/* Section 2: Home Default Account Daily Holding P&L + Contribution Bars + Inline Reconciliation */}
							<TodayAccountSection
								accountPnl={summary.account_pnl ?? null}
								accountsDegraded={accountsDegraded}
								fallbackReason={accountSelection.fallbackReason}
								activeInstrumentId={activeInstrumentId}
								onFocusInstrument={setActiveInstrumentId}
								onOpenInstrument={openInstrumentFullScreen}
								onToggleQuickChart={openQuickChartFor}
								liveQuotes={liveQuotes.quoteByInstrumentId}
								liveQuotesActive={liveQuotes.isActive}
								liveQuotesFetching={liveQuotes.isLiveFetching}
								planByInstrumentId={signalPlansProgress.byInstrumentId}
							/>

							{/* Section 3: Watchlist Alerts & Active Strategy New Signals */}
							<section
								data-info-level="l2"
								data-info-unit="today-alerts-signals"
								className="hairline-band grid grid-cols-1 gap-x-6 gap-y-4 px-(--density-gutter) py-4 sm:grid-cols-[clamp(156px,16vw,216px)_minmax(0,1fr)]"
							>
								<div className="flex flex-col gap-1.5">
									<div className="flex items-center gap-1.5 text-sm font-medium text-(--color-foreground)">
										<svg
											width={16}
											height={16}
											viewBox="0 0 20 20"
											fill="none"
											stroke="currentColor"
											strokeWidth={2}
											aria-hidden="true"
											className="shrink-0 text-(--icon-primary)"
										>
											<path d="M10 3L2.5 16.5h15L10 3Z" strokeLinejoin="round" />
											<path d="M10 8v4M10 14.5h.01" strokeLinecap="round" />
										</svg>
										<h2>自选越线与信号</h2>
									</div>
									<div
										data-testid="today-alerts-count"
										className="font-data text-xl font-medium text-(--color-foreground)"
									>
										{triggerCount}
									</div>
									<p className="text-xs text-(--color-foreground-tertiary)">J/K 选行 · Space 联动 K 线分屏</p>
									<div className="flex flex-wrap gap-3 pt-0.5 text-xs">
										<Link to="/markets/watchlist" className="text-(--text-link) underline underline-offset-2">
											自选清单 →
										</Link>
										<Link
											to="/portfolio/signals"
											className="text-(--color-foreground-secondary) underline underline-offset-2"
										>
											信号执行 →
										</Link>
									</div>
								</div>

								<div className="min-w-0 space-y-4">
									{/* Watchlist threshold crossings */}
									<div>
										<h3 className="mb-1.5 text-xs font-medium text-(--color-foreground-secondary)">
											自选异动与排雷提示（{watchlistAlerts.length}）
										</h3>
										{watchlistAlerts.length === 0 ? (
											<p className="text-xs text-(--color-foreground-tertiary)">
												当前自选标的在此时点无越线或排雷告警。
											</p>
										) : (
											<DittoTable
												tableId="today-watchlist-alerts"
												caption="自选异动与排雷提示"
												tableAriaLabel="自选异动与排雷提示"
												rows={watchlistAlerts}
												columns={
													[
														{
															id: "instrument",
															header: "标的",
															sticky: true,
															alwaysVisible: true,
															sortKey: "name",
															render: (alert) => (
																<>
																	<Link
																		to="/instruments/$id"
																		params={{ id: String(alert.instrument_id) }}
																		search={{
																			tab: "chart",
																			...(alert.trade_date ? { observeDate: alert.trade_date } : {}),
																		}}
																		data-trail-selection-key={`today-instrument-${alert.instrument_id}`}
																		onClick={() =>
																			useNavigationTrailStore.getState().pushFrame({
																				route: "/",
																				label: "今日驾驶舱",
																				selectionKey: String(alert.instrument_id),
																				focusSelector: `[data-trail-selection-key="today-instrument-${alert.instrument_id}"]`,
																			})
																		}
																		className="font-medium text-(--color-foreground) hover:text-(--text-link)"
																	>
																		{alert.name}
																	</Link>{" "}
																	<span className="font-data text-(--color-foreground-tertiary)">{alert.ticker}</span>
																</>
															),
														},
														{
															id: "price",
															header: "前收 → 现价",
															numeric: true,
															sortKey: "close",
															render: (alert) => (
																<span className="font-data text-(--color-foreground-secondary)">
																	{alert.pre_close !== null && alert.pre_close !== undefined
																		? alert.pre_close.toFixed(2)
																		: "—"}{" "}
																	→{" "}
																	<span className="text-(--color-foreground)">
																		{alert.close !== null && alert.close !== undefined ? alert.close.toFixed(2) : "—"}
																	</span>
																</span>
															),
														},
														{
															id: "pct",
															header: "涨跌幅",
															numeric: true,
															sortable: true,
															sortKey: "change_rate",
															render: (alert) => (
																<span className={`font-data font-medium ${pctDirectionClass(alert.change_rate)}`}>
																	{formatSignedPct(alert.change_rate)}
																</span>
															),
														},
														{
															id: "flags",
															header: "触发标记",
															render: (alert) => (
																<div className="flex flex-wrap gap-1">
																	{(alert.alert_flags ?? []).map((flag) => (
																		<span
																			key={flag}
																			className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-muted) px-1.5 py-0.5 text-xs text-(--color-foreground-secondary)"
																		>
																			{ALERT_FLAG_LABELS[flag] ?? flag}
																		</span>
																	))}
																</div>
															),
														},
													] satisfies readonly DittoTableColumn<WatchlistAlertResponse>[]
												}
												getRowKey={(alert) => String(alert.instrument_id)}
												activeRowKey={activeInstrumentId !== null ? String(activeInstrumentId) : null}
												onActiveRowChange={(alert) => setActiveInstrumentId(alert.instrument_id)}
												onToggleQuickChart={(alert, el) =>
													openQuickChartFor(
														{
															instrumentId: alert.instrument_id,
															ticker: alert.ticker,
															name: alert.name,
															observeDate: alert.trade_date ?? summary?.market_breadth.trade_date ?? null,
														},
														el,
													)
												}
												onEnterRow={(alert) =>
													openInstrumentFullScreen(
														alert.instrument_id,
														alert.trade_date ?? summary?.market_breadth.trade_date ?? null,
													)
												}
												getRowAttributes={(alert) => ({
													"data-testid": `today-alert-row-${alert.instrument_id}`,
												})}
												enableGlobalKeys={false}
												showPresetBar={false}
											/>
										)}
									</div>

									{/* Synced Multi-Fill Execution Plan Progress (View 1 of 7-View Sync) */}
									{signalPlansProgress.plans.length > 0 && (
										<div
											data-testid="today-execution-plans-strip"
											className="border-t border-(--color-border-subtle) pt-3"
										>
											<h3 className="mb-1.5 text-xs font-medium text-(--color-foreground-secondary)">
												今日分批执行进度同步（{signalPlansProgress.plans.length}）
											</h3>
											<ul className="flex flex-wrap gap-2">
												{signalPlansProgress.plans.map((plan) => (
													<li key={plan.plan_id}>
														<Link
															to="/portfolio/signals"
															data-testid={`today-plan-progress-${plan.plan_id}`}
															data-trail-selection-key={`today-plan-${plan.plan_id}`}
															onClick={() =>
																useNavigationTrailStore.getState().pushFrame({
																	route: "/",
																	label: "今日驾驶舱",
																	selectionKey: plan.plan_id,
																	focusSelector: `[data-testid="today-plan-progress-${plan.plan_id}"]`,
																})
															}
															className="inline-flex items-center gap-1.5 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 py-1 font-data text-xs text-(--text-primary) hover:border-(--brand-accent)"
														>
															<span>#{plan.instrument_id}</span>
															<span className="text-(--brand-accent)">{formatPlanProgressShort(plan.progress)}</span>
														</Link>
													</li>
												))}
											</ul>
										</div>
									)}

									{/* Active strategy signals */}
									<div className="border-t border-(--color-border-subtle) pt-3">
										<h3 className="mb-1.5 text-xs font-medium text-(--color-foreground-secondary)">
											活跃策略新信号（{activeStrategySignals.length}）
										</h3>
										{activeStrategySignals.length === 0 ? (
											<p className="text-xs text-(--color-foreground-tertiary)">当前暂无活跃策略生成新信号。</p>
										) : (
											<ul className="divide-y divide-(--color-border-subtle)">
												{activeStrategySignals.map((sig) => (
													<li
														key={`${sig.strategy_id}-${sig.run_id}`}
														className="flex flex-wrap items-center justify-between gap-2 py-2 text-xs"
													>
														<div className="min-w-0">
															<Link
																to="/portfolio/signals"
																data-trail-selection-key={`today-signal-${sig.strategy_id}`}
																onClick={() =>
																	useNavigationTrailStore.getState().pushFrame({
																		route: "/",
																		label: "今日驾驶舱",
																		selectionKey: sig.strategy_id,
																		focusSelector: `[data-trail-selection-key="today-signal-${sig.strategy_id}"]`,
																	})
																}
																className="font-medium text-(--color-foreground) hover:text-(--text-link)"
															>
																{sig.strategy_name}
															</Link>
															<p className="mt-0.5 text-(--color-foreground-secondary)">{sig.summary}</p>
														</div>
														<div className="flex shrink-0 items-center gap-3 font-data text-(--color-foreground-tertiary)">
															<span>{sig.target_count} 标的</span>
															<span>{sig.signal_date}</span>
														</div>
													</li>
												))}
											</ul>
										)}
									</div>
								</div>
							</section>
						</>
					) : null}
				</div>

				{/* After the canvas in the document so the page h1 stays the first heading. */}
				{/* Narrow (<900px) or QuickChart split active: collapse Continue rail to protect 1366px main canvas. */}
				{!quickChartOpen && (
					<div className="order-1 min-[900px]:order-2">
						<TodayContinueRail snapshot={recentResearch ?? null} studyDrafts={studyDraftsQuery.data?.drafts} />
					</div>
				)}
			</div>
		</div>
	);

	if (renderQuickChartSplit) {
		return (
			<>
				{renderQuickChartSplit({
					children: mainCanvas,
					open: quickChartOpen,
					target: quickChartTarget,
					onClose: () => setQuickChartOpen(false),
					returnFocusEl: returnFocusRef.current,
				})}
			</>
		);
	}

	return mainCanvas;
}
