import { Popover as BasePopover } from "@base-ui/react/popover";
import { Link } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { type QueryClockPhase, selectClockStepAvailability, useQueryClockStore } from "@/features/shell";
import { useSystemDataHealth } from "@/features/system";

function formatUpdatedAtShanghai(tsMs: number): string | null {
	if (!Number.isFinite(tsMs) || tsMs <= 0) return null;
	try {
		return new Intl.DateTimeFormat("zh-CN", {
			timeZone: "Asia/Shanghai",
			month: "2-digit",
			day: "2-digit",
			hour: "2-digit",
			minute: "2-digit",
			second: "2-digit",
			hour12: false,
		}).format(new Date(tsMs));
	} catch {
		return new Date(tsMs).toISOString().slice(11, 19);
	}
}

function phaseLabel(phase: QueryClockPhase): string {
	return phase === "PRE_OPEN" ? "盘前 PRE_OPEN" : "盘后 POST_CLOSE";
}

function statusDotClass(
	status: "healthy" | "degraded" | "critical" | undefined,
	isHistorical: boolean,
	isHealthError: boolean,
): string {
	if (isHistorical) return "bg-(--color-risk-warning)";
	if (isHealthError || status === "critical") return "bg-(--color-risk-critical)";
	if (status === "degraded") return "bg-(--color-risk-warning)";
	return "bg-(--color-foreground-tertiary)";
}

export interface QueryClockPillWorkflowProps {
	readonly open: boolean;
	readonly onOpenChange: (open: boolean) => void;
}

