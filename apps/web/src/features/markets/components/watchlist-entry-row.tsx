import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect } from "react";
import { ApiError } from "@/api/errors";
import { formatPlanProgressShort, type SignalPlanDetailResponse } from "@/entities/account";
import type { LiveQuoteItemResponse, WatchlistItemResponse } from "@/entities/instrument";
import { useNavigationTrailStore } from "@/features/navigation";
import type { WatchlistQuoteItem, WatchlistQuotesMode } from "../api/watchlist-quotes";
import { marketsQueries } from "../queries/markets-queries";
import type { MarketCatalogInstrument, WatchlistEntryFn } from "./market-view-contracts";

const WEEKDAY_ZH = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"] as const;
const QUOTE_CELL_WIDTH_CLASS = "inline-flex w-[22rem] flex-none justify-end";

export function weekdayLabel(isoDate: string | null | undefined): string {
	if (!isoDate) return "";
	const parsed = new Date(`${isoDate}T00:00:00Z`);
	if (Number.isNaN(parsed.getTime())) return "";
	return WEEKDAY_ZH[parsed.getUTCDay()] ?? "";
}

function formatSigned(value: number, digits = 2): string {
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	return `${sign}${Math.abs(value).toFixed(digits)}`;
}

function isCrossBorderQdiiEtf(instrument: MarketCatalogInstrument): boolean {
	if (instrument.asset_class !== "etf") return false;
	return (
		/^(513|1595\d{2}|1596\d{2})/.test(instrument.ticker) ||
		/纳指|标普|QDII|恒生|日经|海外|美国|德国|道琼斯|港股/i.test(instrument.name)
	);
}

