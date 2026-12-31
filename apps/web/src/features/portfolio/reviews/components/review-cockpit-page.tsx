import { Link } from "@tanstack/react-router";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { DittoTableColumn } from "@/components/data";
import { HistoricalIndependentBanner } from "@/components/domain";
import { Button } from "@/components/ui/button";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { describeApiError } from "@/lib/api-error-text";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type { TagExpectancyRowResponse, TradeReplayMetricsResponse } from "../../api/review-cockpit";
import { type ReviewInstrumentLabel, type ReviewStrategyOption, useReviewCockpit } from "../hooks/use-review-cockpit";
import { fmtReviewSignedMoney, fmtReviewSignedPct, type ReviewTabId } from "../model/review-view-model";
import type { BlindReplayWorkspaceProps } from "./blind-replay-workspace";
import { ReviewAttributionTab } from "./review-attribution-tab";
import { ReviewHeader } from "./review-header";
import { ReviewBlindTab, ReviewTagsTab, ReviewTcaTab } from "./review-secondary-tabs";

const LazyTradeReplayDrawer = lazy(() =>
	import("./review-trade-replay-drawer").then((module) => ({ default: module.TradeReplayDrawer })),
);

const LazyBlindReplayWorkspace = lazy(() =>
	import("./blind-replay-workspace").then((module) => ({ default: module.BlindReplayWorkspace })),
);

const LazyMarkdownReportModal = lazy(() =>
	import("./review-markdown-report-modal").then((module) => ({ default: module.ReviewMarkdownReportModal })),
);

interface ReplaySelection {
	readonly accountKind: "manual" | "paper";
	readonly startDate: string;
	readonly endDate: string;
	readonly historical: boolean;
	readonly trade: TradeReplayMetricsResponse;
	readonly sample: Omit<BlindReplayWorkspaceProps, "onExit" | "paused" | "onRetry">;
}

function sameFill(a: TradeReplayMetricsResponse, b: TradeReplayMetricsResponse) {
	// FIFO can match the same sale to a different entry after a correction.
	// An open position's exit price is a mark, not a fill.
	return (
		a.trade_id === b.trade_id &&
		a.signal_id === b.signal_id &&
		a.instrument_id === b.instrument_id &&
		a.entry_date === b.entry_date &&
		a.entry_price === b.entry_price &&
		a.quantity === b.quantity &&
		a.is_closed === b.is_closed &&
		a.exit_date === b.exit_date &&
		(!a.is_closed || a.exit_price === b.exit_price)
	);
}

function useReplayVerification(rc: ReturnType<typeof useReviewCockpit>, cutoff: string | null) {
	const [state, setState] = useState<"ready" | "checking" | "failed">("ready");
	const { refetch: readCockpit } = rc.cockpitQuery;
	const { refetch: readTrades } = rc.tradesQuery;
	const account = rc.effectiveAccountId;
	const directoryUnavailable = rc.activeDirectory.isError;
	const hadClock = useRef(false);
	useEffect(() => {
		if (!cutoff || directoryUnavailable) {
			if (hadClock.current) setState("checking");
			return;
		}
		hadClock.current = true;
		if (!account || state !== "checking") return;
		// Restoring the same clock doesn't change either query key.
		let current = true;
		void Promise.all([readCockpit({ throwOnError: true }), readTrades({ throwOnError: true })]).then(
			() => {
				if (current) setState("ready");
			},
			() => {
				if (current) setState("failed");
			},
		);
		return () => {
			current = false;
		};
	}, [account, cutoff, directoryUnavailable, state, readCockpit, readTrades]);
	// A response from another ledger or range cannot establish that the original fill disappeared.
	const verified = Boolean(rc.cockpit && rc.tradeRecord);
	const failed = state === "failed" || (state === "ready" && !verified);
	const retry = () => {
		if (directoryUnavailable) void rc.activeDirectory.refetch();
		else setState("checking");
	};
	return {
		verificationFailed: state === "failed",
		paused: !account || !cutoff || directoryUnavailable || state !== "ready" || !verified,
		retry: cutoff && (failed || directoryUnavailable) ? retry : undefined,
		directoryUnavailable,
	};
}

