import { Link } from "@tanstack/react-router";
import { type RefObject, useEffect, useId } from "react";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { stepSelect } from "@/components/ui/select-navigation";
import { useNavigationTrailStore } from "@/features/navigation";
import { splitCurrencyParts } from "@/lib/format-market";
import { ConservationDetail } from "../../accounts/components/account-performance-strip";
import { triggerBlobDownload } from "../../accounts/lib/download";
import type {
	ReviewCockpitResponse,
	TagExpectancyRowResponse,
	TradeReplayMetricsResponse,
} from "../../api/review-cockpit";
import type { ReviewStrategyOption } from "../hooks/use-review-cockpit";
import { exportReviewSummaryPng } from "../lib/review-export-png";
import {
	BENCHMARK_INDEX_OPTIONS,
	buildReviewConclusionHeadline,
	buildReviewMarkdown,
	buildTradesCsv,
	fmtReviewMoney,
	fmtReviewSignedMoney,
	mapReviewPerformanceMetrics,
	REVIEW_TAB_OPTIONS,
	type ReviewPeriodPreset,
	type ReviewTabId,
} from "../model/review-view-model";

const SELECT_CLASS =
	"h-7 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 font-data text-sm text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

export interface ReviewHeaderProps {
	readonly cockpit: ReviewCockpitResponse | undefined;
	readonly accountRef?: RefObject<HTMLSelectElement | null>;
	readonly onFocusWaterfall?: (() => void) | undefined;
	readonly activeAccountKind: "manual" | "paper";
	readonly effectiveAccountId: string;
	readonly allAccountOptions: readonly {
		readonly accountId: string;
		readonly accountName: string;
		readonly kind: "manual" | "paper";
	}[];
	readonly onAccountChange: (id: string) => void;
	readonly paperAccountOptions: readonly { readonly account_id: string; readonly account_name: string }[];
	readonly comparePaperAccountId: string;
	readonly onComparePaperChange: (id: string) => void;
	readonly selectableStrategyOptions: readonly ReviewStrategyOption[];
	readonly compareStrategyId: string;
	readonly onCompareStrategyChange: (id: string) => void;
	readonly benchmarkIndexCode: string;
	readonly onBenchmarkChange: (code: string) => void;
	readonly periodPreset: ReviewPeriodPreset;
	readonly onApplyPreset: (preset: ReviewPeriodPreset) => void;
	readonly startDate: string;
	readonly endDate: string;
	readonly onStartDateChange: (val: string) => void;
	readonly onEndDateChange: (val: string) => void;
	readonly isHistoricalReadOnly: boolean;
	readonly clockAsOfDate: string | null;
	readonly activeTab: ReviewTabId;
	readonly onTabChange: (tab: ReviewTabId) => void;
	readonly selectedLegId: string | null;
	readonly expandedPlanId: string | null;
	readonly allTrades: readonly TradeReplayMetricsResponse[] | undefined;
	readonly tagRows: readonly TagExpectancyRowResponse[] | undefined;
	readonly onOpenMarkdownModal: () => void;
	readonly onOpenBlindReplay: (() => void) | undefined;
}

/**
 * V15 Full-Width Conclusion Header for `/portfolio/review`:
 * - Left: 24px `.ditto-verdict` `<h1>` + 1-line attribution summary + `whitespace-nowrap` cash identity strip
 * - Right: unified account/period/3-track selectors + V15 4-Tab `SegmentedControl` + consolidated `@base-ui/react` `Menu` `导出`
 */
