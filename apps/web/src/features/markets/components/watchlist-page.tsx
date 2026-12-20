import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "@/api/errors";
import type { LiveQuoteItemResponse } from "@/api/intraday";
import { formatPlanProgressShort, type SignalPlanDetailResponse } from "@/api/signal-plans";
import {
	deleteWatchlistItem,
	importLegacyWatchlist,
	listWatchlistItems,
	type UpsertWatchlistItemInput,
	upsertWatchlistItem,
	type WatchlistItemResponse,
	watchlistItemsKeys,
} from "@/api/watchlist-items";
import { PriceRuler } from "@/components/data";
import { HistoricalIndependentBanner } from "@/components/domain";
import { PageActionBar } from "@/components/domain/page-action-overlay";
import { Button } from "@/components/ui/button";
import { useNavigationTrailStore } from "@/features/navigation";
import {
	CatalogLayout,
	Panel,
	PanelBody,
	PanelHeader,
	selectQueryClockKey,
	toQueryClockParams,
	useQueryClockStore,
} from "@/features/shell";
import { useLiveQuotes } from "@/hooks/use-live-quotes";
import { useSignalPlansProgress } from "@/hooks/use-signal-plans-progress";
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
import { WatchlistOverlay, type WatchlistOverlayId } from "./watchlist-overlay";

const watchlistActions = [
	{ id: "add-instrument", label: "添加标的" },
	{ id: "bulk-delete", label: "批量删除" },
] as const;

const SELECTED_ID_STORAGE_KEY = "ditto.watchlist-selected-id.v1";
const MODE_STORAGE_KEY = "ditto.watchlist-mode.v1";
const WEEKDAY_ZH = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"] as const;

function readStoredMode(): WatchlistQuotesMode {
	try {
		return window.sessionStorage.getItem(MODE_STORAGE_KEY) === "common_date" ? "common_date" : "latest";
	} catch {
		return "latest";
	}
}

function weekdayLabel(isoDate: string | null | undefined): string {
	if (!isoDate) return "";
	const parsed = new Date(`${isoDate}T00:00:00Z`);
	if (Number.isNaN(parsed.getTime())) return "";
	return WEEKDAY_ZH[parsed.getUTCDay()] ?? "";
}

