import { Link } from "@tanstack/react-router";
import { type DepthLevelItem, OrderBookDepthLadder, ShareConservationScale } from "@/components/data";
import { Button } from "@/components/ui/button";
import { formatPlanProgressShort, type SignalPlanProgressResponse } from "@/entities/account";
import type { WatchlistItemResponse } from "@/entities/instrument";
import { simulatePreTrade1R } from "@/lib/quant-decimal";
import type {
	DualContextPlanProgressResponse,
	InstrumentDualContextResponse,
	InstrumentObservationResponse,
} from "../api/dual-context";

export interface InstrumentChartDecisionRailProps {
	readonly numericInstrumentId: number;
	readonly ticker: string;
	readonly name: string;
	readonly anchoredEndDate: string | null;
	readonly hasRouter: boolean;
	readonly clockMode: "live" | "historical";
	readonly activeObjectMode: "tomorrow_candidate" | "today_plan";
	readonly dualContext: InstrumentDualContextResponse | undefined;
	readonly activeTodayPlanProgress: SignalPlanProgressResponse | DualContextPlanProgressResponse | null;
	readonly activeTodayPlanMeta: {
		readonly plan_price: number | string;
		readonly stop_price?: number | string | null | undefined;
		readonly target_price?: number | string | null | undefined;
		readonly side: "buy" | "sell";
	} | null;
	readonly activeTodayPlanAccountId: string | undefined;
	readonly draftHref: string;
	readonly observationNote: string;
	readonly onObservationNoteChange: (val: string) => void;
	readonly onSaveObservation: () => void;
	readonly savingObservation: boolean;
	readonly observationFeedback: string | null;
	readonly observations: readonly InstrumentObservationResponse[];
	readonly watchlistItems: readonly WatchlistItemResponse[];
	readonly activeMicroItem:
		| {
				readonly buy_levels?: readonly DepthLevelItem[] | undefined;
				readonly sell_levels?: readonly DepthLevelItem[] | undefined;
				readonly spread_bps?: number | null | undefined;
				readonly obi_5?: number | null | undefined;
				readonly same_side_depth_5_cny?: number | null | undefined;
				readonly order_to_depth_ratio?: number | null | undefined;
				readonly warning_reasons?: readonly string[] | undefined;
		  }
		| undefined;
	readonly liveMicroActive: boolean;
	readonly trialEntry: number | null;
	readonly trialStop: number | null;
	readonly onResetTrialLevels?: (() => void) | undefined;
}

