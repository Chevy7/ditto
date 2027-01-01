import { Link } from "@tanstack/react-router";
import { FormattedFigure, HairlineBand, HairlineBandCell } from "@/components/layout";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { formatSignedPct, pctDirectionClass, splitCurrencyParts } from "@/lib/format-market";
import type { TodayAccountPnlViewModel } from "../api/today-summary";
import type { TodaySignalQueue } from "../model/today-signal-queue";

export interface TodayHeroBandProps {
	readonly accountAction: "create" | "check" | null;
	readonly accountPnl: TodayAccountPnlViewModel | null;
	readonly activeClockDate?: string | null | undefined;
	readonly csi300ChangeRate: number | null;
	readonly onOpenQueue: () => void;
	readonly queue: TodaySignalQueue;
	readonly onRetry: () => void;
	readonly triggerCount: number | null;
	readonly liveQuotesActive: boolean;
	readonly liveQuotesFetching: boolean;
	readonly reconcileOpen: boolean;
	readonly onToggleReconcile: () => void;
}

function formatShortMmDd(isoDate: string): string {
	return isoDate.length >= 10 ? isoDate.slice(5, 10) : isoDate;
}

/**
 * V15 102px 4-Cell Hairline Primary Figure Band (`1.25fr 1.15fr 1fr 0.7fr`):
 * Cell 1: Date-attributed Holding P&L (`34px .ditto-figure` with `.num-currency` & `.num-decimal`)
 * Cell 2: Account Total Equity (`25px .ditto-figure-md`)
 * Cell 3: Portfolio Risk & Alert Summary (`25px .ditto-figure-md`)
 * Cell 4: Direct links to Pending Signals & Cash Reconciliation
 */
