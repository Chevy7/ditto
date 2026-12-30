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
	readonly through?: string | null;
	readonly selectedDate?: string | null | undefined;
	readonly onSelectDate?: ((tradeDate: string) => void) | undefined;
	readonly onChangeMonth?: ((year: number, month: number) => void) | undefined;
	readonly testId?: string | undefined;
}

const TRADING_WEEK_COLUMNS = ["周一", "周二", "周三", "周四", "周五", "周小计"] as const;

type HeatmapStep = "n3" | "n2" | "n1" | "0" | "p1" | "p2" | "p3";

const HEATMAP_STEP_CLASSES: Readonly<
	Record<HeatmapStep, { readonly cell: string; readonly fg: string; readonly mutedFg: string }>
> = {
	p3: {
		cell: "bg-(--hm-p3) border-(--hm-p3) text-(--hm-p3-fg)",
		fg: "text-(--hm-p3-fg)",
		mutedFg: "text-(--hm-p3-fg)",
	},
	p2: {
		cell: "bg-(--hm-p2) border-(--hm-p2) text-(--hm-p2-fg)",
		fg: "text-(--hm-p2-fg)",
		mutedFg: "text-(--hm-p2-fg)",
	},
	p1: {
		cell: "bg-(--hm-p1) border-(--market-up-fg)/25 text-(--hm-p1-fg)",
		fg: "text-(--hm-p1-fg)",
		mutedFg: "text-(--hm-p1-fg)",
	},
	"0": {
		cell: "bg-(--hm-0) border-(--border-subtle) text-(--hm-0-fg)",
		fg: "text-(--hm-0-fg)",
		mutedFg: "text-(--text-tertiary)",
	},
	n1: {
		cell: "bg-(--hm-n1) border-(--market-down-fg)/25 text-(--hm-n1-fg)",
		fg: "text-(--hm-n1-fg)",
		mutedFg: "text-(--hm-n1-fg)",
	},
	n2: {
		cell: "bg-(--hm-n2) border-(--hm-n2) text-(--hm-n2-fg)",
		fg: "text-(--hm-n2-fg)",
		mutedFg: "text-(--hm-n2-fg)",
	},
	n3: {
		cell: "bg-(--hm-n3) border-(--hm-n3) text-(--hm-n3-fg)",
		fg: "text-(--hm-n3-fg)",
		mutedFg: "text-(--hm-n3-fg)",
	},
};

function resolveHeatmapStep(pnl: number, maxAbsPnl: number): HeatmapStep {
	if (pnl === 0 || !Number.isFinite(pnl)) return "0";
	const ratio = maxAbsPnl > 0 ? Math.abs(pnl) / maxAbsPnl : 1;
	if (pnl > 0) {
		if (ratio >= 0.7) return "p3";
		if (ratio >= 0.35) return "p2";
		return "p1";
	}
	if (ratio >= 0.7) return "n3";
	if (ratio >= 0.35) return "n2";
	return "n1";
}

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

interface TradingWeekRow {
	readonly weekIndex: number;
	readonly weekdays: readonly {
		readonly weekdayKey: string;
		readonly dayNum: number | null;
		readonly iso: string | null;
	}[];
	readonly weeklyPnl: number;
	readonly weeklyFills: number;
	readonly hasActivity: boolean;
}

const WEEKDAY_KEYS = ["mon", "tue", "wed", "thu", "fri"] as const;

function emptyWeekSlots(): { readonly weekdayKey: string; dayNum: number | null; iso: string | null }[] {
	return WEEKDAY_KEYS.map((weekdayKey) => ({ weekdayKey, dayNum: null, iso: null }));
}

/**
 * Trading-week (Mon–Fri + Weekly Subtotal) monthly PnL & PA/ICT discipline calendar heatmap.
 * Uses V15 7-step `--hm-n3..p3` paired tokens (auto-flips with CN/Intl & Mist/Carbon) + explicit +/- signs.
 */