export type { ReviewInstrumentLabel, ReviewStrategyOption };

export interface ReviewCockpitPageProps {
	readonly clockSyncFailed?: boolean;
	readonly initialAccountId?: string | undefined;
	readonly initialAccountKind?: "manual" | "paper" | undefined;
	readonly initialStartDate?: string | undefined;
	readonly initialEndDate?: string | undefined;
	readonly initialExpandedPlanId?: string | undefined;
	readonly initialTab?: ReviewTabId | undefined;
	readonly onTabChange?: ((tab: ReviewTabId) => void) | undefined;
	readonly strategyOptions?: readonly ReviewStrategyOption[] | undefined;
	readonly instrumentLabelsById?: Readonly<Record<number, ReviewInstrumentLabel>> | undefined;
}

/**
 * V15 Depth Review & Execution Attribution Workbench (`/portfolio/review`):
 * - Single full-width conclusion header + 4-Tab mutually exclusive `SegmentedControl`
 *   (`三账户归因 | 日内成本 TCA | 纪律标签 | 独立盲测`), eliminating the 2.63x vertical dump
 * - Consolidated `@base-ui/react` `Menu` `导出` (Markdown report / raw MD / CSV / PNG)
 * - 58/42 `WorkspaceSplitLayout` per tab, with full-canvas anti-peeking Blind Replay mode.
 */
