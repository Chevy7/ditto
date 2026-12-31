import { DataLineageCapsule, type DataLineageSummaryViewModel } from "@/components/data";
import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { ORDER_BASKET_FORMAT_OPTIONS, type OrderBasketFormat } from "../lib/order-basket-export";
import { SIGNALS_MODE_OPTIONS, type SignalsViewMode } from "../model/signals-view-model";

export interface SignalsAccountOption {
	readonly account_id: string;
	readonly account_name: string;
}

const SELECT_CLASS =
	"h-7 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 font-data text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

export interface SignalsHeaderProps {
	readonly signalDate: string;
	readonly onSignalDateChange: (next: string) => void;
	readonly effectiveManualId: string;
	readonly onManualAccountChange: (id: string) => void;
	readonly manualAccounts: readonly SignalsAccountOption[];
	readonly effectivePaperId: string;
	readonly onPaperAccountChange: (id: string) => void;
	readonly paperAccounts: readonly SignalsAccountOption[];
	readonly strategyFilter: string;
	readonly onStrategyFilterChange: (id: string) => void;
	readonly strategyFilterOptions: readonly {
		readonly id: string;
		readonly name: string;
		readonly isPortfolio: boolean;
	}[];
	readonly hasNettedPortfolioSignals: boolean;
	readonly nettedPortfolioOnly: boolean;
	readonly onNettedPortfolioOnlyChange: (checked: boolean) => void;
	readonly viewMode: SignalsViewMode;
	readonly onViewModeChange: (mode: SignalsViewMode) => void;
	readonly auctionAnomalyOnly: boolean;
	readonly onToggleAuctionAnomalyOnly: () => void;
	readonly showMorningAuctionPill: boolean;
	readonly anomalyCount: number;
	readonly isHistoricalReadOnly: boolean;
	readonly clockAsOfDate: string | null;
	readonly liveQuotesActive: boolean;
	readonly liveQuotesFetching: boolean;
	readonly countsUnknown: boolean;
	readonly hasSignals: boolean;
	readonly activeStrategyCount: number;
	readonly totalSignalsCount: number;
	readonly pendingReviewCount: number | null;
	readonly bookedCount: number | null;
	readonly minefieldCount: number;
	readonly vetoCount: number | null;
	readonly canPreOpen: boolean;
	readonly preOpenPending: boolean;
	readonly onRunPreOpenCheck: () => void;
	readonly dataLineageSummary?: DataLineageSummaryViewModel | null | undefined;
	readonly lineageScopeLabel?: string | undefined;
	readonly canOpenGenerationDiff?: boolean | undefined;
	readonly onOpenGenerationDiff?: (() => void) | undefined;
	readonly basketFormat: OrderBasketFormat;
	readonly onBasketFormatChange: (fmt: OrderBasketFormat) => void;
	readonly exportableBasketCount: number;
	readonly orderSummary: string;
	readonly orderIssues: readonly string[];
	readonly feePercent: string;
	readonly onFeeChange: (value: string) => void;
	readonly batchSelectedCount: number;
	readonly onDownloadBasketCsv: () => void;
	readonly onCopyBasketClipboard: () => void;
}

/**
 * V15 48px Hairline Header for `/portfolio/signals`:
 * - `<h1>` `次日信号` + inline summary strip (replaces redundant 4-zero KPI card wall)
 * - Compact date / account / strategy selectors
 * - Morning `09:15–09:29` auction-anomaly quick filter pill + pre-open check trigger
 * - Explicit `SegmentedControl` (`浏览 | 核对 | 批量`, replacing opaque `62/38 48/52 59/41` ratios)
 * - Compact single-line offline order basket export bar
 */
