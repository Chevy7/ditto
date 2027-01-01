import { Link, useRouter } from "@tanstack/react-router";
import type { ComponentRef, MouseEvent as ReactMouseEvent, ReactNode } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { readFailure } from "@/api/operation-result";
import {
	AuctionPrecheckBadge,
	DittoTable,
	type DittoTableColumn,
	LotDiscretizationStrip,
	OrderBookDepthLadder,
	PreTrade1RCalculator,
	ShareConservationBar,
	TriStateDecisionGlyph,
} from "@/components/data";
import { WorkspaceSplitLayout } from "@/components/layout";
import { Accordion, AccordionContent, AccordionItem, AccordionTrigger } from "@/components/ui/accordion";
import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { DittoIcon } from "@/components/ui/ditto-icon";
import {
	formatPlanProgressShort,
	missingSignalPackage,
	needsSignalReview,
	type SignalQueueHealth,
	type SignalQueueRow,
} from "@/entities/account";
import { formatTickPrice, resolvePricePrecision } from "@/entities/instrument";
import { useQueryClockStore } from "@/entities/query-clock";
import { returnThroughHistory, useNavigationTrailStore } from "@/features/navigation";
import { ActionDiagnostic } from "@/lib/error-boundary";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { useSignalsWorkbench } from "../hooks/use-signals-workbench";
import {
	mapTodaySignalsLineageDtoToViewModel,
	resolveEffectiveDiffStrategyId,
} from "../model/generation-diff-view-model";
import { type SignalReceipt, signalHref, signalSearch } from "../model/signal-receipt";
import { fmtSignalWeightPoints, type SignalsViewMode, VETO_REASONS, wholeVetoBlock } from "../model/signals-view-model";
import { retryPlanReceipts } from "../stores/plan-receipts";
import { SignalBatchSimulationPanel } from "./signal-batch-simulation-panel";
import { SignalPlanExecutionPanel } from "./signal-plan-execution-panel";
import { SignalsEmptyState } from "./signals-empty-state";
import { SignalsHeader } from "./signals-header";
import { SignalsManualFillPanel } from "./signals-manual-fill-panel";
import { SignalsVetoPanel } from "./signals-veto-panel";
import { StrategyGenerationDiffDrawer } from "./strategy-generation-diff-drawer";

export interface SignalsQuickChartSlotProps {
	readonly children: ReactNode;
	readonly open: boolean;
	readonly target: {
		readonly instrumentId: number;
		readonly ticker: string;
		readonly name: string;
		readonly observeDate?: string | null;
		readonly onExpand?: () => void;
		readonly snapshot?: { readonly date: string; readonly phase: "PRE_OPEN" | "POST_CLOSE" };
	} | null;
	readonly onClose: () => void;
	readonly returnFocusEl: HTMLElement | null;
}

export interface SignalsPageProps {
	readonly signalHealth?: SignalQueueHealth | undefined;
	readonly receipt?: SignalReceipt | undefined;
	readonly initialViewMode?: SignalsViewMode;
	readonly onViewModeChange?: (mode: SignalsViewMode) => void;
	readonly renderQuickChartSplit?: ((props: SignalsQuickChartSlotProps) => ReactNode) | undefined;
}

/**
 * V15 Next-Day Signals Workbench (`/portfolio/signals`):
 * - Single 48px hairline header with `SegmentedControl` (`浏览 | 核对 | 批量`)
 * - `核对` mode: 48/52 `WorkspaceSplitLayout` (left queue + right verification sheet & collapsed auction accordion)
 * - `浏览` mode: full-width queue table with J/K + Space quick chart
 * - `批量` mode: queue + batch what-if simulation & basket export
 * - Empty queue: full-width centered guidance + collapsible standalone 1R calculator
 */
export function SignalsPage(props: SignalsPageProps = {}) {
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockLiveDate = useQueryClockStore((s) => s.liveDate);
	const clockPhase = useQueryClockStore((s) => s.phase);
	// Absorb cold-load liveDate hydration (null -> D) into the initial live epoch so resolving
	// /api/v1/system/data-health never clobbers user edits, while still remounting cleanly on
	// every live<->historical switch, historical date/phase change, or real live cross-day rollover.
	const initialLiveDateRef = useRef<string | null>(clockLiveDate);
	if (clockMode === "live" && initialLiveDateRef.current === null && clockLiveDate !== null) {
		initialLiveDateRef.current = clockLiveDate;
	}
	const sessionKey =
		clockMode === "historical"
			? `historical:${clockAsOfDate ?? ""}:${clockPhase}`
			: clockLiveDate === initialLiveDateRef.current
				? "live:initial"
				: `live:${clockLiveDate ?? "init"}`;

	if (
		clockMode === "historical" &&
		clockAsOfDate &&
		props.receipt?.date &&
		(props.receipt.date > clockAsOfDate ||
			(props.receipt.date === clockAsOfDate && clockPhase === "PRE_OPEN" && props.receipt.phase === "POST_CLOSE"))
	) {
		return (
			<div role="alert" className="p-4 text-sm">
				来源回执超出当前历史时点，请返回来源页或
				<a className="underline" href="/portfolio/signals">
					按当前时点重新选择信号
				</a>
				。
			</div>
		);
	}
	return <SignalsPageSession key={sessionKey} {...props} />;
}

