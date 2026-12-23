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
import { useSignalPlansProgress } from "@/entities/account";
import {
	deleteWatchlistItem,
	importLegacyWatchlist,
	listWatchlistItems,
	type UpsertWatchlistItemInput,
	upsertWatchlistItem,
	useLiveQuotes,
	type WatchlistItemResponse,
	watchlistItemsKeys,
} from "@/entities/instrument";
import { useNavigationTrailStore } from "@/features/navigation";
import { selectQueryClockKey, toQueryClockParams, useQueryClockStore } from "@/features/shell";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { LOCAL_WATCHLIST_STORAGE_KEY, readLocalWatchlist } from "@/lib/local-watchlist";
import { fetchWatchlistQuotes, type WatchlistQuoteItem, type WatchlistQuotesMode } from "../api/watchlist-quotes";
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
	const [pendingLegacyIds, setPendingLegacyIds] = useState<readonly number[]>(readLocalWatchlist);
	const [isMigratingLegacy, setIsMigratingLegacy] = useState<boolean>(() => readLocalWatchlist().length > 0);
	const [migratedNote, setMigratedNote] = useState<string | null>(null);
	const migrationAttemptedRef = useRef(false);
	const [mode, setMode] = useState<WatchlistQuotesMode>(readStoredMode);
	const [selectedId, setSelectedId] = useState<number | null>(() => readStoredSelectedId(readLocalWatchlist()));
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

	const sqliteItemsQuery = useQuery({
		queryKey: watchlistItemsKeys.list(),
		queryFn: ({ signal }) => listWatchlistItems(undefined, signal),
		enabled: !isMigratingLegacy,
		retry: false,
	});
	const signalPlansProgress = useSignalPlansProgress();

	useEffect(() => {
		if (migrationAttemptedRef.current) return;
		const legacy = readLocalWatchlist();
		if (legacy.length === 0) {
			migrationAttemptedRef.current = true;
			setIsMigratingLegacy(false);
			return;
		}
		migrationAttemptedRef.current = true;
		void importLegacyWatchlist(legacy.map((instrumentId, idx) => ({ instrument_id: instrumentId, sort_order: idx })))
			.then(async (res) => {
				await queryClient.cancelQueries({ queryKey: watchlistItemsKeys.all });
				queryClient.setQueryData(watchlistItemsKeys.list(), res.items);
				try {
					localStorage.removeItem(LOCAL_WATCHLIST_STORAGE_KEY);
				} catch {
					// Ignore restricted localStorage
				}
				setPendingLegacyIds([]);
				if (res.imported_count > 0) {
					setMigratedNote(`已自动迁移 ${res.imported_count} 只旧版浏览器自选至 SQLite 持久化表。`);
				}
				setIsMigratingLegacy(false);
				void queryClient.invalidateQueries({ queryKey: watchlistItemsKeys.all });
			})
			.catch(() => {
				setIsMigratingLegacy(false);
			});
	}, [queryClient]);

	const sqliteItemById = useMemo(() => {
		const map = new Map<number, WatchlistItemResponse>();
		for (const item of sqliteItemsQuery.data ?? []) map.set(item.instrument_id, item);
		return map;
	}, [sqliteItemsQuery.data]);

	const ids = useMemo<number[]>(() => {
		const seen = new Set<number>();
		const ordered: number[] = [];
		for (const item of sqliteItemsQuery.data ?? []) {
			if (!seen.has(item.instrument_id)) {
				seen.add(item.instrument_id);
				ordered.push(item.instrument_id);
			}
		}
		for (const legacyId of pendingLegacyIds) {
			if (!seen.has(legacyId)) {
				seen.add(legacyId);
				ordered.push(legacyId);
			}
		}
		return ordered;
	}, [pendingLegacyIds, sqliteItemsQuery.data]);

	useEffect(() => {
		if (ids.length === 0) {
			setSelectedId(null);
			setQuickChartOpen(false);
		} else if (selectedId === null || !ids.includes(selectedId)) {
			setSelectedId(ids[0] ?? null);
		}
	}, [ids, selectedId]);

	const upsertMutation = useMutation({
		mutationFn: ({ instrumentId, body }: { readonly instrumentId: number; readonly body: UpsertWatchlistItemInput }) =>
			upsertWatchlistItem(instrumentId, body),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: watchlistItemsKeys.all });
		},
	});

	const deleteMutation = useMutation({
		mutationFn: (instrumentId: number) => deleteWatchlistItem(instrumentId),
		onSuccess: (_res, removedId) => {
			setPendingLegacyIds((prev) => prev.filter((id) => id !== removedId));
			void queryClient.invalidateQueries({ queryKey: watchlistItemsKeys.all });
		},
	});

	const clearAllMutation = useMutation({
		mutationFn: async (targetIds: readonly number[]) => {
			await Promise.all(targetIds.map((id) => deleteWatchlistItem(id).catch(() => null)));
			try {
				localStorage.removeItem(LOCAL_WATCHLIST_STORAGE_KEY);
			} catch {
				// Ignore restricted localStorage
			}
		},
		onSuccess: () => {
			setPendingLegacyIds([]);
			setActiveOverlay(null);
			void queryClient.invalidateQueries({ queryKey: watchlistItemsKeys.all });
		},
	});

	useEffect(() => {
		try {
			if (selectedId !== null) window.sessionStorage.setItem(SELECTED_ID_STORAGE_KEY, String(selectedId));
			else window.sessionStorage.removeItem(SELECTED_ID_STORAGE_KEY);
		} catch {
			// Ignore restricted sessionStorage
		}
	}, [selectedId]);

	useEffect(() => {
		try {
			window.sessionStorage.setItem(MODE_STORAGE_KEY, mode);
		} catch {
			// Ignore restricted sessionStorage
		}
	}, [mode]);

	const clockParams = toQueryClockParams(clockKey);
	const quotesQuery = useQuery({
		queryKey: ["watchlist-quotes", ids, mode, clockKey],
		queryFn: () =>
			fetchWatchlistQuotes({
				instrumentIds: ids,
				mode,
				...(clockParams ? { asOfDate: clockParams.as_of_date, phase: clockParams.phase } : {}),
			}),
		enabled: ids.length > 0,
		retry: false,
	});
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

	const isHistoricalClock = clockKey.mode === "historical";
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
		const quoteItem = quoteByInstrument.get(selectedId);
		const observeDate = mode === "common_date" ? commonTradeDate : (quoteItem?.quote_date ?? null);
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
	}, [commonTradeDate, mode, navigate, quoteByInstrument, selectedId]);

	useEffect(() => {
		if (activeOverlay !== null || nextDayPlanDrawerOpen || ids.length === 0) return;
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
	}, [activeOverlay, nextDayPlanDrawerOpen, ids, openSelectedInstrument, selectedId]);

	function addInstrument(instrumentId: number): void {
		upsertMutation.mutate({ instrumentId, body: { sort_order: ids.length } });
		setSelectedId(instrumentId);
		setActiveOverlay(null);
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
					<h1 className="text-sm font-semibold text-(--text-primary)">混合自选</h1>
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
					<PageActionBar ariaLabel="自选页面操作" actions={watchlistActions} onOpen={setActiveOverlay} />
				</div>
			</div>
			{isHistoricalClock && (
				<div className="border-t border-(--border-subtle) px-4 py-1.5">
					<HistoricalIndependentBanner isHistorical={isHistoricalClock} asOfDate={clockAsOfDate} />
				</div>
			)}
		</div>
	);

	const leftPane = (
		<div className="flex min-h-0 flex-1 flex-col">
			<div data-info-level="l1" data-info-unit="watchlist-summary">
				<HairlineBand testId="watchlist-summary" className="grid-cols-2 md:grid-cols-3">
					<HairlineBandCell label="当前清单" meta={liveQuotes.isActive ? "盘中实时参考" : "SQLite 持久化"}>
						<div className="flex items-baseline gap-2">
							<span className="font-tabular text-sm font-semibold text-(--text-primary)">{ids.length} 个自选标的</span>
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
					<HairlineBandCell label="计划关联">
						<span className="font-tabular text-xs text-(--text-secondary)">
							已同步 {signalPlansProgress.byInstrumentId.size} 条今日执行计划
						</span>
					</HairlineBandCell>
				</HairlineBand>
			</div>

			{migratedNote && (
				<p
					role="status"
					data-testid="watchlist-legacy-migrated-note"
					className="border-b border-(--border-subtle) bg-(--surface-strip) px-4 py-1.5 text-xs text-(--text-secondary)"
				>
					{migratedNote}
				</p>
			)}

			<div
				className="min-h-0 flex-1 overflow-y-auto"
				data-info-level="l1"
				data-info-unit="watchlist-catalog"
				data-testid="watchlist-catalog"
			>
				{ids.length === 0 ? (
					<div className="p-12 text-center">
						<p className="text-sm font-medium text-(--text-primary)">尚未添加标的</p>
						<p className="mt-1 text-xs text-(--text-tertiary)">使用「添加标的」按名称或代码检索真实目录。</p>
					</div>
				) : (
					<ul aria-label="自选标的列表" className="divide-y divide-(--border-subtle)">
						{ids.map((id) => (
							<WatchlistEntryRow
								key={id}
								instrumentId={id}
								sqliteItem={sqliteItemById.get(id)}
								syncedPlan={signalPlansProgress.byInstrumentId.get(id)}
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
								onRemove={() => deleteMutation.mutate(id)}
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
			syncedPlan={selectedId !== null ? signalPlansProgress.byInstrumentId.get(selectedId) : undefined}
			quoteItem={selectedQuote}
			liveQuote={
				selectedId !== null && liveQuotes.isActive ? liveQuotes.quoteByInstrumentId.get(selectedId) : undefined
			}
			observeDate={selectedObserveDate}
			editingPlan={editingPlanInInspector}
			onEditingPlanChange={setEditingPlanInInspector}
			onSavePlan={(instrumentId, body) => upsertMutation.mutate({ instrumentId, body })}
			savingPlan={upsertMutation.isPending}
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

			{/* On-demand Next-Day Plan Drawer (auto-opened on ?judgment= deep links) */}
			<Sheet open={nextDayPlanDrawerOpen} onOpenChange={setNextDayPlanDrawerOpen}>
				<SheetContent side="right" className="w-full max-w-[520px] overflow-y-auto">
					<SheetHeader>
						<div className="flex items-center justify-between gap-2 pr-6">
							<div>
								<SheetTitle>候选理由与次日计划</SheetTitle>
								<SheetDescription>盘后判断留档与次日执行计划核对</SheetDescription>
							</div>
							<Button type="button" size="xs" variant="outline" onClick={() => setDrawerAddOpen((open) => !open)}>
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
				onClear={() => clearAllMutation.mutate(ids)}
				onClose={() => setActiveOverlay(null)}
				addForm={<WatchlistSearchForm savedIds={ids} searchCatalog={searchCatalog} onAdd={addInstrument} />}
			/>
		</>
	);
}
