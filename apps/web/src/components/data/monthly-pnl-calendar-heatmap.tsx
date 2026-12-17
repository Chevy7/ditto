import { useId, useMemo } from "react";

export interface CalendarDayItem {
	readonly tradeDate: string;
	readonly realizedPnl: number;
	readonly totalPnl: number;
	readonly fillCount: number;
	readonly structureTagCount: number;
	readonly disciplineViolationCount: number;
	readonly planCount: number;
	readonly hasReviewNote: boolean;
	readonly tags: readonly string[];
}

export interface MonthlyPnlCalendarHeatmapProps {
	readonly year: number;
	readonly month: number;
	readonly days: readonly CalendarDayItem[];
	readonly selectedDate?: string | null | undefined;
	readonly onSelectDate?: ((tradeDate: string) => void) | undefined;
	readonly onChangeMonth?: ((year: number, month: number) => void) | undefined;
	readonly testId?: string | undefined;
}

const WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"] as const;

function formatSignedMoney(amount: number): string {
	const sign = amount > 0 ? "+" : amount < 0 ? "−" : "";
	const abs = Math.abs(amount);
	if (abs >= 10_000) {
		return `${sign}${(abs / 10_000).toFixed(2)}万`;
	}
	return `${sign}${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(abs)}`;
}

