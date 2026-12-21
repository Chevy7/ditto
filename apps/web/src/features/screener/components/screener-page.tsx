import { Dialog as BaseDialog } from "@base-ui/react/dialog";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useRouter } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { DittoTable, type DittoTableColumn, RankCrossingLegend, RankCrossingPlot } from "@/components/data";
import { MiniSparkline } from "@/components/data-viz";
import { FilterDrawerTrigger, WorkspaceSplitLayout } from "@/components/layout";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { formatPlanProgressShort, useSignalPlansProgress } from "@/entities/account";
import { PrivateResearchNotesPanel } from "@/entities/query-clock";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore } from "@/features/shell";
import { shanghaiTodayIso } from "@/lib/format-market";
import { shortIdentity } from "@/lib/short-identity";
import {
	convertScreenerToStrategyDraft,
	deleteWatchedScreener,
	fetchScreenerDailyChanges,
	listWatchedScreeners,
	runScreener,
	type ScreenerCandidateResponse,
	type ScreenerChangeItemResponse,
	type ScreenerChangeSourceResponse,
	type ScreenerSpecRequest,
	screenerKeys,
	upsertWatchedScreener,
} from "../api/screener";
import { ScreenerInspectorPane } from "./screener-inspector-pane";
import { ScreenerRulesDrawer } from "./screener-rules-drawer";

export interface ScreenerQuickChartSlotProps {
	readonly children: ReactNode;
	readonly open: boolean;
	readonly target: {
		readonly instrumentId: number;
		readonly ticker: string;
		readonly name: string;
		readonly observeDate?: string | null;
	} | null;
	readonly onClose: () => void;
	readonly returnFocusEl: HTMLElement | null;
}

export interface ScreenerManualAccountOption {
	readonly accountId: string;
	readonly accountName: string;
}

export interface ScreenerNextDayPlanPayload {
	readonly observationDate: string;
	readonly candidateNotes: readonly { readonly instrumentId: number; readonly reason: string }[];
	readonly nextDayPlan: string;
	readonly accountId: string | null;
	readonly screenerSources: readonly {
		readonly screenerId: string;
		readonly screenerName: string;
		readonly observationDate: string;
		readonly comparisonDate: string | null;
		readonly changeKind: "added" | "exited" | "matched";
		readonly hitValue: number | null;
		readonly threshold: number | null;
	}[];
	readonly structuredCondition: string | null;
}

export type ScreenerChangeFilter = "all" | "added" | "exited";
export type ScreenerViewTab = "changes" | "run";

export interface ScreenerPageProps {
	readonly manualAccounts?: readonly ScreenerManualAccountOption[] | undefined;
	readonly initialFilter?: ScreenerChangeFilter | undefined;
	readonly onFilterChange?: ((filter: ScreenerChangeFilter) => void) | undefined;
	readonly initialTab?: ScreenerViewTab | undefined;
	readonly onTabChange?: ((tab: ScreenerViewTab) => void) | undefined;
	readonly onRecordNextDayPlan?:
		| ((payload: ScreenerNextDayPlanPayload) => Promise<{ readonly planId: string }>)
		| undefined;
	readonly onNavigateToStrategyDraft?: ((strategyId: string) => void) | undefined;
	readonly renderQuickChartSplit?: ((props: ScreenerQuickChartSlotProps) => ReactNode) | undefined;
}

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2.5 py-1.5 font-data text-sm text-(--color-foreground) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

const CHANGE_STATUS_COPY: Readonly<Record<string, { readonly label: string; readonly hint: string }>> = {
	waiting_close: {
		label: "等待收盘数据",
		hint: "当前观察日盘后收盘快照尚未就绪，收盘 Wave 1/2 完成后自动生成固定筛选变化。",
	},
	no_comparable_prior: {
		label: "暂无可比结果",
		hint: "首次生成同口径筛选快照，尚无前序可比交易日；明日收盘后将自动输出新增与退出清单。",
	},
	no_changes: {
		label: "无新增无退出",
		hint: "已与最近同口径交易日比对，当前观察日全部关注筛选器均无新增或退出标的。",
	},
	changes_found: {
		label: "发现候选变化",
		hint: "按单标的一行聚合全部筛选器来源；展开可核对各自比较日、命中值与阈值，并原行记入次日计划。",
	},
};

function findScrollContainer(node: HTMLElement | null): HTMLElement | null {
	if (!node) return null;
	const main = node.closest("main");
	if (main instanceof HTMLElement) return main;
	return node;
}

function sparklineTrend(values: readonly number[]): "up" | "down" | "neutral" {
	if (values.length < 2) return "neutral";
	const first = values[0] ?? 0;
	const last = values[values.length - 1] ?? 0;
	if (last > first) return "up";
	if (last < first) return "down";
	return "neutral";
}

function buildStructuredRuleText(sources: readonly ScreenerChangeSourceResponse[]): string {
	return sources
		.map((src) => {
			const dir = src.change_kind === "added" ? "新增" : "退出";
			const metric = src.metric_label || "score";
			const thr = src.threshold !== null ? `阈值 ${src.threshold}` : "TopK 入选";
			return `${src.screener_name}(${dir}): ${metric} ${thr}`;
		})
		.join("；");
}

interface PlanDraftModalState {
	readonly instrumentId: number;
	readonly tsCode: string;
	readonly name: string;
	readonly allSources: readonly ScreenerChangeSourceResponse[];
	readonly checkedScreenerIds: readonly string[];
	readonly accountId: string;
	readonly nextDayPlanText: string;
	readonly structuredCondition: string | null;
	readonly savedScrollTop: number;
}

