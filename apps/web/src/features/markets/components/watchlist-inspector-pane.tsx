import { Link } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { PriceRuler, ShareConservationScale } from "@/components/data";
import { Button } from "@/components/ui/button";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { formatPlanProgressShort, type SignalPlanDetailResponse } from "@/entities/account";
import type { LiveQuoteItemResponse, UpsertWatchlistItemInput, WatchlistItemResponse } from "@/entities/instrument";
import type { WatchlistQuoteItem } from "../api/watchlist-quotes";
import type { MarketCatalogInstrument } from "./market-view-contracts";

export interface WatchlistInspectorPaneProps {
	readonly instrumentId: number | null;
	readonly instrument: MarketCatalogInstrument | undefined;
	readonly sqliteItem: WatchlistItemResponse | undefined;
	readonly syncedPlan: SignalPlanDetailResponse | undefined;
	readonly quoteItem: WatchlistQuoteItem | undefined;
	readonly liveQuote: LiveQuoteItemResponse | undefined;
	readonly observeDate: string | null;
	readonly editingPlan: boolean;
	readonly onEditingPlanChange: (open: boolean) => void;
	readonly onSavePlan: (instrumentId: number, body: UpsertWatchlistItemInput) => void;
	readonly savingPlan: boolean;
	readonly onOpenNextDayPlanDrawer: () => void;
}

