import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { WorkspaceSplitLayout } from "@/components/layout";
import { type SignalPlanDetailResponse, signalPlanQueries } from "@/entities/account";
import { useQueryClockStore } from "@/entities/query-clock";
import { useNavigationTrailStore } from "@/features/navigation";

import { describeApiError } from "@/lib/api-error-text";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { readScopedSessionDraft, writeScopedSessionDraft } from "@/lib/scoped-session-draft";
import { shortIdentity } from "@/lib/short-identity";
import {
	convertScreenerToStrategyDraft,
	deleteWatchedScreener,
	runScreener,
	type ScreenerChangeItemResponse,
	type ScreenerChangeSourceResponse,
	type ScreenerSpecRequest,
	type ScreenerSpecResponse,
	screenerKeys,
	upsertWatchedScreener,
} from "../api/screener";
import type { ScreenerChangeFilter, ScreenerManualAccountOption, ScreenerViewTab } from "../model/screener-view-types";
import { screenerQueries } from "../queries/screener-queries";
import { ScreenerInspectorPane } from "./screener-inspector-pane";
import { type PlanDraftModalState, ScreenerNextDayPlanModal } from "./screener-next-day-plan-modal";
import { ScreenerResultsPane } from "./screener-results-pane";
import { ScreenerRulesDrawer } from "./screener-rules-drawer";
import { ScreenerToolbar } from "./screener-toolbar";

export interface ScreenerQuickChartSlotProps {
	readonly children: ReactNode;
	readonly open: boolean;
	readonly target: {
		readonly instrumentId: number;
		readonly ticker: string;
		readonly name: string;
		readonly observeDate?: string | null;
		readonly onExpand?: () => void;
	} | null;
	readonly onClose: () => void;
	readonly returnFocusEl: HTMLElement | null;
}

export type { ScreenerChangeFilter, ScreenerManualAccountOption, ScreenerViewTab } from "../model/screener-view-types";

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

