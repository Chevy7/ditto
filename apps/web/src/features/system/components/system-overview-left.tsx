import { useEffect, useRef, useState } from "react";
import { StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import type { SystemDataHealth, WaveHealthSummary } from "../api/system";
import { type ParsedRecoveryAction, parseRecoveryAction } from "../lib/recovery-action";
import {
	buildBusinessStatusHero,
	CLOCK_AXIS_SPAN_MIN,
	CLOCK_AXIS_START_MIN,
	formatDatasetKeyZh,
	formatDurationMs,
	formatIsoShort,
	formatReadinessDetail,
	parseScheduleMinutes,
	statusBadgeVariant,
	statusLabelZh,
} from "../lib/system-format";

const DAILY_WAVE_KEYS = new Set(["wave4", "wave1", "wave2", "wave3"]);

function ProportionalWaveClockAxis({
	waves,
	selectedWaveKey,
}: {
	readonly waves: readonly WaveHealthSummary[];
	readonly selectedWaveKey: string | null;
}) {
	const containerRef = useRef<HTMLDivElement | null>(null);
	const [axisWidth, setAxisWidth] = useState(900);

	useEffect(() => {
		const el = containerRef.current;
		if (!el) return;
		const measure = () => {
			const next = Math.round(el.getBoundingClientRect().width);
			if (next >= 240) setAxisWidth(next);
		};
		measure();
		if (typeof ResizeObserver === "undefined") return;
		const observer = new ResizeObserver(measure);
		observer.observe(el);
		return () => observer.disconnect();
	}, []);

	// 1:1 ResizeObserver SVG coordinates guarantee every <text fontSize={12}> renders at >= 12 CSS px.
	const padX = 24;
	const usableW = Math.max(1, axisWidth - padX * 2);
	const toX = (mins: number) =>
		padX + Math.max(0, Math.min(1, (mins - CLOCK_AXIS_START_MIN) / CLOCK_AXIS_SPAN_MIN)) * usableW;
	const morningStart = toX(9 * 60 + 30);
	const morningEnd = toX(11 * 60 + 30);
	const afternoonStart = toX(13 * 60);
	const afternoonEnd = toX(15 * 60);
	const dailyWaves = waves.filter((w) => DAILY_WAVE_KEYS.has(w.wave));
	const axisTicks = [
		{ label: "08:00", mins: 8 * 60, anchor: "start" as const },
		{ label: "09:30", mins: 9 * 60 + 30, anchor: "middle" as const },
		{ label: "11:30", mins: 11 * 60 + 30, anchor: "middle" as const },
		{ label: "15:00", mins: 15 * 60, anchor: "middle" as const },
		{ label: "17:30", mins: 17 * 60 + 30, anchor: "middle" as const },
		{ label: "20:15", mins: 20 * 60 + 15, anchor: "middle" as const },
		{ label: "22:15", mins: 22 * 60 + 15, anchor: "middle" as const },
		{ label: "23:00", mins: 23 * 60, anchor: "end" as const },
	];

	return (
		<div data-testid="system-proportional-clock-axis" className="border-b border-(--border-subtle) px-4 py-1.5">
			<div className="mb-1 flex flex-wrap items-center justify-between gap-2 text-sm">
				<span className="font-medium text-(--text-primary)">08:00–23:00 每日四波次时钟轴（Asia/Shanghai）</span>
				<span className="font-data text-(--text-tertiary)">
					08:45 盘前 · 09:30–15:00 交易 · 17:30 / 20:15 / 22:15 盘后
				</span>
			</div>
			<div ref={containerRef} className="w-full">
				<svg
					width={axisWidth}
					height={56}
					viewBox={`0 0 ${axisWidth} 56`}
					role="img"
					aria-label="08:00 至 23:00 每日四波次与交易时段比例时钟轴"
					className="block max-w-full"
					data-axis-width={axisWidth}
				>
					<rect x={0} y={24} width={axisWidth} height={3} rx={1.5} fill="var(--border-subtle)" />
					<rect
						x={morningStart}
						y={18}
						width={Math.max(1, morningEnd - morningStart)}
						height={14}
						rx={2}
						fill="var(--brand-accent-subtle)"
					/>
					<rect
						x={afternoonStart}
						y={18}
						width={Math.max(1, afternoonEnd - afternoonStart)}
						height={14}
						rx={2}
						fill="var(--brand-accent-subtle)"
					/>
					{dailyWaves.map((wave) => {
						const mins = parseScheduleMinutes(wave.schedule_time_shanghai, wave.wave);
						const cx = toX(mins);
						const variant = statusBadgeVariant(wave.latest_status);
						const isSelected = selectedWaveKey === wave.wave;
						const fill =
							variant === "healthy"
								? "var(--status-ok-fg)"
								: variant === "critical"
									? "var(--status-danger-fg)"
									: variant === "warning"
										? "var(--status-warn-fg)"
										: "var(--text-tertiary)";
						return (
							<g key={wave.wave}>
								<line x1={cx} y1={15} x2={cx} y2={38} stroke={fill} strokeWidth={isSelected ? 2 : 1.5} />
								<circle
									cx={cx}
									cy={30}
									r={isSelected ? 6 : 4.5}
									fill={fill}
									stroke={isSelected ? "var(--surface-panel-base)" : "none"}
									strokeWidth={isSelected ? 2 : 0}
								/>
								<text
									x={cx}
									y={12}
									textAnchor="middle"
									fill={isSelected ? "var(--text-primary)" : "var(--text-secondary)"}
									fontSize={12}
									fontWeight={isSelected ? 700 : 600}
								>
									{wave.wave.toUpperCase()}
								</text>
							</g>
						);
					})}
					{axisTicks.map((tick) => {
						const x = tick.label === "08:00" ? 2 : tick.label === "23:00" ? axisWidth - 2 : toX(tick.mins);
						const labelX = tick.label === "22:15" ? x - 8 : x;
						return (
							<g key={tick.label}>
								<line x1={x} y1={30} x2={x} y2={36} stroke="var(--border-strong)" strokeWidth={1} />
								<text x={labelX} y={50} textAnchor={tick.anchor} fill="var(--text-tertiary)" fontSize={12}>
									{tick.label}
								</text>
							</g>
						);
					})}
				</svg>
			</div>
		</div>
	);
}

export interface SystemOverviewLeftProps {
	readonly health: SystemDataHealth;
	readonly selectedWaveKey: string | null;
	readonly triggeringWave: string | null;
	readonly waveBlocked: (wave: string) => boolean;
	readonly onSelectWave: (waveKey: string) => void;
	readonly onTriggerWave: (waveKey: string) => void;
	readonly onRecoveryAction: (parsed: ParsedRecoveryAction) => void;
	readonly isRecoveryPending: (parsed: ParsedRecoveryAction) => boolean;
}

export function SystemOverviewLeft({
	health,
	selectedWaveKey,
	triggeringWave,
	waveBlocked,
	onSelectWave,
	onTriggerWave,
	onRecoveryAction,
	isRecoveryPending,
}: SystemOverviewLeftProps) {
	const hero = buildBusinessStatusHero(health);
	const recommendedRecovery = parseRecoveryAction(health.recommended_action);
	const affected = new Map<string, string[]>();
	for (const use of health.use_readiness ?? []) {
		const action = use.recovery_action?.trim();
		if (!action) continue;
		const labels = affected.get(action) ?? [];
		labels.push(use.label);
		affected.set(action, labels);
	}
	const shown = new Set<string>();
	if (recommendedRecovery) shown.add(recommendedRecovery.rawAction);

	return (
		<div className="flex flex-col">
			{/* Band 1: 22px human-language business readiness verdict */}
			<section
				aria-label="业务就绪总览"
				data-info-level="l1"
				data-info-unit="system-overview"
				data-testid="system-affected-banner"
				className={`border-b border-(--border-subtle) px-4 py-2 ${
					hero.tone === "critical"
						? "bg-(--feedback-banner-critical-bg)"
						: hero.tone === "warning"
							? "bg-(--feedback-banner-warning-bg)"
							: "bg-(--surface-panel-base)"
				}`}
			>
				<div data-testid="system-business-status-hero">
					<div className="flex flex-wrap items-center justify-between gap-2 text-sm">
						<span className="font-medium text-(--text-secondary)">现在能做什么</span>
						<span className="font-data tabular-nums text-(--text-tertiary)">
							{health.datasets.length} 表 · {health.blocking_unresolved_count ?? 0} 阻塞 /{" "}
							{health.total_unresolved_count ?? health.anomalies.length} 未结（展示{" "}
							{health.returned_sample_count ?? health.anomalies.length}/{health.sample_limit ?? 100}）·{" "}
							{health.drift_logs.length} 漂移
						</span>
					</div>
					<p className="ditto-verdict mt-0.5 text-(--text-primary)">{hero.headline}</p>
					<p className="mt-0.5 text-sm text-(--text-secondary)">{hero.detail}</p>
				</div>

				{recommendedRecovery && (
					<div
						data-testid="system-recommended-action"
						className="mt-1.5 flex flex-wrap items-center justify-between gap-2 border-t border-(--border-subtle) pt-1.5 text-sm"
					>
						<span className="text-(--text-primary)">
							{affected.get(recommendedRecovery.rawAction)?.join("、")} · 建议动作 {recommendedRecovery.description}
						</span>
						{recommendedRecovery.buttonLabel && (
							<Button
								type="button"
								size="xs"
								variant="outline"
								data-testid="system-recommended-action-btn"
								disabled={isRecoveryPending(recommendedRecovery)}
								onClick={() => onRecoveryAction(recommendedRecovery)}
							>
								{recommendedRecovery.buttonLabel}
							</Button>
						)}
					</div>
				)}
			</section>

			{/* Band 2: 5-use single-line readiness strip */}
			{health.use_readiness && health.use_readiness.length > 0 && (
				<section
					aria-label="五大核心用途就绪条"
					data-testid="system-use-readiness"
					className="grid grid-cols-2 divide-x divide-(--border-subtle) border-b border-(--border-subtle) bg-(--surface-canvas) text-sm sm:grid-cols-3 lg:grid-cols-5"
				>
					{health.use_readiness.map((useItem) => {
						const action = parseRecoveryAction(useItem.recovery_action);
						const useRecovery = action && !shown.has(action.rawAction) ? action : null;
						if (useRecovery) shown.add(useRecovery.rawAction);

						const variant = statusBadgeVariant(useItem.status);
						const dotClass =
							variant === "healthy"
								? "bg-(--status-ok-fg)"
								: variant === "critical"
									? "bg-(--status-danger-fg)"
									: variant === "warning"
										? "bg-(--status-warn-fg)"
										: "bg-(--text-tertiary)";
						return (
							<div
								key={useItem.use_key}
								data-testid={`system-use-${useItem.use_key}`}
								className="flex min-w-0 flex-col items-start gap-0.5 px-2.5 py-1"
							>
								<div className="flex w-full items-center gap-1.5 whitespace-nowrap">
									<span className={`inline-block h-1.5 w-1.5 shrink-0 rounded-full ${dotClass}`} aria-hidden="true" />
									<span className="font-medium text-(--text-primary)">{useItem.label}</span>
									<span className="text-(--text-secondary)">{statusLabelZh(useItem.status)}</span>
								</div>
								<div
									title={formatReadinessDetail(health.current_clock, useItem)}
									className="line-clamp-2 w-full wrap-anywhere font-data tabular-nums text-(--text-tertiary)"
								>
									{formatReadinessDetail(health.current_clock, useItem)}
								</div>
								{useRecovery && !useRecovery.buttonLabel && (
									<div className="w-full truncate font-data text-(--text-tertiary)">
										修复：{useRecovery.description}
									</div>
								)}
								{useRecovery && (affected.get(useRecovery.rawAction)?.length ?? 0) > 1 && (
									<span>影响 {affected.get(useRecovery.rawAction)?.join("、")}</span>
								)}
								{useRecovery?.buttonLabel && (
									<Button
										type="button"
										size="xs"
										variant="outline"
										className="h-auto min-h-6 max-w-full whitespace-normal wrap-anywhere"
										data-testid={`system-use-recover-${useItem.use_key}`}
										disabled={isRecoveryPending(useRecovery)}
										onClick={() => onRecoveryAction(useRecovery)}
									>
										{useRecovery.buttonLabel}
									</Button>
								)}
							</div>
						);
					})}
				</section>
			)}

			{/* Band 3: Proportional 08:00-23:00 4-wave clock axis */}
			<ProportionalWaveClockAxis waves={health.waves} selectedWaveKey={selectedWaveKey} />

			{/* Band 4: Compact 4-row clickable wave status table */}
			<section aria-label="四波次调度状态表" data-testid="system-waves-timeline" className="px-4 py-2">
				<div className="mb-1 flex items-center justify-between text-sm">
					<h2 className="font-semibold text-(--text-primary)">每日四波次与周期任务</h2>
					<span className="text-(--text-tertiary)">选中或回车查看详情</span>
				</div>
				{health.waves.length === 0 ? (
					<p className="py-4 text-sm text-(--text-tertiary)">当前暂无已注册波次记录。</p>
				) : (
					<div className="overflow-x-auto border-t border-(--border-subtle)">
						<table className="w-full border-collapse text-sm">
							<thead>
								<tr className="border-b border-(--border-subtle) text-(--text-tertiary)">
									<th className="py-1.5 pr-2 text-left font-medium whitespace-nowrap">波次</th>
									<th className="px-1.5 py-1.5 text-left font-medium whitespace-nowrap">计划时刻</th>
									<th className="px-1.5 py-1.5 text-left font-medium whitespace-nowrap">状态</th>
									<th className="px-1.5 py-1.5 text-right font-medium whitespace-nowrap">表就绪</th>
									<th className="px-1.5 py-1.5 text-right font-medium whitespace-nowrap">最近耗时</th>
									<th className="py-1.5 pl-1.5 text-right font-medium whitespace-nowrap">操作</th>
								</tr>
							</thead>
							<tbody className="divide-y divide-(--border-subtle)">
								{health.waves.map((wave) => {
									const isSelected = selectedWaveKey === wave.wave;
									return (
										<tr
											key={wave.wave}
											data-testid={`system-wave-${wave.wave}`}
											data-row-selected={isSelected ? "true" : undefined}
											aria-selected={isSelected}
											onFocus={(event) => {
												if (event.target === event.currentTarget) onSelectWave(wave.wave);
											}}
											tabIndex={0}
											onClick={() => onSelectWave(wave.wave)}
											onKeyDown={(e) => {
												if (e.target !== e.currentTarget) return;
												if (e.key === "Enter" || e.key === " ") {
													e.preventDefault();
													onSelectWave(wave.wave);
												}
											}}
											className={`cursor-pointer focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
												isSelected ? "bg-(--interaction-selected-bg)" : "hover:bg-(--interaction-hover-subtle-bg)"
											}`}
										>
											<td className="py-0.5 pr-2 font-medium text-(--text-primary)">
												<div className="flex items-center gap-1.5 leading-tight whitespace-nowrap">
													<span className="max-w-[180px] truncate">{wave.label}</span>
													{wave.target_date_executed === false && (
														<span
															data-testid={`system-wave-unexecuted-${wave.wave}`}
															className="shrink-0 rounded-(--radius-2) border border-(--border-warning) bg-(--feedback-banner-warning-bg) px-1 text-xs font-medium text-(--text-warning)"
														>
															目标日未执行
														</span>
													)}
												</div>
												{wave.failed_datasets && wave.failed_datasets.length > 0 && (
													<div
														title={wave.failed_datasets.map(formatDatasetKeyZh).join("、")}
														className="max-w-[240px] truncate font-data text-xs text-(--status-warn-fg)"
													>
														异常 {wave.failed_datasets.length} 表：
														{wave.failed_datasets.map(formatDatasetKeyZh).join("、")}
													</div>
												)}
												{wave.lagging_datasets && wave.lagging_datasets.length > 0 && (
													<div
														data-testid={`system-wave-lagging-${wave.wave}`}
														title={wave.lagging_datasets.map(formatDatasetKeyZh).join("、")}
														className="max-w-[240px] truncate font-data text-xs text-(--text-warning)"
													>
														滞后 {wave.lagging_datasets.length} 表：
														{wave.lagging_datasets.map(formatDatasetKeyZh).join("、")}
													</div>
												)}
											</td>
											<td className="px-1.5 py-1 font-data tabular-nums text-(--text-secondary) whitespace-nowrap">
												<div className="leading-tight">{wave.schedule_time_shanghai}</div>
												{wave.expected_business_date && (
													<div
														className={
															wave.cutoff_status === "overdue"
																? "text-xs font-medium leading-tight text-(--status-warn-fg)"
																: "text-xs leading-tight text-(--text-secondary)"
														}
													>
														目标数据日 {wave.expected_business_date}
														{wave.cutoff_status && wave.cutoff_status !== "unknown"
															? ` · ${
																	wave.cutoff_status === "pending_window"
																		? "未到"
																		: wave.cutoff_status === "ready"
																			? "已就绪"
																			: wave.cutoff_status === "caught_up"
																				? "计划时刻后就绪"
																				: "到期未就绪"
																}`
															: ""}
													</div>
												)}
											</td>
											<td className="px-1.5 py-1 whitespace-nowrap">
												<StatusBadge
													label={statusLabelZh(wave.latest_status)}
													variant={statusBadgeVariant(wave.latest_status)}
													size="sm"
												/>
											</td>
											<td className="px-1.5 py-1 text-right font-data tabular-nums text-(--text-primary) whitespace-nowrap">
												{wave.ready_datasets}/{wave.total_datasets}
											</td>
											<td className="px-1.5 py-1 text-right font-data tabular-nums text-(--text-secondary) whitespace-nowrap">
												<div className="leading-tight">{formatDurationMs(wave.last_duration_ms)}</div>
												<div className="text-xs leading-tight text-(--text-tertiary)">
													{formatIsoShort(wave.last_run_at)}
												</div>
											</td>
											<td className="py-1 pl-1.5 text-right whitespace-nowrap">
												<Button
													type="button"
													size="xs"
													variant="ghost"
													aria-label={`立即执行 · ${wave.label}`}
													data-testid={`system-trigger-wave-${wave.wave}`}
													disabled={waveBlocked(wave.wave)}
													onClick={(event) => {
														event.stopPropagation();
														onTriggerWave(wave.wave);
													}}
												>
													{triggeringWave === wave.wave ? "执行中…" : "立即执行"}
												</Button>
											</td>
										</tr>
									);
								})}
							</tbody>
						</table>
					</div>
				)}
			</section>
		</div>
	);
}