/** 与图表主读数同口径的有符号数字（负号用 U+2212），保证表图数字对齐。 */
function formatSigned(value: number, digits = 2): string {
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	return `${sign}${Math.abs(value).toFixed(digits)}`;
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

const QUOTE_CELL_WIDTH_CLASS = "inline-flex w-[24rem] flex-none justify-end";

function isCrossBorderQdiiEtf(instrument: MarketCatalogInstrument): boolean {
	if (instrument.asset_class !== "etf") return false;
	return (
		/^(513|1595\d{2}|1596\d{2})/.test(instrument.ticker) ||
		/纳指|标普|QDII|恒生|日经|海外|美国|德国|道琼斯|港股/i.test(instrument.name)
	);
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
	const [quickChartOpen, setQuickChartOpen] = useState(false);
	const [activeOverlay, setActiveOverlay] = useState<WatchlistOverlayId | null>(null);
	const [resolvedMeta, setResolvedMeta] = useState<Readonly<Record<number, MarketCatalogInstrument>>>({});
	const rowRefs = useRef<Map<number, HTMLElement>>(new Map());

	const clockMode = useQueryClockStore((state) => state.mode);
	const clockAsOfDate = useQueryClockStore((state) => state.asOfDate);
	const clockPhase = useQueryClockStore((state) => state.phase);
	const clockLivePhase = useQueryClockStore((state) => state.livePhase);
	const clockKey = selectQueryClockKey({
		mode: clockMode,
		asOfDate: clockAsOfDate,
		phase: clockPhase,
		livePhase: clockLivePhase,
	});

	// SQLite-backed mixed Watchlist query (Tier-1 persistence + hot backup).
	// Wait for one-time legacy localStorage migration before issuing the initial GET
	// so a pre-import GET cannot finish after POST /import-legacy and overwrite cache
	// (TanStack Query v5 skips cancelRefetch when initial query data is still undefined).
	const sqliteItemsQuery = useQuery({
		queryKey: watchlistItemsKeys.list(),
		queryFn: ({ signal }) => listWatchlistItems(undefined, signal),
		enabled: !isMigratingLegacy,
		retry: false,
	});
	const signalPlansProgress = useSignalPlansProgress();

	// Automatic one-time idempotent migration from legacy browser localStorage to SQLite
	useEffect(() => {
		if (migrationAttemptedRef.current) return;
		const legacy = readLocalWatchlist();
		if (legacy.length === 0) {
			migrationAttemptedRef.current = true;
			setIsMigratingLegacy(false);
			return;
		}
		migrationAttemptedRef.current = true;
		void importLegacyWatchlist(
			legacy.map((instrumentId, idx) => ({
				instrument_id: instrumentId,
				sort_order: idx,
			})),
		)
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
				// Keep pendingLegacyIds visible on transient network failure; still load SQLite items
				setIsMigratingLegacy(false);
			});
	}, [queryClient]);

	const sqliteItemById = useMemo(() => {
		const map = new Map<number, WatchlistItemResponse>();
		for (const item of sqliteItemsQuery.data ?? []) {
			map.set(item.instrument_id, item);
		}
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
			if (selectedId !== null) {
				window.sessionStorage.setItem(SELECTED_ID_STORAGE_KEY, String(selectedId));
			} else {
				window.sessionStorage.removeItem(SELECTED_ID_STORAGE_KEY);
			}
		} catch {
			// Ignore restricted sessionStorage.
		}
	}, [selectedId]);

	useEffect(() => {
		try {
			window.sessionStorage.setItem(MODE_STORAGE_KEY, mode);
		} catch {
			// Ignore restricted sessionStorage.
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
		for (const item of quotesQuery.data?.items ?? []) {
			map.set(item.instrument_id, item);
		}
		return map;
	}, [quotesQuery.data]);

	// Independent asset-class latest dates: in historical QueryClock mode never fall back
	// to live close-readiness dates (fail closed so future dates never leak into headers/badges).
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
		const candidates = [stockLatestDate, etfLatestDate].filter((value): value is string => Boolean(value));
		if (candidates.length === 0) return null;
		return candidates.sort().at(-1) ?? null;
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
		return {
			instrumentId: selectedId,
			ticker,
			name,
			observeDate,
		};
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
			search: {
				tab: "chart",
				...(observeDate ? { observeDate } : {}),
			},
		});
	}, [commonTradeDate, mode, navigate, quoteByInstrument, selectedId]);

	useEffect(() => {
		if (activeOverlay !== null || ids.length === 0) return;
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
	}, [activeOverlay, ids, openSelectedInstrument, selectedId]);

	function addInstrument(instrumentId: number): void {
		upsertMutation.mutate({
			instrumentId,
			body: { sort_order: ids.length },
		});
		setSelectedId(instrumentId);
		setActiveOverlay(null);
	}

	const mainContent = (
		<div className="flex h-full min-h-0 flex-col">
			{isHistoricalClock && (
				<div className="shrink-0 border-b border-(--color-border-subtle) px-4 py-2">
					<HistoricalIndependentBanner isHistorical={isHistoricalClock} asOfDate={clockAsOfDate} />
				</div>
			)}
			<section
				aria-label="观察列表摘要"
				className="grid shrink-0 grid-cols-1 divide-y divide-(--color-border-subtle) border-b border-(--color-border-subtle) bg-(--color-surface-panel-base) md:grid-cols-3 md:divide-x md:divide-y-0"
				data-info-level="l1"
				data-info-unit="watchlist-summary"
			>
				<div className="flex min-w-0 flex-col justify-center px-4 py-2.5">
					<span className="text-xs text-(--color-foreground-tertiary)">当前清单</span>
					<div className="mt-1 flex flex-wrap items-center gap-2">
						<span className="font-data text-sm">{ids.length} 个 SQLite 自选标的</span>
						{liveQuotes.isActive && (
							<span
								data-testid="watchlist-live-reference-badge"
								className="rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 text-xs font-medium text-(--brand-accent-stamp-fg)"
							>
								盘中实时参考{liveQuotes.isLiveFetching ? " · 刷新中" : ""}
							</span>
						)}
					</div>
				</div>
				<div className="flex min-w-0 flex-col justify-center px-4 py-2.5" data-testid="watchlist-anchor">
					<span className="text-xs text-(--color-foreground-tertiary)">
						{mode === "common_date" ? "共同交易日对齐" : "各资产最新行情日"}
					</span>
					{mode === "common_date" ? (
						<span
							data-testid="watchlist-common-date-header"
							className="mt-1 truncate font-data text-sm font-medium text-(--color-foreground)"
						>
							{commonTradeDate
								? `共同交易日 · ${weekdayLabel(commonTradeDate)} ${commonTradeDate}`
								: "等待解析共同交易日"}
						</span>
					) : (
						<span className="mt-1 truncate font-data text-sm">
							{observationDatesLabel(
								{ stock: stockLatestDate, etf: etfLatestDate, commonDate: commonTradeDate },
								observationQuery.isError && quotesQuery.isError,
								observationQuery.isLoading && quotesQuery.isLoading,
							)}
						</span>
					)}
				</div>
				<div className="flex min-w-0 flex-col justify-center px-4 py-2.5">
					<span className="text-xs text-(--color-foreground-tertiary)">日期对齐模式（快捷键 P）</span>
					<div
						data-testid="watchlist-mode-toggle"
						className="mt-1 inline-flex w-fit overflow-hidden rounded-md border border-(--color-border)"
					>
						<button
							type="button"
							aria-pressed={mode === "latest"}
							data-testid="watchlist-mode-latest"
							onClick={() => setMode("latest")}
							className={`px-2.5 py-0.5 text-xs transition-colors ${
								mode === "latest"
									? "bg-(--interaction-selected-bg) font-medium text-(--color-foreground)"
									: "bg-(--color-surface-1) text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
							}`}
						>
							各看最新
						</button>
						<button
							type="button"
							aria-pressed={mode === "common_date"}
							data-testid="watchlist-mode-common"
							onClick={() => setMode("common_date")}
							className={`px-2.5 py-0.5 text-xs transition-colors ${
								mode === "common_date"
									? "bg-(--interaction-selected-bg) font-medium text-(--color-foreground)"
									: "bg-(--color-surface-1) text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
							}`}
						>
							最近共同交易日
						</button>
					</div>
				</div>
			</section>

			<div
				className="min-h-0 flex-1 overflow-y-auto"
				data-info-level="l1"
				data-info-unit="watchlist-catalog"
				data-testid="watchlist-catalog"
			>
				<Panel className="m-(--density-panel-padding)" data-info-unit="watchlist-main">
					<PanelHeader
						title="自选清单"
						subtitle={
							mode === "common_date" && commonTradeDate
								? `${ids.length} 个标的 · 共同交易日 ${commonTradeDate}（缺报价显式标注，不填0不充数）`
								: `${ids.length} 个标的 · J/K 选行 · Space 联动 K 线 · Enter 展开详情 · 含价位标尺与关注逻辑`
						}
					/>
					{migratedNote && (
						<p
							role="status"
							data-testid="watchlist-legacy-migrated-note"
							className="border-b border-(--border-subtle) bg-(--surface-strip) px-4 py-1.5 text-xs text-(--text-secondary)"
						>
							{migratedNote}
						</p>
					)}
					<PanelBody>
						{ids.length === 0 && (
							<div className="p-12 text-center">
								<p className="font-medium">尚未添加标的</p>
								<p className="mt-1 text-sm text-(--color-foreground-tertiary)">
									使用「添加标的」按名称或代码检索真实 metadata 目录。
								</p>
							</div>
						)}
						{ids.length > 0 && (
							<ul aria-label="自选标的列表" className="divide-y divide-(--color-border-subtle)">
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
										onSelect={() => setSelectedId(id)}
										onToggleQuickChart={() => {
											setSelectedId(id);
											setQuickChartOpen((open) => (selectedId === id ? !open : true));
										}}
										onRegisterMeta={handleRegisterMeta}
										registerRowRef={(el) => {
											if (el) {
												rowRefs.current.set(id, el);
											} else {
												rowRefs.current.delete(id);
											}
										}}
										resolveEntry={resolveEntry}
										onSavePlan={(body) => upsertMutation.mutate({ instrumentId: id, body })}
										savingPlan={upsertMutation.isPending}
										onRemove={() => deleteMutation.mutate(id)}
									/>
								))}
							</ul>
						)}
					</PanelBody>
				</Panel>
				<Panel className="m-(--density-panel-padding) mt-0" data-info-unit="watchlist-next-day-plan">
					<PanelHeader title="候选理由与次日计划" subtitle="盘后判断留档" />
					<PanelBody>
						<NextDayPlanPanel
							ids={ids}
							resolveEntry={resolveEntry}
							defaultObservationDate={commonTradeDate ?? marketLatestDate}
							sourceJudgmentId={sourceJudgmentId}
							returnReviewId={returnReviewId}
						/>
					</PanelBody>
				</Panel>
			</div>
		</div>
	);

	const splitBody = renderQuickChartSplit
		? renderQuickChartSplit({
				children: mainContent,
				open: quickChartOpen,
				target: quickChartTarget,
				onClose: () => setQuickChartOpen(false),
				returnFocusEl: selectedId !== null ? (rowRefs.current.get(selectedId) ?? null) : null,
			})
		: mainContent;

	return (
		<>
			<CatalogLayout
				toolbar={
					<div
						data-info-level="l1"
						data-info-unit="watchlist-toolbar"
						className="flex min-h-9 flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) bg-(--color-surface-strip) px-4 py-1"
					>
						<div className="flex min-w-0 items-baseline gap-1 text-xs font-medium">
							<h1 className="truncate">自选监控</h1>
							<span className="truncate font-normal text-(--color-foreground-tertiary)">
								· 区分 A 股 / ETF 真实行情日 · 共同日缺报价显式提示，不填 0 不臆测停牌
							</span>
						</div>
						<PageActionBar ariaLabel="自选页面操作" actions={watchlistActions} onOpen={setActiveOverlay} />
					</div>
				}
				main={splitBody}
				detail={
					<Panel
						className="m-(--density-panel-padding) lg:ml-0"
						data-info-level="l2"
						data-info-unit="watchlist-boundary"
					>
						<PanelHeader title="保存与证据边界" />
						<PanelBody className="space-y-3 p-(--density-panel-padding) text-sm leading-6 text-(--color-foreground-secondary)">
							<p>
								此清单与计划价位、关注逻辑、失效条件已持久化至本地 SQLite（Tier-1
								关键业务数据，纳入工作站热备），首次进入时自动幂等迁移旧版浏览器自选。
							</p>
							<p>
								A 股、场内 ETF 与跨境 QDII（T+1
								净值滞后）各自按真实最新可发布行情日展示；落后于市场最新日的资产类别显式标注「待更新」，与已确认停牌区分。
							</p>
							<p>
								切换「最近共同交易日」时，若单只标的在共同日无报价且无停牌证据，系统明确标注「缺该日报价」，绝不填 0
								或拿前一日价格充数。
							</p>
						</PanelBody>
					</Panel>
				}
			/>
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

function WatchlistEntryRow({
	instrumentId,
	sqliteItem,
	syncedPlan,
	mode,
	commonTradeDate,
	marketLatestDate,
	quoteItem,
	liveQuote,
	quotesLoading,
	quotesError,
	onRetryQuotes,
	selected,
	onSelect,
	onToggleQuickChart,
	onRegisterMeta,
	registerRowRef,
	onSavePlan,
	savingPlan,
	onRemove,
	resolveEntry,
}: {
	readonly instrumentId: number;
	readonly sqliteItem: WatchlistItemResponse | undefined;
	readonly syncedPlan: SignalPlanDetailResponse | undefined;
	readonly mode: WatchlistQuotesMode;
	readonly commonTradeDate: string | null;
	readonly marketLatestDate: string | null;
	readonly quoteItem: WatchlistQuoteItem | undefined;
	readonly liveQuote: LiveQuoteItemResponse | undefined;
	readonly quotesLoading: boolean;
	readonly quotesError: boolean;
	readonly onRetryQuotes: () => void;
	readonly selected: boolean;
	readonly onSelect: () => void;
	readonly onToggleQuickChart: () => void;
	readonly onRegisterMeta: (instrument: MarketCatalogInstrument) => void;
	readonly registerRowRef: (el: HTMLElement | null) => void;
	readonly onSavePlan: (body: UpsertWatchlistItemInput) => void;
	readonly savingPlan: boolean;
	readonly onRemove: () => void;
	readonly resolveEntry: WatchlistEntryFn;
}) {
	const [editingPlan, setEditingPlan] = useState(false);
	const [entryStr, setEntryStr] = useState("");
	const [stopStr, setStopStr] = useState("");
	const [targetStr, setTargetStr] = useState("");
	const [thesisStr, setThesisStr] = useState("");
	const [invalidationStr, setInvalidationStr] = useState("");

	const openEditor = () => {
		setEntryStr(sqliteItem?.planned_entry != null ? String(sqliteItem.planned_entry) : "");
		setStopStr(sqliteItem?.planned_stop != null ? String(sqliteItem.planned_stop) : "");
		setTargetStr(sqliteItem?.planned_target != null ? String(sqliteItem.planned_target) : "");
		setThesisStr(sqliteItem?.thesis ?? "");
		setInvalidationStr(sqliteItem?.invalidation_condition ?? "");
		setEditingPlan(true);
	};

	const parseOptNum = (raw: string): number | null => {
		const trimmed = raw.trim();
		if (!trimmed) return null;
		const parsed = Number(trimmed);
		return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
	};

	const entry = useQuery({
		queryKey: ["watchlist-entry", instrumentId],
		queryFn: () => resolveEntry(instrumentId),
		retry: false,
	});

	useEffect(() => {
		if (entry.data) {
			onRegisterMeta(entry.data);
		}
	}, [entry.data, onRegisterMeta]);

	if (entry.isError) {
		const unknown = entry.error instanceof ApiError && entry.error.status === 404;
		return (
			<li
				data-info-level="l3"
				data-info-unit="watchlist-row"
				data-row-state={unknown ? "unknown" : "error"}
				className="flex items-center justify-between gap-3 px-4 py-3 text-sm"
			>
				<div>
					{unknown ? (
						<p>
							目录中未找到标的 <span className="font-mono">ID {instrumentId}</span>
						</p>
					) : (
						<p>
							标的 <span className="font-mono">ID {instrumentId}</span> 解析失败（网络或服务错误）
						</p>
					)}
					<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
						{unknown ? "该对象不会从清单中静默消失；可移除或保留待目录恢复。" : "该对象保留在清单中，可重试解析。"}
					</p>
				</div>
				<div className="flex shrink-0 items-center gap-2">
					{!unknown && (
						<button
							type="button"
							onClick={() => void entry.refetch()}
							className="rounded-md border border-(--color-border-subtle) px-2 py-1 text-xs hover:bg-(--color-interaction-hover-subtle-bg)"
						>
							重试
						</button>
					)}
					<button
						type="button"
						aria-label={`移除 未知标的 ${instrumentId}`}
						onClick={onRemove}
						className="rounded-md border border-(--color-border-subtle) px-2 py-1 text-xs hover:bg-(--color-interaction-hover-subtle-bg)"
					>
						移除
					</button>
				</div>
			</li>
		);
	}

	if (entry.data === undefined) {
		return (
			<li data-info-level="l3" data-info-unit="watchlist-row" className="px-4 py-3 text-sm">
				<span className="text-(--color-foreground-tertiary)">正在按精确身份解析 ID {instrumentId}…</span>
			</li>
		);
	}

	const instrument = entry.data;
	const observeDate = mode === "common_date" ? commonTradeDate : (quoteItem?.quote_date ?? null);
	const linkSearch = observeDate && quoteItem?.close != null ? ({ tab: "chart", observeDate } as const) : undefined;
	const spotPrice = liveQuote?.last_price ?? quoteItem?.close ?? null;
	const hasRulerLevels =
		sqliteItem?.planned_stop != null || sqliteItem?.planned_entry != null || sqliteItem?.planned_target != null;
	const linkedPlanProgressLabel = syncedPlan
		? formatPlanProgressShort(syncedPlan.progress)
		: sqliteItem?.today_plan_progress
			? sqliteItem.today_plan_progress.progress_label
			: null;
	const isQdii = isCrossBorderQdiiEtf(instrument);

	return (
		<li
			data-info-level="l3"
			data-info-unit="watchlist-row"
			data-instrument-id={instrument.instrument_id}
			data-selected={selected ? "true" : "false"}
			data-row-state={instrument.is_active ? "active" : "delisted"}
			className={`flex flex-col gap-2 border-l-2 px-4 py-2.5 text-sm transition-colors ${
				selected
					? "border-l-(--brand-accent) bg-(--interaction-selected-bg)"
					: "border-l-transparent hover:bg-(--color-interaction-hover-subtle-bg)"
			}`}
		>
			<div className="flex flex-wrap items-center gap-x-4 gap-y-1">
				<div className="min-w-[11rem] flex-1">
					<div className="flex flex-wrap items-center gap-1.5">
						<Link
							ref={registerRowRef}
							to="/instruments/$id"
							params={{ id: String(instrument.instrument_id) }}
							{...(linkSearch ? { search: linkSearch } : {})}
							data-trail-selection-key={String(instrument.instrument_id)}
							onFocus={onSelect}
							onClick={() => {
								onSelect();
								useNavigationTrailStore.getState().pushFrame({
									route: "/markets/watchlist",
									label: "自选清单",
									selectionKey: String(instrument.instrument_id),
									focusSelector: `[data-trail-selection-key="${instrument.instrument_id}"]`,
								});
							}}
							className="font-medium hover:text-(--color-accent)"
						>
							{instrument.name}
						</Link>
						{isQdii && (
							<span
								data-testid={`watchlist-qdii-lag-${instrument.instrument_id}`}
								className="rounded-(--radius-2) border border-(--border-warning) bg-(--feedback-banner-warning-bg) px-1.5 py-0.5 text-xs font-medium text-(--text-warning)"
							>
								QDII T+1 净值滞后
							</span>
						)}
						{linkedPlanProgressLabel && (
							<span
								data-testid={`watchlist-plan-progress-${instrument.instrument_id}`}
								className="rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs text-(--brand-accent-stamp-fg)"
							>
								今日计划 · {linkedPlanProgressLabel}
							</span>
						)}
					</div>
					<p className="font-mono text-xs text-(--color-foreground-tertiary)">ID {instrument.instrument_id}</p>
				</div>
				<span className="w-32 font-mono text-xs text-(--color-foreground-secondary)">
					{instrument.ticker} · {instrument.exchange}
				</span>
				<span className="flex w-24 items-center gap-1 text-(--color-foreground-tertiary)">
					{instrument.asset_class}
					{instrument.is_active ? null : (
						<span className="rounded bg-(--color-risk-warning)/10 px-1 py-0.5 text-xs text-(--color-risk-warning)">
							已退出
						</span>
					)}
				</span>
				<WatchlistQuoteCell
					mode={mode}
					commonTradeDate={commonTradeDate}
					marketLatestDate={marketLatestDate}
					instrumentName={instrument.name}
					item={quoteItem}
					liveQuote={liveQuote}
					isLoading={quotesLoading}
					isError={quotesError}
					onRetry={onRetryQuotes}
				/>
				<div className="flex shrink-0 items-center gap-1.5">
					<button
						type="button"
						data-testid={`watchlist-edit-plan-${instrument.instrument_id}`}
						onClick={(event) => {
							event.stopPropagation();
							if (editingPlan) {
								setEditingPlan(false);
							} else {
								openEditor();
							}
						}}
						className="rounded-md border border-(--color-border-subtle) px-2 py-1 text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
					>
						{editingPlan ? "收起计划" : "计划/逻辑"}
					</button>
					<button
						type="button"
						aria-label={`快查 K 线 ${instrument.name}`}
						data-testid={`watchlist-quick-chart-${instrument.instrument_id}`}
						onClick={(event) => {
							event.stopPropagation();
							onToggleQuickChart();
						}}
						className="rounded-md border border-(--color-border-subtle) px-2 py-1 text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
					>
						K线
					</button>
					<button
						type="button"
						aria-label={`移除 ${instrument.name}`}
						onClick={(event) => {
							event.stopPropagation();
							onRemove();
						}}
						className="rounded-md border border-(--color-border-subtle) px-2 py-1 text-xs hover:bg-(--color-interaction-hover-subtle-bg)"
					>
						移除
					</button>
				</div>
			</div>

			{/* PriceRuler + Thesis / Invalidation Summary */}
			{(hasRulerLevels || sqliteItem?.thesis || sqliteItem?.invalidation_condition) && (
				<div className="flex flex-wrap items-center justify-between gap-3 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) px-3 py-1.5 text-xs">
					{hasRulerLevels && (
						<PriceRuler
							stopPrice={sqliteItem?.planned_stop ?? null}
							entryPrice={sqliteItem?.planned_entry ?? null}
							spotPrice={spotPrice}
							targetPrice={sqliteItem?.planned_target ?? null}
						/>
					)}
					<div className="min-w-0 flex-1 space-y-0.5 text-(--text-secondary)">
						{sqliteItem?.thesis && (
							<p className="truncate">
								<span className="font-medium text-(--text-primary)">逻辑：</span>
								{sqliteItem.thesis}
							</p>
						)}
						{sqliteItem?.invalidation_condition && (
							<p className="truncate">
								<span className="font-medium text-(--status-warn-fg)">失效：</span>
								{sqliteItem.invalidation_condition}
							</p>
						)}
					</div>
				</div>
			)}

			{/* Inline SQLite Plan Levels & Thesis / Invalidation Editor */}
			{editingPlan && (
				<div
					data-testid={`watchlist-plan-editor-${instrument.instrument_id}`}
					className="grid gap-2 rounded-(--radius-3) border border-(--border-default) bg-(--surface-strip) p-2.5 text-xs sm:grid-cols-3"
				>
					<label className="grid gap-1 text-(--text-secondary)">
						计划入场价
						<input
							aria-label="计划入场价"
							type="number"
							step="0.01"
							value={entryStr}
							onChange={(e) => setEntryStr(e.currentTarget.value)}
							className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-2 py-1 font-data text-xs text-(--text-primary)"
						/>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						计划止损价
						<input
							aria-label="计划止损价"
							type="number"
							step="0.01"
							value={stopStr}
							onChange={(e) => setStopStr(e.currentTarget.value)}
							className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-2 py-1 font-data text-xs text-(--text-primary)"
						/>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						计划目标价
						<input
							aria-label="计划目标价"
							type="number"
							step="0.01"
							value={targetStr}
							onChange={(e) => setTargetStr(e.currentTarget.value)}
							className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-2 py-1 font-data text-xs text-(--text-primary)"
						/>
					</label>
					<label className="grid gap-1 text-(--text-secondary) sm:col-span-3">
						关注逻辑
						<input
							aria-label="关注逻辑"
							type="text"
							value={thesisStr}
							onChange={(e) => setThesisStr(e.currentTarget.value)}
							placeholder="记录趋势/结构位或景气逻辑…"
							className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-2 py-1 text-xs text-(--text-primary)"
						/>
					</label>
					<label className="grid gap-1 text-(--text-secondary) sm:col-span-3">
						失效条件
						<input
							aria-label="失效条件"
							type="text"
							value={invalidationStr}
							onChange={(e) => setInvalidationStr(e.currentTarget.value)}
							placeholder="明确跌破何处或什么事件后放弃跟踪…"
							className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-2 py-1 text-xs text-(--text-primary)"
						/>
					</label>
					<div className="flex justify-end gap-2 sm:col-span-3">
						<Button type="button" size="xs" variant="outline" onClick={() => setEditingPlan(false)}>
							取消
						</Button>
						<Button
							type="button"
							size="xs"
							variant="default"
							disabled={savingPlan}
							data-testid={`watchlist-save-plan-${instrument.instrument_id}`}
							onClick={() => {
								onSavePlan({
									planned_entry: parseOptNum(entryStr),
									planned_stop: parseOptNum(stopStr),
									planned_target: parseOptNum(targetStr),
									thesis: thesisStr.trim(),
									invalidation_condition: invalidationStr.trim(),
								});
								setEditingPlan(false);
							}}
						>
							保存至 SQLite
						</Button>
					</div>
				</div>
			)}
		</li>
	);
}

function WatchlistQuoteCell({
	mode,
	commonTradeDate,
	marketLatestDate,
	instrumentName,
	item,
	liveQuote,
	isLoading,
	isError,
	onRetry,
}: {
	readonly mode: WatchlistQuotesMode;
	readonly commonTradeDate: string | null;
	readonly marketLatestDate: string | null;
	readonly instrumentName: string;
	readonly item: WatchlistQuoteItem | undefined;
	readonly liveQuote: LiveQuoteItemResponse | undefined;
	readonly isLoading: boolean;
	readonly isError: boolean;
	readonly onRetry: () => void;
}) {
	if (isLoading) {
		return <span className={QUOTE_CELL_WIDTH_CLASS}>行情解析中…</span>;
	}
	if (isError) {
		return (
			<span className={`${QUOTE_CELL_WIDTH_CLASS} flex items-center justify-end gap-2`}>
				<span data-quote-state="error" className="text-xs text-(--color-risk-warning-fg)">
					行情读取失败
				</span>
				<button
					type="button"
					aria-label={`重试行情 ${instrumentName}`}
					onClick={(event) => {
						event.stopPropagation();
						onRetry();
					}}
					className="rounded-md border border-(--color-border-subtle) px-2 py-1 text-xs hover:bg-(--color-interaction-hover-subtle-bg)"
				>
					重试
				</button>
			</span>
		);
	}

	if (mode === "common_date" && (item?.missing_reason === "NO_QUOTE_ON_DATE" || item?.close == null)) {
		const targetDay = commonTradeDate ?? "";
		const weekday = weekdayLabel(targetDay);
		return (
			<span
				data-quote-state="no-quote-on-date"
				title={`共同交易日 ${targetDay} 无报价且无停牌证据；系统不填 0、不拿前一日价格充数、不臆测停牌`}
				className={`${QUOTE_CELL_WIDTH_CLASS} items-center gap-2`}
			>
				<span className="rounded border border-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg) px-2 py-0.5 font-data text-xs whitespace-nowrap text-(--color-foreground)">
					{weekday ? `缺${weekday}报价` : "缺当日报价"}
					{targetDay ? ` (${targetDay})` : ""}
				</span>
			</span>
		);
	}

	if (!item || item.close == null || item.missing_reason === "NO_HISTORY") {
		return (
			<span data-quote-state="unavailable" className={QUOTE_CELL_WIDTH_CLASS}>
				<span className="text-xs text-(--color-foreground-tertiary)">行情不可得</span>
			</span>
		);
	}

	const direction =
		item.change === null || item.change === undefined || item.change === 0 ? "flat" : item.change > 0 ? "up" : "down";
	const waitingDay = weekdayLabel(marketLatestDate);

	return (
		<span className={`${QUOTE_CELL_WIDTH_CLASS} flex items-baseline justify-end gap-3`}>
			{liveQuote && (
				<span
					data-testid={`watchlist-live-quote-${liveQuote.instrument_id ?? liveQuote.ticker}`}
					className="rounded-(--radius-2) bg-(--surface-canvas) px-1.5 py-0.5 font-data text-xs tabular-nums text-(--brand-accent)"
				>
					实时 {liveQuote.last_price.toFixed(2)}
					{liveQuote.change_rate != null
						? ` ${liveQuote.change_rate > 0 ? "+" : liveQuote.change_rate < 0 ? "−" : ""}${(Math.abs(liveQuote.change_rate) * 100).toFixed(2)}%`
						: ""}
				</span>
			)}
			<span data-quote-field="close" className="w-20 text-right font-data text-sm tabular-nums">
				{item.close.toFixed(2)}
			</span>
			<span
				data-quote-field="change"
				className={`w-[8.5rem] whitespace-nowrap text-right font-data text-sm tabular-nums ${
					direction === "up"
						? "text-(--color-market-up)"
						: direction === "down"
							? "text-(--color-market-down)"
							: "text-(--color-foreground-secondary)"
				}`}
			>
				{item.change == null
					? "—"
					: `${formatSigned(item.change)}${item.change_rate == null ? "" : ` (${formatSigned(item.change_rate * 100)}%)`}`}
			</span>
			<span
				data-quote-field="date"
				className="inline-flex items-center gap-1.5 whitespace-nowrap text-right text-xs text-(--color-foreground-tertiary)"
			>
				<span className="font-data">行情日 {item.quote_date ?? "—"}</span>
				{mode === "latest" && item.waiting_update && (
					<span
						data-waiting-update="true"
						className="rounded border border-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg) px-1.5 py-0.5 text-xs text-(--color-foreground)"
					>
						{waitingDay ? `${waitingDay}待更新` : `${marketLatestDate ?? "当日"}待更新`}
					</span>
				)}
			</span>
		</span>
	);
}

function WatchlistSearchForm({
	onAdd,
	savedIds,
	searchCatalog,
}: {
	readonly onAdd: (instrumentId: number) => void;
	readonly savedIds: readonly number[];
	readonly searchCatalog: WatchlistSearchFn;
}) {
	const [draft, setDraft] = useState("");
	const [term, setTerm] = useState("");
	const results = useInfiniteQuery({
		queryKey: ["watchlist-search", term],
		queryFn: ({ pageParam }) => searchCatalog(term, pageParam),
		initialPageParam: 0,
		getNextPageParam: (lastPage, allPages) => {
			const loaded = allPages.reduce((count, page) => count + page.items.length, 0);
			return loaded < lastPage.total && lastPage.items.length > 0 ? loaded : undefined;
		},
		enabled: term.length > 0,
		retry: false,
	});
	const items = results.data?.pages.flatMap((page) => page.items) ?? [];
	const total = results.data?.pages.at(0)?.total ?? 0;

	function submit(event: React.FormEvent): void {
		event.preventDefault();
		const next = draft.trim();
		if (next === term) {
			void results.refetch();
			return;
		}
		setTerm(next);
	}

	return (
		<div className="space-y-4">
			<form className="grid gap-1" onSubmit={submit}>
				<label className="grid gap-1 text-xs text-(--color-foreground-tertiary)">
					搜索代码或名称
					<input
						aria-label="搜索代码或名称"
						value={draft}
						onChange={(event) => setDraft(event.currentTarget.value)}
						className="rounded-md border border-(--color-border-primary) bg-(--color-surface-1) px-3 py-2 text-sm text-(--color-foreground)"
						placeholder="例如 贵州茅台 / 600519 / 510300.SH"
					/>
				</label>
				<button
					type="submit"
					disabled={draft.trim().length === 0}
					className="w-full rounded-md bg-(--action-primary-bg) px-3 py-2 text-sm font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover) disabled:opacity-50"
				>
					检索
				</button>
			</form>
			{term.length > 0 && results.isLoading && (
				<p className="text-xs text-(--color-foreground-tertiary)">正在检索 metadata 目录…</p>
			)}
			{term.length > 0 && results.isError && (
				<p role="alert" className="text-xs text-(--color-risk-warning-fg)">
					检索失败：{results.error instanceof Error ? results.error.message : "未知错误"}。清单未修改，可重试。
				</p>
			)}
			{term.length > 0 && !results.isLoading && !results.isError && items.length === 0 && (
				<p role="alert" className="text-xs text-(--color-foreground-tertiary)">
					没有匹配的标的；请调整名称或代码后重试。
				</p>
			)}
			{term.length > 0 && !results.isLoading && !results.isError && items.length > 0 && (
				<>
					<p className="text-xs text-(--color-foreground-tertiary)" data-testid="watchlist-search-evidence">
						共 {total} 项 · 已加载 {items.length}
					</p>
					<ul className="grid gap-2" aria-label="候选结果">
						{items.map((candidate) => (
							<li
								key={candidate.instrument_id}
								className="flex items-center justify-between gap-3 rounded-md border border-(--color-border-subtle) px-3 py-2"
							>
								<div className="min-w-0">
									<p className="truncate text-sm font-medium">{candidate.name}</p>
									<p className="truncate font-mono text-xs text-(--color-foreground-tertiary)">
										{candidate.ticker} · {candidate.exchange} · {candidate.asset_class}
										{candidate.is_active ? "" : " · 已退出"}
									</p>
								</div>
								<button
									type="button"
									aria-label={`加入自选 ${candidate.name}`}
									disabled={savedIds.includes(candidate.instrument_id)}
									onClick={() => {
										onAdd(candidate.instrument_id);
										setDraft("");
										setTerm("");
									}}
									className="shrink-0 rounded-md border border-(--color-border-subtle) px-2 py-1 text-xs hover:bg-(--color-interaction-hover-subtle-bg) disabled:opacity-50"
								>
									{savedIds.includes(candidate.instrument_id) ? "已在自选" : "加入自选"}
								</button>
							</li>
						))}
					</ul>
					{results.hasNextPage && (
						<button
							type="button"
							onClick={() => void results.fetchNextPage()}
							disabled={results.isFetchingNextPage}
							className="w-full rounded-md border border-(--color-border-subtle) px-3 py-2 text-xs hover:bg-(--color-interaction-hover-subtle-bg) disabled:opacity-50"
						>
							{results.isFetchingNextPage ? "正在加载…" : "加载更多"}
						</button>
					)}
				</>
			)}
		</div>
	);
}