export function MonthlyPnlCalendarHeatmap({
	year,
	month,
	days,
	through,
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

	const { weekRows, maxAbsPnl, totalMonthPnl, violationDays, activeDays } = useMemo(() => {
		const count = new Date(Date.UTC(year, month, 0)).getUTCDate();
		let pnl = 0;
		let violations = 0;
		let active = 0;
		let peakAbs = 0;
		for (const d of days) {
			pnl += d.totalPnl;
			peakAbs = Math.max(peakAbs, Math.abs(d.totalPnl));
			if (d.disciplineViolationCount > 0) violations += 1;
			if (d.fillCount > 0 || d.planCount > 0 || d.hasReviewNote) active += 1;
		}

		const rows: TradingWeekRow[] = [];
		let currentWeek = emptyWeekSlots();
		let weekPnl = 0;
		let weekFills = 0;
		let weekHasActivity = false;
		let weekHasAnyDay = false;

		for (let dayNum = 1; dayNum <= count; dayNum += 1) {
			const dow = (new Date(Date.UTC(year, month - 1, dayNum)).getUTCDay() + 6) % 7; // 0=Mon..6=Sun
			const iso = isoDateFor(year, month, dayNum);
			const cell = dayMap.get(iso);
			if (dow === 0 && weekHasAnyDay) {
				rows.push({
					weekIndex: rows.length + 1,
					weekdays: currentWeek,
					weeklyPnl: weekPnl,
					weeklyFills: weekFills,
					hasActivity: weekHasActivity,
				});
				currentWeek = emptyWeekSlots();
				weekPnl = 0;
				weekFills = 0;
				weekHasActivity = false;
				weekHasAnyDay = false;
			}
			if (dow < 5) {
				const slot = currentWeek[dow];
				if (slot) {
					slot.dayNum = dayNum;
					slot.iso = iso;
				}
				weekHasAnyDay = true;
			}
			if (cell) {
				weekPnl += cell.totalPnl;
				weekFills += cell.fillCount;
				if (cell.fillCount > 0 || cell.planCount > 0 || cell.hasReviewNote || cell.totalPnl !== 0) {
					weekHasActivity = true;
				}
			}
		}
		if (weekHasAnyDay) {
			rows.push({
				weekIndex: rows.length + 1,
				weekdays: currentWeek,
				weeklyPnl: weekPnl,
				weeklyFills: weekFills,
				hasActivity: weekHasActivity,
			});
		}

		return {
			weekRows: rows,
			maxAbsPnl: peakAbs,
			totalMonthPnl: pnl,
			violationDays: violations,
			activeDays: active,
		};
	}, [dayMap, days, month, year]);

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
			className="hairline-band rounded-(--radius-card) border border-(--border-subtle) p-3"
		>
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2">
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
								disabled={!!through && isoDateFor(year, month, 1).slice(0, 7) >= through.slice(0, 7)}
								onClick={handleNextMonth}
								className="inline-flex min-h-6 min-w-6 items-center justify-center border-l border-(--color-border-subtle) px-2 py-1 text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
							>
								›
							</button>
						</div>
					)}
				</div>
			</div>

			<div className="mt-2 grid grid-cols-6 gap-1 text-center text-xs text-(--color-foreground-secondary)">
				{TRADING_WEEK_COLUMNS.map((colName) => (
					<div key={colName} className="py-1 font-medium">
						{colName}
					</div>
				))}
			</div>

			<div className="space-y-1">
				{weekRows.map((row) => (
					<div key={`w-${year}-${month}-${row.weekIndex}`} className="grid grid-cols-6 gap-1">
						{row.weekdays.map((slot) => {
							if (slot.dayNum === null || slot.iso === null) {
								return (
									<div
										key={`blank-${row.weekIndex}-${slot.weekdayKey}`}
										className="h-16 rounded-(--radius-sm) bg-(--color-surface-strip)/40"
										aria-hidden="true"
									/>
								);
							}
							const { dayNum, iso } = slot;
							const beyond = !!through && iso > through;
							const cell = dayMap.get(iso);
							const isSelected = selectedDate === iso;
							const hasActivity = Boolean(
								cell && (cell.fillCount > 0 || cell.planCount > 0 || cell.hasReviewNote || cell.totalPnl !== 0),
							);
							const pnl = cell?.totalPnl ?? 0;
							const step = hasActivity ? resolveHeatmapStep(pnl, maxAbsPnl) : "0";
							const palette = HEATMAP_STEP_CLASSES[step];

							return (
								<button
									key={iso}
									type="button"
									data-testid={`${testId}-day-${iso}`}
									data-hm-step={step}
									aria-pressed={isSelected}
									disabled={beyond}
									aria-label={`${iso}${beyond ? " 超出复盘截止日" : cell ? ` 损益 ${formatSignedMoney(cell.totalPnl)} 元 成交 ${cell.fillCount} 笔` : " 无记录"}`}
									onClick={() => onSelectDate?.(iso)}
									className={`flex h-16 flex-col justify-between rounded-(--radius-sm) border p-1.5 text-left transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
										hasActivity
											? palette.cell
											: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary)"
									} ${isSelected ? "ring-2 ring-(--border-focus)" : "hover:border-(--brand-accent)"}`}
								>
									<div className="flex items-center justify-between gap-1">
										<span
											className={`font-data text-xs tabular-nums ${hasActivity ? palette.fg : "text-(--text-primary)"}`}
										>
											{dayNum}
										</span>
										<div className="flex items-center gap-0.5">
											{cell && cell.structureTagCount > 0 && (
												<span
													title={`结构标签 ${cell.structureTagCount} 个`}
													className="rounded-xs bg-(--surface-panel-base) px-1 font-data text-xs text-(--brand-accent)"
												>
													S{cell.structureTagCount}
												</span>
											)}
											{cell && cell.disciplineViolationCount > 0 && (
												<span
													title={`违纪标记 ${cell.disciplineViolationCount} 个`}
													className="rounded-xs bg-(--surface-panel-base) px-1 font-data text-xs font-medium text-(--risk-critical-fg)"
												>
													!{cell.disciplineViolationCount}
												</span>
											)}
										</div>
									</div>

									{hasActivity && cell ? (
										<div className="space-y-0.5">
											<div className={`truncate font-data text-xs font-medium tabular-nums ${palette.fg}`}>
												{pnl !== 0 ? formatSignedMoney(pnl) : "0"}
											</div>
											<div className={`flex items-center justify-between text-xs ${palette.mutedFg}`}>
												<span>
													{cell.fillCount > 0 ? `${cell.fillCount}笔` : cell.planCount > 0 ? `${cell.planCount}划` : ""}
												</span>
												{cell.hasReviewNote && <span title="含复盘笔记">记</span>}
											</div>
										</div>
									) : (
										<span className="text-xs text-(--text-tertiary)">—</span>
									)}
								</button>
							);
						})}

						{/* Column 6: Weekly Subtotal */}
						<div
							data-testid={`${testId}-week-${row.weekIndex}`}
							className="flex h-16 flex-col justify-between rounded-(--radius-sm) border border-(--border-subtle) bg-(--surface-strip) p-1.5 text-right"
						>
							<span className="text-xs text-(--text-tertiary)">W{row.weekIndex}</span>
							{row.hasActivity ? (
								<div>
									<div
										className={`truncate font-data text-xs font-semibold tabular-nums ${
											row.weeklyPnl > 0
												? "text-(--market-up-fg)"
												: row.weeklyPnl < 0
													? "text-(--market-down-fg)"
													: "text-(--text-secondary)"
										}`}
									>
										{row.weeklyPnl !== 0 ? formatSignedMoney(row.weeklyPnl) : "0"}
									</div>
									<div className="font-data text-xs text-(--text-tertiary)">{row.weeklyFills}笔</div>
								</div>
							) : (
								<span className="font-data text-xs text-(--text-tertiary)">—</span>
							)}
						</div>
					</div>
				))}
			</div>
		</section>
	);
}