export function WatchlistEntryRow({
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
	onOpenEditPlan,
	onToggleQuickChart,
	onRegisterMeta,
	registerRowRef,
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
	readonly onOpenEditPlan: () => void;
	readonly onToggleQuickChart: () => void;
	readonly onRegisterMeta: (instrument: MarketCatalogInstrument) => void;
	readonly registerRowRef: (el: HTMLElement | null) => void;
	readonly onRemove: (() => void) | undefined;
	readonly resolveEntry: WatchlistEntryFn;
}) {
	const entry = useQuery(marketsQueries.resolvedWatchlistEntry(instrumentId, resolveEntry));

	useEffect(() => {
		if (entry.data) onRegisterMeta(entry.data);
	}, [entry.data, onRegisterMeta]);

	if (entry.isError) {
		const unknown = entry.error instanceof ApiError && entry.error.status === 404;
		return (
			<li
				data-info-level="l3"
				data-info-unit="watchlist-row"
				data-row-state={unknown ? "unknown" : "error"}
				className="flex items-center justify-between gap-3 px-4 py-2.5 text-xs"
			>
				<div>
					<p className="font-medium text-(--text-primary)">
						{unknown ? `目录中未找到标的 ID ${instrumentId}` : `标的 ID ${instrumentId} 解析失败`}
					</p>
					<p className="mt-0.5 text-(--text-tertiary)">
						{unknown ? "该对象不会从清单中静默消失；可移除或保留待目录恢复。" : "该对象保留在清单中，可重试解析。"}
					</p>
				</div>
				<div className="flex shrink-0 items-center gap-1.5">
					{!unknown && (
						<button
							type="button"
							onClick={() => void entry.refetch()}
							className="rounded-(--radius-3) border border-(--border-subtle) px-2 py-1 hover:bg-(--interaction-hover-subtle-bg)"
						>
							重试
						</button>
					)}
					<button
						type="button"
						aria-label={`移除 未知标的 ${instrumentId}`}
						disabled={!onRemove}
						onClick={onRemove}
						className="rounded-(--radius-3) border border-(--border-subtle) px-2 py-1 hover:bg-(--interaction-hover-subtle-bg)"
					>
						移除
					</button>
				</div>
			</li>
		);
	}

	if (entry.data === undefined) {
		return (
			<li data-info-level="l3" data-info-unit="watchlist-row" className="px-4 py-2.5 text-xs text-(--text-tertiary)">
				正在解析标的 {instrumentId}…
			</li>
		);
	}

	const instrument = entry.data;
	const observeDate = mode === "common_date" ? commonTradeDate : null;
	const linkSearch =
		mode === "common_date" && observeDate && quoteItem?.close != null
			? ({ tab: "chart", observeDate } as const)
			: undefined;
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
			data-row-selected={selected ? "true" : undefined}
			data-row-state={instrument.is_active ? "active" : "delisted"}
			onMouseDown={onSelect}
			className={`flex flex-wrap items-center gap-x-3 gap-y-1 border-l-2 px-4 py-2 text-xs transition-colors ${
				selected
					? "border-l-(--brand-accent) bg-(--interaction-selected-bg)"
					: "border-l-transparent hover:bg-(--interaction-hover-subtle-bg)"
			}`}
		>
			<div className="min-w-[10.5rem] flex-1">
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
						className="text-sm font-medium text-(--text-primary) hover:text-(--text-link)"
					>
						{instrument.name}
					</Link>
					<span className="font-data text-(--text-tertiary)">
						{instrument.ticker} · {instrument.exchange}
					</span>
					{!instrument.is_active && (
						<span className="rounded-(--radius-2) bg-(--status-warn-bg) px-1 py-0.5 text-(--status-warn-fg)">
							已退出
						</span>
					)}
					{isQdii && (
						<span
							data-testid={`watchlist-qdii-lag-${instrument.instrument_id}`}
							className="rounded-(--radius-2) border border-(--border-warning) bg-(--status-warn-bg) px-1.5 py-0.5 font-medium text-(--status-warn-fg)"
						>
							QDII T+1 净值滞后
						</span>
					)}
					{linkedPlanProgressLabel && (
						<span
							data-testid={`watchlist-plan-progress-${instrument.instrument_id}`}
							className="rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-(--brand-accent-stamp-fg)"
						>
							{syncedPlan ? `信号 ${syncedPlan.signal_date}` : "已关联计划"} · {linkedPlanProgressLabel}
						</span>
					)}
				</div>
			</div>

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

			<div className="flex shrink-0 items-center gap-1">
				<button
					type="button"
					data-testid={`watchlist-edit-plan-${instrument.instrument_id}`}
					onClick={(event) => {
						event.stopPropagation();
						onOpenEditPlan();
					}}
					className="rounded-(--radius-3) border border-(--border-subtle) px-2 py-1 text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary)"
				>
					计划/逻辑
				</button>
				<button
					type="button"
					aria-label={`快查 K 线 ${instrument.name}`}
					data-testid={`watchlist-quick-chart-${instrument.instrument_id}`}
					onClick={(event) => {
						event.stopPropagation();
						onToggleQuickChart();
					}}
					className="rounded-(--radius-3) border border-(--border-subtle) px-2 py-1 text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary)"
				>
					K线
				</button>
				<button
					type="button"
					aria-label={`移除 ${instrument.name}`}
					disabled={!onRemove}
					onClick={(event) => {
						event.stopPropagation();
						onRemove?.();
					}}
					className="rounded-(--radius-3) border border-(--border-subtle) px-2 py-1 text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary)"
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
	if (isLoading) return <span className={QUOTE_CELL_WIDTH_CLASS}>行情解析中…</span>;
	if (isError) {
		return (
			<span className={`${QUOTE_CELL_WIDTH_CLASS} flex items-center justify-end gap-2`}>
				<span data-quote-state="error" className="text-(--status-warn-fg)">
					行情读取失败
				</span>
				<button
					type="button"
					aria-label={`重试行情 ${instrumentName}`}
					onClick={(event) => {
						event.stopPropagation();
						onRetry();
					}}
					className="rounded-(--radius-3) border border-(--border-subtle) px-2 py-0.5 hover:bg-(--interaction-hover-subtle-bg)"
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
				<span className="rounded-(--radius-2) border border-(--border-warning) bg-(--status-warn-bg) px-1.5 py-0.5 font-data whitespace-nowrap text-(--text-primary)">
					{weekday ? `缺${weekday}报价` : "缺当日报价"}
					{targetDay ? ` (${targetDay})` : ""}
				</span>
			</span>
		);
	}
	if (!item || item.close == null || item.missing_reason === "NO_HISTORY") {
		return (
			<span data-quote-state="unavailable" className={QUOTE_CELL_WIDTH_CLASS}>
				<span className="text-(--text-tertiary)">行情不可得</span>
			</span>
		);
	}

	const direction =
		item.change === null || item.change === undefined || item.change === 0 ? "flat" : item.change > 0 ? "up" : "down";
	const waitingDay = weekdayLabel(marketLatestDate);

	return (
		<span className={`${QUOTE_CELL_WIDTH_CLASS} flex items-baseline justify-end gap-2.5`}>
			{liveQuote && (
				<span
					data-testid={`watchlist-live-quote-${liveQuote.instrument_id ?? liveQuote.ticker}`}
					className="rounded-(--radius-2) bg-(--surface-canvas) px-1.5 py-0.5 font-tabular text-(--brand-accent)"
				>
					实时 {liveQuote.last_price.toFixed(2)}
					{liveQuote.change_rate != null
						? ` ${liveQuote.change_rate > 0 ? "+" : liveQuote.change_rate < 0 ? "−" : ""}${(Math.abs(liveQuote.change_rate) * 100).toFixed(2)}%`
						: ""}
				</span>
			)}
			<span data-quote-field="close" className="w-16 text-right font-tabular text-sm font-medium text-(--text-primary)">
				{item.close.toFixed(2)}
			</span>
			<span
				data-quote-field="change"
				className={`w-[7.5rem] whitespace-nowrap text-right font-tabular ${
					direction === "up"
						? "text-(--color-market-up)"
						: direction === "down"
							? "text-(--color-market-down)"
							: "text-(--text-secondary)"
				}`}
			>
				{item.change == null
					? "—"
					: `${formatSigned(item.change)}${item.change_rate == null ? "" : ` (${formatSigned(item.change_rate * 100)}%)`}`}
			</span>
			<span data-quote-field="date" className="inline-flex items-center gap-1 whitespace-nowrap text-(--text-tertiary)">
				<span className="font-data">行情日 {item.quote_date ?? "—"}</span>
				{mode === "latest" && item.waiting_update && (
					<span
						data-waiting-update="true"
						className="rounded-(--radius-2) border border-(--border-warning) bg-(--status-warn-bg) px-1 py-0.5 text-(--status-warn-fg)"
					>
						{waitingDay ? `${waitingDay}待更新` : `${marketLatestDate ?? "当日"}待更新`}
					</span>
				)}
			</span>
		</span>
	);
}
