import { Link } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { type QueryClockPhase, useQueryClockStore } from "@/features/shell";
import { useSystemDataHealth } from "@/features/system";

function phaseLabel(phase: QueryClockPhase): string {
	return phase === "PRE_OPEN" ? "盘前 PRE_OPEN" : "盘后 POST_CLOSE";
}

function statusDotClass(status: "healthy" | "degraded" | "critical" | undefined, isHistorical: boolean): string {
	if (isHistorical) return "bg-(--color-risk-warning)";
	if (status === "critical") return "bg-(--color-risk-critical)";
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
	const enterHistorical = useQueryClockStore((state) => state.enterHistorical);
	const setPhase = useQueryClockStore((state) => state.setPhase);
	const stepTradingDay = useQueryClockStore((state) => state.stepTradingDay);
	const returnToLive = useQueryClockStore((state) => state.returnToLive);

	const containerRef = useRef<HTMLDivElement | null>(null);
	const isHistorical = mode === "historical" && asOfDate !== null;
	const activeDate = isHistorical ? asOfDate : (liveDate ?? healthQuery.data?.current_clock.as_of_date ?? "");
	const activePhase = isHistorical ? phase : livePhase;
	const [draftDate, setDraftDate] = useState(activeDate);

	useEffect(() => {
		if (activeDate) {
			setDraftDate(activeDate);
		}
	}, [activeDate]);

	useEffect(() => {
		if (!open) return;
		const onMouseDown = (event: MouseEvent) => {
			if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
				onOpenChange(false);
			}
		};
		const onKeyDown = (event: KeyboardEvent) => {
			if (event.key === "Escape") {
				onOpenChange(false);
			}
		};
		document.addEventListener("mousedown", onMouseDown);
		document.addEventListener("keydown", onKeyDown);
		return () => {
			document.removeEventListener("mousedown", onMouseDown);
			document.removeEventListener("keydown", onKeyDown);
		};
	}, [open, onOpenChange]);

	const overallStatus = healthQuery.data?.overall_status;
	const waves = healthQuery.data?.waves ?? [];

	return (
		<div ref={containerRef} className="relative">
			<button
				type="button"
				aria-expanded={open}
				aria-haspopup="dialog"
				data-testid="query-clock-pill"
				data-clock-mode={mode}
				onClick={() => onOpenChange(!open)}
				className={`inline-flex h-8 items-center gap-2 rounded-md border px-2.5 font-data text-xs transition-colors ${
					isHistorical
						? "border-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg) text-(--color-foreground)"
						: "border-(--color-border) bg-(--color-surface-1) text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg) hover:text-(--color-foreground)"
				}`}
			>
				<span
					aria-hidden="true"
					className={`inline-block size-2 rounded-full ${statusDotClass(overallStatus, isHistorical)}`}
				/>
				<span className="whitespace-nowrap">
					{isHistorical
						? `历史 ${asOfDate} · ${phase === "PRE_OPEN" ? "盘前" : "盘后"}`
						: activeDate
							? `${activeDate} · ${activePhase === "PRE_OPEN" ? "盘前" : "盘后"}`
							: "时钟同步中"}
				</span>
			</button>

			{open && (
				<div
					role="dialog"
					aria-label="QueryClock 时点与 4 波次健康"
					data-testid="query-clock-popover"
					className="absolute right-0 z-40 mt-2 w-80 rounded-lg border border-(--color-border-strong) bg-(--color-surface-2) p-3"
				>
					<div className="flex items-center justify-between border-b border-(--color-border-subtle) pb-2">
						<div>
							<p className="text-xs font-semibold text-(--color-foreground)">QueryClock 时间边界</p>
							<p className="font-data text-xs text-(--color-foreground-tertiary)">
								{isHistorical ? `历史视图 · ${asOfDate} ${phase}` : `实时边界 · ${activeDate || "—"} ${activePhase}`}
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
							<input
								id="query-clock-date"
								type="date"
								data-testid="query-clock-date-input"
								value={draftDate}
								max={liveDate ?? undefined}
								onChange={(event) => {
									const nextDate = event.target.value;
									if (nextDate) {
										enterHistorical(nextDate, activePhase);
										const clamped = useQueryClockStore.getState().asOfDate;
										setDraftDate(clamped ?? nextDate);
									} else {
										setDraftDate("");
									}
								}}
								className="min-w-0 flex-1 rounded border border-(--color-border) bg-(--color-surface-1) px-2 py-1 font-data text-xs text-(--color-foreground)"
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
									onClick={() => stepTradingDay(-1)}
									className="rounded border border-(--color-border) bg-(--color-surface-1) px-2 py-1 font-data text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
								>
									[ -1日
								</button>
								<button
									type="button"
									aria-label="前进一个交易日"
									data-testid="query-clock-step-next"
									onClick={() => stepTradingDay(1)}
									className="rounded border border-(--color-border) bg-(--color-surface-1) px-2 py-1 font-data text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
								>
									+1日 ]
								</button>
							</div>
						</div>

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
							<span className="font-data">{overallStatus ?? "loading"}</span>
						</div>
						{waves.length === 0 ? (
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
				</div>
			)}
		</div>
	);
}

export function QueryClockTimeTravelBanner() {
	const mode = useQueryClockStore((state) => state.mode);
	const asOfDate = useQueryClockStore((state) => state.asOfDate);
	const phase = useQueryClockStore((state) => state.phase);
	const stepTradingDay = useQueryClockStore((state) => state.stepTradingDay);
	const returnToLive = useQueryClockStore((state) => state.returnToLive);

	if (mode !== "historical" || !asOfDate) return null;

	return (
		<div
			role="status"
			aria-live="polite"
			data-testid="query-clock-time-travel-banner"
			className="flex flex-wrap items-center justify-between gap-2 border-b border-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg) px-4 py-1.5 text-xs text-(--color-foreground)"
		>
			<div className="flex items-center gap-2 font-data font-medium">
				<span aria-hidden="true" className="inline-block size-2 rounded-full bg-(--color-risk-warning)" />
				<span>
					历史时点视图 · {asOfDate} {phaseLabel(phase)} · 严禁剧透未来
				</span>
			</div>
			<div className="flex items-center gap-1.5">
				<button
					type="button"
					onClick={() => stepTradingDay(-1)}
					className="rounded border border-(--color-border) bg-(--color-surface-1) px-2 py-0.5 font-data text-xs text-(--color-foreground) hover:bg-(--color-surface-2)"
				>
					[ 上一日
				</button>
				<button
					type="button"
					onClick={() => stepTradingDay(1)}
					className="rounded border border-(--color-border) bg-(--color-surface-1) px-2 py-0.5 font-data text-xs text-(--color-foreground) hover:bg-(--color-surface-2)"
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