export function QueryClockPillWorkflow({ open, onOpenChange }: QueryClockPillWorkflowProps) {
	const healthQuery = useSystemDataHealth();
	const mode = useQueryClockStore((state) => state.mode);
	const asOfDate = useQueryClockStore((state) => state.asOfDate);
	const phase = useQueryClockStore((state) => state.phase);
	const liveDate = useQueryClockStore((state) => state.liveDate);
	const livePhase = useQueryClockStore((state) => state.livePhase);
	const tradingCalendarDates = useQueryClockStore((state) => state.tradingCalendarDates);
	const tradingCalendarReady = useQueryClockStore((state) => state.tradingCalendarReady);
	const liveRefreshError = useQueryClockStore((state) => state.liveRefreshError);
	const enterHistorical = useQueryClockStore((state) => state.enterHistorical);
	const setPhase = useQueryClockStore((state) => state.setPhase);
	const stepTradingDay = useQueryClockStore((state) => state.stepTradingDay);
	const returnToLive = useQueryClockStore((state) => state.returnToLive);

	const stepAvailability = selectClockStepAvailability({
		mode,
		asOfDate,
		phase,
		liveDate,
		livePhase,
		tradingCalendarDates,
		tradingCalendarReady,
	});
	const isHistorical = mode === "historical" && asOfDate !== null;
	const isHealthError = healthQuery.isError;
	const hasRefreshError = !isHistorical && (isHealthError || liveRefreshError !== null);
	const lastGoodDate = liveDate ?? healthQuery.data?.current_clock.as_of_date ?? "";
	const activeDate = isHistorical ? asOfDate : lastGoodDate;
	const activePhase = isHistorical ? phase : livePhase;
	const [draftDate, setDraftDate] = useState(activeDate);

	useEffect(() => {
		if (activeDate) {
			setDraftDate(activeDate);
		}
	}, [activeDate]);

	const overallStatus = healthQuery.data?.overall_status;
	const waves = healthQuery.data?.waves ?? [];
	const lastCheckedLabel = formatUpdatedAtShanghai(healthQuery.dataUpdatedAt);
	const pillTitle = liveRefreshError
		? liveRefreshError.message
		: lastCheckedLabel
			? `上次核对时间：${lastCheckedLabel}`
			: "正在核对数据湖健康状态";
	const pillLabel = isHistorical
		? `历史 ${asOfDate} · ${phase === "PRE_OPEN" ? "盘前" : "盘后"}`
		: liveRefreshError
			? activeDate
				? `${activeDate} · 更新失败`
				: "时钟更新失败"
			: isHealthError
				? activeDate
					? `${activeDate} · 同步异常`
					: "时钟连接异常"
				: activeDate
					? `${activeDate} · ${activePhase === "PRE_OPEN" ? "盘前" : "盘后"}`
					: "时钟同步中";

	return (
		<BasePopover.Root open={open} onOpenChange={(nextOpen) => onOpenChange(nextOpen)}>
			<BasePopover.Trigger
				render={
					<button
						type="button"
						aria-expanded={open}
						aria-haspopup="dialog"
						title={pillTitle}
						data-testid="query-clock-pill"
						data-clock-mode={mode}
						className={`inline-flex h-8 items-center gap-2 rounded-md border px-2.5 font-data text-xs transition-colors ${
							isHistorical
								? "border-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg) text-(--color-foreground)"
								: hasRefreshError
									? "border-(--risk-critical-fg)/60 bg-(--risk-critical-bg) text-(--risk-critical-fg)"
									: "border-(--color-border) bg-(--color-surface-1) text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg) hover:text-(--color-foreground)"
						}`}
					/>
				}
			>
				<span
					aria-hidden="true"
					className={`inline-block size-2 rounded-full ${statusDotClass(overallStatus, isHistorical, hasRefreshError)}`}
				/>
				<span className="whitespace-nowrap">{pillLabel}</span>
			</BasePopover.Trigger>

			<BasePopover.Portal>
				<BasePopover.Positioner
					align="end"
					side="bottom"
					sideOffset={8}
					collisionPadding={12}
					className="z-(--z-popover)"
				>
					<BasePopover.Popup
						role="dialog"
						aria-label="QueryClock 时点与 4 波次健康"
						data-testid="query-clock-popover"
						className="w-80 max-w-[calc(100vw-24px)] rounded-(--radius-4) border border-(--color-border-strong) bg-(--color-surface-2) p-3 shadow-lg focus:outline-none"
					>
						<div className="flex items-center justify-between border-b border-(--color-border-subtle) pb-2">
							<div>
								<p className="text-xs font-semibold text-(--color-foreground)">QueryClock 时间边界</p>
								<p className="font-data text-xs text-(--color-foreground-tertiary)">
									{isHistorical
										? `历史视图 · ${asOfDate} ${phase}`
										: isHealthError
											? `最近已知边界 · ${activeDate || "未同步"}`
											: `实时边界 · ${activeDate || "—"} ${activePhase}`}
								</p>
							</div>
							<Link
								to="/system"
								onClick={() => onOpenChange(false)}
								data-testid="query-clock-system-link"
								className="text-xs font-medium text-(--brand-accent) hover:underline"
							>
								运维台 →
							</Link>
						</div>

						<div className="mt-2.5 space-y-2 border-b border-(--color-border-subtle) pb-3">
							<div className="flex items-center gap-2">
								<label htmlFor="query-clock-date" className="text-xs text-(--color-foreground-secondary)">
									历史日
								</label>
								<DittoDateInput
									id="query-clock-date"
									ariaLabel="历史日"
									testId="query-clock-date-input"
									value={draftDate}
									max={liveDate ?? undefined}
									onChange={(nextDate) => {
										if (nextDate) {
											enterHistorical(nextDate, activePhase);
											const clamped = useQueryClockStore.getState().asOfDate;
											setDraftDate(clamped ?? nextDate);
										} else {
											setDraftDate("");
										}
									}}
									className="min-w-0 flex-1"
								/>
							</div>

							<div className="flex items-center justify-between gap-2">
								<div className="inline-flex overflow-hidden rounded border border-(--color-border)">
									{(["PRE_OPEN", "POST_CLOSE"] as const).map((option) => (
										<button
											key={option}
											type="button"
											aria-pressed={activePhase === option}
											data-testid={`query-clock-phase-${option}`}
											onClick={() => setPhase(option)}
											className={`px-2 py-1 text-xs ${
												activePhase === option
													? "bg-(--interaction-selected-bg) font-medium text-(--color-foreground)"
													: "bg-(--color-surface-1) text-(--color-foreground-secondary)"
											}`}
										>
											{option === "PRE_OPEN" ? "盘前" : "盘后"}
										</button>
									))}
								</div>

								<div className="inline-flex items-center gap-1">
									<button
										type="button"
										aria-label="退后一个交易日"
										data-testid="query-clock-step-prev"
										disabled={!stepAvailability.canStepPrev}
										title={stepAvailability.prevDisabledReason ?? "退后一个开市交易日"}
										onClick={() => stepTradingDay(-1)}
										className="rounded border border-(--color-border) bg-(--color-surface-1) px-2 py-1 font-data text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg) disabled:cursor-not-allowed disabled:opacity-45"
									>
										[ -1日
									</button>
									<button
										type="button"
										aria-label="前进一个交易日"
										data-testid="query-clock-step-next"
										disabled={!stepAvailability.canStepNext}
										title={stepAvailability.nextDisabledReason ?? "前进一个开市交易日"}
										onClick={() => stepTradingDay(1)}
										className="rounded border border-(--color-border) bg-(--color-surface-1) px-2 py-1 font-data text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg) disabled:cursor-not-allowed disabled:opacity-45"
									>
										+1日 ]
									</button>
								</div>
							</div>

							{!tradingCalendarReady && (
								<p
									data-testid="query-clock-calendar-unready-reason"
									className="text-xs text-(--color-foreground-tertiary)"
								>
									{stepAvailability.prevDisabledReason}
								</p>
							)}
							{tradingCalendarReady && !stepAvailability.canStepPrev && stepAvailability.prevDisabledReason && (
								<p
									data-testid="query-clock-calendar-boundary-reason"
									className="text-xs text-(--color-foreground-tertiary)"
								>
									{stepAvailability.prevDisabledReason}
								</p>
							)}
							{liveRefreshError && !isHistorical && (
								<div
									role="alert"
									data-testid="query-clock-refresh-error"
									className="space-y-1.5 rounded border border-(--risk-critical-fg)/50 bg-(--risk-critical-bg) p-2 text-xs text-(--risk-critical-fg)"
								>
									<p>{liveRefreshError.message}</p>
									<button
										type="button"
										data-testid="query-clock-refresh-retry"
										onClick={() => {
											void healthQuery.refetch();
										}}
										className="rounded border border-(--risk-critical-fg)/50 bg-(--color-surface-1) px-2 py-1 text-xs font-medium text-(--color-foreground) hover:bg-(--color-surface-2)"
									>
										重试刷新
									</button>
								</div>
							)}

							{isHistorical && (
								<button
									type="button"
									data-testid="query-clock-return-live"
									onClick={() => {
										returnToLive();
										onOpenChange(false);
									}}
									className="w-full rounded border border-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg) px-2.5 py-1.5 text-xs font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
								>
									一键返回今日实时
								</button>
							)}
						</div>

						<div className="mt-2.5">
							<div className="mb-1.5 flex items-center justify-between text-xs text-(--color-foreground-tertiary)">
								<span>4 波次数据湖水位</span>
								<span className="font-data">{overallStatus ?? (isHealthError ? "连接异常" : "同步中")}</span>
							</div>
							{lastCheckedLabel && (
								<p
									data-testid="query-clock-last-checked"
									className="mb-1.5 font-data text-xs text-(--color-foreground-tertiary)"
								>
									上次核对时间：{lastCheckedLabel}
								</p>
							)}
							{isHealthError ? (
								<div
									role="alert"
									data-testid="query-clock-health-error"
									className="space-y-2 rounded border border-(--risk-critical-fg)/50 bg-(--risk-critical-bg) p-2 text-xs text-(--risk-critical-fg)"
								>
									<p>健康接口请求失败，无法刷新实时交易日边界（最近已知：{lastGoodDate || "暂无"}）。</p>
									<button
										type="button"
										data-testid="query-clock-health-retry"
										disabled={healthQuery.isFetching}
										onClick={() => {
											void healthQuery.refetch();
										}}
										className="rounded border border-(--risk-critical-fg)/50 bg-(--color-surface-1) px-2 py-1 text-xs font-medium text-(--color-foreground) hover:bg-(--color-surface-2) disabled:opacity-50"
									>
										{healthQuery.isFetching ? "重试中…" : "重新同步时钟"}
									</button>
								</div>
							) : waves.length === 0 ? (
								<p className="text-xs text-(--color-foreground-tertiary)">暂无波次状态回报</p>
							) : (
								<ul className="space-y-1">
									{waves.map((wave) => (
										<li
											key={wave.wave}
											className="flex items-center justify-between rounded border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 text-xs"
										>
											<span className="truncate text-(--color-foreground-secondary)">
												{wave.label} ({wave.schedule_time_shanghai})
											</span>
											<span className="shrink-0 font-data text-(--color-foreground)">
												{wave.ready_datasets}/{wave.total_datasets}
											</span>
										</li>
									))}
								</ul>
							)}
						</div>
					</BasePopover.Popup>
				</BasePopover.Positioner>
			</BasePopover.Portal>
		</BasePopover.Root>
	);
}