function parseOptNum(raw: string): number | null {
	const trimmed = raw.trim();
	if (!trimmed) return null;
	const parsed = Number(trimmed);
	return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

export function WatchlistInspectorPane({
	instrumentId,
	instrument,
	sqliteItem,
	syncedPlan,
	quoteItem,
	liveQuote,
	observeDate,
	editingPlan,
	onEditingPlanChange,
	onSavePlan,
	savingPlan,
	onOpenNextDayPlanDrawer,
}: WatchlistInspectorPaneProps) {
	const [entryStr, setEntryStr] = useState("");
	const [stopStr, setStopStr] = useState("");
	const [targetStr, setTargetStr] = useState("");
	const [thesisStr, setThesisStr] = useState("");
	const [invalidationStr, setInvalidationStr] = useState("");

	useEffect(() => {
		if (instrumentId === null && !editingPlan) return;
		setEntryStr(sqliteItem?.planned_entry != null ? String(sqliteItem.planned_entry) : "");
		setStopStr(sqliteItem?.planned_stop != null ? String(sqliteItem.planned_stop) : "");
		setTargetStr(sqliteItem?.planned_target != null ? String(sqliteItem.planned_target) : "");
		setThesisStr(sqliteItem?.thesis ?? "");
		setInvalidationStr(sqliteItem?.invalidation_condition ?? "");
	}, [instrumentId, sqliteItem, editingPlan]);

	if (instrumentId === null) {
		return (
			<div
				data-testid="watchlist-inspector-pane"
				className="flex h-full flex-col justify-between p-4 text-xs text-(--text-tertiary)"
			>
				<div className="space-y-2 py-8 text-center">
					<p className="font-medium text-(--text-secondary)">未选中观察标的</p>
					<p>在左侧添加或按 J / K 聚焦标的，即可查看价位相对标尺、关注依据与失效条件。</p>
				</div>
				<p
					data-info-level="l2"
					data-info-unit="watchlist-boundary"
					className="border-t border-(--border-subtle) pt-2.5 text-(--text-tertiary)"
				>
					自选清单与计划价位已持久化至本地 SQLite，A 股/ETF/QDII 按真实行情日区分。
				</p>
			</div>
		);
	}

	const spotPrice = liveQuote?.last_price ?? quoteItem?.close ?? null;
	const displayName = instrument?.name ?? quoteItem?.name ?? `标的 ${instrumentId}`;
	const displayTicker = instrument?.ticker ?? quoteItem?.ticker ?? "";
	const planProgress = syncedPlan
		? {
				label: formatPlanProgressShort(syncedPlan.progress),
				plannedShares: syncedPlan.progress.planned_shares,
				bookedShares: syncedPlan.progress.booked_shares,
				confirmedPendingShares: syncedPlan.progress.confirmed_pending_shares,
			}
		: sqliteItem?.today_plan_progress
			? {
					label: sqliteItem.today_plan_progress.progress_label,
					plannedShares: sqliteItem.today_plan_progress.planned_shares,
					bookedShares: sqliteItem.today_plan_progress.booked_shares,
					confirmedPendingShares: sqliteItem.today_plan_progress.confirmed_pending_shares,
				}
			: null;

	const hasRulerLevels =
		sqliteItem?.planned_stop != null || sqliteItem?.planned_entry != null || sqliteItem?.planned_target != null;

	return (
		<div
			data-testid="watchlist-inspector-pane"
			className="flex h-full min-h-0 flex-col divide-y divide-(--border-subtle) text-xs"
		>
			{/* Focused Instrument Identity + Spot */}
			<section className="space-y-1.5 p-3.5">
				<div className="flex items-start justify-between gap-2">
					<div className="min-w-0">
						<h2 className="truncate text-sm font-semibold text-(--text-primary)">{displayName}</h2>
						<p className="font-data text-(--text-tertiary)">
							{displayTicker || `ID ${instrumentId}`}
							{instrument?.exchange ? ` · ${instrument.exchange}` : ""}
							{quoteItem?.quote_date ? ` · ${quoteItem.quote_date}` : ""}
						</p>
					</div>
					<div className="text-right font-tabular">
						<p className="text-base font-semibold text-(--text-primary)">
							{spotPrice != null ? spotPrice.toFixed(2) : "—"}
						</p>
						{liveQuote && <span className="text-xs text-(--brand-accent)">盘中参考</span>}
					</div>
				</div>

				{/* Quick Action CTAs */}
				<div className="flex flex-wrap items-center gap-1.5 pt-1">
					<Button
						type="button"
						size="xs"
						variant="default"
						data-testid="watchlist-inspector-open-plan"
						onClick={onOpenNextDayPlanDrawer}
					>
						核对计划
					</Button>
					<Link
						to="/instruments/$id"
						params={{ id: String(instrumentId) }}
						search={{
							tab: "chart",
							period: "5m",
							...(observeDate ? { observeDate } : {}),
						}}
						data-testid="watchlist-inspector-5m-link"
						className="inline-flex h-7 items-center gap-1 rounded-(--radius-3) border border-(--border-default) bg-(--surface-panel-base) px-2.5 text-xs font-medium text-(--text-primary) hover:bg-(--interaction-hover-subtle-bg)"
					>
						<DittoIcon name="chart-line" size={12} />
						看最新 5 分钟图
					</Link>
					<Button type="button" size="xs" variant="outline" onClick={() => onEditingPlanChange(!editingPlan)}>
						{editingPlan ? "收起编辑" : "编辑价位"}
					</Button>
				</div>
			</section>

			{/* Visual PriceRuler (Stop - Entry - Spot - Target) */}
			<section aria-label="价位相对位置尺" className="space-y-2 p-3.5">
				<div className="flex items-center justify-between">
					<span className="font-medium text-(--text-secondary)">价位标尺（止损 · 入场 · 现价 · 目标）</span>
				</div>
				{hasRulerLevels ? (
					<PriceRuler
						stopPrice={sqliteItem?.planned_stop ?? null}
						entryPrice={sqliteItem?.planned_entry ?? null}
						spotPrice={spotPrice}
						targetPrice={sqliteItem?.planned_target ?? null}
					/>
				) : (
					<p className="text-(--text-tertiary)">尚未设定计划价位，点击「编辑价位」录入止损/入场/目标位。</p>
				)}
				<dl className="grid grid-cols-3 gap-2 font-data tabular-nums text-(--text-secondary)">
					<div>
						<dt className="text-(--text-tertiary)">止损</dt>
						<dd className="text-(--text-primary)">
							{sqliteItem?.planned_stop != null ? sqliteItem.planned_stop.toFixed(2) : "—"}
						</dd>
					</div>
					<div>
						<dt className="text-(--text-tertiary)">入场</dt>
						<dd className="text-(--text-primary)">
							{sqliteItem?.planned_entry != null ? sqliteItem.planned_entry.toFixed(2) : "—"}
						</dd>
					</div>
					<div>
						<dt className="text-(--text-tertiary)">目标</dt>
						<dd className="text-(--text-primary)">
							{sqliteItem?.planned_target != null ? sqliteItem.planned_target.toFixed(2) : "—"}
						</dd>
					</div>
				</dl>
			</section>

			{/* Thesis & Invalidation Condition */}
			<section aria-label="关注依据与退出笔记" className="space-y-2 p-3.5">
				<div>
					<span className="font-medium text-(--text-secondary)">关注依据</span>
					<p className="mt-0.5 text-(--text-primary)">
						{sqliteItem?.thesis?.trim() ? sqliteItem.thesis : "暂无记录，点击「编辑价位」补充结构逻辑。"}
					</p>
				</div>
				<div>
					<span className="font-medium text-(--status-warn-fg)">失效条件</span>
					<p className="mt-0.5 text-(--text-primary)">
						{sqliteItem?.invalidation_condition?.trim()
							? sqliteItem.invalidation_condition
							: "尚未明确跌破或证伪条件。"}
					</p>
				</div>
			</section>

			{/* Plan Editor inside Inspector */}
			{editingPlan && (
				<section
					data-testid={`watchlist-plan-editor-${instrumentId}`}
					className="space-y-2.5 bg-(--surface-panel-base) p-3.5"
				>
					<div className="grid grid-cols-3 gap-2">
						<label className="grid gap-1 text-(--text-secondary)">
							计划入场价
							<input
								aria-label="计划入场价"
								type="number"
								step="0.01"
								value={entryStr}
								onChange={(e) => setEntryStr(e.currentTarget.value)}
								className="rounded-(--radius-2) border border-(--border-default) bg-(--surface-panel-base) px-2 py-1 font-data text-xs text-(--text-primary)"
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
								className="rounded-(--radius-2) border border-(--border-default) bg-(--surface-panel-base) px-2 py-1 font-data text-xs text-(--text-primary)"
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
								className="rounded-(--radius-2) border border-(--border-default) bg-(--surface-panel-base) px-2 py-1 font-data text-xs text-(--text-primary)"
							/>
						</label>
					</div>
					<label className="grid gap-1 text-(--text-secondary)">
						关注逻辑
						<input
							aria-label="关注逻辑"
							type="text"
							value={thesisStr}
							onChange={(e) => setThesisStr(e.currentTarget.value)}
							placeholder="记录趋势/结构位或景气逻辑…"
							className="rounded-(--radius-2) border border-(--border-default) bg-(--surface-panel-base) px-2 py-1 text-xs text-(--text-primary)"
						/>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						失效条件
						<input
							aria-label="失效条件"
							type="text"
							value={invalidationStr}
							onChange={(e) => setInvalidationStr(e.currentTarget.value)}
							placeholder="明确跌破何处或什么事件后放弃跟踪…"
							className="rounded-(--radius-2) border border-(--border-default) bg-(--surface-panel-base) px-2 py-1 text-xs text-(--text-primary)"
						/>
					</label>
					<div className="flex justify-end gap-2 pt-1">
						<Button type="button" size="xs" variant="outline" onClick={() => onEditingPlanChange(false)}>
							取消
						</Button>
						<Button
							type="button"
							size="xs"
							variant="default"
							disabled={savingPlan}
							data-testid={`watchlist-save-plan-${instrumentId}`}
							onClick={() => {
								onSavePlan(instrumentId, {
									planned_entry: parseOptNum(entryStr),
									planned_stop: parseOptNum(stopStr),
									planned_target: parseOptNum(targetStr),
									thesis: thesisStr.trim(),
									invalidation_condition: invalidationStr.trim(),
								});
								onEditingPlanChange(false);
							}}
						>
							保存价位与依据
						</Button>
					</div>
				</section>
			)}

			{/* Synced Signal Execution Progress */}
			{planProgress && (
				<section className="space-y-1.5 p-3.5">
					<div className="flex items-center justify-between">
						<span className="font-medium text-(--text-secondary)">今日关联计划进度</span>
						<span className="font-data text-(--brand-accent)">{planProgress.label}</span>
					</div>
					<ShareConservationScale
						plannedShares={planProgress.plannedShares}
						bookedShares={planProgress.bookedShares}
						confirmedPendingShares={planProgress.confirmedPendingShares}
						compact
					/>
				</section>
			)}

			<footer data-info-level="l2" data-info-unit="watchlist-boundary" className="mt-auto p-3 text-(--text-tertiary)">
				自选与计划已持久化至本地 SQLite（纳入热备）；A 股、ETF 与跨境 QDII 按真实行情日区分，缺报价绝不填 0。
			</footer>
		</div>
	);
}