export function TodayHeroBand({
	accountPnl,
	accountAction,
	activeClockDate = null,
	csi300ChangeRate,
	onOpenQueue,
	queue,
	onRetry,
	triggerCount,
	liveQuotesActive,
	liveQuotesFetching,
	reconcileOpen,
	onToggleReconcile,
}: TodayHeroBandProps) {
	const vm = accountPnl;
	if (!vm) {
		const create = accountAction === "create";
		const check = accountAction === "check";
		return (
			<HairlineBand testId="today-hero-band" className="min-h-[102px] grid-cols-[1fr_auto] items-center">
				<HairlineBandCell>
					<h2 data-testid="today-uninitialized-account-copy" className="text-3xl font-semibold text-(--text-primary)">
						{queue.label}
					</h2>
					<p className="text-sm text-(--text-secondary)">
						{create
							? "录入起始资金和持仓后，才能计算购买力、盈亏与组合待办。"
							: check
								? "先核对实盘或模拟账户，再读取持仓、购买力与待办。"
								: "暂不计算盈亏与组合待办。"}
					</p>
				</HairlineBandCell>
				{(create || check) && (
					<HairlineBandCell className="justify-center">
						<Link
							to="/portfolio/accounts"
							search={{ tab: "manual", ...(create ? { onboarding: "1" as const } : {}) }}
							className="inline-flex min-h-8 items-center gap-2 rounded-(--radius-3) bg-(--action-primary-bg) px-3 text-sm font-medium text-(--action-primary-fg) focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-(--border-focus)"
						>
							{create ? "建立手工账户" : "核对账户"}
							<DittoIcon name="arrow-right" size={13} />
						</Link>
					</HairlineBandCell>
				)}
			</HairlineBand>
		);
	}
	const pnlReturnRate = vm.valuationComplete && vm.prevEquity > 0 ? vm.dailyHoldingPnlAfterFees / vm.prevEquity : null;
	const ledgerTab = vm.accountKind === "paper" ? ("paper" as const) : ("manual" as const);
	const heroPnlParts = splitCurrencyParts(vm.dailyHoldingPnlAfterFees, { signed: true, digits: 2 });
	const mmdd = formatShortMmDd(vm.asOf);
	const isSameDayAsClock = activeClockDate != null && activeClockDate !== "" && vm.asOf === activeClockDate;
	const pnlHeading = isSameDayAsClock ? `${mmdd} 收盘 · 今日持仓损益（费后）` : `${mmdd} 收盘 · 当日持仓损益（费后）`;

	return (
		<HairlineBand
			testId="today-hero-band"
			className="min-h-[102px] grid-cols-1 sm:grid-cols-2 xl:grid-cols-[1.5fr_1.1fr_0.95fr_0.75fr]"
		>
			{/* Cell 1: 34px Primary Holding PnL */}
			<HairlineBandCell
				label={
					<span className="inline-flex items-center gap-1.5">
						<span>{pnlHeading}</span>
						<span className="text-(--text-secondary)">· {vm.accountName}</span>
					</span>
				}
				meta={
					liveQuotesActive ? (
						<span
							data-testid="today-live-quotes-badge"
							className="shrink-0 whitespace-nowrap rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 text-sm font-medium text-(--brand-accent-stamp-fg)"
						>
							盘中实时参考 · 非PIT{liveQuotesFetching ? " · 刷新中" : ""}
						</span>
					) : undefined
				}
			>
				<div className="space-y-1">
					<div className="flex flex-wrap items-baseline gap-2.5">
						{vm.valuationComplete ? (
							<div
								data-testid="today-account-pnl-primary"
								className={`ditto-figure ${pctDirectionClass(vm.dailyHoldingPnlAfterFees)}`}
							>
								<span className="sr-only">{mmdd} 扣费后持仓损益</span>
								<span className="num-currency">¥</span>
								{heroPnlParts.sign}
								{heroPnlParts.integer}
								<span className="num-decimal">{heroPnlParts.decimal}</span>
								<span className="ml-1 font-sans text-sm font-normal tracking-normal text-(--text-tertiary)">元</span>
							</div>
						) : (
							<div data-testid="today-account-pnl-primary" className="ditto-figure text-(--text-warning)">
								待核
								<span className="ml-2 font-sans text-sm font-normal tracking-normal text-(--text-secondary)">
									缺 {vm.missingPriceInstruments.length} 只收盘价
								</span>
							</div>
						)}
						{pnlReturnRate !== null && (
							<span className={`font-tabular text-sm font-semibold ${pctDirectionClass(pnlReturnRate)}`}>
								{formatSignedPct(pnlReturnRate)}
							</span>
						)}
					</div>
					{liveQuotesActive && (
						<p className="text-xs text-(--text-tertiary)">含盘中参考价估算；收盘复盘按已结算收盘价计</p>
					)}
					<div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-sm text-(--text-tertiary)">
						<span>
							基准{" "}
							<span className={`font-tabular ${pctDirectionClass(csi300ChangeRate)}`}>
								{formatSignedPct(csi300ChangeRate)}
							</span>
						</span>
						<button
							type="button"
							data-testid="today-reconciliation-toggle"
							aria-expanded={reconcileOpen}
							onClick={onToggleReconcile}
							className="text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
						>
							{reconcileOpen ? "收起权益对账" : "展开损益与权益对账"}
						</button>
					</div>
				</div>
			</HairlineBandCell>

			{/* Cell 2: Account Total Equity */}
			<HairlineBandCell label={`账户总权益 · 估值日 ${vm.asOf}`}>
				<div className="space-y-1">
					<FormattedFigure
						value={vm.currEquity}
						currency="¥"
						decimals={2}
						size="md"
						className="text-(--text-primary)"
						testId="today-account-equity"
					/>
					<div className="flex flex-wrap items-center justify-between gap-2 text-sm text-(--text-tertiary)">
						<span className="font-tabular">
							较上日 {vm.equityChange >= 0 ? "+" : "−"}¥
							{Math.abs(vm.equityChange).toLocaleString("en-US", { maximumFractionDigits: 0 })}
						</span>
						<Link to="/system/settings" className="underline underline-offset-2 hover:text-(--text-primary)">
							偏好设置切换首页默认账户
						</Link>
					</div>
				</div>
			</HairlineBandCell>

			{/* Cell 3: Portfolio Risk & Alert Count */}
			<HairlineBandCell label="自选提醒">
				<div className="space-y-1">
					<div className="flex items-baseline gap-2">
						<span data-testid="today-alerts-count" className="ditto-figure-md text-(--text-primary)">
							{triggerCount ?? "—"}
						</span>
						<span className="text-sm text-(--text-tertiary)">只触发</span>
					</div>
					<p className="font-tabular text-sm text-(--text-tertiary)">
						{vm.valuationComplete ? "账户估值完整" : "账户估值待补齐"}
					</p>
				</div>
			</HairlineBandCell>

			{/* Cell 4: Direct Navigation Links */}
			<HairlineBandCell label="本账户组合待办" className="justify-center gap-1 text-right">
				{queue.search ? (
					<Link
						to="/portfolio/signals"
						data-testid="today-signal-badge"
						onClick={onOpenQueue}
						search={queue.search}
						className="text-sm font-medium text-(--text-link) hover:underline"
					>
						{queue.label}
						<DittoIcon name="arrow-right" size={12} />
					</Link>
				) : (
					<span className="break-words text-sm text-(--text-secondary)">
						{queue.label}{" "}
						{queue.retryable && (
							<button type="button" onClick={onRetry}>
								重读
							</button>
						)}
					</span>
				)}
				{queue.strategyAction && (
					<div className="flex flex-wrap justify-end gap-2 text-xs text-(--text-link) underline">
						<Link to="/research/strategies">{queue.strategyAction}</Link>
						<Link to="/system">查看用途截止</Link>
					</div>
				)}
				<Link
					to="/portfolio/accounts"
					search={{
						tab: ledgerTab,
						account_id: vm.accountId,
						session_id: undefined,
					}}
					className="inline-flex items-center justify-end gap-1 text-sm font-medium text-(--text-secondary) hover:text-(--text-primary) hover:underline"
				>
					<span>资金核对</span>
					<DittoIcon name="arrow-right" size={12} />
				</Link>
			</HairlineBandCell>
		</HairlineBand>
	);
}