export function QueryClockTimeTravelBanner() {
	const mode = useQueryClockStore((state) => state.mode);
	const asOfDate = useQueryClockStore((state) => state.asOfDate);
	const phase = useQueryClockStore((state) => state.phase);
	const liveDate = useQueryClockStore((state) => state.liveDate);
	const livePhase = useQueryClockStore((state) => state.livePhase);
	const tradingCalendarDates = useQueryClockStore((state) => state.tradingCalendarDates);
	const tradingCalendarReady = useQueryClockStore((state) => state.tradingCalendarReady);
	const stepTradingDay = useQueryClockStore((state) => state.stepTradingDay);
	const returnToLive = useQueryClockStore((state) => state.returnToLive);

	if (mode !== "historical" || !asOfDate) return null;

	const stepAvailability = selectClockStepAvailability({
		mode,
		asOfDate,
		phase,
		liveDate,
		livePhase,
		tradingCalendarDates,
		tradingCalendarReady,
	});

	return (
		<div
			role="status"
			aria-live="polite"
			data-testid="query-clock-time-travel-banner"
			className="flex flex-wrap items-center justify-between gap-2 border-t-2 border-t-(--temporal-historical-rule) border-b border-b-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg) px-4 py-1.5 text-xs text-(--color-foreground)"
		>
			<div className="flex items-center gap-2 font-data font-medium">
				<DittoIcon name="clock-history" size={14} className="shrink-0 text-(--status-warn-fg)" />
				<span>
					历史视界：{asOfDate} {phaseLabel(phase)} · 账本只读 · 严禁剧透未来
				</span>
			</div>
			<div className="flex items-center gap-1.5">
				<button
					type="button"
					disabled={!stepAvailability.canStepPrev}
					title={stepAvailability.prevDisabledReason ?? "退后一个开市交易日"}
					onClick={() => stepTradingDay(-1)}
					className="rounded border border-(--color-border) bg-(--color-surface-1) px-2 py-0.5 font-data text-xs text-(--color-foreground) hover:bg-(--color-surface-2) disabled:cursor-not-allowed disabled:opacity-45"
				>
					[ 上一日
				</button>
				<button
					type="button"
					disabled={!stepAvailability.canStepNext}
					title={stepAvailability.nextDisabledReason ?? "前进一个开市交易日"}
					onClick={() => stepTradingDay(1)}
					className="rounded border border-(--color-border) bg-(--color-surface-1) px-2 py-0.5 font-data text-xs text-(--color-foreground) hover:bg-(--color-surface-2) disabled:cursor-not-allowed disabled:opacity-45"
				>
					下一日 ]
				</button>
				<button
					type="button"
					data-testid="query-clock-banner-return-live"
					onClick={returnToLive}
					className="rounded border border-(--feedback-banner-warning-border) bg-(--color-surface-1) px-2.5 py-0.5 text-xs font-semibold text-(--color-foreground) hover:bg-(--color-surface-2)"
				>
					一键返回今日
				</button>
			</div>
		</div>
	);
}
