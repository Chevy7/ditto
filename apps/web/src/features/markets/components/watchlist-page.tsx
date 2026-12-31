import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { HistoricalIndependentBanner } from "@/components/domain";
import { PageActionBar } from "@/components/domain/page-action-overlay";
import { HairlineBand, HairlineBandCell, WorkspaceSplitLayout } from "@/components/layout";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { formatPlanProgressShort, useSignalPlansProgress } from "@/entities/account";
import {
	deleteWatchlistItem,
	instrumentCaption,
	instrumentEntityQueries,
	type UpsertWatchlistItemInput,
	upsertWatchlistItem,
	useInstrumentLabels,
	useLiveQuotes,
	type WatchlistItemResponse,
	watchlistItemsKeys,
} from "@/entities/instrument";
import { useNavigationTrailStore } from "@/features/navigation";
import { selectQueryClockKey, useQueryClockStore } from "@/features/shell";
import { useMeasuredRead } from "@/hooks/use-measured-read";
import { ActionDiagnostic } from "@/lib/error-boundary";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import type { WatchlistQuoteItem, WatchlistQuotesMode } from "../api/watchlist-quotes";
import { marketsQueries } from "../queries/markets-queries";
import type {
	MarketCatalogInstrument,
	MarketObservationDatesQuery,
	WatchlistEntryFn,
	WatchlistSearchFn,
} from "./market-view-contracts";
import { observationDatesLabel } from "./market-view-contracts";
import { NextDayPlanPanel } from "./next-day-plan-panel";
import { WatchlistEntryRow, weekdayLabel } from "./watchlist-entry-row";
import { WatchlistInspectorPane } from "./watchlist-inspector-pane";
import { WatchlistOverlay, type WatchlistOverlayId } from "./watchlist-overlay";
import { WatchlistSearchForm } from "./watchlist-search-form";

const watchlistActions = [
	{ id: "add-instrument", label: "添加标的" },
	{ id: "bulk-delete", label: "批量删除" },
] as const;

const SELECTED_ID_STORAGE_KEY = "ditto.watchlist-selected-id.v1";
const MODE_STORAGE_KEY = "ditto.watchlist-mode.v1";

function RecentVisitedInstruments() {
	const frames = useNavigationTrailStore((s) => s.frames);
	const recent = useMemo(() => {
		const seen = new Set<string>();
		const items: { readonly id: string; readonly label: string }[] = [];
		for (let i = frames.length - 1; i >= 0 && items.length < 5; i -= 1) {
			const frame = frames[i];
			const match = /^\/instruments\/(\d+)$/.exec(frame?.destination ?? frame?.route ?? "");
			const id = match?.[1];
			if (!id || seen.has(id)) continue;
			seen.add(id);
			items.push({ id, label: frame?.label && frame.label !== "自选清单" ? frame.label : `标的 #${id}` });
		}
		return items;
	}, [frames]);
	if (recent.length === 0) return null;
	return (
		<div data-testid="watchlist-recent-visited" className="space-y-1.5 border-t border-(--border-subtle) pt-3">
			<p className="text-xs font-medium text-(--text-secondary)">最近访问</p>
			<div className="flex flex-wrap gap-1.5">
				{recent.map((item) => (
					<a
						key={item.id}
						href={`/instruments/${item.id}?tab=chart`}
						className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-2 py-1 text-xs text-(--text-primary) hover:bg-(--surface-hover)"
					>
						{item.label}
					</a>
				))}
			</div>
		</div>
	);
}

function readStoredMode(): WatchlistQuotesMode {
	try {
		return window.sessionStorage.getItem(MODE_STORAGE_KEY) === "common_date" ? "common_date" : "latest";
	} catch {
		return "latest";
	}
}

function readStoredSelectedId(ids: readonly number[]): number | null {
	try {
		const raw = window.sessionStorage.getItem(SELECTED_ID_STORAGE_KEY);
		if (!raw) return ids[0] ?? null;
		const parsed = Number(raw);
		return ids.includes(parsed) ? parsed : (ids[0] ?? null);
	} catch {
		return ids[0] ?? null;
	}
}

export interface WatchlistQuickChartTarget {
	readonly instrumentId: number;
	readonly ticker: string;
	readonly name: string;
	readonly observeDate?: string | null;
}

