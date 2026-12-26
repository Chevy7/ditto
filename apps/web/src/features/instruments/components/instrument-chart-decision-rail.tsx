import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { type DepthLevelItem, OrderBookDepthLadder, ShareConservationScale } from "@/components/data";
import { Button } from "@/components/ui/button";
import { formatPlanProgressShort, type SignalPlanProgressResponse, signalPlanQueries } from "@/entities/account";
import type { WatchlistItemResponse } from "@/entities/instrument";
import { useQueryClockStore } from "@/features/shell";
import { simulatePreTrade1R } from "@/lib/quant-decimal";
import type {
	DualContextPlanProgressResponse,
	InstrumentDualContextResponse,
	InstrumentObservationResponse,
} from "../api/dual-context";

export interface InstrumentChartDecisionRailProps {
	readonly reviewHref?: string | undefined;
	readonly planError?: string | null | undefined;
	readonly isHalted?: boolean | undefined;
	readonly allowManualTransfer?: boolean | undefined;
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
		readonly signal_date?: string | undefined;
		readonly basis_close_date?: string | null | undefined;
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

function fmtMd(iso: string | null | undefined): string | null {
	if (!iso) return null;
	const match = /^\d{4}-(\d{2}-\d{2})/.exec(iso.trim());
	return match?.[1] ?? iso;
}

export function InstrumentChartDecisionRail(props: InstrumentChartDecisionRailProps) {
	const {
		reviewHref,
		planError,
		isHalted,
		allowManualTransfer,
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

	const [sizingMode, setSizingMode] = useState<"auto" | "paper" | "hypothetical">("auto");
	const isConfirmedPostClose = useQueryClockStore((s) =>
		s.mode === "historical" ? s.phase === "POST_CLOSE" : s.liveDate !== null && s.livePhase === "POST_CLOSE",
	);
	const isPostCloseOrHistorical = isConfirmedPostClose;
	const [selectedPaperAccountId, setSelectedPaperAccountId] = useState<string>("");
	const [hypotheticalCapitalStr, setHypotheticalCapitalStr] = useState("1000000");
	const valuationDay = useQueryClockStore((s) =>
		s.mode === "historical" ? s.asOfDate : (s.liveDate ?? anchoredEndDate),
	);
	const valuationPhase = useQueryClockStore((s) => (s.mode === "historical" ? s.phase : s.livePhase));
	const capitalBasisQuery = useQuery(
		signalPlanQueries.sizingCapitalBasis(
			{
				preferredAccountId: activeTodayPlanAccountId,
				asOfDate: valuationDay,
				phase: valuationPhase ?? "POST_CLOSE",
				selectedMode: sizingMode,
				selectedPaperAccountId: selectedPaperAccountId || undefined,
			},
			{ enabled: trialEntry !== null && trialStop !== null && trialEntry > trialStop },
		),
	);
	const capitalBasis = capitalBasisQuery.isError || capitalBasisQuery.isFetching ? undefined : capitalBasisQuery.data;
	const parsedHypothetical = Number(hypotheticalCapitalStr);
	const hypotheticalCapital = Number.isFinite(parsedHypothetical) && parsedHypothetical > 0 ? parsedHypothetical : 0;
	const isStaleAccount = capitalBasis?.status === "stale_account";
	const activeSizingNav =
		capitalBasis?.status === "manual" || capitalBasis?.status === "paper"
			? (capitalBasis.equityCny ?? 0)
			: capitalBasis?.status === "hypothetical"
				? hypotheticalCapital
				: 0;
	const trialCapitalLabel =
		capitalBasis?.status === "manual"
			? `实盘账户权益 ¥${Math.round(activeSizingNav).toLocaleString("zh-CN")}（${capitalBasis.accountName ?? capitalBasis.accountId}）`
			: capitalBasis?.status === "paper"
				? `Paper 账户权益 ¥${Math.round(activeSizingNav).toLocaleString("zh-CN")}（${capitalBasis.accountName ?? capitalBasis.accountId}）`
				: isStaleAccount
					? `账户 ${capitalBasis.accountId} 已失效，请重新选择（禁止自动换户）`
					: capitalBasis?.status === "choose_paper"
						? capitalBasis.paperOptions.length
							? "请选择 Paper 账户后试算"
							: "暂无可供试算的 Paper 账户"
						: capitalBasisQuery.isError
							? "权益读取失败，请重新核对账户"
							: !capitalBasis
								? "正在核对账户权益…"
								: hypotheticalCapital > 0
									? `假设本金 ¥${hypotheticalCapital.toLocaleString("zh-CN")}（可编辑 · 仅试算，不可登记/否决/导出真实指令）`
									: "请填写大于零的假设本金";

	const trialSizing =
		trialEntry !== null && trialStop !== null && trialEntry > trialStop && activeSizingNav > 0
			? simulatePreTrade1R({
					entryPrice: trialEntry,
					stopPrice: trialStop,
					shares: 0,
					navCny: activeSizingNav,
					maxRiskRatio: 0.01,
					instrumentCode: ticker,
				})
			: null;

	return (
		<aside
			aria-label="双对象决策侧栏"
			data-testid="chart-decision-rail"
			data-object-mode={activeObjectMode}
			className="hairline-divider space-y-3 border-t bg-(--surface-canvas) p-3 text-sm lg:border-t-0 lg:border-l"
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

			{trialEntry !== null && trialStop !== null && trialEntry > trialStop && (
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
								{trialEntry} / {trialStop}
							</dd>
						</div>
						<div>
							<dt className="text-(--text-tertiary)">1% 风险预算可报</dt>
							<dd className="text-(--text-primary)">
								{isStaleAccount ? "账户已失效" : trialSizing ? `${trialSizing.maxAllowedShares} 股` : "待核对"}
							</dd>
						</div>
					</dl>
					<div className="flex flex-wrap items-center gap-1.5 text-(--text-tertiary)">
						<button
							type="button"
							onClick={() => setSizingMode("auto")}
							className={`underline underline-offset-2 ${sizingMode === "auto" ? "font-semibold text-(--brand-accent)" : ""}`}
						>
							自动(实盘优先)
						</button>
						<button
							type="button"
							onClick={() => setSizingMode("hypothetical")}
							className={`underline underline-offset-2 ${sizingMode === "hypothetical" ? "font-semibold text-(--brand-accent)" : ""}`}
						>
							假设本金
						</button>
						<button
							type="button"
							onClick={() => setSizingMode("paper")}
							className="min-h-6 underline"
							aria-pressed={sizingMode === "paper"}
						>
							Paper 账户
						</button>
						{sizingMode === "paper" && (capitalBasis?.paperOptions.length ?? 0) > 0 && (
							<select
								aria-label="选取 Paper 账户权益"
								value={selectedPaperAccountId}
								onChange={(e) => {
									setSelectedPaperAccountId(e.currentTarget.value);
									setSizingMode("paper");
								}}
								className="h-6 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-1 text-xs text-(--text-primary)"
							>
								<option value="">Paper…</option>
								{(capitalBasis?.paperOptions ?? []).map((p) => (
									<option key={p.accountId} value={p.accountId}>
										{p.accountName}
									</option>
								))}
							</select>
						)}
					</div>
					<p className={isStaleAccount ? "text-(--status-danger-fg)" : "text-(--text-tertiary)"}>{trialCapitalLabel}</p>
					{capitalBasis?.status === "hypothetical" && (
						<label className="grid gap-1 text-(--text-tertiary)">
							<span>编辑假设本金（元）</span>
							<input
								type="number"
								aria-label="假设本金（元）"
								data-testid="chart-trial-capital-input"
								min="1000"
								step="10000"
								value={hypotheticalCapitalStr}
								onChange={(e) => setHypotheticalCapitalStr(e.currentTarget.value)}
								className="h-7 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 font-data text-xs text-(--text-primary)"
							/>
						</label>
					)}
				</div>
			)}

			{dualContext &&
				(activeObjectMode === "tomorrow_candidate" ? (
					<>
						<div className="space-y-1 border-b border-(--border-subtle) pb-2">
							<div className="flex flex-wrap items-center justify-between gap-1.5">
								<span className="text-sm font-semibold text-(--text-primary)">
									{(() => {
										const obsMd = fmtMd(
											dualContext.candidate_object?.temporal_context.observation_date ?? anchoredEndDate,
										);
										return obsMd ? `${obsMd} 候选观察` : "明日候选观察";
									})()}
								</span>
								<span className="rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1.5 py-0.5 font-medium text-(--brand-accent-stamp-fg)">
									{(() => {
										const tc = dualContext.candidate_object?.temporal_context;
										const basisMd = fmtMd(tc?.basis_close_date);
										const execMd = fmtMd(tc?.earliest_executable_date);
										if (basisMd && execMd) {
											return isPostCloseOrHistorical
												? `已收 ${basisMd} 确认 · 最早 ${execMd}`
												: `待 ${basisMd} 收盘 · 最早 ${execMd}`;
										}
										return isPostCloseOrHistorical
											? "观察候选 · 已收盘确认 · 最早下一交易日开盘"
											: "观察中 · 待收盘确认 · 最早下一交易日开盘";
									})()}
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
							盘面观察记录（不干扰今日计划）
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

						{clockMode === "historical" ? (
							<p>历史只读，不能保存观察</p>
						) : isHalted ? (
							<p>停牌中，可记录观察，暂不准备委托</p>
						) : (
							<p>仅保存候选观察，既有计划保持不变</p>
						)}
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
								<span className="text-sm font-semibold text-(--text-primary)">
									{(() => {
										const sigMd = fmtMd(activeTodayPlanMeta?.signal_date ?? anchoredEndDate);
										return activeTodayPlanMeta ? (sigMd ? `${sigMd} 已有计划` : "已有计划") : "核对原计划";
									})()}
								</span>
								<span className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-strip) px-1.5 py-0.5 font-medium text-(--text-primary)">
									{(() => {
										const sigMd = fmtMd(activeTodayPlanMeta?.signal_date);
										const basisMd = fmtMd(activeTodayPlanMeta?.basis_close_date);
										if (sigMd && basisMd) return `${sigMd} 计划 · 依据 ${basisMd} 收盘`;
										if (basisMd) return `计划 · 依据 ${basisMd} 收盘`;
										return "缺少计划依据日";
									})()}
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

						{planError && <p role="status">{planError}</p>}
						{reviewHref ? (
							<Button asChild size="sm" className="w-full">
								<a data-testid="chart-review-plan" href={reviewHref}>
									{planError ? "返回原信号核对" : "核对原计划"}
								</a>
							</Button>
						) : (
							!planError && <p>缺少原信号定位信息，请从信号台重新选择</p>
						)}
						{!allowManualTransfer ? null : hasRouter ? (
							<Link
								to="/portfolio/accounts"
								search={{
									tab: "manual",
									...(activeTodayPlanAccountId ? { account_id: activeTodayPlanAccountId } : {}),
									draft_instrument_id: numericInstrumentId,
									draft_ticker: ticker,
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
								data-testid="chart-transfer-manual-draft"
								className="inline-flex w-full items-center justify-center rounded-(--radius-3) border border-(--brand-accent) bg-(--brand-accent-subtle) px-3 py-1.5 font-medium text-(--brand-accent-stamp-fg) hover:bg-(--interaction-selected-bg)"
							>
								按原计划准备手工成交（保留原稿）→
							</Link>
						) : (
							<a
								href={draftHref}
								data-testid="chart-transfer-manual-draft"
								className="inline-flex w-full items-center justify-center rounded-(--radius-3) border border-(--brand-accent) bg-(--brand-accent-subtle) px-3 py-1.5 font-medium text-(--brand-accent-stamp-fg) hover:bg-(--interaction-selected-bg)"
							>
								按原计划准备手工成交（保留原稿）→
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