export function ReviewHeader({
	cockpit,
	accountRef,
	onFocusWaterfall,
	activeAccountKind,
	effectiveAccountId,
	allAccountOptions,
	onAccountChange,
	paperAccountOptions,
	comparePaperAccountId,
	onComparePaperChange,
	selectableStrategyOptions,
	compareStrategyId,
	onCompareStrategyChange,
	benchmarkIndexCode,
	onBenchmarkChange,
	periodPreset,
	onApplyPreset,
	startDate,
	endDate,
	onStartDateChange,
	onEndDateChange,
	isHistoricalReadOnly,
	clockAsOfDate,
	activeTab,
	onTabChange,
	selectedLegId,
	expandedPlanId,
	allTrades,
	tagRows,
	onOpenMarkdownModal,
	onOpenBlindReplay,
}: ReviewHeaderProps) {
	const comparisonHelp = useId();
	const conclusion = buildReviewConclusionHeadline(cockpit);
	const performanceMetrics = mapReviewPerformanceMetrics(cockpit);
	const cash = cockpit?.cash_identity;
	useEffect(() => {
		if (useNavigationTrailStore.getState().pendingRestore) return;
		accountRef?.current?.focus({ preventScroll: true });
	}, [accountRef]);

	const pushReviewTrail = (selectionKey: string, focusSelector: string) => {
		useNavigationTrailStore.getState().pushFrame({
			route: "/portfolio/review",
			search: {
				account_id: effectiveAccountId,
				account_kind: activeAccountKind,
				start_date: startDate,
				end_date: endDate,
			},
			label: "深度复盘",
			selectionKey: selectedLegId ?? expandedPlanId ?? selectionKey,
			focusSelector,
		});
	};

	const accountsLinkSearch = {
		tab: activeAccountKind,
		account_id: effectiveAccountId,
		session_id: undefined,
		return_to: "review" as const,
		review_start: startDate,
		review_end: endDate,
		review_account_id: effectiveAccountId,
		review_account_kind: activeAccountKind,
		review_plan_id: expandedPlanId ?? undefined,
	};

	return (
		<div className="shrink-0 border-b border-(--border-subtle) bg-(--surface-panel-base)">
			{/* Row 1: Conclusion Headline + V15 4-Tab SegmentedControl + Export Menu + Blind Replay */}
			<header
				data-info-level="l1"
				data-info-unit="portfolio-review-header"
				className="flex flex-wrap items-center justify-between gap-2 px-4 py-1.5"
			>
				<div className="min-w-0 space-y-0.5">
					<div className="flex flex-wrap items-center gap-2">
						<span
							className={`inline-block size-2 rounded-full ${
								activeAccountKind === "paper" ? "bg-(--chart-combo-paper)" : "bg-(--chart-combo-manual)"
							}`}
							aria-hidden="true"
						/>
						<h1 className="ditto-verdict truncate text-(--text-primary)">{conclusion.title}</h1>
						{isHistoricalReadOnly && (
							<span
								data-testid="review-historical-readonly-badge"
								className="rounded-(--radius-2) border border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) px-1.5 py-0.5 text-xs font-medium text-(--risk-medium-fg)"
							>
								历史快照只读（≤ {clockAsOfDate}）
							</span>
						)}
					</div>
					<p className="truncate text-sm text-(--text-secondary)">{conclusion.subtitle}</p>
				</div>

				<div className="flex flex-wrap items-center gap-2 text-sm">
					<SegmentedControl<ReviewTabId>
						ariaLabel="深度复盘视图切换"
						size="xs"
						value={activeTab}
						onValueChange={onTabChange}
						options={REVIEW_TAB_OPTIONS}
					/>

					{cockpit && (
						<Menu>
							<MenuTrigger
								data-testid="review-export-menu-trigger"
								className="inline-flex h-7 items-center gap-1 rounded-(--radius-3) border border-(--border-default) bg-(--surface-panel-base) px-2.5 text-sm font-medium text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
							>
								<DittoIcon name="download" size={13} />
								<span>导出</span>
								<DittoIcon name="caret-down" size={11} />
							</MenuTrigger>
							<MenuContent align="end">
								<MenuItem data-testid="review-export-report-markdown" onClick={onOpenMarkdownModal}>
									周期复盘报告预览 (MD)
								</MenuItem>
								{tagRows && (
									<MenuItem
										data-testid="review-export-md"
										onClick={() =>
											triggerBlobDownload(
												`ditto-review-${effectiveAccountId}-${startDate}-${endDate}.md`,
												new Blob(
													[
														buildReviewMarkdown({
															accountId: effectiveAccountId,
															startDate,
															endDate,
															cockpit,
															tagRows,
														}),
													],
													{ type: "text/markdown;charset=utf-8" },
												),
											)
										}
									>
										导出 Markdown (.md)
									</MenuItem>
								)}
								{allTrades && (
									<MenuItem
										data-testid="review-export-csv"
										onClick={() =>
											triggerBlobDownload(
												`ditto-review-trades-${effectiveAccountId}-${startDate}-${endDate}.csv`,
												new Blob([buildTradesCsv(effectiveAccountId, startDate, endDate, allTrades)], {
													type: "text/csv;charset=utf-8",
												}),
											)
										}
									>
										导出交易明细 (.csv)
									</MenuItem>
								)}
								<MenuItem
									data-testid="review-export-png"
									onClick={() => exportReviewSummaryPng({ accountId: effectiveAccountId, startDate, endDate, cockpit })}
								>
									导出摘要卡片 (.png)
								</MenuItem>
							</MenuContent>
						</Menu>
					)}

					<Button
						size="xs"
						variant="default"
						data-testid="review-open-blind-replay"
						disabled={!onOpenBlindReplay}
						onClick={onOpenBlindReplay}
					>
						进入独立盲测训练营
					</Button>
				</div>
			</header>

			{/* Row 2: Unified Scope & 3-Track Comparator Control Strip (zero duplicate comparator dropdowns) */}
			<div className="flex flex-wrap items-center justify-between gap-2 border-t border-(--border-subtle) bg-(--surface-canvas) px-4 py-1.5 text-sm">
				<div className="group/compare flex min-w-0 flex-wrap items-center gap-1.5">
					<span className="text-(--text-tertiary)">三轨对照</span>
					<select
						ref={accountRef}
						aria-label="复盘账户"
						aria-describedby={comparisonHelp}
						onKeyDown={(event) => stepSelect(event, onAccountChange)}
						value={effectiveAccountId}
						onChange={(e) => onAccountChange(e.currentTarget.value)}
						className={SELECT_CLASS}
					>
						<option value="">选择账户</option>
						{activeAccountKind === "paper" &&
							effectiveAccountId &&
							!allAccountOptions.some((item) => item.accountId === effectiveAccountId) && (
								<option value={effectiveAccountId}>Paper · {effectiveAccountId}</option>
							)}
						{allAccountOptions.map((acc) => (
							<option key={`${acc.kind}:${acc.accountId}`} value={acc.accountId}>
								{acc.kind === "paper" ? "Paper" : "Manual"} · {acc.accountName}
							</option>
						))}
					</select>

					<select
						aria-label="对照 Paper 账户"
						aria-describedby={comparisonHelp}
						onKeyDown={(event) => stepSelect(event, onComparePaperChange)}
						value={comparePaperAccountId}
						onChange={(e) => onComparePaperChange(e.currentTarget.value)}
						className={SELECT_CLASS}
					>
						<option value="">未指定 Paper 账户</option>
						{paperAccountOptions.map((acc) => (
							<option key={acc.account_id} value={acc.account_id}>
								Paper · {acc.account_name}
							</option>
						))}
					</select>
					<select
						aria-label="对照 Model 策略"
						aria-describedby={comparisonHelp}
						onKeyDown={(event) => stepSelect(event, onCompareStrategyChange)}
						value={compareStrategyId}
						onChange={(e) => onCompareStrategyChange(e.currentTarget.value)}
						className={SELECT_CLASS}
					>
						<option value="">未指定 Model 策略</option>
						{selectableStrategyOptions.map((opt) => (
							<option key={opt.strategyId} value={opt.strategyId}>
								Model · {opt.name}
							</option>
						))}
					</select>
					{activeTab === "attribution" && (
						<Button size="sm" variant="outline" disabled={!onFocusWaterfall} onClick={onFocusWaterfall}>
							直达归因图
						</Button>
					)}
					<span
						id={comparisonHelp}
						className="text-sm text-(--text-secondary) sr-only group-focus-within/compare:not-sr-only"
					>
						↑↓ 切换账户或策略{onFocusWaterfall && activeTab === "attribution" && " · ←→ 逐步读图"}
					</span>
				</div>

				<div className="flex flex-wrap items-center gap-1.5">
					<div className="inline-flex overflow-hidden rounded-(--radius-3) border border-(--border-subtle)">
						{(
							[
								["week", "周"],
								["month", "月"],
								["quarter", "季"],
								["custom", "自定义"],
							] as const
						).map(([key, label]) => (
							<button
								key={key}
								type="button"
								aria-pressed={periodPreset === key}
								onClick={() => onApplyPreset(key)}
								className={`h-7 px-2 text-sm ${
									periodPreset === key
										? "bg-(--interaction-selected-bg) font-medium text-(--text-primary)"
										: "bg-(--surface-panel-base) text-(--text-secondary)"
								}`}
							>
								{label}
							</button>
						))}
					</div>

					<DittoDateInput
						ariaLabel="复盘开始日期"
						max={isHistoricalReadOnly && clockAsOfDate ? clockAsOfDate : undefined}
						value={startDate}
						onChange={onStartDateChange}
					/>
					<DittoDateInput
						ariaLabel="复盘结束日期"
						max={isHistoricalReadOnly && clockAsOfDate ? clockAsOfDate : undefined}
						value={endDate}
						onChange={onEndDateChange}
					/>
					<span className="text-xs text-(--text-secondary)">按交易日复盘，包含事后补录与更正</span>
					<select
						aria-label="Brinson 基准指数"
						value={benchmarkIndexCode}
						onChange={(e) => onBenchmarkChange(e.currentTarget.value)}
						className={SELECT_CLASS}
					>
						{BENCHMARK_INDEX_OPTIONS.map((opt) => (
							<option key={opt.code || "auto"} value={opt.code}>
								{opt.label}
							</option>
						))}
					</select>
				</div>
			</div>

			{/* Row 3: Single-line Signed Cash Identity Strip (`whitespace-nowrap`, zero 100% stacked bar) */}
			{cockpit && cash && (
				<section
					aria-label="资金变化与核账恒等式"
					data-testid="review-cash-identity"
					className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 border-t border-(--border-subtle) px-4 py-2 text-sm"
				>
					{(() => {
						const valuationComplete =
							(cash.opening_valuation_complete ?? true) && (cash.ending_valuation_complete ?? true);
						const dailyComplete = cash.daily_valuation_complete ?? true;
						const netPnl = cash.net_pnl_after_fees;
						const pnlParts =
							valuationComplete && netPnl !== null ? splitCurrencyParts(netPnl, { signed: true, digits: 2 }) : null;
						const missingIds = cash.missing_quote_instruments ?? [];
						const conservation = performanceMetrics.conservation;
						const conservationComplete =
							valuationComplete &&
							(conservation ? conservation.openingValuationComplete && conservation.endingValuationComplete : true);
						return (
							<>
								<div className="flex flex-wrap items-baseline gap-4 whitespace-nowrap">
									<span className="font-tabular text-(--text-tertiary)">
										{cockpit.start_date} ~ {cockpit.end_date}
									</span>
									<span className="inline-flex items-baseline gap-1.5">
										<span className="text-(--text-tertiary)">扣费后投资损益</span>
										{pnlParts && netPnl !== null ? (
											<span
												data-testid="review-hero-net-pnl"
												className={`font-tabular text-base font-semibold ${
													netPnl > 0
														? "text-(--market-up-fg)"
														: netPnl < 0
															? "text-(--market-down-fg)"
															: "text-(--text-primary)"
												}`}
											>
												<span className="num-currency">¥</span>
												{pnlParts.sign}
												{pnlParts.integer}
												<span className="num-decimal">{pnlParts.decimal}</span> 元
											</span>
										) : (
											<span
												data-testid="review-hero-net-pnl"
												className="font-tabular text-base font-semibold text-(--status-warn-fg)"
											>
												缺价待核
												{cockpit.required_position_count > 0
													? `（已估 ${cockpit.valued_position_count}/${cockpit.required_position_count}）`
													: missingIds.length > 0
														? `（${missingIds.length} 只）`
														: ""}
											</span>
										)}
									</span>
									<span className="inline-flex items-baseline gap-1">
										<span className="text-(--text-tertiary)">总变化</span>
										<span data-testid="review-total-change" className="font-tabular font-medium text-(--text-primary)">
											{valuationComplete && cash.total_change !== null
												? `${fmtReviewSignedMoney(cash.total_change)} 元`
												: "待核"}
										</span>
									</span>
									<Link
										to="/portfolio/accounts"
										search={accountsLinkSearch}
										data-trail-selection-key="review-net-inflow"
										onClick={() =>
											pushReviewTrail("review-net-inflow", '[data-trail-selection-key="review-net-inflow"]')
										}
										className="inline-flex items-center gap-1 text-(--text-secondary) hover:text-(--text-link)"
									>
										<span>外部净入金</span>
										<span data-testid="review-net-inflow" className="font-tabular font-medium text-(--text-primary)">
											{fmtReviewSignedMoney(cash.net_external_inflow)} 元
										</span>
									</Link>
									<Link
										to="/portfolio/accounts"
										search={accountsLinkSearch}
										data-trail-selection-key="review-investment-pnl"
										onClick={() =>
											pushReviewTrail("review-investment-pnl", '[data-trail-selection-key="review-investment-pnl"]')
										}
										className="inline-flex items-center gap-1 text-(--text-secondary) hover:text-(--text-link)"
									>
										<span>净损益</span>
										<span data-testid="review-net-pnl" className="font-tabular font-medium text-(--text-primary)">
											{valuationComplete && netPnl !== null ? `${fmtReviewSignedMoney(netPnl)} 元` : "待核"}
										</span>
									</Link>
								</div>
								<div className="flex flex-wrap items-center gap-2 whitespace-nowrap font-tabular text-(--text-tertiary)">
									{!dailyComplete ? (
										<span
											data-testid="review-twr-pending"
											className="rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-1.5 py-0.5 text-(--status-warn-fg)"
										>
											TWR 缺日待核
										</span>
									) : (
										performanceMetrics.twrRate !== null && (
											<span data-testid="review-twr-rate" className="text-(--text-secondary)">
												TWR{" "}
												<strong className="text-(--text-primary)">
													{performanceMetrics.twrRate >= 0 ? "+" : ""}
													{(performanceMetrics.twrRate * 100).toFixed(2)}%
												</strong>
											</span>
										)
									)}
									{dailyComplete && performanceMetrics.mwrXirrRate !== null && (
										<span data-testid="review-xirr-rate" className="text-(--text-secondary)">
											XIRR{" "}
											<strong className="text-(--text-primary)">
												{performanceMetrics.mwrXirrRate >= 0 ? "+" : ""}
												{(performanceMetrics.mwrXirrRate * 100).toFixed(2)}%
											</strong>
										</span>
									)}
									{!valuationComplete && cash.cash_reconciled && (
										<span
											data-testid="review-cash-reconciled-badge"
											className="rounded-(--radius-2) border border-(--status-ok-fg)/30 bg-(--status-ok-bg) px-1.5 py-0.5 font-medium text-(--status-ok-fg)"
										>
											现金流水守恒
										</span>
									)}
									{conservation ? (
										<Popover key={JSON.stringify([cockpit.account_id, cockpit.start_date, cockpit.end_date])}>
											<PopoverTrigger
												data-testid="review-seven-term-conservation"
												className={`rounded-(--radius-2) border px-1.5 py-0.5 font-medium hover:underline focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
													!conservationComplete
														? "border-(--status-warn-fg)/40 bg-(--status-warn-bg) text-(--status-warn-fg)"
														: conservation.isReconciled
															? "border-(--status-ok-fg)/30 bg-(--status-ok-bg) text-(--status-ok-fg)"
															: "border-(--risk-critical-fg)/40 bg-(--risk-critical-bg) text-(--risk-critical-fg)"
												}`}
											>
												{!conservationComplete
													? "7项缺价待核"
													: `${conservation.isReconciled ? "7项守恒" : "7项残差"} ${conservation.residual.toFixed(2)}`}{" "}
												· 明细
											</PopoverTrigger>
											<PopoverContent
												aria-label="七项净值核账"
												align="center"
												className="max-h-[45vh] w-80 overflow-y-auto text-sm"
											>
												<ConservationDetail conservation={conservation} />
											</PopoverContent>
										</Popover>
									) : cockpit.equity_conservation ? (
										<span role="alert" className="text-(--risk-critical-fg)">
											7 项数据异常，无法核账
										</span>
									) : null}
									<span data-testid="review-cash-equation">
										期初 {fmtReviewMoney(cash.opening_equity)} + 净入金 {fmtReviewSignedMoney(cash.net_external_inflow)}{" "}
										+ 损益 {fmtReviewSignedMoney(netPnl)} = 期末 {fmtReviewMoney(cash.ending_equity)}
									</span>
									{valuationComplete && cash.is_zero_change && (
										<span className="text-(--text-secondary)">· 净变化为 0 元</span>
									)}
									{valuationComplete &&
										(!cash.reconciles || (cash.discrepancy !== null && Math.abs(cash.discrepancy) > 0.01)) && (
											<span
												data-testid="review-cash-discrepancy"
												className="rounded-(--radius-2) bg-(--risk-medium-bg) px-1.5 py-0.5 font-semibold text-(--risk-medium-fg)"
											>
												待解释差额 {fmtReviewSignedMoney(cash.discrepancy)} 元
											</span>
										)}
								</div>
							</>
						);
					})()}
				</section>
			)}
		</div>
	);
}