export function ReviewCockpitPage(props: ReviewCockpitPageProps = {}) {
	const rc = useReviewCockpit(props);
	const cockpit = rc.cockpit;
	const cash = cockpit?.cash_identity;
	const [selection, setSelection] = useState<ReplaySelection | null>(null);
	const [activeTradeId, setActiveTradeId] = useState<string | null>(null);
	const replayCutoff = props.clockSyncFailed ? null : rc.replayCutoff;
	const eligibleTrades = useMemo(
		() =>
			!replayCutoff
				? undefined
				: rc.tradeRecord?.trades.filter((trade) => {
						const date = trade.exit_date ?? trade.entry_date;
						return (
							trade.trade_id.trim() &&
							trade.instrument_id > 0 &&
							isValidIsoCalendarDate(trade.entry_date) &&
							isValidIsoCalendarDate(date) &&
							trade.entry_date <= date &&
							date >= rc.startDate &&
							date <= replayCutoff
						);
					}),
		[rc.tradeRecord, rc.startDate, replayCutoff],
	);
	const seed = eligibleTrades?.[0];
	const [changed, setChanged] = useState(false);
	const check = useReplayVerification(rc, replayCutoff);
	const activeSample =
		selection &&
		selection.accountKind === rc.activeAccountKind &&
		selection.historical === rc.isHistoricalReadOnly &&
		selection.startDate === rc.startDate &&
		selection.endDate === rc.endDate &&
		(selection.sample.accountId === rc.effectiveAccountId || check.directoryUnavailable) &&
		(!replayCutoff || selection.sample.cutoff === replayCutoff) &&
		(check.paused || (cockpit && rc.tradeRecord?.trades.some((t) => sameFill(t, selection.trade))))
			? selection.sample
			: null;
	useEffect(() => {
		if (selection && !activeSample) {
			setSelection(null);
			setChanged(true);
		}
	}, [selection, activeSample]);
	const openBlindReplay =
		!check.paused && cockpit && rc.effectiveAccountId && replayCutoff && seed
			? () => {
					setChanged(false);
					setSelection({
						accountKind: rc.activeAccountKind,
						startDate: rc.startDate,
						endDate: rc.endDate,
						historical: rc.isHistoricalReadOnly,
						trade: seed,
						sample: {
							accountId: rc.effectiveAccountId,
							tradeRef: seed.trade_id,
							entryDate: seed.entry_date,
							cutoff: replayCutoff,
							instrumentId: seed.instrument_id,
							instrumentLabel: `${seed.ticker} ${seed.name}`,
						},
					});
				}
			: undefined;
	const linkedTradeId =
		rc.lastReadTcaTradeId && rc.lastReadTag && rc.tradeTagsById[rc.lastReadTcaTradeId]?.includes(rc.lastReadTag)
			? rc.lastReadTcaTradeId
			: null;

	const isComparable = Boolean(cockpit?.comparability?.is_comparable && cockpit?.alpha_waterfall);
	const accountRef = useRef<HTMLSelectElement>(null);
	const trackRef = useRef<HTMLDivElement>(null);
	const vetoCoverageText =
		cockpit?.comparability && cockpit.comparability.veto_total_count > 0
			? `否决反事实覆盖 ${cockpit.comparability.veto_evaluated_count} / ${cockpit.comparability.veto_total_count}`
			: undefined;

	const activeWaterfallLeg =
		cockpit?.alpha_waterfall?.legs.find((l) => l.leg_id === rc.selectedLegId) ??
		cockpit?.alpha_waterfall?.legs.find((l) => l.leg_id === rc.activeWaterfallStepId) ??
		null;
	const evidenceRailTrades =
		activeWaterfallLeg && activeWaterfallLeg.linked_trade_ids.length > 0
			? rc.allTrades.filter((t) => activeWaterfallLeg.linked_trade_ids.includes(t.trade_id))
			: [];

	const pendingTagFocus = useRef<string | null>(null);
	const tagColumns = useMemo<readonly DittoTableColumn<TagExpectancyRowResponse>[]>(
		() => [
			{
				id: "tag",
				header: "结构 / 纪律标签",
				sticky: true,
				alwaysVisible: true,
				sortable: true,
				accessor: (r) => r.tag,
				render: (r) => (
					<span className="inline-flex items-center gap-1.5 font-medium text-(--text-primary)">
						{r.tag}
						{r.is_discipline_violation && (
							<span className="rounded-xs bg-(--risk-critical-bg) px-1 text-sm text-(--risk-critical-fg)">违纪</span>
						)}
					</span>
				),
			},
			{
				id: "trade_count",
				header: "笔数",
				numeric: true,
				sortable: true,
				accessor: (r) => r.trade_count,
				render: (r) => String(r.trade_count),
			},
			{
				id: "win_rate",
				header: "胜率",
				numeric: true,
				sortable: true,
				accessor: (r) => r.win_rate,
				render: (r) => `${(r.win_rate * 100).toFixed(1)}%`,
			},
			{
				id: "payoff_ratio",
				header: "盈亏比",
				numeric: true,
				render: (r) => (r.payoff_ratio !== null ? r.payoff_ratio.toFixed(2) : "—"),
			},
			{
				id: "r_sample_count",
				header: "有效 1R",
				numeric: true,
				render: (r) => String(r.r_sample_count),
			},
			{
				id: "expectancy_r",
				header: "期望 R",
				numeric: true,
				sortable: true,
				accessor: (r) => r.expectancy_r ?? -Infinity,
				render: (r) =>
					r.expectancy_r !== null ? `${r.expectancy_r >= 0 ? "+" : ""}${r.expectancy_r.toFixed(2)}R` : "—",
			},
			{
				id: "avg_mae_r",
				header: "MAE(R)",
				numeric: true,
				render: (r) => (r.avg_mae_r !== null ? `${r.avg_mae_r.toFixed(2)}R` : "—"),
			},
			{
				id: "avg_mfe_r",
				header: "MFE(R)",
				numeric: true,
				render: (r) => (r.avg_mfe_r !== null ? `${r.avg_mfe_r.toFixed(2)}R` : "—"),
			},
			{
				id: "tca_link",
				header: "日内 TCA",
				alwaysVisible: true,
				render: (r) => (
					<button
						type="button"
						data-testid={`review-tag-jump-tca-${r.tag}`}
						data-tag-name={r.tag}
						ref={(el) => {
							if (el && pendingTagFocus.current === r.tag) {
								pendingTagFocus.current = null;
								el.focus();
							}
						}}
						onClick={() => {
							if (rc.lastReadTag !== r.tag) rc.setLastReadTcaTradeId(null);
							rc.setActiveDisciplineTag(r.tag);
							rc.setLastReadTag(r.tag);
							rc.setActiveTab("tca");
						}}
						className="inline-flex items-center gap-0.5 text-sm font-medium text-(--text-link) hover:underline"
					>
						<span>联动 TCA</span>
						<DittoIcon name="arrow-right" size={11} />
					</button>
				),
			},
		],
		[rc.setActiveDisciplineTag, rc.setActiveTab, rc.setLastReadTag, rc.lastReadTag, rc.setLastReadTcaTradeId],
	);

	const openDailyReplay = useCallback(
		(tradeId: string, trigger: HTMLElement | null) => {
			setActiveTradeId(tradeId);
			rc.tradeReplayReturnFocusRef.current = trigger;
			rc.setSelectedTradeInitialPeriod("daily");
			rc.setSelectedTradeId(tradeId);
		},
		[rc.setSelectedTradeId, rc.setSelectedTradeInitialPeriod, rc.tradeReplayReturnFocusRef],
	);
	const tradeColumns = useMemo<readonly DittoTableColumn<TradeReplayMetricsResponse>[]>(
		() => [
			{
				id: "ticker",
				header: "标的",
				sticky: true,
				alwaysVisible: true,
				sortable: true,
				accessor: (t) => t.ticker,
				render: (t) => (
					<span className="font-data font-medium text-(--text-primary)">
						<span className="block max-w-28 whitespace-normal break-words">{t.name}</span>
						<span className="block whitespace-nowrap">{t.ticker}</span>
						<span className="font-tabular">
							{t.quantity} 股 · {t.is_closed ? "已平仓" : "持仓"}
						</span>
					</span>
				),
			},
			{
				id: "dates",
				header: "入 / 离场日",
				render: (t) => (
					<span className="font-tabular text-sm text-(--text-tertiary)">
						{t.entry_date}
						<br />
						{t.exit_date ?? "持仓"}
					</span>
				),
			},
			{
				id: "net_pnl",
				header: "净损益(元) / R",
				numeric: true,
				sortable: true,
				accessor: (t) => t.net_pnl ?? -Infinity,
				render: (t) => (
					<div className="grid justify-items-end">
						{t.net_pnl !== null ? (
							<span
								className={t.net_pnl > 0 ? "text-(--market-up-fg)" : t.net_pnl < 0 ? "text-(--market-down-fg)" : ""}
							>
								{fmtReviewSignedMoney(t.net_pnl)}
							</span>
						) : (
							<span className="text-(--status-warn-fg)">待核</span>
						)}
						<span>{t.realized_r !== null ? `${t.realized_r >= 0 ? "+" : ""}${t.realized_r.toFixed(2)}R` : "—"}</span>
					</div>
				),
			},
			{
				id: "mae_mfe",
				header: "最大不利／有利",
				alwaysVisible: true,
				numeric: true,
				render: (t) => (
					<div className="grid justify-items-end">
						<span>MAE {t.mae_rate !== null ? fmtReviewSignedPct(t.mae_rate) : "—"}</span>
						<span>MFE {t.mfe_rate !== null ? fmtReviewSignedPct(t.mfe_rate) : "—"}</span>
					</div>
				),
			},
			{
				id: "replay",
				header: "回放",
				alwaysVisible: true,
				render: (t) => (
					<Button
						size="xs"
						variant="secondary"
						aria-label={`${t.name} ${t.ticker} K 线回放 · 入场 ${t.entry_date} · ${t.quantity} 股 · ${t.is_closed ? "已平仓" : "持仓"}`}
						data-testid={`review-replay-btn-${t.trade_id}`}
						onClick={(e) => openDailyReplay(t.trade_id, e.currentTarget)}
					>
						回放
					</Button>
				),
			},
		],
		[openDailyReplay],
	);

	// Full-Canvas Anti-Peeking Blind Replay Studio
	if (activeSample) {
		return (
			<Suspense
				fallback={
					<div className="flex min-h-screen items-center justify-center bg-(--surface-canvas) p-8 text-sm text-(--text-secondary)">
						正在启动全画布反偷看盲测训练营…
					</div>
				}
			>
				<LazyBlindReplayWorkspace
					{...activeSample}
					paused={check.paused}
					onRetry={check.retry}
					onExit={() => setSelection(null)}
				/>
			</Suspense>
		);
	}

	return (
		<div data-testid="review-cockpit-page" className="flex h-full min-h-0 flex-col bg-(--surface-panel-base)">
			<HistoricalIndependentBanner
				isHistorical={rc.isHistoricalReadOnly}
				asOfDate={rc.clockAsOfDate}
				scopeNote="复盘使用最新账本修订，可能包含快照日后补录的流水。"
			/>

			<ReviewHeader
				cockpit={cockpit}
				accountRef={accountRef}
				onFocusWaterfall={isComparable && cash ? () => trackRef.current?.focus() : undefined}
				activeAccountKind={rc.activeAccountKind}
				effectiveAccountId={rc.effectiveAccountId}
				allAccountOptions={rc.allAccountOptions}
				onAccountChange={rc.setAccountId}
				paperAccountOptions={rc.paperAccountOptions}
				comparePaperAccountId={rc.comparePaperAccountId}
				onComparePaperChange={rc.setComparePaperAccountId}
				selectableStrategyOptions={rc.selectableStrategyOptions}
				compareStrategyId={rc.compareStrategyId}
				onCompareStrategyChange={rc.setCompareStrategyId}
				benchmarkIndexCode={rc.benchmarkIndexCode}
				onBenchmarkChange={rc.setBenchmarkIndexCode}
				periodPreset={rc.periodPreset}
				onApplyPreset={rc.applyPreset}
				startDate={rc.startDate}
				endDate={rc.endDate}
				onStartDateChange={rc.setStartDate}
				onEndDateChange={rc.setEndDate}
				isHistoricalReadOnly={rc.isHistoricalReadOnly}
				clockAsOfDate={rc.clockAsOfDate}
				activeTab={rc.activeTab}
				onTabChange={rc.setActiveTab}
				selectedLegId={rc.selectedLegId}
				expandedPlanId={rc.expandedPlanId}
				allTrades={rc.tradeRecord?.trades}
				tagRows={rc.tagRows}
				onOpenMarkdownModal={() => rc.setMarkdownModalOpen(true)}
				onOpenBlindReplay={openBlindReplay}
			/>

			{changed && (
				<p role="alert" className="px-4 py-1 text-xs text-(--text-secondary)">
					原成交或复盘范围已变化，盲测已结束。请重新选择。
				</p>
			)}
			{check.verificationFailed && check.retry && (
				<Button size="sm" onClick={check.retry}>
					重新核对盲测依据
				</Button>
			)}
			{cockpit && !replayCutoff && (
				<p className="px-4 py-1 text-xs text-(--text-secondary)">盲测行情截止待核，业务时钟确认后可启动盲测。</p>
			)}
			{rc.effectiveAccountId && !rc.tradeRecord && !rc.tradesQuery.isPending && (
				<div role="alert" className="flex items-center gap-2 px-4 py-1 text-xs text-(--risk-critical-fg)">
					{rc.tradesQuery.isError ? "成交明细读取失败" : "成交明细与复盘账户或区间不符"}，明细导出和盲测暂停。
					<Button
						size="xs"
						variant="outline"
						disabled={rc.tradesQuery.isFetching}
						onClick={() => void rc.tradesQuery.refetch()}
					>
						重试成交明细
					</Button>
				</div>
			)}
			{rc.effectiveAccountId && !rc.tagRows && !rc.tagStatsQuery.isPending && (
				<div role="alert" className="flex items-center gap-2 px-4 py-1 text-xs text-(--risk-critical-fg)">
					{rc.tagStatsQuery.isError ? "标签统计读取失败" : "标签统计与复盘账户或区间不符"}，本地 Markdown 导出暂停。
					<Button
						size="xs"
						variant="outline"
						disabled={rc.tagStatsQuery.isFetching}
						onClick={() => void rc.tagStatsQuery.refetch()}
					>
						重试标签统计
					</Button>
				</div>
			)}
			<div className="min-h-0 flex-1">
				{!rc.effectiveAccountId && rc.failedDirectory ? (
					<div role="alert" className="p-6 text-sm text-(--risk-critical-fg)">
						复盘账户目录暂不可用
						<Button
							size="xs"
							variant="outline"
							disabled={rc.failedDirectory.query.isFetching}
							onClick={() => void rc.failedDirectory?.query.refetch()}
						>
							重试读取{rc.failedDirectory.name}目录
						</Button>
					</div>
				) : !rc.effectiveAccountId && rc.accountPrompt ? (
					<p role="status" className="p-8 text-center text-sm text-(--text-secondary)">
						{rc.accountPrompt}
					</p>
				) : !rc.effectiveAccountId ? (
					<div className="p-8 text-center text-sm text-(--text-secondary)">
						请先在{" "}
						<Link
							to="/portfolio/accounts"
							search={{ tab: "manual", account_id: undefined, session_id: undefined }}
							className="text-(--text-link) underline"
						>
							三账户账本
						</Link>{" "}
						创建一个 Manual 实盘账户后再查看复盘驾驶舱。
					</div>
				) : rc.cockpitQuery.isLoading ? (
					<div className="p-8 text-center text-sm text-(--text-secondary)">
						正在聚合资金恒等式、四腿执行 Alpha 与 Brinson 归因…
					</div>
				) : rc.cockpitQuery.isError || !cockpit || !cash ? (
					<div role="alert" className="p-6 text-sm text-(--risk-critical-fg)">
						{rc.cockpitQuery.isSuccess && !cockpit ? (
							"复盘回执与所选账户或区间不符"
						) : (
							<>复盘数据加载失败 · {describeApiError(rc.cockpitQuery.error)}</>
						)}
						<Button
							size="xs"
							variant="outline"
							disabled={rc.cockpitQuery.isFetching}
							onClick={() => void rc.cockpitQuery.refetch()}
						>
							重试复盘
						</Button>
					</div>
				) : rc.activeTab === "attribution" ? (
					<ReviewAttributionTab
						cockpit={cockpit}
						accountRef={accountRef}
						trackRef={trackRef}
						replayOpen={rc.selectedTradeId !== null}
						isComparable={isComparable}
						vetoCoverageText={vetoCoverageText}
						selectedLegId={rc.selectedLegId}
						onSelectLeg={rc.setSelectedLegId}
						activeWaterfallStepId={rc.activeWaterfallStepId}
						onSelectStep={rc.setActiveWaterfallStepId}
						activeWaterfallLeg={activeWaterfallLeg}
						evidenceRailTrades={evidenceRailTrades}
						activeTradeId={activeTradeId}
						onActiveTradeChange={setActiveTradeId}
						onOpenTradeReplay={openDailyReplay}
						driftPaperAccountId={rc.driftPaperAccountId}
						paperAccountsError={rc.paperAccountsQuery.isError}
						paperAccountsSuccess={rc.paperAccountsQuery.isSuccess}
						onRetryPaperAccounts={() => void rc.paperAccountsQuery.refetch()}
						strategyCatalogReady={rc.strategyCatalogReady}
						driftStrategyId={rc.driftStrategyId}
						driftBoundStrategyId={rc.driftBoundStrategyId}
						driftBoundStrategyName={rc.driftAccount?.bound_strategy_name ?? undefined}
						liveBacktestDrift={rc.liveBacktestDrift}
						onRetryDrift={
							rc.liveBacktestDriftQuery.isPending ? undefined : () => void rc.liveBacktestDriftQuery.refetch()
						}
						calendarYm={rc.calendarYm}
						onChangeCalendarYm={rc.setCalendarYm}
						calendarDays={rc.calendarDays}
						calendarThrough={rc.isHistoricalReadOnly ? rc.clockAsOfDate : null}
						onRetryCalendar={rc.calendarQuery.isPending ? undefined : () => void rc.calendarQuery.refetch()}
						selectedCalendarDate={rc.selectedCalendarDate}
						onSelectCalendarDate={rc.setSelectedCalendarDate}
						selectedDayCell={rc.selectedDayCell}
						selectedDayTrades={rc.selectedDayTrades}
						planDeviations={rc.planDeviations}
						expandedPlanId={rc.expandedPlanId}
						onToggleExpandedPlan={(planId) => rc.setExpandedPlanId((prev) => (prev === planId ? null : planId))}
						instrumentLabelMap={rc.instrumentLabelMap}
						filteredTrades={rc.tradeRecord ? rc.filteredTrades : undefined}
						tradeColumns={tradeColumns}
						onOpenBlindReplay={openBlindReplay}
					/>
				) : rc.activeTab === "tca" ? (
					<ReviewTcaTab
						tca={rc.intradayTca}
						status={rc.intradayTcaQuery.status}
						onRetry={() => {
							void rc.intradayTcaQuery.refetch();
						}}
						activeDisciplineTag={rc.activeDisciplineTag}
						lastReadTcaTradeId={linkedTradeId}
						tradeTagsById={rc.tradeRecord ? rc.tradeTagsById : undefined}
						onClearTagFilter={() => rc.setActiveDisciplineTag(null)}
						onReturnToTag={(tag, tradeId) => {
							pendingTagFocus.current = tag;
							rc.setActiveDisciplineTag(tag);
							rc.setLastReadTag(tag);
							rc.setLastReadTcaTradeId(tradeId ?? null);
							rc.setActiveTab("tags");
						}}
						onSelectTrade5m={(tradeId, trigger) => {
							rc.tradeReplayReturnFocusRef.current = trigger;
							rc.setLastReadTcaTradeId(tradeId);
							rc.setSelectedTradeInitialPeriod("5m");
							rc.setSelectedTradeId(tradeId);
						}}
					/>
				) : rc.activeTab === "tags" ? (
					<ReviewTagsTab
						tagRows={rc.tagRows}
						tagColumns={tagColumns}
						tradeCount={cockpit.trade_count}
						rSampleCount={cockpit.r_sample_count}
						lastReadTag={rc.lastReadTag}
						lastReadTcaTradeId={linkedTradeId}
						activeDisciplineTag={rc.activeDisciplineTag}
						allTrades={rc.tradeRecord?.trades}
						onOpenTradeReplay={openDailyReplay}
					/>
				) : (
					<ReviewBlindTab tradeCount={eligibleTrades?.length} onOpenBlindReplay={openBlindReplay} />
				)}
			</div>

			{/* In-place slide-out K-line Trade Replay Drawer */}
			{rc.activeTrade && (
				<Suspense
					fallback={
						<div className="border-t border-(--border-subtle) p-(--density-panel-padding) text-center text-sm text-(--text-secondary)">
							正在加载 K 线交易回放抽屉…
						</div>
					}
				>
					<LazyTradeReplayDrawer
						key={`${rc.activeTrade.trade_id}-${rc.selectedTradeInitialPeriod}`}
						trade={rc.activeTrade}
						overlayBundle={rc.activeOverlayBundle}
						initialPeriod={rc.selectedTradeInitialPeriod}
						executedAt={rc.activeTradeExecutedAt}
						referencePrice={rc.activeTradeReferencePrice}
						onClose={() => {
							rc.setSelectedTradeId(null);
							rc.setSelectedTradeInitialPeriod("daily");
							const target = rc.tradeReplayReturnFocusRef.current;
							rc.tradeReplayReturnFocusRef.current = null;
							if (target?.isConnected) target.focus({ preventScroll: true });
						}}
					/>
				</Suspense>
			)}

			{cockpit && rc.markdownModalOpen && (
				<Suspense
					fallback={
						<div className="fixed inset-0 z-50 flex items-center justify-center bg-(--surface-canvas)/80 text-sm text-(--text-secondary)">
							正在加载结构化 Markdown 复盘报告…
						</div>
					}
				>
					<LazyMarkdownReportModal
						accountId={rc.effectiveAccountId}
						startDate={rc.startDate}
						endDate={rc.endDate}
						paperAccountId={rc.comparePaperAccountId || undefined}
						strategyId={rc.compareStrategyId || undefined}
						benchmarkIndexCode={rc.benchmarkIndexCode || undefined}
						onClose={() => rc.setMarkdownModalOpen(false)}
					/>
				</Suspense>
			)}
		</div>
	);
}