export function ScreenerPage({
	manualAccounts = [],
	initialFilter = "all",
	onFilterChange,
	initialTab = "changes",
	onTabChange,
	onRecordNextDayPlan,
	onNavigateToStrategyDraft,
	renderQuickChartSplit,
}: ScreenerPageProps = {}) {
	const queryClient = useQueryClient();
	const router = useRouter({ warn: false });
	const signalPlans = useSignalPlansProgress();
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockPhase = useQueryClockStore((s) => s.phase);
	const clockLiveDate = useQueryClockStore((s) => s.liveDate);
	const isHistoricalReadOnly = clockMode === "historical";
	const containerRef = useRef<HTMLDivElement | null>(null);
	const planTriggerRef = useRef<HTMLElement | null>(null);

	const initialObsDate =
		clockMode === "historical" && clockAsOfDate ? clockAsOfDate : (clockLiveDate ?? shanghaiTodayIso());
	const [observationDate, setObservationDate] = useState(initialObsDate);
	const [activeTab, setActiveTabState] = useState<ScreenerViewTab>(initialTab);
	const [changeFilter, setChangeFilterState] = useState<ScreenerChangeFilter>(initialFilter);
	const [rulesDrawerOpen, setRulesDrawerOpen] = useState(false);

	useEffect(() => {
		setActiveTabState(initialTab);
	}, [initialTab]);
	useEffect(() => {
		setChangeFilterState(initialFilter);
	}, [initialFilter]);

	const setActiveTab = (next: ScreenerViewTab) => {
		setActiveTabState(next);
		onTabChange?.(next);
	};
	const setChangeFilter = (next: ScreenerChangeFilter) => {
		setChangeFilterState(next);
		onFilterChange?.(next);
	};

	// Block 1 (Universe & Mask) + Block 2 (Alpha / Ranking) state — identical to StrategySpecV3 Block 1+2.
	const [screenerId, setScreenerId] = useState("screener-momentum-clean");
	const [screenerName, setScreenerName] = useState("动量与排雷精选");
	const [assetClass, setAssetClass] = useState<"stock" | "etf">("stock");
	const [excludeSt, setExcludeSt] = useState(true);
	const [excludeSuspended, setExcludeSuspended] = useState(true);
	const [excludeOneWordLimit, setExcludeOneWordLimit] = useState(true);
	const [excludeUnlock30d, setExcludeUnlock30d] = useState(true);
	const [excludeReduce30d, setExcludeReduce30d] = useState(false);
	const [minListingDays, setMinListingDays] = useState(60);
	const [minAdv20d, setMinAdv20d] = useState(10_000_000);
	const [factorName, setFactorName] = useState("mom_20d");
	const [factorExpression, setFactorExpression] = useState("ts_pct_change(close, 20)");
	const [factorDirection, setFactorDirection] = useState<"desc" | "asc">("desc");
	const [topK, setTopK] = useState(20);
	const [ruleThreshold, setRuleThreshold] = useState("");
	const [ruleOperator, setRuleOperator] = useState<"gte" | "lte">("gte");

	// Interactive table & quick-chart & preservation state
	const [selectedInstrumentId, setSelectedInstrumentId] = useState<number | null>(null);
	const [quickChartOpen, setQuickChartOpen] = useState(false);
	const [returnFocusEl, setReturnFocusEl] = useState<HTMLElement | null>(null);
	const [planModal, setPlanModal] = useState<PlanDraftModalState | null>(null);
	const [feedback, setFeedback] = useState<{ readonly kind: "ok" | "error"; readonly text: string } | null>(null);
	const [latestRun, setLatestRun] = useState<Awaited<ReturnType<typeof runScreener>> | null>(null);

	// React immediately to global QueryClock changes: clear future runs/modals & sync date
	const prevClockSigRef = useRef(`${clockMode}|${clockAsOfDate ?? ""}`);
	useEffect(() => {
		const nextSig = `${clockMode}|${clockAsOfDate ?? ""}`;
		if (nextSig === prevClockSigRef.current) return;
		prevClockSigRef.current = nextSig;
		setLatestRun(null);
		setPlanModal(null);
		setSelectedInstrumentId(null);
		setQuickChartOpen(false);
		if (clockMode === "historical" && clockAsOfDate) {
			setObservationDate(clockAsOfDate);
		} else if (clockMode === "live" && clockLiveDate) {
			setObservationDate(clockLiveDate);
		}
	}, [clockAsOfDate, clockLiveDate, clockMode]);

	const currentSpec = useMemo<ScreenerSpecRequest>(
		() => ({
			screener_id: screenerId.trim() || "screener-custom",
			name: screenerName.trim() || "未命名筛选器",
			description: "Block 1+2 选股器 v2",
			universe: {
				asset_class: assetClass,
				exclude_st: excludeSt,
				exclude_suspended: excludeSuspended,
				min_listing_days: minListingDays,
				exclude_one_word_limit: excludeOneWordLimit,
				allowed_boards: assetClass === "stock" ? ["MAIN", "CHINEXT", "STAR"] : null,
				min_adv_20d: minAdv20d,
				exclude_recent_unlock_30d: excludeUnlock30d,
				exclude_recent_holder_reduce_30d: excludeReduce30d,
				exclude_recent_earnings_loss_30d: false,
			},
			alpha: {
				factors: [
					{
						name: factorName.trim() || "score",
						expression: factorExpression.trim() || "ts_pct_change(close, 20)",
						weight: 1,
						direction: factorDirection,
					},
				],
				composite_expression: factorExpression.trim() || "ts_pct_change(close, 20)",
				combine_method: "equal_weight",
				holding_period: 5,
				winsorize_mad: 3,
				standardize: "zscore",
				neutralize_industry: false,
				neutralize_size: false,
				top_k: topK,
			},
			filter_rules:
				ruleThreshold.trim() !== "" && Number.isFinite(Number(ruleThreshold))
					? [
							{
								column: "score",
								operator: ruleOperator,
								threshold: Number(ruleThreshold),
								label: `${factorName} ${ruleOperator === "gte" ? "≥" : "≤"} ${ruleThreshold}`,
							},
						]
					: [],
		}),
		[
			assetClass,
			excludeOneWordLimit,
			excludeReduce30d,
			excludeSt,
			excludeSuspended,
			excludeUnlock30d,
			factorDirection,
			factorExpression,
			factorName,
			minAdv20d,
			minListingDays,
			ruleOperator,
			ruleThreshold,
			screenerId,
			screenerName,
			topK,
		],
	);

	const watchedQuery = useQuery({
		queryKey: screenerKeys.watched(true),
		queryFn: () => listWatchedScreeners(true),
	});

	const changesQuery = useQuery({
		queryKey: [...screenerKeys.changes(observationDate), clockMode, clockAsOfDate ?? ""] as const,
		queryFn: () => fetchScreenerDailyChanges(observationDate),
		enabled: Boolean(observationDate),
	});

	const runMutation = useMutation({
		mutationFn: () =>
			runScreener({
				spec: currentSpec,
				as_of_date: observationDate,
				phase: clockPhase,
				save_run: !isHistoricalReadOnly,
			}),
		onSuccess: (snapshot) => {
			setLatestRun(snapshot);
			setActiveTab("run");
			setFeedback({
				kind: "ok",
				text: `已完成筛选运行 ${snapshot.run_id}，共命中 ${snapshot.candidates.length} 只标的。`,
			});
			void queryClient.invalidateQueries({ queryKey: screenerKeys.changes(observationDate) });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `运行筛选失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const watchMutation = useMutation({
		mutationFn: () => upsertWatchedScreener({ spec: currentSpec, enabled: true }),
		onSuccess: (saved) => {
			setFeedback({ kind: "ok", text: `已将「${saved.name}」加入每日收盘固定跟踪清单。` });
			void queryClient.invalidateQueries({ queryKey: screenerKeys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `保存跟踪筛选失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const draftMutation = useMutation({
		mutationFn: () => {
			const suffix = `${Date.now().toString(36)}-${crypto.randomUUID().slice(0, 8)}`;
			return convertScreenerToStrategyDraft({
				spec: currentSpec,
				strategy_id: `strat-${currentSpec.screener_id}-${suffix}`,
				name: `${currentSpec.name} 策略草稿`,
			});
		},
		onSuccess: (draft) => {
			setFeedback({ kind: "ok", text: `已无损转为 5 积木策略草稿 ${draft.strategy_id}（v${draft.version}）。` });
			onNavigateToStrategyDraft?.(draft.strategy_id);
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `转为策略草稿失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const savePlanMutation = useMutation({
		mutationFn: async (modal: PlanDraftModalState) => {
			if (!onRecordNextDayPlan) {
				throw new Error("未配置次日计划保存入口");
			}
			const pickedSources = modal.allSources.filter((src) => modal.checkedScreenerIds.includes(src.screener_id));
			const reasonSummary = pickedSources
				.map(
					(src) =>
						`${src.screener_name}（${src.change_kind === "added" ? "新增" : "退出"} · 较 ${src.comparison_date}）`,
				)
				.join("；");
			const planText = modal.nextDayPlanText.trim() || modal.structuredCondition || reasonSummary || "次日观察";
			return onRecordNextDayPlan({
				observationDate,
				candidateNotes: [{ instrumentId: modal.instrumentId, reason: reasonSummary || "筛选器候选" }],
				nextDayPlan: planText,
				// §1.4: accountId defaults to null (pure observation plan), never auto-inherited.
				accountId: modal.accountId.trim() ? modal.accountId.trim() : null,
				screenerSources: pickedSources.map((src) => ({
					screenerId: src.screener_id,
					screenerName: src.screener_name,
					observationDate: src.current_date,
					comparisonDate: src.comparison_date,
					changeKind: src.change_kind,
					hitValue: src.hit_value,
					threshold: src.threshold,
				})),
				// §1.4: freehand text is NEVER auto-parsed as a machine rule; structuredCondition is opt-in only.
				structuredCondition: modal.structuredCondition,
			});
		},
		onSuccess: (receipt, modal) => {
			// §1.4: strictly restore original observationDate, active row, sort state, and scrollTop on real scroll container.
			setPlanModal(null);
			setSelectedInstrumentId(modal.instrumentId);
			const scroller = findScrollContainer(containerRef.current);
			if (scroller) {
				scroller.scrollTop = modal.savedScrollTop;
				window.requestAnimationFrame(() => {
					scroller.scrollTop = modal.savedScrollTop;
				});
			}
			setFeedback({
				kind: "ok",
				text: `已保存次日计划 ${shortIdentity(receipt.planId)}（已保留原观察日 ${observationDate}、展开行与滚动位置）。`,
			});
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `保存次日计划失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const closePlanModal = useCallback((savedTop: number) => {
		setPlanModal(null);
		const scroller = findScrollContainer(containerRef.current);
		if (scroller) scroller.scrollTop = savedTop;
		const trigger = planTriggerRef.current;
		if (trigger?.isConnected) {
			window.requestAnimationFrame(() => trigger.focus());
		}
	}, []);

	const openPlanModalForSource = useCallback(
		(item: ScreenerChangeItemResponse, clickedSource: ScreenerChangeSourceResponse) => {
			if (isHistoricalReadOnly) return;
			planTriggerRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
			const scroller = findScrollContainer(containerRef.current);
			setPlanModal({
				instrumentId: item.instrument_id,
				tsCode: item.ticker,
				name: item.name,
				allSources: item.sources,
				// §1.4: default checks ONLY the currently expanded/clicked screener source.
				checkedScreenerIds: [clickedSource.screener_id],
				// §1.4: account defaults to empty (pure observation plan).
				accountId: "",
				// §1.4: verification text defaults to empty.
				nextDayPlanText: "",
				structuredCondition: null,
				savedScrollTop: scroller?.scrollTop ?? 0,
			});
		},
		[isHistoricalReadOnly],
	);

	const changeItems = useMemo(() => {
		const raw = changesQuery.data?.items ?? [];
		if (isHistoricalReadOnly && clockAsOfDate) {
			return raw.filter((item) => item.sources.every((src) => src.current_date <= clockAsOfDate));
		}
		return raw;
	}, [changesQuery.data?.items, clockAsOfDate, isHistoricalReadOnly]);
	const filteredChangeItems = useMemo(() => {
		if (changeFilter === "all") return changeItems;
		return changeItems.filter((item) => item.sources.some((src) => src.change_kind === changeFilter));
	}, [changeFilter, changeItems]);
	const runCandidates = latestRun?.candidates ?? [];

	// Fixed K1 / K2 rank thresholds & shared maxRank across ALL rows/filters (PF-4 coordinate stability)
	const fixedCrossingThresholds = useMemo(() => {
		let k1 = 10;
		let k2 = 30;
		let observedMaxRank = 50;
		for (const item of changeItems) {
			for (const src of item.sources) {
				if (typeof src.entry_rank_threshold === "number" && src.entry_rank_threshold > 0) {
					k1 = src.entry_rank_threshold;
				}
				if (typeof src.exit_rank_threshold === "number" && src.exit_rank_threshold > 0) {
					k2 = src.exit_rank_threshold;
				}
				if (typeof src.rank === "number" && src.rank > observedMaxRank) {
					observedMaxRank = src.rank;
				}
				if (typeof src.prev_rank === "number" && src.prev_rank > observedMaxRank) {
					observedMaxRank = src.prev_rank;
				}
			}
		}
		for (const cand of runCandidates) {
			if (typeof cand.rank === "number" && cand.rank > observedMaxRank) {
				observedMaxRank = cand.rank;
			}
			if (typeof cand.prev_rank === "number" && cand.prev_rank > observedMaxRank) {
				observedMaxRank = cand.prev_rank;
			}
		}
		if (typeof latestRun?.entry_rank_threshold === "number" && latestRun.entry_rank_threshold > 0) {
			k1 = latestRun.entry_rank_threshold;
		}
		if (typeof latestRun?.exit_rank_threshold === "number" && latestRun.exit_rank_threshold > 0) {
			k2 = latestRun.exit_rank_threshold;
		}
		return { k1, k2, maxRank: Math.max(observedMaxRank, k2 + 15) };
	}, [changeItems, latestRun?.entry_rank_threshold, latestRun?.exit_rank_threshold, runCandidates]);

	const temporalContext = activeTab === "run" ? latestRun?.temporal_context : changesQuery.data?.temporal_context;
	const activeTodayPlansCount = useMemo(
		() => signalPlans.plans.filter((p) => p.status !== "vetoed").length,
		[signalPlans.plans],
	);

	const quickChartTarget = useMemo(() => {
		if (selectedInstrumentId === null) return null;
		const fromChanges = changeItems.find((item) => item.instrument_id === selectedInstrumentId);
		if (fromChanges) {
			return {
				instrumentId: fromChanges.instrument_id,
				ticker: fromChanges.ticker,
				name: fromChanges.name,
				observeDate: observationDate,
			};
		}
		const fromRun = runCandidates.find((item) => item.instrument_id === selectedInstrumentId);
		if (fromRun) {
			return {
				instrumentId: fromRun.instrument_id,
				ticker: fromRun.ticker,
				name: fromRun.name,
				observeDate: observationDate,
			};
		}
		return null;
	}, [changeItems, observationDate, runCandidates, selectedInstrumentId]);

	const changeColumns = useMemo<readonly DittoTableColumn<ScreenerChangeItemResponse>[]>(
		() => [
			{
				id: "ticker",
				header: "标的",
				sticky: true,
				alwaysVisible: true,
				sortable: true,
				accessor: (row) => row.ticker,
				render: (row) => {
					const syncedPlan = signalPlans.byInstrumentId.get(row.instrument_id);
					return (
						<div className="flex flex-col gap-0.5">
							<span className="font-data font-medium text-(--color-foreground)">{row.ticker}</span>
							<span className="text-xs text-(--color-foreground-secondary)">{row.name}</span>
							{syncedPlan && (
								<span
									data-testid={`screener-today-plan-progress-${row.instrument_id}`}
									className="w-fit rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs text-(--brand-accent-stamp-fg)"
								>
									今日计划 · {formatPlanProgressShort(syncedPlan.progress)}
								</span>
							)}
						</div>
					);
				},
			},
			{
				id: "rank_crossing",
				header: "排名穿越 (K₁ / K₂)",
				alwaysVisible: true,
				render: (row) => {
					const src = row.sources.find((s) => s.prev_rank != null || s.rank != null) ?? row.sources[0];
					return (
						<RankCrossingPlot
							prevRank={src?.prev_rank ?? null}
							rank={src?.rank ?? null}
							k1={fixedCrossingThresholds.k1}
							k2={fixedCrossingThresholds.k2}
							maxRank={fixedCrossingThresholds.maxRank}
							instrumentName={`${row.ticker} ${row.name}`}
						/>
					);
				},
			},
			{
				id: "sources",
				header: "筛选变化（按标的聚合）",
				alwaysVisible: true,
				render: (row) => (
					<div className="flex flex-wrap items-center gap-1">
						{row.sources.map((src) => (
							<span
								key={`${src.screener_id}:${src.change_kind}`}
								className={`rounded-(--radius-sm) border px-1.5 py-0.5 text-xs ${
									src.change_kind === "added"
										? "border-(--market-up-fg)/40 bg-(--market-up-stamp-bg) text-(--market-up-fg)"
										: "border-(--market-down-fg)/40 bg-(--market-down-stamp-bg) text-(--market-down-fg)"
								}`}
							>
								{src.screener_name} · {src.change_kind === "added" ? "新增" : "退出"}
							</span>
						))}
					</div>
				),
			},
			{
				id: "sparkline",
				header: "近10日走势",
				alwaysVisible: true,
				render: (row) =>
					row.sparkline_10d.length >= 2 ? (
						<MiniSparkline
							data={row.sparkline_10d}
							width={64}
							height={18}
							trend={sparklineTrend(row.sparkline_10d)}
							ariaLabel={`${row.name} 近10日收盘走势`}
						/>
					) : (
						<span className="text-xs text-(--color-foreground-secondary)">—</span>
					),
			},
			{
				id: "close",
				header: "收盘价",
				numeric: true,
				sortable: true,
				accessor: (row) => row.close ?? -Infinity,
				render: (row) => (row.close !== null ? row.close.toFixed(2) : "—"),
			},
			{
				id: "hit_value",
				header: "命中值 / 阈值",
				alwaysVisible: true,
				numeric: true,
				render: (row) => {
					const primary = row.sources[0];
					if (!primary) return "—";
					const hit = primary.hit_value !== null ? primary.hit_value.toFixed(3) : (primary.score?.toFixed(3) ?? "—");
					const thr = primary.threshold !== null ? ` / 阈值 ${primary.threshold.toFixed(2)}` : "";
					return `${hit}${thr}`;
				},
			},
			{
				id: "comparison",
				header: "比较基准日 / 看图",
				alwaysVisible: true,
				render: (row) => {
					const dates = [...new Set(row.sources.map((s) => s.comparison_date))];
					const chartHref = `/instruments/${row.instrument_id}?tab=chart&source=screener&observeDate=${encodeURIComponent(observationDate)}`;
					const pushScreenerTrail = () => {
						useNavigationTrailStore.getState().pushFrame({
							route: "/markets/screener",
							label: "选股器",
							selectionKey: String(row.instrument_id),
							focusSelector: `[data-testid="screener-open-chart-${row.instrument_id}"]`,
						});
					};
					return (
						<div className="flex flex-col items-start gap-1">
							<span className="font-data text-xs text-(--color-foreground-secondary)">较 {dates.join(" / ")}</span>
							{router ? (
								<Link
									to="/instruments/$id"
									params={{ id: String(row.instrument_id) }}
									search={{ tab: "chart", source: "screener", observeDate: observationDate }}
									data-testid={`screener-open-chart-${row.instrument_id}`}
									data-trail-selection-key={String(row.instrument_id)}
									onClick={pushScreenerTrail}
									className="text-xs text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
								>
									看图（明日候选）→
								</Link>
							) : (
								<a
									href={chartHref}
									data-testid={`screener-open-chart-${row.instrument_id}`}
									data-trail-selection-key={String(row.instrument_id)}
									onClick={pushScreenerTrail}
									className="text-xs text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
								>
									看图（明日候选）→
								</a>
							)}
						</div>
					);
				},
			},
		],
		[
			fixedCrossingThresholds.k1,
			fixedCrossingThresholds.k2,
			fixedCrossingThresholds.maxRank,
			observationDate,
			router,
			signalPlans.byInstrumentId,
		],
	);

	const runColumns = useMemo<readonly DittoTableColumn<ScreenerCandidateResponse>[]>(
		() => [
			{
				id: "rank",
				header: "排名",
				sticky: true,
				alwaysVisible: true,
				numeric: true,
				sortable: true,
				accessor: (row) => row.rank,
				render: (row) => `#${row.rank}`,
			},
			{
				id: "ticker",
				header: "标的",
				alwaysVisible: true,
				sortable: true,
				accessor: (row) => row.ticker,
				render: (row) => {
					const syncedPlan = signalPlans.byInstrumentId.get(row.instrument_id);
					return (
						<div className="flex flex-col gap-0.5">
							<span className="font-data font-medium text-(--color-foreground)">{row.ticker}</span>
							<span className="text-xs text-(--color-foreground-secondary)">{row.name}</span>
							{syncedPlan && (
								<span
									data-testid={`screener-run-plan-progress-${row.instrument_id}`}
									className="w-fit rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs text-(--brand-accent-stamp-fg)"
								>
									今日计划 · {formatPlanProgressShort(syncedPlan.progress)}
								</span>
							)}
						</div>
					);
				},
			},
			{
				id: "rank_crossing",
				header: "排名穿越 (K₁ / K₂)",
				alwaysVisible: true,
				render: (row) => (
					<RankCrossingPlot
						prevRank={row.prev_rank ?? null}
						rank={row.rank}
						k1={fixedCrossingThresholds.k1}
						k2={fixedCrossingThresholds.k2}
						maxRank={fixedCrossingThresholds.maxRank}
						instrumentName={`${row.ticker} ${row.name}`}
						stayDays={row.stay_days}
					/>
				),
			},
			{
				id: "sparkline",
				header: "近10日走势",
				alwaysVisible: true,
				render: (row) =>
					row.sparkline_10d.length >= 2 ? (
						<MiniSparkline
							data={row.sparkline_10d}
							width={64}
							height={18}
							trend={sparklineTrend(row.sparkline_10d)}
							ariaLabel={`${row.name} 近10日收盘走势`}
						/>
					) : (
						"—"
					),
			},
			{
				id: "score",
				header: "综合得分",
				alwaysVisible: true,
				numeric: true,
				sortable: true,
				accessor: (row) => row.score,
				render: (row) => row.score.toFixed(4),
			},
			{
				id: "close",
				header: "收盘价",
				numeric: true,
				sortable: true,
				accessor: (row) => row.close ?? -Infinity,
				render: (row) => (row.close !== null ? row.close.toFixed(2) : "—"),
			},
			{
				id: "hit",
				header: "命中值 / 阈值",
				alwaysVisible: true,
				numeric: true,
				render: (row) =>
					`${row.hit_value !== null ? row.hit_value.toFixed(3) : row.score.toFixed(3)}${row.threshold !== null ? ` / ${row.threshold.toFixed(2)}` : ""}`,
			},
		],
		[
			fixedCrossingThresholds.k1,
			fixedCrossingThresholds.k2,
			fixedCrossingThresholds.maxRank,
			signalPlans.byInstrumentId,
		],
	);

	const statusInfo = changesQuery.data ? CHANGE_STATUS_COPY[changesQuery.data.status] : null;
	const activeRulesCount =
		Number(excludeSt) +
		Number(excludeSuspended) +
		Number(excludeOneWordLimit) +
		Number(excludeUnlock30d) +
		Number(excludeReduce30d) +
		(ruleThreshold.trim() ? 1 : 0);

	const focusedChange = useMemo(
		() =>
			filteredChangeItems.find((item) => item.instrument_id === selectedInstrumentId) ?? filteredChangeItems[0] ?? null,
		[filteredChangeItems, selectedInstrumentId],
	);
	const focusedCandidate = useMemo(
		() => runCandidates.find((item) => item.instrument_id === selectedInstrumentId) ?? runCandidates[0] ?? null,
		[runCandidates, selectedInstrumentId],
	);
	const focusedInstrumentId =
		activeTab === "changes" ? (focusedChange?.instrument_id ?? null) : (focusedCandidate?.instrument_id ?? null);

	const leftPane = (
		<div className="flex min-h-full flex-col bg-(--surface-panel-base)">
			{/* Compact 28px Dual-Temporal & Rank Crossing Legend Strip (keeps table thead <= 145px) */}
			<div
				data-testid="screener-dual-temporal-banner"
				className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) bg-(--surface-canvas) px-4 py-1 text-xs"
			>
				<div className="flex flex-wrap items-center gap-2">
					<span className="font-medium text-(--brand-accent-stamp-fg)">观察中 · 待今日收盘确认 · 最早明日开盘</span>
					<span className="font-tabular text-(--text-tertiary)">
						观察日 {temporalContext?.observation_date ?? observationDate}
						{temporalContext?.earliest_executable_date
							? ` · 最早可执行 ${temporalContext.earliest_executable_date}`
							: ""}
					</span>
					<span aria-hidden="true" className="text-(--border-default)">
						|
					</span>
					<span className="text-(--text-secondary)">今日计划 · 依据昨日收盘（活跃 {activeTodayPlansCount} 笔）</span>
				</div>
				<div className="flex items-center gap-3">
					{statusInfo && activeTab === "changes" && (
						<span data-testid="screener-change-status" className="font-medium text-(--text-primary)">
							{statusInfo.label}
						</span>
					)}
					{activeTab === "changes" && (
						<RankCrossingLegend k1={fixedCrossingThresholds.k1} k2={fixedCrossingThresholds.k2} />
					)}
				</div>
			</div>

			{feedback && (
				<div
					role={feedback.kind === "error" ? "alert" : "status"}
					data-testid="screener-feedback"
					className={`border-b px-4 py-1.5 text-xs ${
						feedback.kind === "error"
							? "border-(--risk-critical-fg)/40 bg-(--risk-critical-bg) text-(--risk-critical-fg)"
							: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-primary)"
					}`}
				>
					{feedback.text}
				</div>
			)}

			{activeTab === "changes" ? (
				<section aria-label="每日新增退出变化清单" className="min-h-0 flex-1">
					{changesQuery.isLoading ? (
						<div className="p-6 text-center text-xs text-(--text-secondary)">正在比对每日固定筛选变化…</div>
					) : changesQuery.isError ? (
						<div role="alert" className="p-(--density-panel-padding) text-xs text-(--risk-critical-fg)">
							读取变化清单失败：{String(changesQuery.error)}
						</div>
					) : (
						<DittoTable
							tableId="screener-changes"
							caption="选股器每日新增与退出变化清单"
							tableAriaLabel="选股器每日新增与退出变化清单"
							rows={filteredChangeItems}
							columns={changeColumns}
							getRowKey={(row) => String(row.instrument_id)}
							showPresetBar={false}
							enableGlobalKeys
							activeRowKey={focusedChange ? String(focusedChange.instrument_id) : null}
							onActiveRowChange={(row) => setSelectedInstrumentId(row.instrument_id)}
							onToggleQuickChart={(row, rowElement) => {
								setReturnFocusEl(rowElement);
								setSelectedInstrumentId(row.instrument_id);
								setQuickChartOpen((prev) => !prev || selectedInstrumentId !== row.instrument_id);
							}}
							emptyMessage={statusInfo ? `${statusInfo.label}：${statusInfo.hint}` : "暂无筛选变化记录。"}
							renderExpandedRow={(row) => (
								<div
									data-testid={`screener-expanded-${row.instrument_id}`}
									className="space-y-2 bg-(--surface-canvas) p-(--density-panel-padding) text-xs"
								>
									<div className="flex flex-wrap items-center justify-between gap-2">
										<span className="font-semibold text-(--text-primary)">
											{row.ticker} {row.name} · 多筛选器命中明细
										</span>
										<button
											type="button"
											onClick={() => {
												setReturnFocusEl(document.activeElement as HTMLElement | null);
												setSelectedInstrumentId(row.instrument_id);
												setQuickChartOpen(true);
											}}
											className="text-(--text-link) underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-(--border-focus)"
										>
											打开右侧联动 K 线（Space）
										</button>
									</div>
									<div className="divide-y divide-(--border-subtle) border-y border-(--border-subtle) bg-(--surface-panel-base)">
										{row.sources.map((src) => (
											<div
												key={`${src.screener_id}:${src.change_kind}`}
												className="flex flex-wrap items-center justify-between gap-2 px-3 py-2"
											>
												<div className="flex flex-wrap items-center gap-2">
													<span className="font-medium text-(--text-primary)">{src.screener_name}</span>
													<span className="font-tabular text-(--text-secondary)">
														{src.change_kind === "added" ? "新增" : "退出"} · {src.current_date} 较{" "}
														{src.comparison_date}
													</span>
													<span className="font-tabular text-(--text-secondary)">
														{src.metric_label || "score"}:{" "}
														{src.hit_value !== null ? src.hit_value.toFixed(3) : (src.score?.toFixed(3) ?? "—")}
														{src.threshold !== null ? `（阈值 ${src.threshold.toFixed(2)}）` : ""}
													</span>
												</div>
												<Button
													size="xs"
													variant="secondary"
													disabled={isHistoricalReadOnly}
													title={isHistoricalReadOnly ? "历史快照只读模式下不可记入次日计划" : undefined}
													data-testid={`screener-plan-btn-${row.instrument_id}-${src.screener_id}`}
													onClick={() => openPlanModalForSource(row, src)}
												>
													记入次日计划
												</Button>
											</div>
										))}
									</div>
								</div>
							)}
						/>
					)}
				</section>
			) : (
				<section aria-label="即时运行候选列表" className="min-h-0 flex-1">
					<DittoTable
						tableId="screener-candidates"
						caption="选股器即时筛选结果"
						tableAriaLabel="选股器即时筛选结果"
						rows={runCandidates}
						columns={runColumns}
						getRowKey={(row) => String(row.instrument_id)}
						showPresetBar
						enableGlobalKeys
						activeRowKey={focusedCandidate ? String(focusedCandidate.instrument_id) : null}
						onActiveRowChange={(row) => setSelectedInstrumentId(row.instrument_id)}
						onToggleQuickChart={(row, rowElement) => {
							setReturnFocusEl(rowElement);
							setSelectedInstrumentId(row.instrument_id);
							setQuickChartOpen(true);
						}}
						emptyMessage="点击右上角「运行筛选」即可按 Block 1+2 规则产出最新候选排名。"
					/>
				</section>
			)}

			{isHistoricalReadOnly && (
				<div className="border-t border-(--border-subtle) p-(--density-panel-padding)">
					<PrivateResearchNotesPanel
						snapshotAsOfDate={clockAsOfDate ?? observationDate}
						subjectType="screener"
						subjectId={screenerId.trim() || "all"}
						isHistoricalMode={isHistoricalReadOnly}
						title="选股私人研究手记（绑定快照日）"
					/>
				</div>
			)}
		</div>
	);

	const rightPane = !quickChartOpen ? (
		<ScreenerInspectorPane
			mode={activeTab}
			focusedChange={focusedChange}
			focusedCandidate={focusedCandidate}
			syncedPlan={focusedInstrumentId !== null ? (signalPlans.byInstrumentId.get(focusedInstrumentId) ?? null) : null}
			k1={fixedCrossingThresholds.k1}
			k2={fixedCrossingThresholds.k2}
			maxRank={fixedCrossingThresholds.maxRank}
			observationDate={observationDate}
			isHistoricalReadOnly={isHistoricalReadOnly}
			onOpenPlanModal={openPlanModalForSource}
			onOpenQuickChart={() => setQuickChartOpen(true)}
		/>
	) : undefined;

	const content = (
		<div
			ref={containerRef}
			data-testid="screener-v2-page"
			className="flex h-full min-h-0 flex-col bg-(--surface-panel-base)"
		>
			{/* V15 Single 48px Hairline Top Control Bar */}
			<header className="flex min-h-[48px] shrink-0 flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) px-4 py-1.5">
				<div className="flex flex-wrap items-center gap-2.5">
					<h1 className="text-xl font-semibold text-(--text-primary)">选股器</h1>
					<SegmentedControl<ScreenerChangeFilter>
						ariaLabel="穿越方向筛选"
						size="xs"
						value={changeFilter}
						onValueChange={(next) => {
							setActiveTab("changes");
							setChangeFilter(next);
						}}
						options={[
							{ value: "all", label: `全部 (${changeItems.length})`, testId: "screener-filter-all" },
							{
								value: "added",
								label: `新增 (${changeItems.filter((i) => i.sources.some((s) => s.change_kind === "added")).length})`,
								testId: "screener-filter-added",
							},
							{
								value: "exited",
								label: `退出 (${changeItems.filter((i) => i.sources.some((s) => s.change_kind === "exited")).length})`,
								testId: "screener-filter-exited",
							},
						]}
					/>
					<button
						type="button"
						aria-pressed={activeTab === "run"}
						onClick={() => setActiveTab(activeTab === "run" ? "changes" : "run")}
						className={`h-7 rounded-(--radius-3) border px-2 text-xs font-medium ${
							activeTab === "run"
								? "border-(--brand-accent) bg-(--interaction-selected-bg) text-(--text-primary)"
								: "border-(--border-subtle) bg-(--surface-panel-base) text-(--text-secondary)"
						}`}
					>
						即时运行 ({runCandidates.length})
					</button>
					<FilterDrawerTrigger
						label={`编辑筛选条件 (${activeRulesCount})`}
						active={rulesDrawerOpen}
						onClick={() => setRulesDrawerOpen((v) => !v)}
						testId="screener-rules-drawer-trigger"
					/>
					{(watchedQuery.data?.length ?? 0) > 0 && (
						<>
							<select
								aria-label="载入已关注筛选器"
								value=""
								onChange={(e) => {
									const picked = watchedQuery.data?.find((item) => item.screener_id === e.currentTarget.value);
									if (!picked) return;
									setScreenerId(picked.screener_id);
									setScreenerName(picked.name);
									setAssetClass(picked.universe.asset_class);
									setExcludeSt(picked.universe.exclude_st);
									setExcludeSuspended(picked.universe.exclude_suspended);
									setExcludeOneWordLimit(picked.universe.exclude_one_word_limit);
									setExcludeUnlock30d(picked.universe.exclude_recent_unlock_30d);
									setExcludeReduce30d(picked.universe.exclude_recent_holder_reduce_30d);
									setMinListingDays(picked.universe.min_listing_days);
									setMinAdv20d(picked.universe.min_adv_20d);
									setTopK(picked.alpha.top_k);
									const f0 = picked.alpha.factors[0];
									if (f0) {
										setFactorName(f0.name);
										setFactorExpression(f0.expression);
										setFactorDirection(f0.direction);
									}
									const r0 = picked.alpha.filter_rules?.[0];
									if (r0) {
										setRuleOperator(r0.operator === "lte" || r0.operator === "lt" ? "lte" : "gte");
										setRuleThreshold(String(r0.threshold));
									} else {
										setRuleOperator("gte");
										setRuleThreshold("");
									}
								}}
								className="h-7 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 text-xs text-(--text-primary)"
							>
								<option value="">已跟踪预设 ({watchedQuery.data?.length ?? 0})</option>
								{(watchedQuery.data ?? []).map((spec) => (
									<option key={spec.screener_id} value={spec.screener_id}>
										{spec.name}
									</option>
								))}
							</select>
							{(watchedQuery.data ?? []).some((s) => s.screener_id === screenerId) && (
								<Button
									type="button"
									size="xs"
									variant="destructive"
									data-testid="screener-delete-watched-btn"
									onClick={() => {
										void deleteWatchedScreener(screenerId)
											.then(() => {
												setFeedback({ kind: "ok", text: `已删除跟踪筛选「${screenerName || screenerId}」。` });
												void queryClient.invalidateQueries({ queryKey: screenerKeys.all });
											})
											.catch((err: unknown) => {
												setFeedback({
													kind: "error",
													text: `删除跟踪筛选失败：${err instanceof Error ? err.message : String(err)}`,
												});
											});
									}}
								>
									删除此跟踪筛选
								</Button>
							)}
						</>
					)}
					{isHistoricalReadOnly && (
						<span
							data-testid="screener-historical-readonly-badge"
							className="rounded-(--radius-2) border border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) px-1.5 py-0.5 text-xs font-medium text-(--risk-medium-fg)"
						>
							历史快照只读（≤ {clockAsOfDate}）
						</span>
					)}
				</div>

				<div className="flex flex-wrap items-center gap-1.5 text-xs">
					<label className="inline-flex items-center gap-1 text-(--text-tertiary)">
						<span>观察日</span>
						<input
							aria-label="选股观察日"
							type="date"
							max={isHistoricalReadOnly && clockAsOfDate ? clockAsOfDate : undefined}
							value={observationDate}
							onChange={(e) => {
								const raw = e.currentTarget.value;
								const clamped = isHistoricalReadOnly && clockAsOfDate && raw > clockAsOfDate ? clockAsOfDate : raw;
								setObservationDate(clamped);
								setLatestRun(null);
							}}
							className="h-7 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 font-data text-xs text-(--text-primary)"
						/>
					</label>
					<Button
						variant="outline"
						size="xs"
						disabled={isHistoricalReadOnly || watchMutation.isPending}
						title={isHistoricalReadOnly ? "历史快照只读模式下不可保存跟踪" : undefined}
						onClick={() => watchMutation.mutate()}
					>
						加入每日跟踪
					</Button>
					<Button
						variant="outline"
						size="xs"
						disabled={isHistoricalReadOnly || draftMutation.isPending}
						title={isHistoricalReadOnly ? "历史快照只读模式下不可创建策略草稿" : undefined}
						onClick={() => draftMutation.mutate()}
						data-testid="screener-to-strategy-draft"
					>
						{draftMutation.isPending ? "转换中…" : "转为策略草稿"}
					</Button>
					<Button
						variant="default"
						size="xs"
						disabled={runMutation.isPending}
						onClick={() => runMutation.mutate()}
						data-testid="screener-run-button"
					>
						{runMutation.isPending ? "运行中…" : isHistoricalReadOnly ? "运行筛选（只读）" : "运行筛选"}
					</Button>
				</div>
			</header>

			{/* Collapsible Block 1 + Block 2 Drawer (collapsed by default -> table thead y <= 145px) */}
			<ScreenerRulesDrawer
				open={rulesDrawerOpen}
				onClose={() => setRulesDrawerOpen(false)}
				watchedScreeners={watchedQuery.data ?? []}
				screenerId={screenerId}
				screenerName={screenerName}
				onScreenerNameChange={setScreenerName}
				assetClass={assetClass}
				onAssetClassChange={setAssetClass}
				minListingDays={minListingDays}
				onMinListingDaysChange={setMinListingDays}
				excludeSt={excludeSt}
				onExcludeStChange={setExcludeSt}
				excludeSuspended={excludeSuspended}
				onExcludeSuspendedChange={setExcludeSuspended}
				excludeOneWordLimit={excludeOneWordLimit}
				onExcludeOneWordLimitChange={setExcludeOneWordLimit}
				excludeUnlock30d={excludeUnlock30d}
				onExcludeUnlock30dChange={setExcludeUnlock30d}
				excludeReduce30d={excludeReduce30d}
				onExcludeReduce30dChange={setExcludeReduce30d}
				factorExpression={factorExpression}
				onFactorExpressionChange={setFactorExpression}
				topK={topK}
				onTopKChange={setTopK}
				factorDirection={factorDirection}
				onFactorDirectionChange={setFactorDirection}
				ruleOperator={ruleOperator}
				onRuleOperatorChange={setRuleOperator}
				ruleThreshold={ruleThreshold}
				onRuleThresholdChange={setRuleThreshold}
				onDeleteWatched={() => {
					void deleteWatchedScreener(screenerId)
						.then(() => {
							setFeedback({ kind: "ok", text: `已删除跟踪筛选「${screenerName || screenerId}」。` });
							void queryClient.invalidateQueries({ queryKey: screenerKeys.all });
						})
						.catch((err: unknown) => {
							setFeedback({
								kind: "error",
								text: `删除跟踪筛选失败：${err instanceof Error ? err.message : String(err)}`,
							});
						});
				}}
			/>

			<div className="min-h-0 flex-1">
				<WorkspaceSplitLayout
					rightWidth="340px"
					left={leftPane}
					right={rightPane}
					leftHint="J/K 扫行 · Enter 展开多源明细 · Space 快查 K 线"
					rightHint="右侧检视排名穿越与决定性条件 · 一键保存观察"
				/>
			</div>

			{/* §1.4 Next-Day Plan Modal with Base UI Dialog focus trap & return-focus + scrollTop preservation */}
			<BaseDialog.Root
				open={planModal !== null}
				onOpenChange={(open) => {
					if (!open && planModal) {
						closePlanModal(planModal.savedScrollTop);
					}
				}}
			>
				{planModal && (
					<BaseDialog.Portal>
						<BaseDialog.Backdrop className="fixed inset-0 z-50 bg-(--surface-overlay)/80" />
						<BaseDialog.Popup
							aria-label="记入次日计划"
							data-testid="screener-next-day-plan-modal"
							finalFocus={planTriggerRef}
							className="fixed top-[50%] left-[50%] z-50 w-full max-w-lg -translate-x-1/2 -translate-y-1/2 rounded-(--radius-md) border border-(--color-border-primary) bg-(--color-surface-2) p-(--density-panel-padding) shadow-lg focus:outline-none"
						>
							<div className="flex items-center justify-between border-b border-(--color-border-subtle) pb-2">
								<BaseDialog.Title className="text-sm font-semibold text-(--color-foreground)">
									记入次日计划 · {planModal.tsCode} {planModal.name}
								</BaseDialog.Title>
								<span className="font-data text-xs text-(--color-foreground-secondary)">观察日 {observationDate}</span>
							</div>

							<div className="mt-3 space-y-3 text-xs">
								<fieldset className="space-y-1.5">
									<legend className="font-medium text-(--color-foreground)">
										引用的筛选依据（默认仅勾选当前展开项）
									</legend>
									{planModal.allSources.map((src) => {
										const checked = planModal.checkedScreenerIds.includes(src.screener_id);
										return (
											<label
												key={src.screener_id}
												className="flex items-center justify-between gap-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2.5 py-1.5"
											>
												<span className="flex items-center gap-2 text-(--color-foreground)">
													<input
														type="checkbox"
														checked={checked}
														onChange={(e) => {
															const next = e.currentTarget.checked
																? [...planModal.checkedScreenerIds, src.screener_id]
																: planModal.checkedScreenerIds.filter((id) => id !== src.screener_id);
															setPlanModal({ ...planModal, checkedScreenerIds: next });
														}}
													/>
													{src.screener_name} · {src.change_kind === "added" ? "新增" : "退出"}
												</span>
												<span className="font-data text-(--color-foreground-secondary)">较 {src.comparison_date}</span>
											</label>
										);
									})}
								</fieldset>

								<label className="grid gap-1 text-(--color-foreground-secondary)">
									账户归属（默认留空 = 纯观察计划，不自动归入 Paper/首页账户）
									<select
										aria-label="次日计划账户归属"
										value={planModal.accountId}
										onChange={(e) => setPlanModal({ ...planModal, accountId: e.currentTarget.value })}
										className={INPUT_CLASS}
									>
										<option value="">纯观察计划（不绑定账户）</option>
										{manualAccounts.map((acc) => (
											<option key={acc.accountId} value={acc.accountId}>
												Manual · {acc.accountName} ({acc.accountId})
											</option>
										))}
									</select>
								</label>

								<div className="space-y-1.5">
									<div className="flex items-center justify-between">
										<label htmlFor="screener-plan-verify-text" className="text-(--color-foreground-secondary)">
											明天要验证什么（手写自由文本，绝不自动解析为机器规则）
										</label>
										<button
											type="button"
											data-testid="screener-adopt-filter-rule"
											onClick={() => {
												const checkedSources = planModal.allSources.filter((src) =>
													planModal.checkedScreenerIds.includes(src.screener_id),
												);
												const ruleText = buildStructuredRuleText(
													checkedSources.length > 0 ? checkedSources : planModal.allSources,
												);
												setPlanModal({ ...planModal, structuredCondition: ruleText });
											}}
											className="text-(--color-accent) underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-(--border-focus)"
										>
											沿用筛选条件
										</button>
									</div>
									<textarea
										id="screener-plan-verify-text"
										rows={3}
										placeholder="留空或手写明天开盘/盘后需要人工验证的价格结构与量价观察…"
										value={planModal.nextDayPlanText}
										onChange={(e) => setPlanModal({ ...planModal, nextDayPlanText: e.currentTarget.value })}
										className={`${INPUT_CLASS} w-full`}
									/>
									{planModal.structuredCondition && (
										<div
											data-testid="screener-structured-condition"
											className="flex items-center justify-between gap-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-2.5 py-1.5 text-(--color-foreground)"
										>
											<span>已绑定结构化条件：{planModal.structuredCondition}</span>
											<button
												type="button"
												onClick={() => setPlanModal({ ...planModal, structuredCondition: null })}
												className="text-(--color-foreground-secondary) underline"
											>
												清除
											</button>
										</div>
									)}
								</div>
							</div>

							<div className="mt-4 flex items-center justify-end gap-2">
								<Button variant="secondary" size="sm" onClick={() => closePlanModal(planModal.savedScrollTop)}>
									取消
								</Button>
								<Button
									variant="default"
									size="sm"
									disabled={
										isHistoricalReadOnly || savePlanMutation.isPending || planModal.checkedScreenerIds.length === 0
									}
									onClick={() => savePlanMutation.mutate(planModal)}
									data-testid="screener-save-plan-submit"
								>
									{savePlanMutation.isPending ? "保存中…" : "保存并返回原行"}
								</Button>
							</div>
						</BaseDialog.Popup>
					</BaseDialog.Portal>
				)}
			</BaseDialog.Root>
		</div>
	);

	if (!renderQuickChartSplit) return content;

	return renderQuickChartSplit({
		children: content,
		open: quickChartOpen && quickChartTarget !== null,
		target: quickChartTarget,
		onClose: () => setQuickChartOpen(false),
		returnFocusEl,
	});
}