function isoDateFor(year: number, month: number, day: number): string {
	return `${String(year).padStart(4, "0")}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

/**
 * Natural-day monthly PnL & PA/ICT discipline calendar heatmap.
 * Uses Market colors ONLY for PnL (with explicit +/- signs) + dual-coded discipline badges.
 */
export function MonthlyPnlCalendarHeatmap({
	year,
	month,
	days,
	selectedDate = null,
	onSelectDate,
	onChangeMonth,
	testId = "monthly-pnl-calendar",
}: MonthlyPnlCalendarHeatmapProps) {
	const headingId = useId();

	const dayMap = useMemo(() => {
		const map = new Map<string, CalendarDayItem>();
		for (const item of days) {
			map.set(item.tradeDate, item);
		}
		return map;
	}, [days]);

	const { leadingBlanks, daysInMonth, totalMonthPnl, violationDays, activeDays } = useMemo(() => {
		const first = new Date(Date.UTC(year, month - 1, 1));
		// Convert Sunday=0..Saturday=6 into Monday=0..Sunday=6
		const blanks = (first.getUTCDay() + 6) % 7;
		const count = new Date(Date.UTC(year, month, 0)).getUTCDate();
		let pnl = 0;
		let violations = 0;
		let active = 0;
		for (const d of days) {
			pnl += d.totalPnl;
			if (d.disciplineViolationCount > 0) violations += 1;
			if (d.fillCount > 0 || d.planCount > 0 || d.hasReviewNote) active += 1;
		}
		return {
			leadingBlanks: blanks,
			daysInMonth: count,
			totalMonthPnl: pnl,
			violationDays: violations,
			activeDays: active,
		};
	}, [days, month, year]);

	const handlePrevMonth = () => {
		if (!onChangeMonth) return;
		if (month === 1) onChangeMonth(year - 1, 12);
		else onChangeMonth(year, month - 1);
	};

	const handleNextMonth = () => {
		if (!onChangeMonth) return;
		if (month === 12) onChangeMonth(year + 1, 1);
		else onChangeMonth(year, month + 1);
	};

	return (
		<section
			aria-labelledby={headingId}
			data-testid={testId}
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
		>
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
				<div className="flex items-center gap-2">
					<h3 id={headingId} className="text-sm font-semibold text-(--color-foreground)">
						月度盈亏与纪律日历
					</h3>
					<span className="font-data text-xs text-(--color-foreground-secondary)">
						{year} 年 {String(month).padStart(2, "0")} 月
					</span>
				</div>
				<div className="flex flex-wrap items-center gap-3 text-xs">
					<span className="text-(--color-foreground-secondary)">
						月度损益{" "}
						<strong
							className={`font-data tabular-nums ${
								totalMonthPnl > 0
									? "text-(--market-up-fg)"
									: totalMonthPnl < 0
										? "text-(--market-down-fg)"
										: "text-(--color-foreground)"
							}`}
						>
							{formatSignedMoney(totalMonthPnl)} 元
						</strong>
					</span>
					<span className="text-(--color-foreground-secondary)">活跃 {activeDays} 日</span>
					{violationDays > 0 && (
						<span className="rounded-(--radius-sm) bg-(--risk-medium-bg) px-1.5 py-0.5 text-(--risk-medium-fg)">
							违纪 {violationDays} 日
						</span>
					)}
					{onChangeMonth && (
						<div className="inline-flex overflow-hidden rounded-(--radius-sm) border border-(--color-border-subtle)">
							<button
								type="button"
								aria-label="上个月"
								onClick={handlePrevMonth}
								className="inline-flex min-h-6 min-w-6 items-center justify-center px-2 py-1 text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
							>
								‹
							</button>
							<button
								type="button"
								aria-label="下个月"
								onClick={handleNextMonth}
								className="inline-flex min-h-6 min-w-6 items-center justify-center border-l border-(--color-border-subtle) px-2 py-1 text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
							>
								›
							</button>
						</div>
					)}
				</div>
			</div>

			<div className="mt-2 grid grid-cols-7 gap-1 text-center text-xs text-(--color-foreground-secondary)">
				{WEEKDAYS.map((dayName) => (
					<div key={dayName} className="py-1 font-medium">
						{dayName}
					</div>
				))}
			</div>

			<div className="grid grid-cols-7 gap-1">
				{Array.from({ length: leadingBlanks }, (_, i) => `${year}-${month}-lead-${i + 1}`).map((blankKey) => (
					<div key={blankKey} className="h-16 rounded-(--radius-sm) bg-(--color-surface-strip)/40" aria-hidden="true" />
				))}
				{Array.from({ length: daysInMonth }, (_, idx) => {
					const dayNum = idx + 1;
					const iso = isoDateFor(year, month, dayNum);
					const cell = dayMap.get(iso);
					const isSelected = selectedDate === iso;
					const hasActivity = Boolean(
						cell && (cell.fillCount > 0 || cell.planCount > 0 || cell.hasReviewNote || cell.totalPnl !== 0),
					);
					const pnl = cell?.totalPnl ?? 0;

					const bgClass =
						pnl > 0
							? "bg-(--market-up-stamp-bg) border-(--market-up-fg)/30"
							: pnl < 0
								? "bg-(--market-down-stamp-bg) border-(--market-down-fg)/30"
								: "bg-(--color-surface-strip)/60 border-(--color-border-subtle)";

					return (
						<button
							key={iso}
							type="button"
							data-testid={`${testId}-day-${iso}`}
							aria-pressed={isSelected}
							aria-label={`${iso}${cell ? ` 损益 ${formatSignedMoney(cell.totalPnl)} 元 成交 ${cell.fillCount} 笔` : " 无记录"}`}
							onClick={() => onSelectDate?.(iso)}
							className={`flex h-16 flex-col justify-between rounded-(--radius-sm) border p-1.5 text-left transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${bgClass} ${
								isSelected ? "ring-2 ring-(--border-focus)" : "hover:border-(--brand-accent)"
							}`}
						>
							<div className="flex items-center justify-between gap-1">
								<span className="font-data text-xs tabular-nums text-(--color-foreground)">{dayNum}</span>
								<div className="flex items-center gap-0.5">
									{cell && cell.structureTagCount > 0 && (
										<span
											title={`结构标签 ${cell.structureTagCount} 个`}
											className="rounded-xs bg-(--color-surface-1) px-1 font-data text-xs text-(--color-accent)"
										>
											S{cell.structureTagCount}
										</span>
									)}
									{cell && cell.disciplineViolationCount > 0 && (
										<span
											title={`违纪标记 ${cell.disciplineViolationCount} 个`}
											className="rounded-xs bg-(--risk-critical-bg) px-1 font-data text-xs text-(--risk-critical-fg)"
										>
											!{cell.disciplineViolationCount}
										</span>
									)}
								</div>
							</div>

							{hasActivity && cell ? (
								<div className="space-y-0.5">
									<div
										className={`truncate font-data text-xs font-medium tabular-nums ${
											pnl > 0
												? "text-(--market-up-fg)"
												: pnl < 0
													? "text-(--market-down-fg)"
													: "text-(--color-foreground-secondary)"
										}`}
									>
										{pnl !== 0 ? formatSignedMoney(pnl) : "0"}
									</div>
									<div className="flex items-center justify-between text-xs text-(--color-foreground-secondary)">
										<span>
											{cell.fillCount > 0 ? `${cell.fillCount}笔` : cell.planCount > 0 ? `${cell.planCount}划` : ""}
										</span>
										{cell.hasReviewNote && <span title="含复盘笔记">记</span>}
									</div>
								</div>
							) : (
								<span className="text-xs text-(--color-foreground-secondary)/60">—</span>
							)}
						</button>
					);
				})}
			</div>
		</section>
	);
}
