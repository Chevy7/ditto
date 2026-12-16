import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "@/api/errors";
import type { LiveQuoteItemResponse } from "@/api/intraday";
import { PageActionBar } from "@/components/domain/page-action-overlay";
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
	const navigate = useNavigate();
	const [ids, setIds] = useState<number[]>(readLocalWatchlist);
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

	useEffect(() => {
		localStorage.setItem(LOCAL_WATCHLIST_STORAGE_KEY, JSON.stringify(ids));
		if (ids.length === 0) {
			setSelectedId(null);
			setQuickChartOpen(false);
		} else if (selectedId === null || !ids.includes(selectedId)) {
			setSelectedId(ids[0] ?? null);
		}
	}, [ids, selectedId]);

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
		setIds((current) => (current.includes(instrumentId) ? current : [...current, instrumentId]));
		setSelectedId(instrumentId);
		setActiveOverlay(null);
	}

	const mainContent = (
		<div className="flex h-full min-h-0 flex-col">
			<section
				aria-label="观察列表摘要"
				className="grid shrink-0 grid-cols-1 divide-y divide-(--color-border-subtle) border-b border-(--color-border-subtle) bg-(--color-surface-panel-base) md:grid-cols-3 md:divide-x md:divide-y-0"
				data-info-level="l1"
				data-info-unit="watchlist-summary"
			>
				<div className="flex min-w-0 flex-col justify-center px-4 py-2.5">
					<span className="text-xs text-(--color-foreground-tertiary)">当前清单</span>
					<div className="mt-1 flex flex-wrap items-center gap-2">
						<span className="font-data text-sm">{ids.length} 个本地标的</span>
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
						title="本地 Watchlist"
						subtitle={
							mode === "common_date" && commonTradeDate
								? `${ids.length} symbols · 共同交易日 ${commonTradeDate}（缺报价显式标注，不填0不充数）`
								: `${ids.length} symbols · J/K 选行 · Space 联动 K 线 · Enter 展开详情`
						}
					/>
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
										onRemove={() => setIds((current) => current.filter((entry) => entry !== id))}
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
						<p className="truncate text-xs font-medium">
							自选监控{" "}
							<span className="font-normal text-(--color-foreground-tertiary)">
								· 区分 A 股 / ETF 真实行情日 · 共同日缺报价显式提示，不填 0 不臆测停牌
							</span>
						</p>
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
							<p>此清单仅保存在当前浏览器，不会同步到服务端或其他设备。</p>
							<p>
								A 股与 ETF
								各自按真实最新可发布行情日展示；落后于市场最新日的资产类别显式标注「待更新」，与已确认停牌区分。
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
				onClear={() => {
					setIds([]);
					setActiveOverlay(null);
				}}
				onClose={() => setActiveOverlay(null)}
				addForm={<WatchlistSearchForm savedIds={ids} searchCatalog={searchCatalog} onAdd={addInstrument} />}
			/>
		</>
	);
}

function WatchlistEntryRow({
	instrumentId,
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
	onRemove,
	resolveEntry,
}: {
	readonly instrumentId: number;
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
	readonly onRemove: () => void;
	readonly resolveEntry: WatchlistEntryFn;
}) {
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

	return (
		<li
			data-info-level="l3"
			data-info-unit="watchlist-row"
			data-instrument-id={instrument.instrument_id}
			data-selected={selected ? "true" : "false"}
			data-row-state={instrument.is_active ? "active" : "delisted"}
			className={`flex flex-wrap items-center gap-x-4 gap-y-1 border-l-2 px-4 py-2.5 text-sm transition-colors ${
				selected
					? "border-l-(--brand-accent) bg-(--interaction-selected-bg)"
					: "border-l-transparent hover:bg-(--color-interaction-hover-subtle-bg)"
			}`}
		>
			<div className="min-w-[11rem] flex-1">
				<Link
					ref={registerRowRef}
					to="/instruments/$id"
					params={{ id: String(instrument.instrument_id) }}
					{...(linkSearch ? { search: linkSearch } : {})}
					onFocus={onSelect}
					onClick={onSelect}
					className="font-medium hover:text-(--color-accent)"
				>
					{instrument.name}
				</Link>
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
					data-testid={`watchlist-live-quote-${liveQuote.instrument_id ?? liveQuote.ts_code}`}
					className="rounded-(--radius-2) bg-(--surface-canvas) px-1.5 py-0.5 font-data text-xs tabular-nums text-(--brand-accent)"
				>
					实时 {liveQuote.last_price.toFixed(2)}
					{liveQuote.change_pct != null
						? ` ${liveQuote.change_pct > 0 ? "+" : liveQuote.change_pct < 0 ? "−" : ""}${Math.abs(liveQuote.change_pct).toFixed(2)}%`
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
					: `${formatSigned(item.change)}${item.change_pct == null ? "" : ` (${formatSigned(item.change_pct * 100)}%)`}`}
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
					className="w-full rounded-md bg-(--brand-accent) px-3 py-2 text-sm font-medium text-(--brand-accent-fg) disabled:opacity-50"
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