export function InstrumentChartDecisionRail(props: InstrumentChartDecisionRailProps) {
	const {
		numericInstrumentId,
		ticker,
		name,
		anchoredEndDate,
		hasRouter,
		clockMode,
		activeObjectMode,
		dualContext,
		activeTodayPlanProgress,
		activeTodayPlanMeta,
		activeTodayPlanAccountId,
		draftHref,
		observationNote,
		onObservationNoteChange,
		onSaveObservation,
		savingObservation,
		observationFeedback,
		observations,
		watchlistItems,
		activeMicroItem,
		liveMicroActive,
		trialEntry,
		trialStop,
		onResetTrialLevels,
	} = props;

	const trialSizing =
		trialEntry !== null && trialStop !== null && trialEntry > trialStop
			? simulatePreTrade1R({
					entryPrice: trialEntry,
					stopPrice: trialStop,
					shares: 100,
					navCny: 1_000_000,
					maxRiskRatio: 0.01,
				})
			: null;

	return (
		<aside
			aria-label="双对象决策侧栏"
			data-testid="chart-decision-rail"
			data-object-mode={activeObjectMode}
			className="hairline-divider space-y-3 border-t bg-(--surface-canvas) p-3 text-xs lg:border-t-0 lg:border-l"
		>
			{liveMicroActive && activeMicroItem && (
				<div data-testid="chart-rail-dom-orderbook">
					<OrderBookDepthLadder
						buyLevels={activeMicroItem.buy_levels ?? []}
						sellLevels={activeMicroItem.sell_levels ?? []}
						spreadBps={activeMicroItem.spread_bps}
						obi5={activeMicroItem.obi_5}
						sameSideDepth5Cny={activeMicroItem.same_side_depth_5_cny}
						orderToDepthRatio={activeMicroItem.order_to_depth_ratio}
						warningReasons={activeMicroItem.warning_reasons}
						compact
					/>
				</div>
			)}

			{trialSizing && (
				<div data-testid="chart-trial-1r-card" className="space-y-1.5 border-b border-(--border-subtle) pb-2.5">
					<div className="flex items-center justify-between gap-2">
						<span className="font-semibold text-(--status-warn-fg)">◇ 图上拖拽 1R 试算</span>
						{onResetTrialLevels && (
							<button
								type="button"
								onClick={onResetTrialLevels}
								className="text-(--text-tertiary) underline underline-offset-2 hover:text-(--text-primary)"
							>
								复位
							</button>
						)}
					</div>
					<dl className="grid grid-cols-2 gap-1.5 font-data tabular-nums">
						<div>
							<dt className="text-(--text-tertiary)">试算入场 / 止损</dt>
							<dd className="text-(--text-primary)">
								{trialEntry?.toFixed(2)} / {trialStop?.toFixed(2)}
							</dd>
						</div>
						<div>
							<dt className="text-(--text-tertiary)">1% 预算整手</dt>
							<dd className="text-(--text-primary)">{trialSizing.maxAllowedShares} 股</dd>
						</div>
					</dl>
				</div>
			)}

			{dualContext &&
				(activeObjectMode === "tomorrow_candidate" ? (
					<>
						<div className="space-y-1 border-b border-(--border-subtle) pb-2">
							<div className="flex flex-wrap items-center justify-between gap-1.5">
								<span className="text-sm font-semibold text-(--text-primary)">明日候选观察</span>
								<span className="rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1.5 py-0.5 font-medium text-(--brand-accent-stamp-fg)">
									观察中 · 待今日收盘确认 · 最早明日开盘
								</span>
							</div>
							{dualContext.candidate_object && (
								<p className="font-data text-xs text-(--text-secondary)">
									{dualContext.candidate_object.screener_name ?? "观察候选"} · 排名{" "}
									{dualContext.candidate_object.prev_rank != null
										? `#${dualContext.candidate_object.prev_rank} → `
										: ""}
									{dualContext.candidate_object.rank != null ? `#${dualContext.candidate_object.rank}` : "—"} ·
									最早可执行 {dualContext.candidate_object.temporal_context.earliest_executable_date}
								</p>
							)}
						</div>

						<label className="grid gap-1 text-(--text-secondary)">
							盘面观察记录（落盘 SQLite，不干扰今日计划）
							<textarea
								data-testid="chart-observation-note-input"
								rows={3}
								placeholder="记录结构位、突破量能或明日开盘验证条件…"
								value={observationNote}
								onChange={(e) => onObservationNoteChange(e.currentTarget.value)}
								className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) p-2 text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
							/>
						</label>

						<Button
							type="button"
							size="sm"
							variant="default"
							data-testid="chart-save-observation-btn"
							disabled={savingObservation || clockMode === "historical"}
							onClick={onSaveObservation}
							className="w-full"
						>
							{savingObservation ? "保存中…" : "保存观察"}
						</Button>

						{observationFeedback && (
							<p role="status" className="text-xs text-(--text-secondary)">
								{observationFeedback}
							</p>
						)}

						{observations.length > 0 && (
							<div className="space-y-1.5 border-t border-(--border-subtle) pt-2">
								<p className="font-medium text-(--text-secondary)">已保存观察（{observations.length}）</p>
								<ul className="divide-y divide-(--border-subtle)">
									{observations.map((obs) => (
										<li key={obs.observation_id} className="space-y-0.5 py-1.5">
											<div className="font-data text-xs text-(--text-tertiary)">
												基准收盘 {obs.basis_close_date} · 最早 {obs.earliest_executable_date}
											</div>
											<p className="text-(--text-primary)">{obs.thesis}</p>
										</li>
									))}
								</ul>
							</div>
						)}
					</>
				) : (
					<>
						<div className="space-y-1 border-b border-(--border-subtle) pb-2">
							<div className="flex flex-wrap items-center justify-between gap-1.5">
								<span className="text-sm font-semibold text-(--text-primary)">今日已有计划</span>
								<span className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-strip) px-1.5 py-0.5 font-medium text-(--text-primary)">
									今日计划 · 依据昨日收盘
								</span>
							</div>
							{activeTodayPlanProgress && (
								<p className="font-data text-xs text-(--brand-accent)">
									{formatPlanProgressShort(activeTodayPlanProgress)}
								</p>
							)}
						</div>

						{activeTodayPlanProgress && (
							<ShareConservationScale
								plannedShares={activeTodayPlanProgress.planned_shares}
								bookedShares={activeTodayPlanProgress.booked_shares}
								confirmedPendingShares={activeTodayPlanProgress.confirmed_pending_shares}
							/>
						)}

						{activeTodayPlanMeta && (
							<dl className="grid grid-cols-2 gap-2 border-y border-(--border-subtle) py-2 font-data tabular-nums">
								<div>
									<dt className="text-(--text-tertiary)">计划入场价</dt>
									<dd className="text-(--text-primary)">¥{activeTodayPlanMeta.plan_price}</dd>
								</div>
								<div>
									<dt className="text-(--text-tertiary)">结构止损</dt>
									<dd className="text-(--text-primary)">
										{activeTodayPlanMeta.stop_price ? `¥${activeTodayPlanMeta.stop_price}` : "—"}
									</dd>
								</div>
								<div>
									<dt className="text-(--text-tertiary)">计划目标</dt>
									<dd className="text-(--text-primary)">
										{activeTodayPlanMeta.target_price ? `¥${activeTodayPlanMeta.target_price}` : "—"}
									</dd>
								</div>
								<div>
									<dt className="text-(--text-tertiary)">方向</dt>
									<dd className="text-(--text-primary)">{activeTodayPlanMeta.side === "sell" ? "卖出" : "买入"}</dd>
								</div>
							</dl>
						)}

						{hasRouter ? (
							<Link
								to="/portfolio/accounts"
								search={{
									tab: "manual",
									...(activeTodayPlanAccountId ? { account_id: activeTodayPlanAccountId } : {}),
									draft_instrument_id: numericInstrumentId,
									draft_ts_code: ticker,
									draft_name: name,
									draft_side: activeTodayPlanMeta?.side ?? "buy",
									draft_price: activeTodayPlanMeta ? Number(activeTodayPlanMeta.plan_price) : undefined,
									draft_stop: activeTodayPlanMeta?.stop_price ? Number(activeTodayPlanMeta.stop_price) : undefined,
									draft_target: activeTodayPlanMeta?.target_price
										? Number(activeTodayPlanMeta.target_price)
										: undefined,
									draft_quantity: activeTodayPlanProgress
										? activeTodayPlanProgress.remaining_shares || activeTodayPlanProgress.planned_shares
										: undefined,
								}}
								data-testid="chart-create-plan-draft-link"
								className="inline-flex w-full items-center justify-center rounded-(--radius-3) border border-(--brand-accent) bg-(--brand-accent-subtle) px-3 py-1.5 font-medium text-(--brand-accent-stamp-fg) hover:bg-(--interaction-selected-bg)"
							>
								建计划草稿（保护现有草稿）→
							</Link>
						) : (
							<a
								href={draftHref}
								data-testid="chart-create-plan-draft-link"
								className="inline-flex w-full items-center justify-center rounded-(--radius-3) border border-(--brand-accent) bg-(--brand-accent-subtle) px-3 py-1.5 font-medium text-(--brand-accent-stamp-fg) hover:bg-(--interaction-selected-bg)"
							>
								建计划草稿（保护现有草稿）→
							</a>
						)}
					</>
				))}

			{watchlistItems.length > 0 && (
				<div data-testid="instrument-watchlist-quick-switcher" className="hairline-divider space-y-1.5 border-t pt-2.5">
					<div className="flex items-center justify-between gap-2">
						<span className="font-semibold text-(--text-primary)">标的速切（J / K）</span>
						<span className="font-data text-(--text-tertiary)">{watchlistItems.length} 只自选</span>
					</div>
					<ul className="max-h-56 divide-y divide-(--border-subtle) overflow-y-auto border-y border-(--border-subtle)">
						{watchlistItems.map((item) => {
							const active = item.instrument_id === numericInstrumentId;
							return (
								<li key={item.instrument_id}>
									{hasRouter ? (
										<Link
											to="/instruments/$id"
											params={{ id: String(item.instrument_id) }}
											search={{
												tab: "chart",
												...(anchoredEndDate ? { observeDate: anchoredEndDate } : {}),
											}}
											aria-current={active ? "page" : undefined}
											data-row-selected={active ? "true" : undefined}
											className={`flex items-center justify-between gap-2 px-2 py-1.5 text-xs transition-colors ${
												active
													? "font-semibold text-(--text-primary)"
													: "text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg)"
											}`}
										>
											<span className="truncate">{item.name}</span>
											<span className="shrink-0 font-data text-(--text-tertiary)">{item.ticker}</span>
										</Link>
									) : (
										<a
											href={`/instruments/${item.instrument_id}?tab=chart`}
											aria-current={active ? "page" : undefined}
											data-row-selected={active ? "true" : undefined}
											className={`flex items-center justify-between gap-2 px-2 py-1.5 text-xs ${
												active ? "font-semibold text-(--text-primary)" : "text-(--text-secondary)"
											}`}
										>
											<span className="truncate">{item.name}</span>
											<span className="shrink-0 font-data text-(--text-tertiary)">{item.ticker}</span>
										</a>
									)}
								</li>
							);
						})}
					</ul>
				</div>
			)}
		</aside>
	);
}