export interface WatchlistQuickChartSlotProps {
	readonly children: ReactNode;
	readonly open: boolean;
	readonly target: WatchlistQuickChartTarget | null;
	readonly onClose: () => void;
	readonly returnFocusEl: HTMLElement | null;
}

export function WatchlistPage({
	resolveEntry,
	searchCatalog,
	observationQuery,
	renderQuickChartSplit,
	sourceJudgmentId = "",
	returnReviewId = "",
}: {
	readonly resolveEntry: WatchlistEntryFn;
	readonly searchCatalog: WatchlistSearchFn;
	readonly observationQuery: MarketObservationDatesQuery;
	readonly renderQuickChartSplit?: (props: WatchlistQuickChartSlotProps) => ReactNode;
	readonly sourceJudgmentId?: string;
	readonly returnReviewId?: string;
}) {
	const queryClient = useQueryClient();
	const navigate = useNavigate();
	const [mode, setMode] = useState<WatchlistQuotesMode>(readStoredMode);
	const [selectedId, setSelectedId] = useState<number | null>(() => readStoredSelectedId([]));
	const [editingPlanInInspector, setEditingPlanInInspector] = useState(false);
	const [nextDayPlanDrawerOpen, setNextDayPlanDrawerOpen] = useState<boolean>(() =>
		Boolean(sourceJudgmentId || returnReviewId),
	);
	const [drawerAddOpen, setDrawerAddOpen] = useState(false);
	const [quickChartOpen, setQuickChartOpen] = useState(false);
	const [activeOverlay, setActiveOverlay] = useState<WatchlistOverlayId | null>(null);
	const [resolvedMeta, setResolvedMeta] = useState<Readonly<Record<number, MarketCatalogInstrument>>>({});
	const rowRefs = useRef<Map<number, HTMLElement>>(new Map());

	const clockMode = useQueryClockStore((state) => state.mode);
	const clockAsOfDate = useQueryClockStore((state) => state.asOfDate);
	const clockPhase = useQueryClockStore((state) => state.phase);
	const clockLiveDate = useQueryClockStore((state) => state.liveDate);
	const clockLivePhase = useQueryClockStore((state) => state.livePhase);
	const clockKey = selectQueryClockKey({
		mode: clockMode,
		asOfDate: clockAsOfDate,
		phase: clockPhase,
		liveDate: clockLiveDate,
		livePhase: clockLivePhase,
	});

	const { query: sqliteItemsQuery, retry: retryList } = useMeasuredRead("watchlist", (beginRead) =>
		instrumentEntityQueries.watchlistItems({ retry: false, beginRead }),
	);
	const listReady = sqliteItemsQuery.isSuccess;
	const [clearSelection, setClearSelection] = useState<readonly number[]>([]);
	const listUpdated = sqliteItemsQuery.dataUpdatedAt;
	const isHistoricalClock = clockMode === "historical";
	const planDate = isHistoricalClock ? clockAsOfDate : clockLiveDate;
	const signalPlansProgress = useSignalPlansProgress({
		enabled: !!planDate,
		isReopening: true,
		valuation: planDate ? { asOfDate: planDate, phase: clockKey.phase, historical: isHistoricalClock } : undefined,
	});
	const [showPlans, setShowPlans] = useState(false);
	const planTrigger = useRef<HTMLButtonElement>(null);
	const { query: planQuery } = signalPlansProgress;
	const plansReady = !!planDate && planQuery.isSuccess && planQuery.fetchStatus === "idle";
	const plans = plansReady ? signalPlansProgress.plans : [];
	// This cross-account read verifies versions only. The local item also embeds live progress.
	const liveProgress = plansReady && !isHistoricalClock ? signalPlansProgress.byInstrumentId : undefined;
	const planNames = useInstrumentLabels(showPlans ? plans.map((p) => p.instrument_id) : []);

	const sqliteItemById = useMemo(() => {
		const map = new Map<number, WatchlistItemResponse>();
		for (const item of sqliteItemsQuery.data ?? []) {
			map.set(
				item.instrument_id,
				!liveProgress && item.today_plan_progress ? { ...item, today_plan_progress: null } : item,
			);
		}
		return map;
	}, [sqliteItemsQuery.data, liveProgress]);

	const ids = useMemo<number[]>(() => {
		const seen = new Set<number>();
		const ordered: number[] = [];
		for (const item of sqliteItemsQuery.data ?? []) {
			if (!seen.has(item.instrument_id)) {
				seen.add(item.instrument_id);
				ordered.push(item.instrument_id);
			}
		}
		return ordered;
	}, [sqliteItemsQuery.data]);

	useEffect(() => {
		if (!listReady) return;
		if (ids.length === 0) {
			setSelectedId(null);
			setQuickChartOpen(false);
		} else if (selectedId === null || !ids.includes(selectedId)) {
			setSelectedId(readStoredSelectedId(ids));
		}
	}, [ids, selectedId, listReady]);

	const upsertMutation = useMutation({
		mutationFn: ({ instrumentId, body }: { readonly instrumentId: number; readonly body: UpsertWatchlistItemInput }) =>
			upsertWatchlistItem(instrumentId, body),
		onSuccess: async (_, variables) => {
			await queryClient.invalidateQueries({ queryKey: watchlistItemsKeys.all });
			setSelectedId(variables.instrumentId);
			setActiveOverlay(null);
		},
	});

	const deleteMutation = useMutation({
		mutationFn: (instrumentId: number) => deleteWatchlistItem(instrumentId),
		onSettled: () => queryClient.invalidateQueries({ queryKey: watchlistItemsKeys.all }),
	});

	const clearAllMutation = useMutation({
		mutationFn: async (targetIds: readonly number[]) => {
			const outcomes = await Promise.allSettled(targetIds.map(deleteWatchlistItem));
			const failed = outcomes.find((outcome) => outcome.status === "rejected");
			if (failed) throw failed.reason;
		},
		onSettled: () => {
			setActiveOverlay(null);
			return queryClient.invalidateQueries({ queryKey: watchlistItemsKeys.all });
		},
	});

	useEffect(() => {
		try {
			if (!listReady) return;
			if (selectedId !== null) window.sessionStorage.setItem(SELECTED_ID_STORAGE_KEY, String(selectedId));
			else window.sessionStorage.removeItem(SELECTED_ID_STORAGE_KEY);
		} catch {
			// Ignore restricted sessionStorage
		}
	}, [selectedId, listReady]);

	useEffect(() => {
		try {
			window.sessionStorage.setItem(MODE_STORAGE_KEY, mode);
		} catch {
			// Ignore restricted sessionStorage
		}
	}, [mode]);

	const listWritable =
		listReady && !clearAllMutation.isPending && !deleteMutation.isPending && !upsertMutation.isPending;
	const canClear =
		listWritable &&
		!sqliteItemsQuery.isFetching &&
		clearSelection.length === ids.length &&
		clearSelection.every((id, i) => id === ids[i]);
	const quotesQuery = useQuery(marketsQueries.watchlistQuotes({ ids, mode, clockKey }));
	const liveQuotes = useLiveQuotes({
		instrumentIds: ids,
		clockMode: clockKey.mode,
		asOfDate: clockKey.asOfDate,
	});

	const quoteByInstrument = useMemo(() => {
		const map = new Map<number, WatchlistQuoteItem>();
		for (const item of quotesQuery.data?.items ?? []) map.set(item.instrument_id, item);
		return map;
	}, [quotesQuery.data]);

	const stockLatestDate = isHistoricalClock
		? (quotesQuery.data?.asset_class_latest_dates?.["stock"] ?? null)
		: (quotesQuery.data?.asset_class_latest_dates?.["stock"] ?? observationQuery.data?.stock ?? null);
	const etfLatestDate = isHistoricalClock
		? (quotesQuery.data?.asset_class_latest_dates?.["etf"] ?? null)
		: (quotesQuery.data?.asset_class_latest_dates?.["etf"] ?? observationQuery.data?.etf ?? null);
	const commonTradeDate = isHistoricalClock
		? (quotesQuery.data?.common_trade_date ?? null)
		: (quotesQuery.data?.common_trade_date ?? observationQuery.data?.commonDate ?? null);
	const marketLatestDate = useMemo(() => {
		const candidates = [stockLatestDate, etfLatestDate].filter((v): v is string => Boolean(v));
		return candidates.length === 0 ? null : (candidates.sort().at(-1) ?? null);
	}, [stockLatestDate, etfLatestDate]);

	const handleRegisterMeta = useCallback((instrument: MarketCatalogInstrument) => {
		setResolvedMeta((prev) =>
			prev[instrument.instrument_id]?.ticker === instrument.ticker
				? prev
				: { ...prev, [instrument.instrument_id]: instrument },
		);
	}, []);

	const quickChartTarget = useMemo<WatchlistQuickChartTarget | null>(() => {
		if (selectedId === null) return null;
		const quoteItem = quoteByInstrument.get(selectedId);
		const meta = resolvedMeta[selectedId];
		const ticker = quoteItem?.ticker ?? meta?.ticker;
		const name = quoteItem?.name ?? meta?.name;
		if (!ticker || !name) return null;
		const observeDate = mode === "common_date" ? commonTradeDate : (quoteItem?.quote_date ?? marketLatestDate);
		return { instrumentId: selectedId, ticker, name, observeDate };
	}, [selectedId, quoteByInstrument, resolvedMeta, mode, commonTradeDate, marketLatestDate]);

	const openSelectedInstrument = useCallback(() => {
		if (selectedId === null) return;
		const observeDate = mode === "common_date" ? commonTradeDate : null;
		useNavigationTrailStore.getState().pushFrame({
			route: "/markets/watchlist",
			label: "自选清单",
			selectionKey: String(selectedId),
			focusSelector: `[data-trail-selection-key="${selectedId}"]`,
		});
		void navigate({
			to: "/instruments/$id",
			params: { id: String(selectedId) },
			search: { tab: "chart", ...(observeDate ? { observeDate } : {}) },
		});
	}, [commonTradeDate, mode, navigate, selectedId]);

	useEffect(() => {
		if (activeOverlay !== null || nextDayPlanDrawerOpen || showPlans || ids.length === 0) return;
		return attachGlobalShortcuts({
			onListKey: (key) => {
				if (key === "j") {
					const idx = selectedId === null ? -1 : ids.indexOf(selectedId);
					const next = ids[Math.min(ids.length - 1, idx + 1)] ?? ids[0] ?? null;
					setSelectedId(next);
					if (next !== null) rowRefs.current.get(next)?.focus();
				} else if (key === "k") {
					const idx = selectedId === null ? 0 : ids.indexOf(selectedId);
					const prev = ids[Math.max(0, idx - 1)] ?? ids[0] ?? null;
					setSelectedId(prev);
					if (prev !== null) rowRefs.current.get(prev)?.focus();
				} else if (key === "space") {
					if (selectedId === null && ids[0] !== undefined) {
						setSelectedId(ids[0]);
						setQuickChartOpen(true);
					} else {
						setQuickChartOpen((open) => !open);
					}
				} else if (key === "enter") {
					if (document.activeElement?.closest("[data-info-unit='watchlist-row']")) {
						openSelectedInstrument();
					}
				} else if (key === "p") {
					setMode((current) => (current === "latest" ? "common_date" : "latest"));
				}
			},
		});
	}, [activeOverlay, nextDayPlanDrawerOpen, showPlans, ids, openSelectedInstrument, selectedId]);

	function addInstrument(instrumentId: number): void {
		if (!listWritable || sqliteItemById.has(instrumentId)) return;
		upsertMutation.mutate({ instrumentId, body: { sort_order: ids.length } });
	}

	const selectedQuote = selectedId !== null ? quoteByInstrument.get(selectedId) : undefined;
	const selectedObserveDate =
		mode === "common_date" ? commonTradeDate : (selectedQuote?.quote_date ?? marketLatestDate);

	const headerNode = (
		<div className="flex flex-col">
			<div
				data-info-level="l1"
				data-info-unit="watchlist-toolbar"
				className="flex min-h-10 flex-wrap items-center justify-between gap-2 px-4 py-1.5 text-xs"
			>
				<div className="flex flex-wrap items-center gap-3">
					<h1 className="ditto-page-title font-semibold text-(--text-primary)">混合自选</h1>
					<SegmentedControl
						testId="watchlist-mode-toggle"
						ariaLabel="日期对齐模式"
						value={mode}
						onValueChange={setMode}
						options={[
							{ value: "latest", label: "各看最新", testId: "watchlist-mode-latest" },
							{ value: "common_date", label: "最近共同交易日", testId: "watchlist-mode-common" },
						]}
					/>
					<span data-testid="watchlist-anchor" className="font-data text-(--text-secondary)">
						{mode === "common_date" ? (
							<span data-testid="watchlist-common-date-header">
								{commonTradeDate
									? `共同交易日 · ${weekdayLabel(commonTradeDate)} ${commonTradeDate}`
									: "等待解析共同交易日"}
							</span>
						) : (
							observationDatesLabel(
								{ stock: stockLatestDate, etf: etfLatestDate, commonDate: commonTradeDate },
								observationQuery.isError && quotesQuery.isError,
								observationQuery.isLoading && quotesQuery.isLoading,
							)
						)}
					</span>
				</div>
				<div className="flex items-center gap-2">
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="watchlist-open-next-day-plan-drawer"
						onClick={() => setNextDayPlanDrawerOpen(true)}
					>
						记录次日计划
					</Button>
					<PageActionBar
						ariaLabel="自选页面操作"
						actions={watchlistActions}
						disabled={!listWritable}
						onOpen={(overlay) => {
							if (overlay === "bulk-delete") setClearSelection(ids);
							setActiveOverlay(overlay);
						}}
					/>
				</div>
			</div>
			{isHistoricalClock && (
				<div className="border-t border-(--border-subtle) px-4 py-1.5">
					<HistoricalIndependentBanner isHistorical={isHistoricalClock} asOfDate={clockAsOfDate} />
				</div>
			)}
		</div>
	);

	const planNotice = planQuery.isError ? (
		<Button size="xs" variant="outline" onClick={() => void planQuery.refetch()}>
			重试读取计划
		</Button>
	) : !plansReady ? (
		<span>计划结果未到</span>
	) : plans.length === 0 ? (
		<span>暂无执行计划</span>
	) : null;
	const leftPane = (
		<div className="flex min-h-0 flex-1 flex-col">
			<div data-info-level="l1" data-info-unit="watchlist-summary">
				<HairlineBand testId="watchlist-summary" className="grid-cols-2 md:grid-cols-3">
					<HairlineBandCell label="当前清单" meta={liveQuotes.isActive ? "盘中实时参考" : "本机保存"}>
						<div className="flex items-baseline gap-2">
							<span className="font-tabular text-sm font-semibold text-(--text-primary)">
								{sqliteItemsQuery.isSuccess
									? `${ids.length} 个自选标的`
									: sqliteItemsQuery.isError
										? "读取失败"
										: "读取中"}
							</span>
							{liveQuotes.isActive && (
								<span
									data-testid="watchlist-live-reference-badge"
									className="rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 text-xs font-medium text-(--brand-accent-stamp-fg)"
								>
									盘中实时参考{liveQuotes.isLiveFetching ? " · 刷新中" : ""}
								</span>
							)}
						</div>
					</HairlineBandCell>
					<HairlineBandCell label="快捷键">
						<span className="font-data text-xs text-(--text-secondary)">J/K 聚焦 · Space 联动 K 线 · P 切对齐</span>
					</HairlineBandCell>
					<HairlineBandCell label="执行计划">
						{planNotice ?? (
							<Button
								ref={planTrigger}
								type="button"
								size="xs"
								variant="outline"
								aria-haspopup="dialog"
								onClick={() => setShowPlans(true)}
							>
								快看已有计划 · {plans.length} 笔
							</Button>
						)}
					</HairlineBandCell>
				</HairlineBand>
			</div>

			<div
				className="min-h-0 flex-1 overflow-y-auto"
				data-info-level="l1"
				data-info-unit="watchlist-catalog"
				data-testid="watchlist-catalog"
			>
				{(deleteMutation.isError || clearAllMutation.isError) && (
					<div role="alert" className="p-(--density-panel-padding) text-sm">
						移除结果未确认，请核对最新清单。
						<ActionDiagnostic operation="watchlist" error={deleteMutation.error ?? clearAllMutation.error} />
						<Button
							type="button"
							size="xs"
							onClick={() => {
								deleteMutation.reset();
								clearAllMutation.reset();
							}}
						>
							知道了
						</Button>
					</div>
				)}
				{sqliteItemsQuery.isError && (
					<div role="alert" className="p-5 text-sm">
						自选清单读取失败。
						{listUpdated > 0
							? `上次读取于 ${new Date(listUpdated).toLocaleString("zh-CN", { hour12: false, timeZone: "Asia/Shanghai" })}，已保留清单。`
							: ""}
						核实前暂停更改。
						<ActionDiagnostic operation="watchlist" error={sqliteItemsQuery.error} />
						<Button type="button" variant="outline" disabled={sqliteItemsQuery.isFetching} onClick={retryList}>
							重试读取自选
						</Button>
					</div>
				)}
				{sqliteItemsQuery.isPending ? (
					<p role="status" className="p-5 text-sm">
						正在读取自选清单
					</p>
				) : !listReady && ids.length === 0 ? null : ids.length === 0 ? (
					<div data-testid="watchlist-empty-inline-search" className="mx-auto max-w-xl space-y-4 p-6">
						<div className="space-y-1">
							<p className="text-sm font-medium text-(--text-primary)">尚未添加标的</p>
							<p className="text-xs text-(--text-secondary)">可直接按代码、名称或拼音搜索并加入混合自选。</p>
						</div>
						<fieldset disabled={!listWritable} className="m-0 border-0 p-0">
							{activeOverlay !== "add-instrument" && !drawerAddOpen ? (
								<WatchlistSearchForm savedIds={ids} searchCatalog={searchCatalog} onAdd={addInstrument} />
							) : (
								<p className="text-xs text-(--text-tertiary)">请在打开的搜索面板中输入代码或名称。</p>
							)}
						</fieldset>
						<RecentVisitedInstruments />
					</div>
				) : (
					<ul aria-label="自选标的列表" className="divide-y divide-(--border-subtle)">
						{ids.map((id) => (
							<WatchlistEntryRow
								key={id}
								instrumentId={id}
								sqliteItem={sqliteItemById.get(id)}
								syncedPlan={liveProgress?.get(id)}
								mode={mode}
								commonTradeDate={commonTradeDate}
								marketLatestDate={marketLatestDate}
								quoteItem={quoteByInstrument.get(id)}
								liveQuote={liveQuotes.isActive ? liveQuotes.quoteByInstrumentId.get(id) : undefined}
								quotesLoading={quotesQuery.isLoading}
								quotesError={quotesQuery.isError}
								onRetryQuotes={() => void quotesQuery.refetch()}
								selected={selectedId === id}
								onSelect={() => {
									setSelectedId(id);
									setEditingPlanInInspector(false);
								}}
								onOpenEditPlan={() => {
									setSelectedId(id);
									setEditingPlanInInspector(true);
								}}
								onToggleQuickChart={() => {
									setSelectedId(id);
									setQuickChartOpen((open) => (selectedId === id ? !open : true));
								}}
								onRegisterMeta={handleRegisterMeta}
								registerRowRef={(el) => {
									if (el) rowRefs.current.set(id, el);
									else rowRefs.current.delete(id);
								}}
								resolveEntry={resolveEntry}
								onRemove={listWritable ? () => deleteMutation.mutate(id) : undefined}
							/>
						))}
					</ul>
				)}
			</div>
		</div>
	);

	const rightInspector = (
		<WatchlistInspectorPane
			instrumentId={selectedId}
			instrument={selectedId !== null ? resolvedMeta[selectedId] : undefined}
			sqliteItem={selectedId !== null ? sqliteItemById.get(selectedId) : undefined}
			syncedPlan={selectedId !== null ? liveProgress?.get(selectedId) : undefined}
			quoteItem={selectedQuote}
			liveQuote={
				selectedId !== null && liveQuotes.isActive ? liveQuotes.quoteByInstrumentId.get(selectedId) : undefined
			}
			observeDate={selectedObserveDate}
			editingPlan={editingPlanInInspector}
			onEditingPlanChange={setEditingPlanInInspector}
			onSavePlan={(instrumentId, body) => {
				if (listWritable) upsertMutation.mutate({ instrumentId, body });
			}}
			savingPlan={!listWritable}
			onOpenNextDayPlanDrawer={() => setNextDayPlanDrawerOpen(true)}
		/>
	);

	const workspace = (
		<WorkspaceSplitLayout
			header={headerNode}
			left={leftPane}
			right={rightInspector}
			rightWidth="340px"
			leftHint="J/K 切换标的 · Space 联动 K 线 · Enter 进入看图"
			rightHint="检视价位标尺、关注依据与失效条件"
			testId="watchlist-split-layout"
		/>
	);

	const splitBody = renderQuickChartSplit
		? renderQuickChartSplit({
				children: workspace,
				open: quickChartOpen,
				target: quickChartTarget,
				onClose: () => setQuickChartOpen(false),
				returnFocusEl: selectedId !== null ? (rowRefs.current.get(selectedId) ?? null) : null,
			})
		: workspace;

	return (
		<>
			<div className="h-full min-h-0 w-full">{splitBody}</div>

			<Sheet open={showPlans} onOpenChange={setShowPlans}>
				<SheetContent side="right" className="w-full max-w-[520px] overflow-y-auto" finalFocus={planTrigger}>
					<SheetHeader>
						<SheetTitle>已有执行计划</SheetTitle>
						<SheetDescription>
							各账户已保存的计划 ·{" "}
							{isHistoricalClock ? "仅列该时点可见的版本，登记进度请按账户核对" : "计划价与行情分列"}
						</SheetDescription>
					</SheetHeader>
					{planNotice}
					<ul className="divide-y divide-(--border-subtle) px-4 text-sm">
						{plans.map((plan) => {
							const id = plan.instrument_id;
							const label = planNames.get(id);
							const name = label?.name ?? `待解析 #${id}`;
							const saved = sqliteItemById.has(id);
							return (
								<li key={plan.plan_id} className="space-y-1.5 py-3" data-testid={`watchlist-saved-${plan.plan_id}`}>
									<div className="flex flex-wrap items-center justify-between gap-2">
										<strong>{instrumentCaption(planNames, id)}</strong>
										{!sqliteItemsQuery.isSuccess ? (
											<span>清单待核</span>
										) : saved ? (
											<span>已在自选</span>
										) : (
											<Button
												size="xs"
												variant="outline"
												disabled={!listWritable || !label}
												aria-label={`添加${name}到自选`}
												onClick={() => addInstrument(id)}
											>
												未添加 · 加入自选
											</Button>
										)}
									</div>
									<p className="font-tabular">
										{plan.side === "buy" ? "买入" : "卖出"} {plan.planned_shares} 股 · 计划价 ¥{plan.plan_price}
										{!isHistoricalClock &&
											` · ${plan.status === "blocked" ? "已拦截" : formatPlanProgressShort(plan.progress)}`}
									</p>
									<p className="text-(--text-secondary)">
										信号 {plan.signal_date} · 最早 {plan.earliest_executable_date}
									</p>
									<p className="break-all text-(--text-secondary)">
										账户 {plan.account_id} · 版本 {plan.plan_version}
									</p>
									{upsertMutation.isError && upsertMutation.variables?.instrumentId === id && (
										<p role="alert">加入自选失败，请重试</p>
									)}
								</li>
							);
						})}
					</ul>
				</SheetContent>
			</Sheet>
			{/* On-demand Next-Day Plan Drawer (auto-opened on ?judgment= deep links) */}
			<Sheet open={nextDayPlanDrawerOpen} onOpenChange={setNextDayPlanDrawerOpen}>
				<SheetContent side="right" className="w-full max-w-[520px] overflow-y-auto">
					<SheetHeader>
						<div className="flex items-center justify-between gap-2 pr-6">
							<div>
								<SheetTitle>候选理由与次日计划</SheetTitle>
								<SheetDescription>盘后判断留档与次日执行计划核对</SheetDescription>
							</div>
							<Button
								type="button"
								size="xs"
								variant="outline"
								disabled={!listWritable}
								onClick={() => setDrawerAddOpen((open) => !open)}
							>
								{drawerAddOpen ? "收起添加" : "添加标的"}
							</Button>
						</div>
					</SheetHeader>
					{drawerAddOpen && (
						<div className="mt-3 border-b border-(--border-subtle) pb-3">
							<WatchlistSearchForm
								savedIds={ids}
								searchCatalog={searchCatalog}
								onAdd={(instrumentId) => {
									addInstrument(instrumentId);
									setDrawerAddOpen(false);
								}}
							/>
						</div>
					)}
					<div className="mt-4" data-info-unit="watchlist-next-day-plan">
						<NextDayPlanPanel
							ids={ids}
							resolveEntry={resolveEntry}
							defaultObservationDate={commonTradeDate ?? marketLatestDate}
							sourceJudgmentId={sourceJudgmentId}
							returnReviewId={returnReviewId}
						/>
					</div>
				</SheetContent>
			</Sheet>

			<WatchlistOverlay
				active={activeOverlay}
				count={ids.length}
				onClear={canClear ? () => clearAllMutation.mutate(clearSelection) : undefined}
				onClose={() => setActiveOverlay(null)}
				addForm={
					<fieldset disabled={!listWritable}>
						<WatchlistSearchForm savedIds={ids} searchCatalog={searchCatalog} onAdd={addInstrument} />
					</fieldset>
				}
			/>
		</>
	);
}