function SignalsPageSession({
	signalHealth,
	receipt,
	initialViewMode = "verify",
	onViewModeChange,
	renderQuickChartSplit,
}: SignalsPageProps) {
	const router = useRouter({ warn: false });
	const focusBatch = useRef(false);
	const focusOriginalAfter = useRef<number | null>(null);
	const signalTable = useRef<ComponentRef<typeof DittoTable>>(null);
	const planPanel = useRef<HTMLDivElement>(null);
	const calcSectionRef = useRef<HTMLDetailsElement>(null);
	const wb = useSignalsWorkbench(initialViewMode, onViewModeChange, receipt);

	const {
		signals,
		baseSignals,
		signalsQuery,
		selectedSignal,
		selectedSignalId,
		selectedPlan,
		selectedHasConfirmedPending,
		selectedSide,
		getPlanForSignal,
		liveQuotes,
		activeMicroItem,
		activePlan,
		plannedOrderCny,
		effectiveManualId,
		effectiveCapitalStr,
		effectiveCapitalNum,
		riskPctStr,
		isHistoricalReadOnly,
		signalDate,
		batchSelectedIds,
		locallyVetoedSignalIds,
		preOpenBySignalId,
		openFillDraftFromRow,
		openVetoForRow,
		toggleBatchSelection,
		unvetoMutation,
	} = wb;

	const writesUnavailable =
		isHistoricalReadOnly ||
		wb.receiptStorage === "invalid" ||
		wb.receiptStorage === "unread" ||
		wb.hypothetical ||
		wb.factsPending ||
		!!wb.factsError ||
		!!wb.conflict;
	const isSignalsError = signalsQuery.isError;
	// The API short-circuits future requests with zero placeholders, not a verified empty package.
	const countsUnknown =
		!signalsQuery.isSuccess || signalsQuery.fetchStatus === "paused" || signalDate > wb.effectiveSimAsOfDate;
	const planCountsReady = !countsUnknown && !wb.factsPending && !wb.factsError && !wb.conflict;
	useEffect(() => {
		if (focusOriginalAfter.current === null || wb.factsPending) return;
		if (!wb.factsError && signalsQuery.dataUpdatedAt === focusOriginalAfter.current) return;
		focusOriginalAfter.current = null;
		if (wb.factsError || !wb.conflict || !wb.originalForReview) return;
		// Selecting a signal accepts the latest plan. Re-reading must only reveal it.
		signalTable.current?.focusRow(wb.originalForReview.signal_id, "focus-only");
	}, [wb.factsPending, wb.factsError, wb.conflict, wb.originalForReview, signalsQuery.dataUpdatedAt]);

	function selectRow(row: SignalQueueRow) {
		// Browsing/switching rows must NEVER implicitly accept a newer plan version.
		wb.setSelectedSignalId(row.signal_id);
		wb.clearServerSizeResult();
		if (wb.fillDraft && wb.fillDraft.row.signal_id !== row.signal_id) wb.setFillDraft(null);
	}
	function acceptReviewedRow(row: SignalQueueRow) {
		wb.acceptLatest();
		selectRow(row);
	}
	const [activeDraftShares, setActiveDraftShares] = useState<number | null>(null);
	const hasSignals = signalsQuery.isSuccess && baseSignals.length > 0;
	const minefieldCount = baseSignals.filter(
		(s) => s.is_one_word_limit || s.is_suspended || s.has_recent_unlock_30d,
	).length;
	const bookedCount = baseSignals.filter((s) => (getPlanForSignal(s)?.progress.booked_shares ?? 0) > 0).length;
	const pendingReviewCount = baseSignals.filter((row) => needsSignalReview(row, getPlanForSignal(row))).length;

	const [diffDrawerOpen, setDiffDrawerOpen] = useState(false);
	const [diffStrategyId, setDiffStrategyId] = useState("");

	// Layered Esc: close open inline fill/veto panels before popping navigation trail.
	useEffect(() => {
		if (!wb.fillDraft && !wb.vetoDraft) return;
		return attachGlobalShortcuts({
			priority: "default",
			onEscape: () => {
				if (wb.fillDraft) {
					wb.setFillDraft(null);
					return true;
				}
				if (wb.vetoDraft) {
					wb.clearVetoDraft();
					return true;
				}
				return false;
			},
		});
	}, [wb]);

	const lineageVm = useMemo(() => mapTodaySignalsLineageDtoToViewModel(signalsQuery.data), [signalsQuery.data]);

	const nonPortfolioStrategyOptions = useMemo(() => {
		const opts = wb.strategyFilterOptions.filter((o) => !o.isPortfolio).map((o) => ({ id: o.id, name: o.name }));
		if (opts.length > 0) return opts;
		return lineageVm.strategies.map((item) => ({
			id: item.id,
			name: item.name,
		}));
	}, [lineageVm.strategies, wb.strategyFilterOptions]);

	const activeLineageEntry = useMemo(() => {
		if (wb.strategyFilter && !wb.nettedPortfolioOnly) {
			const matched = lineageVm.strategies.find((item) => item.id === wb.strategyFilter);
			if (matched) {
				return {
					summary: matched.summary,
					label: matched.name,
				};
			}
		}
		return {
			summary: lineageVm.aggregateSummary,
			label: undefined,
		};
	}, [lineageVm.aggregateSummary, lineageVm.strategies, wb.nettedPortfolioOnly, wb.strategyFilter]);

	const effectiveDiffStrategyId = useMemo(
		() =>
			resolveEffectiveDiffStrategyId({
				selectedStrategyId: diffStrategyId,
				strategyFilter: wb.strategyFilter,
				availableOptions: nonPortfolioStrategyOptions,
			}),
		[diffStrategyId, nonPortfolioStrategyOptions, wb.strategyFilter],
	);

	const originFor = useCallback(
		(row: SignalQueueRow): SignalReceipt => {
			const plan = getPlanForSignal(row);
			return {
				signalId: row.signal_id,
				signalDate,
				accountId: effectiveManualId,
				planId: plan?.plan_id,
				version: plan?.plan_version,
				mode: wb.viewMode,
				strategy: wb.strategyFilter,
				netted: wb.nettedPortfolioOnly,
				auction: wb.auctionAnomalyOnly,
				queueCount: wb.pendingOnly ? receipt?.queueCount : undefined,
				queuePreview: wb.pendingOnly ? receipt?.queuePreview : undefined,
				selectedIds: batchSelectedIds,
				reviewKey: wb.reviewKey,
				date: wb.effectiveSimAsOfDate,
				phase: wb.effectiveSimPhase,
				generation: signalsQuery.data?.lake_generation_id ?? undefined,
				historical: isHistoricalReadOnly,
			};
		},
		[
			getPlanForSignal,
			signalDate,
			effectiveManualId,
			wb.viewMode,
			wb.strategyFilter,
			wb.nettedPortfolioOnly,
			wb.auctionAnomalyOnly,
			wb.pendingOnly,
			receipt?.queueCount,
			receipt?.queuePreview,
			wb.reviewKey,
			batchSelectedIds,
			wb.effectiveSimAsOfDate,
			wb.effectiveSimPhase,
			signalsQuery.data?.lake_generation_id,
			isHistoricalReadOnly,
		],
	);
	const chartFor = useCallback(
		(row: SignalQueueRow) => {
			const origin = originFor(row);
			const from = signalSearch(origin);
			const search = {
				tab: "chart" as const,
				source: "signals" as const,
				returnTo: signalHref(from),
				observeDate: origin.signalDate,
				...(origin.accountId ? { account_id: origin.accountId } : {}),
				...(origin.planId ? { plan_id: origin.planId, plan_version: origin.version } : {}),
			};
			const href = `/instruments/${row.instrument_id}?${new URLSearchParams(Object.entries(search).map(([key, value]) => [key, String(value)]))}`;
			const open = () => {
				wb.saveReview(origin);
				if (!router) {
					window.location.assign(href);
					return;
				}
				useNavigationTrailStore.getState().pushFrame({
					route: "/portfolio/signals",
					destination: `/instruments/${row.instrument_id}`,
					search: from,
					label: "次日信号",
					selectionKey: row.signal_id,
					focusSelector: `[data-trail-selection-key="${CSS.escape(row.signal_id)}"]`,
					accountId: origin.accountId,
					planId: origin.planId,
					planVersion: origin.version,
				});
				void router
					.navigate({ to: "/portfolio/signals", search: from, replace: true, resetScroll: false })
					.then(() => router.navigate({ to: "/instruments/$id", params: { id: String(row.instrument_id) }, search }));
			};
			return { search, href, open };
		},
		[originFor, router, wb.saveReview],
	);
	const batchBySignal = useMemo(
		() =>
			new Map(
				(planCountsReady && !wb.reviewError && !wb.batchAwaitingReceipt ? wb.batchLines : []).map((line) => [
					line.signalId,
					line,
				]),
			),
		[planCountsReady, wb.reviewError, wb.batchAwaitingReceipt, wb.batchLines],
	);
	const activeLine = selectedSignal ? batchBySignal.get(selectedSignal.signal_id) : undefined;
	const columns = useMemo<readonly DittoTableColumn<SignalQueueRow>[]>(
		() => [
			{
				id: "instrument",
				header: "批量 · 标的 / 方向与策略",
				sticky: true,
				alwaysVisible: true,
				sortable: true,
				accessor: (row) => row.ticker,
				render: (row) => {
					const plan = getPlanForSignal(row);
					const isRowVetoed =
						row.is_vetoed || plan?.status === "vetoed" || locallyVetoedSignalIds.includes(row.signal_id);
					const progressLabel = plan ? formatPlanProgressShort(plan.progress) : null;
					const checked = batchSelectedIds.includes(row.signal_id);
					const batchLine = batchBySignal.get(row.signal_id);
					const pending = wb.hasPendingReceipt(row.signal_id);
					const glyphState =
						plan?.progress.booked_shares && plan.progress.booked_shares > 0
							? "booked"
							: plan?.confirmed_pending
								? "simulated"
								: "planned";
					const chart = chartFor(row);
					const pushSignalsTrail = (e: ReactMouseEvent) => {
						e.stopPropagation();
						if (!router || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.button !== 0) return;
						e.preventDefault();
						chart.open();
					};
					return (
						<div className="flex flex-col gap-0.5">
							<div className="flex items-center gap-1.5">
								<DittoCheckbox
									ariaLabel={`加入批量试算 ${row.ticker}`}
									testId={`signal-batch-check-${row.signal_id}`}
									checked={checked}
									disabled={
										pending ? !checked : isRowVetoed || (isHistoricalReadOnly && row.direction === "hold" && !plan)
									}
									title={pending ? "原回执尚未核实，请切换到核对模式重读回执" : undefined}
									onClick={(e) => e.stopPropagation()}
									onCheckedChange={() => toggleBatchSelection(row.signal_id)}
								/>
								<TriStateDecisionGlyph state={glyphState} />
								<span className="max-w-44 font-data font-medium whitespace-normal break-all text-(--text-primary) @max-[880px]/queue:max-w-28">
									{row.name} <span className="inline-block whitespace-nowrap">{row.ticker}</span>
								</span>
								{router ? (
									<Link
										to="/instruments/$id"
										params={{ id: String(row.instrument_id) }}
										search={chart.search}
										data-testid={`signal-open-chart-${row.instrument_id}`}
										data-trail-selection-key={row.signal_id}
										onClick={pushSignalsTrail}
										className="inline-flex items-center gap-0.5 text-sm text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
									>
										<span>看图</span>
										<DittoIcon name="arrow-right" size={11} />
									</Link>
								) : (
									<a
										href={chart.href}
										data-testid={`signal-open-chart-${row.instrument_id}`}
										data-trail-selection-key={row.signal_id}
										onClick={pushSignalsTrail}
										className="inline-flex items-center gap-0.5 text-sm text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
									>
										<span>看图</span>
										<DittoIcon name="arrow-right" size={11} />
									</a>
								)}
							</div>
							<span className="max-w-64 whitespace-normal break-all text-(--text-tertiary) @max-[880px]/queue:max-w-44">
								<span className="mr-1">
									<span
										className={`rounded-(--radius-2) border px-1.5 py-0.5 text-sm font-medium ${
											row.direction === "buy"
												? "border-(--market-up-fg)/40 bg-(--market-up-stamp-bg) text-(--market-up-fg)"
												: row.direction === "sell"
													? "border-(--market-down-fg)/40 bg-(--market-down-stamp-bg) text-(--market-down-fg)"
													: "border-(--border-subtle) text-(--text-secondary)"
										}`}
									>
										{row.direction === "buy" ? "买入" : row.direction === "sell" ? "卖出" : "持有"}
									</span>
								</span>
								{row.strategy_name} · #{row.rank} · {row.industry || "未分类"}
							</span>
							{isHistoricalReadOnly ? (
								<span className="hidden font-tabular @max-[1050px]/queue:block">
									模型 {(row.target_weight * 100).toFixed(1)}%
								</span>
							) : (
								<details
									className="hidden max-w-48 font-tabular whitespace-normal text-(--text-secondary) @max-[1050px]/queue:block"
									onClick={(e) => e.stopPropagation()}
									onKeyDown={(e) => {
										if (e.key === " " || e.key === "Enter") e.stopPropagation();
									}}
								>
									<summary className="cursor-pointer">
										较实盘 {fmtSignalWeightPoints(row.weight_delta_vs_manual)} 个百分点
									</summary>
									模型 {(row.target_weight * 100).toFixed(1)}% · 模拟 {(row.paper_current_weight * 100).toFixed(1)}% ·
									实盘 {(row.manual_current_weight * 100).toFixed(1)}%
								</details>
							)}
							{plan && progressLabel && (
								<div className="flex max-w-56 flex-wrap items-center gap-1 whitespace-normal @max-[880px]/queue:max-w-44">
									<ShareConservationBar
										plannedShares={plan.progress.planned_shares}
										bookedShares={plan.progress.booked_shares}
										confirmedPendingShares={plan.progress.confirmed_pending_shares}
										draftShares={
											row.signal_id === selectedSignal?.signal_id &&
											!plan.confirmed_pending &&
											activeDraftShares != null
												? activeDraftShares
												: 0
										}
									/>
									<span
										data-testid={`signal-row-progress-${row.instrument_id}`}
										className="font-tabular text-sm text-(--brand-accent-stamp-fg)"
									>
										{progressLabel.split(" · ").map((part, index) => (
											<span key={part} className="inline-block whitespace-nowrap">
												{index > 0 && " · "}
												{part}
											</span>
										))}
										{row === wb.originalForReview && (
											<strong className="block whitespace-nowrap">新版 v{plan.plan_version} · 按 Enter 核对</strong>
										)}
										{batchLine?.excluded && (
											<strong className="block whitespace-nowrap">本批暂不计入 {batchLine.availableShares} 股</strong>
										)}
									</span>
								</div>
							)}
						</div>
					);
				},
			},
			{
				id: "weights",
				header: isHistoricalReadOnly ? "模型权重" : "模型 / 模拟 / 实盘权重",
				widthClass: "@max-[1050px]/queue:hidden",
				numeric: true,
				render: (row) => (
					<div className="flex items-center justify-end gap-1 font-tabular text-sm">
						<span className="text-(--chart-combo-model)">{(row.target_weight * 100).toFixed(1)}%</span>
						{!isHistoricalReadOnly && (
							<>
								<span className="text-(--text-tertiary)">/</span>
								<span className="text-(--chart-combo-paper)">{(row.paper_current_weight * 100).toFixed(1)}%</span>
								<span className="text-(--text-tertiary)">/</span>
								<span className="text-(--chart-combo-manual)">{(row.manual_current_weight * 100).toFixed(1)}%</span>
							</>
						)}
					</div>
				),
			},
			{
				id: "delta",
				header: "较实盘（百分点）",
				widthClass: "@max-[1050px]/queue:hidden",
				numeric: true,
				sortable: !isHistoricalReadOnly,
				accessor: (row) => (isHistoricalReadOnly ? null : row.weight_delta_vs_manual),
				render: (row) =>
					isHistoricalReadOnly ? (
						"—"
					) : (
						<span className="font-tabular">{fmtSignalWeightPoints(row.weight_delta_vs_manual)}</span>
					),
			},
			{
				id: "price",
				header: liveQuotes.isActive ? (wb.viewMode === "batch" ? "盘中参考（元）" : "盘中（元）") : "参考价（元）",
				numeric: true,
				render: (row) => {
					const showPrice = (value: number) =>
						!Number.isFinite(value) || value <= 0
							? "缺价"
							: row.price_increment
								? formatTickPrice(value, resolvePricePrecision({ priceIncrement: row.price_increment }))
								: String(value);
					const quote = liveQuotes.quoteByInstrumentId.get(row.instrument_id);
					if (!quote || quote.last_price == null) {
						return (
							<span className="font-tabular">
								{liveQuotes.isActive
									? `盘中缺价 · 参考 ${showPrice(row.reference_price)}`
									: showPrice(row.reference_price)}
							</span>
						);
					}
					const pct = quote.change_rate != null ? quote.change_rate * 100 : null;
					const toneClass =
						pct === null || pct === 0
							? "text-(--text-secondary)"
							: pct > 0
								? "text-(--market-up-fg)"
								: "text-(--market-down-fg)";
					return (
						<div className="flex flex-col items-end font-tabular leading-tight">
							<span className="text-(--text-primary)">{showPrice(quote.last_price)}</span>
							<span className={`text-sm ${toneClass}`}>
								{pct !== null ? `${pct > 0 ? "+" : ""}${pct.toFixed(2)}%` : `参考 ${showPrice(row.reference_price)}`}
							</span>
						</div>
					);
				},
			},
			{
				id: "minefields",
				header: "排雷与状态",
				render: (row) => {
					const precheck = preOpenBySignalId?.get(row.signal_id);
					return (
						<div className="flex max-w-56 flex-wrap items-center gap-1 whitespace-normal @max-[880px]/queue:max-w-32">
							{precheck && (
								<AuctionPrecheckBadge
									verdict={precheck.verdict}
									gapAtr={precheck.gap_atr}
									gapPct={precheck.gap_rate}
									auctionVolRatio={precheck.auction_vol_ratio}
									auctionTrend={precheck.auction_trend_0920_0925}
									auctionPriceChangePct={precheck.auction_price_change_0920_0925_rate}
									isSuspended={precheck.is_suspended}
									isSt={precheck.is_st}
									isOneWordLimit={precheck.is_one_word_limit}
									isLimitUpBlocked={precheck.is_limit_up_blocked}
									isLimitDownBlocked={precheck.is_limit_down_blocked}
									reasons={precheck.reasons}
								/>
							)}
							{precheck?.has_near_up_limit_warning && (
								<span
									data-testid={`signal-near-up-limit-${row.instrument_id}`}
									className="rounded-(--radius-2) bg-(--risk-medium-bg) px-1.5 py-0.5 text-sm text-(--risk-medium-fg)"
								>
									逼近涨停 ≤0.5%
								</span>
							)}
							{precheck?.has_etf_nav_premium_warning && (
								<span
									data-testid={`signal-etf-premium-${row.instrument_id}`}
									className="rounded-(--radius-2) bg-(--risk-medium-bg) px-1.5 py-0.5 text-sm text-(--risk-medium-fg)"
								>
									ETF 折溢价{" "}
									{precheck.etf_nav_premium_rate != null
										? `${(precheck.etf_nav_premium_rate * 100).toFixed(1)}%`
										: ">1.5%"}
								</span>
							)}
							{precheck?.has_gap_below_stop_loss_warning && (
								<span
									data-testid={`signal-gap-stop-${row.instrument_id}`}
									className="rounded-(--radius-2) bg-(--risk-critical-bg) px-1.5 py-0.5 text-sm text-(--risk-critical-fg)"
								>
									跳空跌破止损价
								</span>
							)}
							{(precheck?.overnight_minefields ?? []).map((mf) => (
								<span
									key={`${mf.dataset_key}-${mf.category}-${mf.available_date}-${mf.summary}`}
									data-testid={`signal-overnight-mf-${row.instrument_id}-${mf.category}`}
									title={mf.summary}
									className="rounded-(--radius-2) bg-(--risk-critical-bg) px-1.5 py-0.5 text-sm text-(--risk-critical-fg)"
								>
									{mf.category === "earnings_warning"
										? "隔夜业绩预警"
										: mf.category === "insider_reduction"
											? "隔夜减持披露"
											: "隔夜解禁披露"}
								</span>
							))}
							{row.is_one_word_limit && (
								<span className="rounded-(--radius-2) bg-(--risk-critical-bg) px-1.5 py-0.5 text-sm text-(--risk-critical-fg)">
									一字板
								</span>
							)}
							{row.is_suspended && (
								<span className="rounded-(--radius-2) bg-(--risk-critical-bg) px-1.5 py-0.5 text-sm text-(--risk-critical-fg)">
									停牌
								</span>
							)}
							{row.has_recent_unlock_30d && (
								<span className="rounded-(--radius-2) bg-(--risk-medium-bg) px-1.5 py-0.5 text-sm text-(--risk-medium-fg)">
									近30日解禁
								</span>
							)}
							{row.is_vetoed && (
								<span className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 py-0.5 text-sm text-(--text-secondary)">
									已否决 · {VETO_REASONS.find((item) => item.code === row.veto_reason_code)?.label ?? "已记录否决"}
								</span>
							)}
							{!precheck &&
								!row.is_one_word_limit &&
								!row.is_suspended &&
								!row.has_recent_unlock_30d &&
								!row.is_vetoed && <span className="text-sm text-(--text-tertiary)">未见排雷标记</span>}
						</div>
					);
				},
			},
			{
				id: "actions",
				header: "执行动作",
				alwaysVisible: true,
				render: (row) => {
					const plan = getPlanForSignal(row);

					const isRowVetoed =
						row.is_vetoed || plan?.status === "vetoed" || locallyVetoedSignalIds.includes(row.signal_id);
					return (
						<div className="flex items-center gap-1.5 @max-[1210px]/queue:flex-col">
							<Button
								size="xs"
								variant={row.signal_id === selectedSignal?.signal_id ? "default" : "outline"}
								disabled={writesUnavailable || wb.rowWriteBlocked(row.signal_id)}
								title={isHistoricalReadOnly ? "历史快照只读模式下不可录单" : undefined}
								data-testid={`signal-fill-btn-${row.signal_id}`}
								onClick={() => {
									if (!plan) return openFillDraftFromRow(row);
									wb.setFillDraft(null);
									wb.clearVetoDraft();
									wb.setSelectedSignalId(row.signal_id);
									if (wb.viewMode === "browse") wb.setViewMode("verify");
									requestAnimationFrame(() => {
										planPanel.current?.focus();
										planPanel.current?.scrollIntoView?.({ block: "start" });
									});
								}}
							>
								{plan ? "核对原计划" : "记入实盘成交"}
							</Button>
							{isRowVetoed ? (
								<Button
									size="xs"
									variant="outline"
									disabled={writesUnavailable || wb.rowWriteBlocked(row.signal_id) || unvetoMutation.isPending}
									data-testid={`signal-unveto-btn-${row.signal_id}`}
									onClick={() => unvetoMutation.mutate(row)}
								>
									撤销否决
								</Button>
							) : !wholeVetoBlock(plan) ? (
								<Button
									size="xs"
									variant="secondary"
									disabled={writesUnavailable || wb.rowWriteBlocked(row.signal_id) || row.direction === "hold"}
									title={isHistoricalReadOnly ? "历史快照只读模式下不可否决" : undefined}
									data-testid={`signal-veto-btn-${row.signal_id}`}
									onClick={() => openVetoForRow(row)}
								>
									{row.direction === "hold" ? "持有免否决" : "放弃并选理由"}
								</Button>
							) : null}
						</div>
					);
				},
			},
		],
		[
			activeDraftShares,
			batchSelectedIds,
			batchBySignal,
			getPlanForSignal,
			isHistoricalReadOnly,
			writesUnavailable,
			selectedSignal?.signal_id,
			wb.hasPendingReceipt,
			wb.originalForReview,
			wb.rowWriteBlocked,
			wb.setFillDraft,
			wb.clearVetoDraft,
			wb.setSelectedSignalId,
			wb.viewMode,
			wb.setViewMode,
			liveQuotes.isActive,
			liveQuotes.quoteByInstrumentId,
			locallyVetoedSignalIds,
			openFillDraftFromRow,
			openVetoForRow,
			preOpenBySignalId,
			router,
			toggleBatchSelection,
			unvetoMutation,
			chartFor,
		],
	);

	const quickChartTarget = selectedSignal
		? (() => {
				const matchedPlan = getPlanForSignal(selectedSignal);
				const planPriceNum = matchedPlan ? Number(matchedPlan.plan_price) : selectedSignal.reference_price;
				const stopPriceNum = matchedPlan?.stop_price != null ? Number(matchedPlan.stop_price) : null;
				return {
					instrumentId: selectedSignal.instrument_id,
					ticker: selectedSignal.ticker,
					name: selectedSignal.name,
					observeDate: signalDate,
					onExpand: chartFor(selectedSignal).open,
					...(isHistoricalReadOnly ? { snapshot: { date: wb.effectiveSimAsOfDate, phase: wb.effectiveSimPhase } } : {}),
					planPrice: Number.isFinite(planPriceNum) && planPriceNum > 0 ? planPriceNum : null,
					stopPrice: stopPriceNum !== null && Number.isFinite(stopPriceNum) && stopPriceNum > 0 ? stopPriceNum : null,
				};
			})()
		: null;

	const showBatchBar = hasSignals && wb.viewMode === "batch";
	const showRightPane = (hasSignals || !!wb.planReceipt.pending) && wb.viewMode !== "browse";
	const splitColumns = wb.viewMode === "batch" ? "minmax(0, 56fr) minmax(0, 44fr)" : "minmax(0, 48fr) minmax(0, 52fr)";

	const leftPane = (
		<div className="flex min-h-full flex-col bg-(--surface-panel-base)">
			{wb.preOpenResult && (
				<section
					aria-label="盘前竞价与 5 档流动性预检摘要"
					data-testid="signals-pre-open-summary"
					className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) bg-(--surface-canvas) px-4 py-2 text-xs"
				>
					<div className="flex flex-wrap items-center gap-2 font-tabular">
						<span className="font-semibold text-(--text-primary)">盘前四级预检</span>
						<span className="text-(--status-ok-fg)">可执行 {wb.preOpenResult.executable_count}</span>
						<span className="text-(--status-warn-fg)">追高警示 {wb.preOpenResult.chase_warning_count}</span>
						<span className="text-(--status-warn-fg)">流动性偏紧 {wb.preOpenResult.tight_liquidity_count}</span>
						<span className="text-(--status-danger-fg)">停牌拦截 {wb.preOpenResult.blocked_count}</span>
					</div>
					<span className="font-data text-(--text-tertiary)">
						{wb.preOpenResult.short_circuited
							? "未取实时行情"
							: wb.preOpenResult.freshness_semantics === "degraded_tencent_fallback"
								? "备用行情"
								: "盘前实时"}{" "}
						·{" "}
						{wb.preOpenResult.market_session === "PRE_OPEN"
							? "盘前竞价"
							: wb.preOpenResult.market_session === "LIVE"
								? "盘中交易"
								: wb.preOpenResult.market_session === "LUNCH_BREAK"
									? "午间休市"
									: wb.preOpenResult.market_session === "HISTORICAL"
										? "历史快照"
										: "盘后"}
					</span>
					{wb.preOpenResult.wave4_status === "pending" && (
						<span
							data-testid="signals-wave4-pending-badge"
							className="basis-full rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--risk-medium-bg) px-2 py-0.5 font-medium text-(--risk-medium-fg)"
						>
							隔夜公告补拉中（未知）· 待就绪 {(wb.preOpenResult.wave4_pending_datasets ?? []).length} 表
							{(wb.preOpenResult.wave4_pending_datasets ?? []).length > 0
								? `（${(wb.preOpenResult.wave4_pending_datasets ?? []).join(", ")}）`
								: ""}
							，请勿视为零排雷
						</span>
					)}
					{wb.preOpenResult.wave4_status === "ready" && (
						<span data-testid="signals-wave4-ready-badge" className="text-(--status-ok-fg)">
							Wave 4 隔夜增量已就绪（{(wb.preOpenResult.wave4_ready_datasets ?? []).length} 表）
						</span>
					)}
					{(wb.preOpenResult.cross_market_overnight_alerts ?? []).length > 0 && (
						<div
							data-testid="signals-cross-market-alerts"
							className="flex basis-full flex-wrap items-center gap-1.5 pt-0.5"
						>
							<span className="font-medium text-(--text-secondary)">隔夜跨市场异动：</span>
							{(wb.preOpenResult.cross_market_overnight_alerts ?? []).map((alert) => (
								<span
									key={`${alert.dataset_key}-${alert.instrument_id}`}
									className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-1.5 py-0.5 font-tabular text-(--text-primary)"
								>
									{alert.summary}
								</span>
							))}
						</div>
					)}
					{wb.preOpenResult.degraded_reason && (
						<span data-testid="signals-pre-open-degraded" className="basis-full text-(--status-warn-fg)">
							{wb.preOpenResult.freshness_semantics === "degraded_tencent_fallback"
								? "降级行情（腾讯兜底），缺五档不判为可执行："
								: "部分实时数据不可用："}
							{wb.preOpenResult.degraded_reason}
						</span>
					)}
				</section>
			)}

			{isSignalsError && (
				<div
					role="alert"
					data-testid="signals-error-banner"
					className="flex flex-wrap items-center justify-between gap-2 border-b border-(--risk-critical-fg)/40 bg-(--risk-critical-bg) px-4 py-2.5 text-xs text-(--risk-critical-fg)"
				>
					<div>
						<strong>信号接口读取失败（以下计数均标为未知，已保留当前日期与账户筛选）：</strong>
						<span className="ml-1">{readFailure(signalsQuery.error)}</span>{" "}
						<ActionDiagnostic operation="signal" error={signalsQuery.error} />
					</div>
					<Button
						size="xs"
						variant="secondary"
						disabled={signalsQuery.isFetching}
						onClick={() => {
							void signalsQuery.refetch();
						}}
					>
						重试读取信号
					</Button>
				</div>
			)}

			{receipt?.returnTo && (
				<div className="flex flex-wrap items-center gap-x-2 px-2 text-sm">
					<a
						className="inline-flex min-h-6 items-center text-(--text-link) underline"
						aria-describedby={wb.viewMode === "batch" ? "risk-return-scope" : undefined}
						href={receipt.returnTo}
						onClick={(event) => {
							if (
								!event.metaKey &&
								!event.ctrlKey &&
								!event.altKey &&
								!event.shiftKey &&
								returnThroughHistory("/portfolio/risk")
							)
								event.preventDefault();
						}}
					>
						返回组合风险
					</a>
					{wb.viewMode === "batch" && (
						<span id="risk-return-scope" className="text-(--text-secondary)">
							返回后沿用原情景。要保留本批勾选和暂不计入的余量，请切到「核对」。
						</span>
					)}
				</div>
			)}
			{wb.useReceiptClock && (
				<div className="px-2 text-sm">
					回执只读 · {wb.effectiveSimAsOfDate} · {wb.effectiveSimPhase === "PRE_OPEN" ? "盘前" : "盘后"}{" "}
					<button type="button" onClick={wb.followClock} className="min-h-6 text-(--text-link)">
						回到当前业务钟
					</button>
				</div>
			)}
			{wb.receiptStorage !== "ok" && (
				<p role="alert" className="px-2 text-sm text-(--status-warn-fg)">
					{wb.receiptStorage === "unread" ? (
						<>
							待核回执暂时无法读取，暂停操作。
							<button type="button" className="min-h-6 underline" onClick={retryPlanReceipts}>
								重新读取待核回执
							</button>
						</>
					) : wb.receiptStorage === "invalid" ? (
						"本页待核回执损坏，暂停操作。请先在三账户账本逐笔核对已保存的计划与流水。"
					) : (
						"浏览器无法保存待核回执。关闭或刷新前，请先核对账户流水和计划，避免重复提交。"
					)}
				</p>
			)}
			{wb.factsPaused && (
				<p role="status" className="p-2 text-sm text-(--status-warn-fg)">
					{wb.factsError}
				</p>
			)}
			{wb.reviewError && (
				<div role="alert" className="px-2 text-sm">
					{wb.reviewError}{" "}
					<button type="button" className="min-h-6 underline" onClick={wb.resetReview}>
						清除旧试算并重选
					</button>
				</div>
			)}
			{wb.accountIssue ? (
				<p role="alert" className="p-2 text-sm text-(--status-warn-fg)">
					{wb.accountIssue}
				</p>
			) : (
				wb.conflict && (
					<div
						role="alert"
						data-testid="signal-receipt-changed"
						className="space-y-1 border-b border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-3 py-2 text-sm text-(--status-warn-fg)"
					>
						<p>{wb.conflict}。浏览、取消或切户均不会自动接纳新版，重读仅刷新数据。</p>
						{wb.originalForReview &&
							(() => {
								const revPlan = getPlanForSignal(wb.originalForReview);
								if (!revPlan) return null;
								return (
									<p className="font-tabular text-xs text-(--text-secondary)">
										新旧对比：{wb.originalForReview.name}（{wb.originalForReview.ticker}）· 账户 {effectiveManualId} ·{" "}
										原链接 v{receipt?.version ?? "?"} → 当前 v{revPlan.plan_version}（
										{formatPlanProgressShort(revPlan.progress)}）
									</p>
								);
							})()}
						<div className="flex flex-wrap items-center gap-2 pt-0.5">
							<button
								type="button"
								onClick={() => {
									focusOriginalAfter.current = signalsQuery.dataUpdatedAt;
									wb.retryFacts();
								}}
								className="min-h-6 rounded border border-(--border-default) bg-(--surface-panel-base) px-2 py-0.5 text-xs text-(--text-primary) hover:bg-(--interaction-hover-subtle-bg)"
							>
								重读原笔
							</button>
							{effectiveManualId &&
								(router ? (
									<Link
										to="/portfolio/accounts"
										search={{ tab: "manual", account_id: effectiveManualId, session_id: undefined }}
										className="text-xs text-(--text-link) underline underline-offset-2"
									>
										查看新账
									</Link>
								) : (
									<a
										href={`/portfolio/accounts?tab=manual&account_id=${encodeURIComponent(effectiveManualId)}`}
										className="text-xs text-(--text-link) underline underline-offset-2"
									>
										查看新账
									</a>
								))}
							{wb.originalForReview &&
								(() => {
									const reviewRow = wb.originalForReview;
									const revPlan = getPlanForSignal(reviewRow);
									if (!revPlan) return null;
									return (
										<button
											type="button"
											data-testid="signal-accept-latest-version-btn"
											onClick={() => {
												wb.acceptLatest();
												const acceptedOrigin = originFor(reviewRow);
												const acceptedSearch = signalSearch({
													...acceptedOrigin,
													planId: revPlan.plan_id,
													version: revPlan.plan_version,
												});
												wb.saveReview({
													...acceptedOrigin,
													planId: revPlan.plan_id,
													version: revPlan.plan_version,
												});
												if (router) {
													void router.navigate({
														to: "/portfolio/signals",
														search: acceptedSearch,
														replace: true,
														resetScroll: false,
													});
												}
												wb.setSelectedSignalId(reviewRow.signal_id);
											}}
											className="min-h-6 rounded border border-(--brand-accent) bg-(--brand-accent-subtle) px-2 py-0.5 text-xs font-medium text-(--brand-accent-stamp-fg)"
										>
											接纳最新版本 v{revPlan.plan_version}
										</button>
									);
								})()}
						</div>
					</div>
				)
			)}
			{wb.pendingOnly && (
				<div className="flex items-center justify-between gap-2 px-2 text-sm">
					<span>今日待办 · {signalDate} · 仅待核对</span>
					<button className="min-h-6 text-(--text-link)" type="button" onClick={wb.showAllRows}>
						查看当日全部信号
					</button>
				</div>
			)}
			{wb.queueChanged && (
				<div role="status" className="p-2 text-sm text-(--status-warn-fg)">
					待办已有变化，当前 {pendingReviewCount} 笔待核对。请从列表重新选择。
					<button type="button" className="min-h-6 text-(--text-link)" onClick={wb.retryFacts}>
						重读信号和计划
					</button>
				</div>
			)}
			{wb.feedback && (
				<div
					role={wb.feedback.kind === "error" ? "alert" : "status"}
					data-testid="signals-feedback"
					className={`border-b px-4 py-2 text-xs ${
						wb.feedback.kind === "error"
							? "border-(--risk-critical-fg)/40 bg-(--risk-critical-bg) text-(--risk-critical-fg)"
							: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-primary)"
					}`}
				>
					{wb.feedback.text}
				</div>
			)}

			{hasSignals && isHistoricalReadOnly && (
				<p className="px-2 text-sm text-(--text-secondary)">
					历史独立否决未核，待办仅按已核计划判断。无法核对历史账户权重，持有信号无计划时不推断买卖方向。整手与行业诊断暂停，仅支持本地
					1R 试算。
				</p>
			)}
			{hasSignals && wb.viewMode !== "verify" && (
				<LotDiscretizationStrip
					diagnostics={wb.lotDiagnostics}
					testId="signals-lot-diagnostics-strip"
					label="次日篮子整手可买性诊断"
				/>
			)}

			{showBatchBar && (
				<div
					className="border-b border-(--border-subtle) p-(--density-panel-padding)"
					ref={(node) => {
						if (node && focusBatch.current) {
							focusBatch.current = false;
							node.querySelector<HTMLElement>('[data-testid="batch-scope"]')?.focus();
						}
					}}
				>
					{wb.comparisonError && (
						<div role="alert" className="text-sm text-(--status-danger-fg)">
							现金试算未更新 · {wb.comparisonError}，请重试逐笔比较。
						</div>
					)}
					<SignalBatchSimulationPanel
						reviewError={wb.reviewError}
						awaitingReceipt={wb.batchAwaitingReceipt}
						accountId={effectiveManualId}
						accountName={wb.activeManualAccountName}
						signalDate={signalDate}
						selectedCount={wb.selectedBatchItems.length}
						simulation={wb.batchSimResult}
						isSimulating={wb.comparisonPending}
						isHistoricalReadOnly={writesUnavailable}
						batchItems={wb.selectedBatchItems}
						batchLines={wb.batchLines}
						onRunCompare={wb.runComparison}
						onExcludeFromBatch={(signalId) => {
							wb.toggleExcludeRemaining(signalId);
						}}
						onFeedback={wb.setFeedback}
					/>
				</div>
			)}

			<section
				aria-label="今日策略目标信号列表"
				className={`@container/queue flex-1 ${showBatchBar ? "min-h-48" : "min-h-0"}`}
			>
				{signalsQuery.isPending && signalsQuery.fetchStatus === "paused" ? (
					<p className="p-3 text-sm">{signalDate} · 信号包尚未读取</p>
				) : signalsQuery.isLoading ? (
					<div className="p-6 text-center text-xs text-(--text-secondary)">正在读取 Active 策略今日信号包…</div>
				) : isSignalsError ? (
					<div className="p-(--density-panel-padding) text-xs text-(--text-secondary)">
						信号列表暂不可用，请点击上方「重试读取信号」。
					</div>
				) : !hasSignals && (wb.pendingOnly || signalsQuery.data?.has_package) ? (
					<p role="status" className="p-4 text-sm">
						{signalDate} ·{" "}
						{wb.pendingOnly
							? signalsQuery.data?.has_package
								? "待办已处理或不在本次筛选内"
								: "原待办已过期，未找到原信号包"
							: signalsQuery.data?.signals.length
								? "当前筛选无匹配信号"
								: "已生成信号包，共 0 笔信号"}
					</p>
				) : !hasSignals ? (
					<SignalsEmptyState
						signalDate={signalDate}
						accounts={wb.manualAccounts}
						liveDate={isHistoricalReadOnly ? undefined : wb.effectiveSimAsOfDate}
						reason={missingSignalPackage({
							date: signalDate,
							historical: isHistoricalReadOnly,
							filtered: !!wb.strategyFilter || wb.nettedPortfolioOnly || wb.auctionAnomalyOnly,
							active:
								!countsUnknown && signalsQuery.fetchStatus === "idle" && signalsQuery.data?.signal_date === signalDate
									? signalsQuery.data.active_strategy_count
									: undefined,
							health: signalHealth,
						})}
						standaloneCalcOpen={wb.standaloneCalcOpen}
						onToggleStandaloneCalc={wb.setStandaloneCalcOpen}
						capital={effectiveCapitalStr}
						onCapitalChange={(val) => wb.setCapitalOverride({ accountId: effectiveManualId, value: val })}
						riskPct={riskPctStr}
						onRiskPctChange={wb.setRiskPctStr}
						standalonePlan={wb.standalonePlan}
						onUpdatePlanField={wb.updateActivePlanField}
					/>
				) : (
					<DittoTable
						tableId="portfolio-signals"
						caption="今日策略信号与持仓差异"
						tableAriaLabel="今日策略信号与持仓差异"
						rows={signals}
						columns={columns}
						getRowKey={(row) => row.signal_id}
						showPresetBar={false}
						enableGlobalKeys
						activeRowKey={selectedSignal?.signal_id ?? null}
						ref={signalTable}
						onActiveRowChange={selectRow}
						{...(wb.originalForReview ? { onEnterRow: acceptReviewedRow } : {})}
						onToggleQuickChart={(row, rowEl) => {
							wb.setReturnFocusEl(rowEl);
							if (selectedSignalId !== row.signal_id) wb.clearServerSizeResult();
							wb.setSelectedSignalId(row.signal_id);
							wb.setQuickChartOpen((prev) => !prev || selectedSignalId !== row.signal_id);
						}}
						emptyMessage="当前筛选条件下无匹配信号。"
					/>
				)}
			</section>

			{wb.viewMode === "browse" && wb.fillDraft && (
				<SignalsManualFillPanel
					fillDraft={wb.fillDraft}
					fillDeviation={wb.fillDeviation}
					isHistoricalReadOnly={writesUnavailable || wb.rowWriteBlocked(wb.fillDraft.row.signal_id)}
					isSubmitting={wb.recordFillMutation.isPending}
					onUpdateDraft={wb.updateFillDraft}
					onClose={() => wb.setFillDraft(null)}
					onSubmit={(draft) => {
						if (!writesUnavailable && !wb.rowWriteBlocked(draft.row.signal_id)) wb.recordFillMutation.mutate(draft);
					}}
				/>
			)}
			{wb.viewMode === "browse" && wb.vetoDraft && (
				<SignalsVetoPanel
					vetoDraft={wb.vetoDraft}
					vetoPreviewResult={wb.vetoPreviewResult}
					isHistoricalReadOnly={writesUnavailable || wb.rowWriteBlocked(wb.vetoDraft.row.signal_id)}
					isSubmitting={wb.vetoMutation.isPending}
					onUpdateDraft={wb.setVetoDraft}
					onClose={wb.clearVetoDraft}
					onSubmit={(draft) => {
						if (!writesUnavailable && !wb.rowWriteBlocked(draft.row.signal_id)) wb.vetoMutation.mutate(draft);
					}}
				/>
			)}
		</div>
	);

	const preTradeCalculatorNode =
		!selectedHasConfirmedPending && selectedSignal ? (
			<>
				{selectedPlan && (
					<p className="text-sm text-(--text-secondary)">独立买入试算，不改变原计划，也不会写入账本。</p>
				)}
				{!wb.hypothetical && (
					<p className="text-sm text-(--text-secondary)">
						{!wb.valuationComplete
							? "账户估值不全 · 1R 待核"
							: isHistoricalReadOnly
								? "历史账户权益"
								: wb.effectiveSimPhase === "PRE_OPEN"
									? "盘前账户权益 · 未含当日流水"
									: "实盘账户权益"}{" "}
						· {wb.activeManualAccountName} · 编辑后转为独立假设
					</p>
				)}
				<PreTrade1RCalculator
					instrumentCode={selectedSignal.ticker}
					instrumentName={selectedSignal.name}
					capital={effectiveCapitalStr}
					onCapitalChange={(val) => wb.setCapitalOverride({ accountId: effectiveManualId, value: val })}
					riskPct={riskPctStr}
					onRiskPctChange={wb.setRiskPctStr}
					entryPrice={activePlan.entry}
					onEntryPriceChange={(val) => wb.updateActivePlanField("entry", val)}
					stopPrice={activePlan.stop}
					onStopPriceChange={(val) => wb.updateActivePlanField("stop", val)}
					targetPrice={activePlan.target}
					onTargetPriceChange={(val) => wb.updateActivePlanField("target", val)}
					disabledWrite={writesUnavailable}
					availableCash={wb.availableCash}
					maxPositionWeight={0.25}
					writeDisabledReason={wb.hypothetical ? "独立假设 · 仅试算" : undefined}
					serverResult={wb.serverSizeResult}
					isCalculatingServer={wb.sizeMutation?.isPending ?? false}
					onCalculateServer={wb.sizeMutation?.mutate}
					onApplyToOrder={selectedPlan ? undefined : (payload) => openFillDraftFromRow(selectedSignal, payload)}
				/>
			</>
		) : null;

	const rightPane =
		showRightPane && selectedSignal ? (
			<div className="flex min-h-full flex-col divide-y divide-(--border-subtle) bg-(--surface-canvas)">
				{wb.factsPaused ? null : wb.factsError ? (
					<p role="alert" className="p-3">
						账户或计划未更新，{wb.factsError}{" "}
						<button type="button" className="min-h-6 text-(--text-link)" onClick={wb.retryFacts}>
							重新读取账户与计划
						</button>
					</p>
				) : wb.factsPending ? (
					<p role="status" className="p-3">
						正在更新账户和计划…
					</p>
				) : null}
				<div
					ref={planPanel}
					tabIndex={-1}
					hidden={wb.factsPending || Boolean(wb.factsError)}
					inert={wb.factsPending || Boolean(wb.factsError)}
				>
					{isHistoricalReadOnly && !selectedPlan && selectedSignal.direction === "hold" ? (
						<p className="p-3 text-sm">{selectedSignal.name} · 持有，暂无可核对的交易计划</p>
					) : (
						<SignalPlanExecutionPanel
							verification={wb.planReceipt}
							batchLine={activeLine}
							onShowBatch={
								wb.viewMode === "verify"
									? () => {
											focusBatch.current = true;
											wb.setViewMode("batch");
										}
									: undefined
							}
							origin={originFor(selectedSignal)}
							onSaveReview={wb.saveReview}
							key={JSON.stringify([effectiveManualId, selectedSignal.signal_id, selectedSignal.signal_date])}
							manualLedgerEvents={wb.manualLedgerEvents}
							ledgerCash={wb.ledgerCash}
							awaitingFacts={wb.factsPending || !!wb.factsError}
							valuationDate={wb.effectiveSimAsOfDate}
							valuationPhase={wb.effectiveSimPhase}
							generation={signalsQuery.data?.lake_generation_id}
							signal={selectedSignal}
							plan={selectedPlan}
							accountId={effectiveManualId}
							accountName={wb.activeManualAccountName}
							totalEquity={effectiveCapitalNum}
							proposal={wb.activeProposal}
							staleProposal={wb.staleProposal}
							onProposalChange={wb.changeProposal}
							defaultPlannedShares={
								selectedSignal.direction === "buy"
									? wb.activeSuggestedShares
									: (wb.buildBatchItemForRow(selectedSignal).planned_shares ?? 0)
							}
							defaultStopPrice={Number(activePlan.stop) || null}
							defaultTargetPrice={activePlan.target.trim() ? Number(activePlan.target) : null}
							existingIndustryWeightPct={
								!isHistoricalReadOnly && !wb.hypothetical && selectedSignal.manual_industry_weight != null
									? selectedSignal.manual_industry_weight * 100
									: undefined
							}
							writesUnavailable={writesUnavailable}
							onOpenVeto={() => openVetoForRow(selectedSignal)}
							onDraftSharesChange={setActiveDraftShares}
							onOpen1RResize={() => {
								const calculator = calcSectionRef.current;
								if (!calculator) return;
								calculator.open = true;
								calculator.querySelector("summary")?.focus();
								calculator.scrollIntoView?.({ block: "nearest" });
							}}
							onFeedback={wb.setFeedback}
						/>
					)}
				</div>

				{!wb.factsPending && !wb.factsError && preTradeCalculatorNode && (
					<details ref={calcSectionRef} key={selectedSignal.signal_id} className="px-4 py-1">
						<summary className="cursor-pointer select-none text-sm font-medium text-(--text-secondary) hover:text-(--text-primary)">
							展开 1R 头寸试算器
						</summary>
						<div className="pt-2">{preTradeCalculatorNode}</div>
					</details>
				)}

				{/* Auction & 5-level Order Book Accordion (collapsed by default in verify stage per C4.2) */}
				<div className="px-4 py-0.5">
					<Accordion>
						<AccordionItem value="auction-microstructure">
							<AccordionTrigger>
								{activeMicroItem ? "竞价与盘口五档（默认收起，点击展开）" : "竞价与盘口（默认收起）"}
							</AccordionTrigger>
							<AccordionContent>
								{activeMicroItem ? (
									<OrderBookDepthLadder
										buyLevels={activeMicroItem.buy_levels ?? []}
										sellLevels={activeMicroItem.sell_levels ?? []}
										spreadBps={activeMicroItem.spread_bps}
										obi5={activeMicroItem.obi_5}
										sameSideDepth5Cny={activeMicroItem.same_side_depth_5_cny}
										plannedOrderCny={plannedOrderCny}
										orderToDepthRatio={
											plannedOrderCny !== null && activeMicroItem.same_side_depth_5_cny > 0
												? plannedOrderCny / activeMicroItem.same_side_depth_5_cny
												: selectedPlan
													? null
													: activeMicroItem.order_to_depth_ratio
										}
										side={selectedSide}
										warningReasons={activeMicroItem.warning_reasons}
									/>
								) : isHistoricalReadOnly ? (
									"历史快照只读模式下不展示盘中五档盘口。"
								) : (
									"点击顶部「盘前竞价与 5 档预检」或在盘中交易时段自动拉取当前标的五档流动性。"
								)}
							</AccordionContent>
						</AccordionItem>
					</Accordion>
				</div>

				{wb.fillDraft && (
					<SignalsManualFillPanel
						fillDraft={wb.fillDraft}
						fillDeviation={wb.fillDeviation}
						isHistoricalReadOnly={writesUnavailable || wb.rowWriteBlocked(wb.fillDraft.row.signal_id)}
						isSubmitting={wb.recordFillMutation.isPending}
						onUpdateDraft={wb.updateFillDraft}
						onClose={() => wb.setFillDraft(null)}
						onSubmit={(draft) => {
							if (!writesUnavailable && !wb.rowWriteBlocked(draft.row.signal_id)) wb.recordFillMutation.mutate(draft);
						}}
					/>
				)}

				{wb.vetoDraft && (
					<SignalsVetoPanel
						vetoDraft={wb.vetoDraft}
						vetoPreviewResult={wb.vetoPreviewResult}
						isHistoricalReadOnly={writesUnavailable || wb.rowWriteBlocked(wb.vetoDraft.row.signal_id)}
						isSubmitting={wb.vetoMutation.isPending}
						onUpdateDraft={wb.setVetoDraft}
						onClose={wb.clearVetoDraft}
						onSubmit={(draft) => {
							if (!writesUnavailable && !wb.rowWriteBlocked(draft.row.signal_id)) wb.vetoMutation.mutate(draft);
						}}
					/>
				)}
			</div>
		) : undefined;

	const content = (
		<div
			data-testid="portfolio-signals-page"
			data-signals-mode={wb.viewMode}
			className="flex h-full min-h-0 flex-col bg-(--surface-panel-base)"
		>
			<SignalsHeader
				signalDate={signalDate}
				onSignalDateChange={wb.setSignalDate}
				effectiveManualId={effectiveManualId}
				onManualAccountChange={wb.setManualAccountId}
				manualAccounts={wb.manualAccounts}
				effectivePaperId={wb.effectivePaperId}
				onPaperAccountChange={wb.setPaperAccountId}
				paperAccounts={wb.paperAccounts}
				strategyFilter={wb.strategyFilter}
				onStrategyFilterChange={wb.setStrategyFilter}
				strategyFilterOptions={wb.strategyFilterOptions}
				hasNettedPortfolioSignals={wb.hasNettedPortfolioSignals}
				nettedPortfolioOnly={wb.nettedPortfolioOnly}
				onNettedPortfolioOnlyChange={wb.setNettedPortfolioOnly}
				viewMode={wb.viewMode}
				onViewModeChange={wb.setViewMode}
				auctionAnomalyOnly={wb.auctionAnomalyOnly}
				onToggleAuctionAnomalyOnly={() => wb.setAuctionAnomalyOnly((v) => !v)}
				showMorningAuctionPill={wb.showMorningAuctionPill}
				anomalyCount={wb.anomalyCount}
				isHistoricalReadOnly={isHistoricalReadOnly}
				clockAsOfDate={wb.clockAsOfDate}
				liveQuotesActive={liveQuotes.isActive}
				liveQuotesFetching={liveQuotes.isLiveFetching}
				countsUnknown={countsUnknown}
				hasSignals={hasSignals}
				activeStrategyCount={signalsQuery.data?.active_strategy_count ?? 0}
				totalSignalsCount={baseSignals.length}
				pendingReviewCount={planCountsReady ? pendingReviewCount : null}
				bookedCount={planCountsReady ? bookedCount : null}
				minefieldCount={minefieldCount}
				vetoCount={signalsQuery.data?.veto_count ?? null}
				canPreOpen={wb.canPreOpen}
				preOpenPending={wb.preOpenMutation.isPending}
				onRunPreOpenCheck={() => wb.preOpenMutation.mutate()}
				dataLineageSummary={activeLineageEntry.summary}
				lineageScopeLabel={activeLineageEntry.label}
				canOpenGenerationDiff={nonPortfolioStrategyOptions.length > 0}
				onOpenGenerationDiff={() => {
					const initialId = resolveEffectiveDiffStrategyId({
						selectedStrategyId: "",
						strategyFilter: wb.strategyFilter,
						availableOptions: nonPortfolioStrategyOptions,
					});
					setDiffStrategyId(initialId);
					setDiffDrawerOpen(true);
				}}
				basketFormat={wb.basketFormat}
				onBasketFormatChange={wb.setBasketFormat}
				exportableBasketCount={wb.exportableBasketRows.length}
				orderSummary={wb.orderSummary}
				orderIssues={wb.orderIssues}
				feePercent={wb.feePercent}
				onFeeChange={wb.setFeePercent}
				batchSelectedCount={batchSelectedIds.length}
				onDownloadBasketCsv={wb.handleDownloadBasketCsv}
				onCopyBasketClipboard={() => void wb.handleCopyBasketClipboard()}
			/>

			{wb.hypothetical && (
				<div
					role="status"
					data-testid="signals-capital-source"
					className="flex items-center gap-3 border-b border-(--border-subtle) px-4 py-1 text-sm text-(--status-warn-fg)"
				>
					独立假设 · 仅试算，无法登记、否决、保存指令或导出
					{effectiveManualId && (
						<button type="button" className="min-h-6 underline" onClick={() => wb.setCapitalOverride(null)}>
							恢复账户权益
						</button>
					)}
				</div>
			)}
			<div data-testid="signals-layout-split" data-signals-layout={wb.viewMode} className="min-h-0 flex-1">
				<WorkspaceSplitLayout
					splitColumns={splitColumns}
					left={leftPane}
					right={rightPane}
					leftHint="J/K 切换信号 · Space 快查 K 线 · 勾选进入批量试算"
					rightHint="1R 核对与分笔守恒 · 已成交后 Tab 直达登记"
				/>
			</div>

			<StrategyGenerationDiffDrawer
				open={diffDrawerOpen}
				onOpenChange={setDiffDrawerOpen}
				strategyId={effectiveDiffStrategyId}
				onStrategyIdChange={setDiffStrategyId}
				strategyOptions={nonPortfolioStrategyOptions}
				signalDate={signalDate}
			/>
		</div>
	);

	if (!renderQuickChartSplit) return content;

	return renderQuickChartSplit({
		children: content,
		open: wb.quickChartOpen && quickChartTarget !== null,
		target: quickChartTarget,
		onClose: () => wb.setQuickChartOpen(false),
		returnFocusEl: wb.returnFocusEl,
	});
}