export function SignalsHeader({
	signalDate,
	onSignalDateChange,
	effectiveManualId,
	onManualAccountChange,
	manualAccounts,
	effectivePaperId,
	onPaperAccountChange,
	paperAccounts,
	strategyFilter,
	onStrategyFilterChange,
	strategyFilterOptions,
	hasNettedPortfolioSignals,
	nettedPortfolioOnly,
	onNettedPortfolioOnlyChange,
	viewMode,
	onViewModeChange,
	auctionAnomalyOnly,
	onToggleAuctionAnomalyOnly,
	showMorningAuctionPill,
	anomalyCount,
	isHistoricalReadOnly,
	clockAsOfDate,
	liveQuotesActive,
	liveQuotesFetching,
	countsUnknown,
	hasSignals,
	activeStrategyCount,
	totalSignalsCount,
	pendingReviewCount,
	bookedCount,
	minefieldCount,
	vetoCount,
	canPreOpen,
	preOpenPending,
	onRunPreOpenCheck,
	dataLineageSummary,
	lineageScopeLabel,
	canOpenGenerationDiff = false,
	onOpenGenerationDiff,
	basketFormat,
	onBasketFormatChange,
	exportableBasketCount,
	orderSummary,
	orderIssues,
	feePercent,
	onFeeChange,
	batchSelectedCount,
	onDownloadBasketCsv,
	onCopyBasketClipboard,
}: SignalsHeaderProps) {
	return (
		<div className="shrink-0 border-b border-(--border-subtle) bg-(--surface-panel-base)">
			<header
				data-info-level="l1"
				data-info-unit="portfolio-signals-summary"
				className="flex min-h-[48px] flex-wrap items-center justify-between gap-2 px-4 py-2"
			>
				<div className="flex flex-wrap items-baseline gap-2.5">
					<h1 className="ditto-page-title font-semibold text-(--text-primary)">次日信号</h1>
					<div className="flex flex-wrap items-center gap-2 font-tabular text-xs text-(--text-secondary)">
						<span>
							待复核 <strong className="text-(--text-primary)">{pendingReviewCount ?? "—"}</strong>
						</span>
						<span aria-hidden="true" className="text-(--border-default)">
							·
						</span>
						<span>
							已录 <strong className="text-(--text-primary)">{bookedCount ?? "—"}</strong>
						</span>
						<span aria-hidden="true" className="text-(--border-default)">
							·
						</span>
						<span>
							否决{" "}
							<strong data-testid="signals-kpi-veto" className="text-(--text-primary)">
								{countsUnknown ? "—" : (vetoCount ?? "—")}
							</strong>
						</span>
						<span aria-hidden="true" className="text-(--border-default)">
							·
						</span>
						<span className="text-(--text-tertiary)">
							策略{" "}
							<strong data-testid="signals-kpi-active-strategies" className="text-(--text-secondary)">
								{countsUnknown ? "—" : activeStrategyCount}
							</strong>{" "}
							/ 信号{" "}
							<strong data-testid="signals-kpi-total" className="text-(--text-secondary)">
								{countsUnknown ? "—" : totalSignalsCount}
							</strong>{" "}
							/ 排雷{" "}
							<strong data-testid="signals-kpi-minefield" className="text-(--text-secondary)">
								{countsUnknown ? "—" : minefieldCount}
							</strong>
						</span>
					</div>
					<DataLineageCapsule
						summary={dataLineageSummary}
						scopeLabel={lineageScopeLabel}
						testId="signals-data-lineage-capsule"
					/>
					{liveQuotesActive && (
						<span
							data-testid="signals-live-reference-badge"
							className="rounded-(--radius-2) bg-(--status-ok-bg) px-1.5 py-0.5 text-xs font-medium text-(--status-ok-fg)"
						>
							盘中实时参考{liveQuotesFetching ? " · 刷新中" : ""}
						</span>
					)}
					{isHistoricalReadOnly && (
						<span
							data-testid="signals-historical-readonly-badge"
							className="rounded-(--radius-2) border border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) px-1.5 py-0.5 text-xs font-medium text-(--risk-medium-fg)"
						>
							历史快照只读（≤ {clockAsOfDate}）· 写操作已禁用
						</span>
					)}
				</div>

				<div className="flex flex-wrap items-center gap-2 text-xs">
					{(auctionAnomalyOnly || ((showMorningAuctionPill || anomalyCount > 0) && hasSignals)) && (
						<button
							type="button"
							aria-pressed={auctionAnomalyOnly}
							data-testid="signals-auction-anomaly-filter"
							onClick={onToggleAuctionAnomalyOnly}
							className={`inline-flex h-7 items-center gap-1 rounded-(--radius-3) border px-2 text-xs font-medium transition-colors ${
								auctionAnomalyOnly
									? "border-(--status-warn-fg) bg-(--status-warn-bg) text-(--status-warn-fg)"
									: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary) hover:text-(--text-primary)"
							}`}
						>
							<DittoIcon name="warning" size={12} />
							<span>竞价异动 ({anomalyCount})</span>
						</button>
					)}

					{onOpenGenerationDiff && (
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="signals-generation-diff-btn"
							disabled={!canOpenGenerationDiff}
							onClick={onOpenGenerationDiff}
						>
							<DittoIcon name="arrows-left-right" size={12} />
							<span>代际重算 Diff</span>
						</Button>
					)}

					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="signals-pre-open-check-btn"
						disabled={!canPreOpen || isHistoricalReadOnly || preOpenPending}
						title={isHistoricalReadOnly ? "历史快照只读模式下不可运行盘前实时预检" : undefined}
						onClick={onRunPreOpenCheck}
					>
						{preOpenPending ? "预检中…" : "盘前竞价与 5 档预检"}
					</Button>

					<SegmentedControl<SignalsViewMode>
						ariaLabel="次日信号视图模式"
						size="xs"
						value={viewMode}
						onValueChange={onViewModeChange}
						options={SIGNALS_MODE_OPTIONS}
					/>
				</div>
			</header>

			{/* Compact hairline filter & offline order-basket strip */}
			<div className="flex flex-wrap items-center justify-between gap-2 border-t border-(--border-subtle) bg-(--surface-canvas) px-4 py-1.5 text-xs">
				<div className="flex flex-wrap items-center gap-2">
					<div className="inline-flex items-center gap-1 text-(--text-tertiary)">
						<span>信号日</span>
						<DittoDateInput
							ariaLabel="信号日期"
							max={isHistoricalReadOnly && clockAsOfDate ? clockAsOfDate : undefined}
							value={signalDate}
							onChange={onSignalDateChange}
						/>
					</div>
					<select
						aria-label="对照 Manual 账户"
						value={effectiveManualId}
						onChange={(e) => onManualAccountChange(e.currentTarget.value)}
						className={SELECT_CLASS}
					>
						<option value="">选择 Manual 账户</option>
						{manualAccounts.map((acc) => (
							<option key={acc.account_id} value={acc.account_id}>
								Manual · {acc.account_name}
							</option>
						))}
					</select>
					<select
						aria-label="对照 Paper 账户"
						value={effectivePaperId}
						onChange={(e) => onPaperAccountChange(e.currentTarget.value)}
						className={SELECT_CLASS}
					>
						<option value="">Paper 账户（默认）</option>
						{paperAccounts.map((acc) => (
							<option key={acc.account_id} value={acc.account_id}>
								Paper · {acc.account_name}
							</option>
						))}
					</select>
					<select
						aria-label="筛选策略或策略组合"
						data-testid="signals-strategy-filter"
						value={strategyFilter}
						disabled={nettedPortfolioOnly}
						onChange={(e) => onStrategyFilterChange(e.currentTarget.value)}
						className={SELECT_CLASS}
					>
						<option value="">全部策略与组合</option>
						{strategyFilterOptions.map((opt) => (
							<option key={opt.id} value={opt.id}>
								{opt.isPortfolio ? `组合净头寸 · ${opt.name}` : `策略 · ${opt.name}`}
							</option>
						))}
					</select>
					{(nettedPortfolioOnly || hasNettedPortfolioSignals) && (
						<DittoCheckbox
							checked={nettedPortfolioOnly}
							onCheckedChange={onNettedPortfolioOnlyChange}
							label="仅看组合净头寸"
							testId="signals-netted-only-toggle"
						/>
					)}
				</div>

				{hasSignals && viewMode !== "verify" && (
					<div data-testid="signals-order-basket-bar" className="flex flex-wrap items-center gap-1.5">
						<span className="hidden font-medium text-(--text-secondary) md:inline">离线指令篮子导出</span>
						<span className="font-tabular text-(--text-tertiary)">
							已选 {batchSelectedCount} 条 · 可导出 {exportableBasketCount} 条
						</span>
						<label>
							预估费率{" "}
							<input
								type="number"
								aria-label="指令预估费率百分比"
								className={`${SELECT_CLASS} w-20`}
								min="0"
								max="100"
								step="0.0001"
								value={feePercent}
								onChange={(e) => onFeeChange(e.currentTarget.value)}
							/>
							%
						</label>
						<select
							aria-label="指令篮子终端格式"
							data-testid="signals-basket-format-select"
							value={basketFormat}
							onChange={(e) => onBasketFormatChange(e.currentTarget.value as OrderBasketFormat)}
							className={SELECT_CLASS}
						>
							{ORDER_BASKET_FORMAT_OPTIONS.map((opt) => (
								<option key={opt.id} value={opt.id}>
									{opt.label}
								</option>
							))}
						</select>
						<Button
							type="button"
							size="xs"
							variant="secondary"
							data-testid="signals-basket-export-csv-btn"
							disabled={exportableBasketCount === 0}
							onClick={onDownloadBasketCsv}
						>
							导出篮子 CSV
						</Button>
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="signals-basket-copy-btn"
							disabled={exportableBasketCount === 0}
							onClick={onCopyBasketClipboard}
						>
							复制指令篮子
						</Button>
						<div
							data-testid="signals-order-check"
							className="flex flex-wrap gap-x-3 basis-full text-sm text-(--text-primary)"
						>
							<span aria-live="polite">{orderSummary}</span>
							{orderIssues.length > 0 && (
								<details>
									<summary className="text-(--text-link) cursor-pointer">查看 {orderIssues.length} 项限制</summary>
									<ul className="max-h-32 overflow-auto py-1">
										{orderIssues.map((issue) => (
											<li key={issue}>{issue}</li>
										))}
									</ul>
								</details>
							)}
						</div>
					</div>
				)}
			</div>
		</div>
	);
}