export interface ScreenerPageProps {
	readonly manualAccounts?: readonly ScreenerManualAccountOption[] | undefined;
	readonly initialVisit?: string | undefined;
	readonly initialInstrument?: number | undefined;
	readonly initialDetail?: boolean | undefined;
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

const CHANGE_STATUS_COPY: Readonly<Record<string, { readonly label: string; readonly hint: string }>> = {
	no_watched_rules: {
		label: "尚未配置跟踪规则",
		hint: "当前有 0 条每日跟踪规则。你可以先「运行一次（不增加跟踪）」查看即时候选，或将当前条件「加入每日跟踪」等待收盘自动比对。",
	},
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

const defaultRules = {
	screenerId: "screener-momentum-clean",
	screenerName: "动量与排雷精选",
	assetClass: "stock" as "stock" | "etf",
	excludeSt: true,
	excludeSuspended: true,
	excludeOneWordLimit: true,
	excludeUnlock30d: true,
	excludeReduce30d: false,
	minListingDays: 60,
	minAdv20d: 10_000_000,
	factorName: "mom_20d",
	factorExpression: "ts_pct_change(close, 20)",
	factorDirection: "desc" as "desc" | "asc",
	topK: 20,
	ruleThreshold: "",
	ruleOperator: "gte" as "gte" | "lte",
};

interface ScreenerVisit {
	readonly rules: typeof defaultRules;
	readonly snapshot: Awaited<ReturnType<typeof runScreener>>;
}

export function ScreenerPage({
	manualAccounts = [],
	initialVisit,
	initialInstrument,
	initialDetail,
	initialFilter = "all",
	onFilterChange,
	initialTab = "changes",
	onTabChange,
	onRecordNextDayPlan,
	onNavigateToStrategyDraft,
	renderQuickChartSplit,
}: ScreenerPageProps = {}) {
	const queryClient = useQueryClient();
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockPhase = useQueryClockStore((s) => (s.mode === "historical" ? s.phase : s.livePhase));
	const clockLiveDate = useQueryClockStore((s) => s.liveDate);
	const isHistoricalReadOnly = clockMode === "historical";
	const containerRef = useRef<HTMLDivElement | null>(null);
	const planTriggerRef = useRef<HTMLElement | null>(null);

	const effectiveClockDate = clockMode === "historical" ? (clockAsOfDate ?? "") : (clockLiveDate ?? "");
	// Keep the submitted rules and result together in this tab. History only carries a lookup key.
	const visitClock = screenerKeys.clock(clockMode, effectiveClockDate, clockPhase);
	const [restored] = useState(() => {
		if (initialTab !== "run" || !initialVisit || !initialInstrument) return;
		const record = queryClient.getQueryState<ScreenerVisit>(
			screenerKeys.visit(initialVisit, initialInstrument, visitClock),
		);
		return record?.isInvalidated ? undefined : record?.data;
	});
	const screenerObsScope = useMemo(
		() => ({
			task: "screener-observation-date",
			accountId: "global",
			objectId: "screener",
			clockKey: `${clockMode}:${clockMode === "historical" ? (clockAsOfDate ?? "") : "live"}`,
			version: 1,
		}),
		[clockAsOfDate, clockMode],
	);
	const initialObsDate = useMemo(() => {
		const saved = readScopedSessionDraft<{ observationDate: string }>(screenerObsScope);
		if (saved.draft?.payload.observationDate) return saved.draft.payload.observationDate;
		return clockMode === "historical" && clockAsOfDate ? clockAsOfDate : (clockLiveDate ?? "");
	}, [clockAsOfDate, clockLiveDate, clockMode, screenerObsScope]);
	const [requestedDate, setObservationDate] = useState(restored?.snapshot.trade_date ?? initialObsDate);
	const [activeTab, setActiveTabState] = useState<ScreenerViewTab>(initialTab);
	const [changeFilter, setChangeFilterState] = useState<ScreenerChangeFilter>(initialFilter);
	const [rulesDrawerOpen, setRulesDrawerOpen] = useState(false);

	useEffect(() => {
		if (!rulesDrawerOpen) return;
		return attachGlobalShortcuts({
			priority: "default",
			onEscape: () => {
				setRulesDrawerOpen(false);
				return true;
			},
		});
	}, [rulesDrawerOpen]);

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

	const [rules, setRules] = useState(restored?.rules ?? defaultRules);
	const {
		screenerId,
		screenerName,
		assetClass,
		excludeSt,
		excludeSuspended,
		excludeOneWordLimit,
		excludeUnlock30d,
		excludeReduce30d,
		minListingDays,
		minAdv20d,
		factorName,
		factorExpression,
		factorDirection,
		topK,
		ruleThreshold,
		ruleOperator,
	} = rules;

	const [selectedInstrumentId, setSelectedInstrumentId] = useState<number | null>(initialInstrument ?? null);
	const [quickChartOpen, setQuickChartOpen] = useState(false);
	const [returnFocusEl, setReturnFocusEl] = useState<HTMLElement | null>(null);
	const [planModal, setPlanModal] = useState<PlanDraftModalState | null>(null);
	const [feedback, setFeedback] = useState<{ readonly kind: "ok" | "error"; readonly text: string } | null>(null);
	const [run, setLatestRun] = useState(() =>
		restored && initialVisit ? { snapshot: restored.snapshot, visit: initialVisit } : null,
	);
	const savedRun = run?.snapshot;
	const clearRun = () => {
		if (initialVisit && initialInstrument)
			queryClient.removeQueries({
				queryKey: screenerKeys.visit(initialVisit, initialInstrument, visitClock),
				exact: true,
			});
		setLatestRun(null);
		setFeedback(null);
		setQuickChartOpen(false);
	};
	const changeRules = (patch: Partial<typeof defaultRules>) => {
		clearRun();
		setRules({ ...rules, ...patch });
	};

	const observationDate = effectiveClockDate && requestedDate > effectiveClockDate ? effectiveClockDate : requestedDate;
	const observationPhase = !effectiveClockDate
		? null
		: observationDate < effectiveClockDate
			? "POST_CLOSE"
			: clockPhase;
	// Candidates follow the observation date. Existing plans follow the workspace clock across accounts.
	const signalPlans = useQuery(
		signalPlanQueries.list(
			{ valuation: { asOfDate: effectiveClockDate, phase: clockPhase, historical: isHistoricalReadOnly } },
			{ enabled: Boolean(effectiveClockDate), isReopening: isHistoricalReadOnly },
		),
	);
	const latestRun =
		savedRun?.trade_date === observationDate && savedRun.as_of_phase === observationPhase ? savedRun : null;
	const prevClock = useRef({ clockMode, effectiveClockDate, clockPhase });
	useEffect(() => {
		const previous = prevClock.current;
		const changedDay = previous.clockMode !== clockMode || previous.effectiveClockDate !== effectiveClockDate;
		if (!changedDay && previous.clockPhase === clockPhase) return;
		prevClock.current = { clockMode, effectiveClockDate, clockPhase };
		if (previous.clockMode === "live" && !previous.effectiveClockDate && clockMode === "live") {
			if (effectiveClockDate && !requestedDate) setObservationDate(effectiveClockDate);
			return;
		}
		setLatestRun(null);
		setFeedback(null);
		setPlanModal(null);
		setSelectedInstrumentId(null);
		setQuickChartOpen(false);
		if (changedDay && effectiveClockDate) setObservationDate(effectiveClockDate);
	}, [clockMode, clockPhase, effectiveClockDate, requestedDate]);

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

	const watchedQuery = useQuery(screenerQueries.watched(true));
	const changesQuery = useQuery(
		screenerQueries.dailyChanges({
			observationDate,
			phase: observationPhase,
			clockMode,
			clockAsOfDate,
		}),
	);

	const handleLoadWatched = (picked: ScreenerSpecResponse) => {
		const factor = picked.alpha.factors[0];
		const filter = picked.alpha.filter_rules?.[0];
		changeRules({
			screenerId: picked.screener_id,
			screenerName: picked.name,
			assetClass: picked.universe.asset_class,
			excludeSt: picked.universe.exclude_st,
			excludeSuspended: picked.universe.exclude_suspended,
			excludeOneWordLimit: picked.universe.exclude_one_word_limit,
			excludeUnlock30d: picked.universe.exclude_recent_unlock_30d,
			excludeReduce30d: picked.universe.exclude_recent_holder_reduce_30d,
			minListingDays: picked.universe.min_listing_days,
			minAdv20d: picked.universe.min_adv_20d,
			topK: picked.alpha.top_k,
			factorName: factor?.name ?? defaultRules.factorName,
			factorExpression: factor?.expression ?? defaultRules.factorExpression,
			factorDirection: factor?.direction ?? defaultRules.factorDirection,
			ruleOperator: filter?.operator === "lte" || filter?.operator === "lt" ? "lte" : "gte",
			ruleThreshold: filter ? String(filter.threshold) : "",
		});
	};

	const handleDeleteWatched = useCallback(() => {
		void deleteWatchedScreener(screenerId)
			.then(() => {
				setFeedback({ kind: "ok", text: `已删除跟踪筛选「${screenerName || screenerId}」。` });
				void queryClient.invalidateQueries({ queryKey: screenerKeys.all });
			})
			.catch((err: unknown) => {
				setFeedback({ kind: "error", text: `删除跟踪筛选失败：${describeApiError(err)}` });
			});
	}, [queryClient, screenerId, screenerName]);

	const runMutation = useMutation({
		mutationFn: (request: {
			rules: typeof defaultRules;
			clock: string;
			spec: ScreenerSpecRequest;
			day: string;
			phase: typeof observationPhase;
			save: boolean;
		}) => {
			if (!request.day || !request.phase) throw new Error("选股时点待确认");
			return runScreener({
				spec: request.spec,
				as_of_date: request.day,
				phase: request.phase,
				save_run: request.save,
			});
		},
		onSuccess: (snapshot, request) => {
			if (
				request.rules !== rules ||
				request.clock !== visitClock ||
				snapshot.trade_date !== observationDate ||
				snapshot.as_of_phase !== observationPhase
			)
				return;
			setLatestRun({ snapshot, visit: crypto.randomUUID() });
			setActiveTab("run");
			setFeedback({
				kind: "ok",
				text: `已完成筛选运行 ${snapshot.run_id}，共命中 ${snapshot.candidates.length} 只标的。`,
			});
			void queryClient.invalidateQueries({ queryKey: screenerKeys.changes(observationDate) });
		},
		onError: (err, request) => {
			if (request.rules !== rules || request.clock !== visitClock || request.day !== observationDate) return;
			setFeedback({ kind: "error", text: `本次筛选未完成。${describeApiError(err)}` });
		},
	});

	const watchMutation = useMutation({
		mutationFn: () => upsertWatchedScreener({ spec: currentSpec, enabled: true }),
		onSuccess: (saved) => {
			setFeedback({ kind: "ok", text: `已将「${saved.name}」加入每日收盘固定跟踪清单。` });
			void queryClient.invalidateQueries({ queryKey: screenerKeys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `保存跟踪筛选失败：${describeApiError(err)}` });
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
			setFeedback({ kind: "error", text: `转为策略草稿失败：${describeApiError(err)}` });
		},
	});

	const savePlanMutation = useMutation({
		mutationFn: async (modal: PlanDraftModalState) => {
			if (!onRecordNextDayPlan) throw new Error("未配置次日计划保存入口");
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
				structuredCondition: modal.structuredCondition,
			});
		},
		onSuccess: (receipt, modal) => {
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
			setFeedback({ kind: "error", text: `保存次日计划失败：${describeApiError(err)}` });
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
				checkedScreenerIds: [clickedSource.screener_id],
				accountId: "",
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
		return changeItems.flatMap((item) => {
			const matches = item.sources.filter((src) => src.change_kind === changeFilter);
			if (!matches.length) return [];
			// Retain the complete provenance for the plan modal, with the selected direction first.
			return [{ ...item, sources: [...matches, ...item.sources.filter((src) => src.change_kind !== changeFilter)] }];
		});
	}, [changeFilter, changeItems]);
	const runCandidates = latestRun?.candidates ?? [];

	const fixedCrossingThresholds = useMemo(() => {
		const onRun = activeTab === "run";
		const k1 = onRun ? (latestRun?.entry_rank_threshold ?? 10) : 10;
		const k2 = onRun ? (latestRun?.exit_rank_threshold ?? 30) : 30;
		const ranks = onRun ? runCandidates : changeItems.flatMap((row) => row.sources);
		let maxRank = Math.max(50, k2 + 15);
		for (const row of ranks)
			maxRank = Math.max(maxRank, row.rank ?? 0, row.prev_rank ?? 0, (row.exit_rank_threshold ?? 0) + 15);
		return { k1, k2, maxRank };
	}, [activeTab, changeItems, runCandidates, latestRun]);

	const temporalContext = activeTab === "run" ? latestRun?.temporal_context : changesQuery.data?.temporal_context;
	const { plansByInstrumentId, planSummary } = useMemo(() => {
		const plansByInstrumentId = new Map<number, SignalPlanDetailResponse[]>();
		if (!effectiveClockDate) return { plansByInstrumentId, planSummary: "计划时点待核" };
		if (signalPlans.isError) return { plansByInstrumentId, planSummary: null };
		if (!signalPlans.data || signalPlans.fetchStatus !== "idle")
			return { plansByInstrumentId, planSummary: "正在核对计划" };
		let active = 0;
		for (const plan of signalPlans.data) {
			const group = plansByInstrumentId.get(plan.instrument_id);
			if (group) group.push(plan);
			else plansByInstrumentId.set(plan.instrument_id, [plan]);
			if (plan.status !== "vetoed") active++;
		}
		const planSummary = isHistoricalReadOnly
			? `历史计划 · 可见版本 ${signalPlans.data.length} 笔，登记进度请按账户核对`
			: `今日计划 · 依据前一交易日收盘（各期活跃 ${active} 笔）`;
		return { plansByInstrumentId, planSummary };
	}, [effectiveClockDate, isHistoricalReadOnly, signalPlans.data, signalPlans.fetchStatus, signalPlans.isError]);

	const router = useRouter({ warn: false });
	const visit = activeTab === "run" && latestRun ? run?.visit : undefined;
	const openChart = useCallback(
		(instrumentId: number, expanded: boolean) => {
			if (visit && latestRun)
				queryClient.setQueryData<ScreenerVisit>(screenerKeys.visit(visit, instrumentId, visitClock), {
					rules,
					snapshot: latestRun,
				});
			const search = { tab: activeTab, filter: changeFilter, row: instrumentId, detail: expanded, visit };
			useNavigationTrailStore.getState().pushFrame({
				route: "/markets/screener",
				destination: `/instruments/${instrumentId}`,
				search,
				label: "选股器",
				selectionKey: String(instrumentId),
				focusSelector: `[data-row-key="${instrumentId}"]`,
			});
			if (router)
				void router.navigate({ to: "/markets/screener", search, replace: true, resetScroll: false }).then(() =>
					router.navigate({
						to: "/instruments/$id",
						params: { id: String(instrumentId) },
						search: { tab: "chart", source: "screener", observeDate: observationDate, visit },
					}),
				);
		},
		[activeTab, changeFilter, observationDate, router, latestRun, queryClient, rules, visitClock, visit],
	);
	const quickChartTarget = useMemo(() => {
		if (selectedInstrumentId === null) return null;
		const onExpand = () =>
			openChart(selectedInstrumentId, returnFocusEl?.closest("tr")?.dataset["expanded"] === "true");
		const fromChanges =
			activeTab === "changes" && changeItems.find((item) => item.instrument_id === selectedInstrumentId);
		if (fromChanges) {
			return {
				onExpand,
				instrumentId: fromChanges.instrument_id,
				ticker: fromChanges.ticker,
				name: fromChanges.name,
				observeDate: observationDate,
			};
		}
		const fromRun = runCandidates.find((item) => item.instrument_id === selectedInstrumentId);
		if (fromRun) {
			return {
				onExpand,
				instrumentId: fromRun.instrument_id,
				ticker: fromRun.ticker,
				name: fromRun.name,
				observeDate: observationDate,
			};
		}
		return null;
	}, [activeTab, changeItems, observationDate, runCandidates, selectedInstrumentId, openChart, returnFocusEl]);

	const statusInfo = changesQuery.data ? (CHANGE_STATUS_COPY[changesQuery.data.status] ?? null) : null;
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

	const handleToggleQuickChart = useCallback(
		(instrumentId: number, rowElement: HTMLElement | null, forceOpen = false) => {
			setReturnFocusEl(rowElement);
			setSelectedInstrumentId(instrumentId);
			setQuickChartOpen((prev) => (forceOpen ? true : !prev || selectedInstrumentId !== instrumentId));
		},
		[selectedInstrumentId],
	);

	const priceLabel = observationPhase === "POST_CLOSE" ? "收盘价" : "观察价";
	const leftPane = (
		<ScreenerResultsPane
			priceLabel={priceLabel}
			observationPhase={observationPhase}
			hasObservation={
				activeTab === "changes"
					? Boolean(
							changesQuery.data &&
								changesQuery.data.status !== "waiting_close" &&
								changesQuery.data.status !== "no_watched_rules",
						)
					: Boolean(latestRun)
			}
			changesStatus={changesQuery.data?.status ?? null}
			watchedIsError={watchedQuery.isError}
			watchedError={watchedQuery.error}
			onRetryWatched={() => void watchedQuery.refetch()}
			onRunOnceWithoutWatch={() => {
				if (latestRun) clearRun();
				else setFeedback(null);
				runMutation.mutate({
					rules,
					clock: visitClock,
					spec: currentSpec,
					day: observationDate,
					phase: observationPhase,
					save: false,
				});
			}}
			onAddDailyWatch={() => watchMutation.mutate()}
			watchPending={watchMutation.isPending}
			restoredInstrument={initialDetail ? (initialInstrument ?? null) : null}
			activeTab={activeTab}
			observationDate={observationDate}
			temporalContext={temporalContext}
			planSummary={
				planSummary ?? (
					<span role="alert" className="text-(--status-warn-fg)">
						{effectiveClockDate} {clockPhase === "PRE_OPEN" ? "盘前" : "盘后"} · 全账户计划读取失败，已有计划待核。{" "}
						<button
							type="button"
							className="min-h-6 text-(--text-link) underline"
							disabled={signalPlans.isFetching}
							onClick={() => void signalPlans.refetch()}
						>
							重查计划列表
						</button>
					</span>
				)
			}
			statusInfo={statusInfo}
			fixedCrossingThresholds={fixedCrossingThresholds}
			feedback={
				feedback ??
				(activeTab === "run" && initialVisit && !latestRun && !runMutation.isPending
					? {
							kind: "error",
							text: "原筛选未恢复。访问记录已失效，或条件、时点已变化。请核对后重新运行筛选。",
						}
					: null)
			}
			changesIsLoading={changesQuery.isLoading}
			changesIsError={changesQuery.isError}
			changesError={changesQuery.error}
			filteredChangeItems={filteredChangeItems}
			runPending={runMutation.isPending}
			runCandidates={runCandidates}
			focusedChange={focusedChange}
			focusedCandidate={focusedCandidate}
			selectedInstrumentId={selectedInstrumentId}
			plansByInstrumentId={plansByInstrumentId}
			isHistoricalReadOnly={isHistoricalReadOnly}
			clockAsOfDate={clockAsOfDate}
			screenerId={screenerId}
			onSelectInstrument={setSelectedInstrumentId}
			onOpenChart={openChart}
			onToggleQuickChart={handleToggleQuickChart}
			onOpenPlanModal={openPlanModalForSource}
		/>
	);

	const rightPane = !quickChartOpen ? (
		<ScreenerInspectorPane
			visit={visit}
			priceLabel={priceLabel}
			mode={activeTab}
			focusedChange={focusedChange}
			focusedCandidate={focusedCandidate}
			manualAccounts={manualAccounts}
			plans={focusedInstrumentId !== null ? plansByInstrumentId.get(focusedInstrumentId) : undefined}
			k1={focusedChange?.sources[0]?.entry_rank_threshold ?? fixedCrossingThresholds.k1}
			k2={focusedChange?.sources[0]?.exit_rank_threshold ?? fixedCrossingThresholds.k2}
			maxRank={fixedCrossingThresholds.maxRank}
			observationDate={observationDate}
			observationPhase={observationPhase}
			earliestExecutableDate={temporalContext?.earliest_executable_date ?? null}
			isHistoricalReadOnly={isHistoricalReadOnly}
			onOpenPlanModal={openPlanModalForSource}
			onOpenChart={openChart}
			onOpenQuickChart={() => {
				setSelectedInstrumentId(focusedInstrumentId);
				setQuickChartOpen(true);
			}}
		/>
	) : undefined;

	const content = (
		<div
			ref={containerRef}
			data-testid="screener-v2-page"
			className="flex h-full min-h-0 flex-col bg-(--surface-panel-base)"
		>
			<ScreenerToolbar
				changeFilter={changeFilter}
				onSelectChangeFilter={(next) => {
					setActiveTab("changes");
					setChangeFilter(next);
				}}
				changeItems={changeItems}
				activeTab={activeTab}
				onToggleRunTab={() => setActiveTab(activeTab === "run" ? "changes" : "run")}
				runCandidatesCount={latestRun ? runCandidates.length : null}
				activeRulesCount={activeRulesCount}
				rulesDrawerOpen={rulesDrawerOpen}
				onToggleRulesDrawer={() => setRulesDrawerOpen((v) => !v)}
				watchedScreeners={watchedQuery.data ?? []}
				currentScreenerId={screenerId}
				onLoadWatched={handleLoadWatched}
				onDeleteWatched={handleDeleteWatched}
				isHistoricalReadOnly={isHistoricalReadOnly}
				clockAsOfDate={clockAsOfDate}
				observationDate={observationDate}
				onObservationDateChange={(raw) => {
					const clamped = effectiveClockDate && raw > effectiveClockDate ? effectiveClockDate : raw;
					setObservationDate(clamped);
					writeScopedSessionDraft(screenerObsScope, { observationDate: clamped }, `选股观察日 ${clamped}`);
					clearRun();
				}}
				watchPending={watchMutation.isPending}
				onWatch={() => watchMutation.mutate()}
				draftPending={draftMutation.isPending}
				onConvertToDraft={() => draftMutation.mutate()}
				runPending={runMutation.isPending}
				onRunScreener={() => {
					if (latestRun) clearRun();
					else setFeedback(null);
					runMutation.mutate({
						rules,
						clock: visitClock,
						spec: currentSpec,
						day: observationDate,
						phase: observationPhase,
						save: !isHistoricalReadOnly,
					});
				}}
			/>

			<ScreenerRulesDrawer
				open={rulesDrawerOpen}
				onClose={() => setRulesDrawerOpen(false)}
				watchedScreeners={watchedQuery.data ?? []}
				screenerId={screenerId}
				screenerName={screenerName}
				onScreenerNameChange={(screenerName) => changeRules({ screenerName })}
				assetClass={assetClass}
				onAssetClassChange={(assetClass) => changeRules({ assetClass })}
				minListingDays={minListingDays}
				onMinListingDaysChange={(minListingDays) => changeRules({ minListingDays })}
				excludeSt={excludeSt}
				onExcludeStChange={(excludeSt) => changeRules({ excludeSt })}
				excludeSuspended={excludeSuspended}
				onExcludeSuspendedChange={(excludeSuspended) => changeRules({ excludeSuspended })}
				excludeOneWordLimit={excludeOneWordLimit}
				onExcludeOneWordLimitChange={(excludeOneWordLimit) => changeRules({ excludeOneWordLimit })}
				excludeUnlock30d={excludeUnlock30d}
				onExcludeUnlock30dChange={(excludeUnlock30d) => changeRules({ excludeUnlock30d })}
				excludeReduce30d={excludeReduce30d}
				onExcludeReduce30dChange={(excludeReduce30d) => changeRules({ excludeReduce30d })}
				factorExpression={factorExpression}
				onFactorExpressionChange={(factorExpression) => changeRules({ factorExpression })}
				topK={topK}
				onTopKChange={(topK) => changeRules({ topK })}
				factorDirection={factorDirection}
				onFactorDirectionChange={(factorDirection) => changeRules({ factorDirection })}
				ruleOperator={ruleOperator}
				onRuleOperatorChange={(ruleOperator) => changeRules({ ruleOperator })}
				ruleThreshold={ruleThreshold}
				onRuleThresholdChange={(ruleThreshold) => changeRules({ ruleThreshold })}
				onDeleteWatched={handleDeleteWatched}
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

			<ScreenerNextDayPlanModal
				planModal={planModal}
				observationDate={observationDate}
				manualAccounts={manualAccounts}
				isHistoricalReadOnly={isHistoricalReadOnly}
				isSaving={savePlanMutation.isPending}
				finalFocusRef={planTriggerRef}
				onChangeModal={setPlanModal}
				onClose={closePlanModal}
				onSubmit={(modal) => savePlanMutation.mutate(modal)}
			/>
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
