import { useState } from "react";
import { StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { sessionDateTime } from "@/lib/iso-calendar-date";
import type { BootstrapStatus, SystemDataHealth, WaveHealthSummary } from "../api/system";
import { formatDurationMs, formatIsoShort, formatMiB, statusBadgeVariant, statusLabelZh } from "../lib/system-format";

export interface SystemOverviewRightProps {
	readonly health: SystemDataHealth;
	readonly selectedWave: WaveHealthSummary | null;
	readonly onInspectWatermarks: () => void;
	readonly pruningCache: boolean;
	readonly bootstrapStatus: BootstrapStatus | undefined;
	readonly bootstrapIssue: string | null;
	readonly onRetryBootstrapStatus: () => void;
	readonly bootstrapStartDate: string;
	readonly bootstrapEndDate: string;
	readonly bootstrapPending: boolean;
	readonly onBootstrapStartDateChange: (next: string) => void;
	readonly onBootstrapEndDateChange: (next: string) => void;
	readonly onStartBootstrap: () => void;
	readonly onPruneIntradayCache: () => void;
}

type Dispatch = NonNullable<SystemDataHealth["strategy_gate_decisions"]>[number]["dispatch"];

function signalOutcome(dispatch: Dispatch) {
	if (!dispatch) return "发包待核";
	const count = dispatch.item_count;
	switch (dispatch.state) {
		case "pending":
			return "未到";
		case "missing":
			return "应到缺失";
		case "recovered_not_sent":
			return "已补未发";
		case "sent":
		case "reissued": {
			if (count == null || !dispatch.issued_at) return "发包待核";
			const label = dispatch.state === "reissued" ? "补发" : "已发";
			return `${label} · ${count === 0 ? "空包 · " : ""}${count} 笔 · ${sessionDateTime(dispatch.issued_at) ?? "时间待核"}`;
		}
		default:
			return "发包待核";
	}
}

export function SystemOverviewRight({
	health,
	selectedWave,
	onInspectWatermarks,
	pruningCache,
	bootstrapStatus,
	bootstrapIssue,
	onRetryBootstrapStatus,
	bootstrapStartDate,
	bootstrapEndDate,
	bootstrapPending,
	onBootstrapStartDateChange,
	onBootstrapEndDateChange,
	onStartBootstrap,
	onPruneIntradayCache,
}: SystemOverviewRightProps) {
	const [startReady, setStartReady] = useState(true);
	const [endReady, setEndReady] = useState(true);
	const invalidRange =
		!startReady ||
		!endReady ||
		!bootstrapStartDate ||
		(bootstrapEndDate !== "" && bootstrapEndDate < bootstrapStartDate);
	const backupOutlook =
		health.core_backup_estimated_bytes != null &&
		health.core_backup_required_free_bytes != null &&
		health.disk_free_bytes != null
			? {
					estimated: health.core_backup_estimated_bytes,
					required: health.core_backup_required_free_bytes,
					free: health.disk_free_bytes,
				}
			: null;

	const schedulerRunning = health.scheduler?.running && health.scheduler.alive;
	const nextRun = schedulerRunning ? sessionDateTime(selectedWave?.next_run_at ?? "") : null;
	const targetData = selectedWave?.expected_business_date
		? `${selectedWave.expected_business_date} 的数据`
		: "本批数据";
	const intraday = health.intraday;
	const usagePct = intraday ? Math.max(0, Math.min(100, intraday.cache.usage_ratio * 100)) : 0;
	const usageBarWidth = Math.round((usagePct / 100) * 200);
	const hitRateLabel =
		intraday?.cache.hit_rate != null && Number.isFinite(intraday.cache.hit_rate)
			? `${(intraday.cache.hit_rate * 100).toFixed(1)}%`
			: "—";

	return (
		<div className="flex flex-col divide-y divide-(--border-subtle) text-sm">
			{/* 1. Selected Wave Inspector */}
			{selectedWave && (
				<section aria-label="选中波次详情" data-testid="system-wave-inspector" className="px-4 py-2">
					<div className="flex items-center justify-between gap-2">
						<div className="flex items-center gap-2">
							<h2 className="font-semibold text-(--text-primary)">{selectedWave.label}</h2>
							<StatusBadge
								label={statusLabelZh(selectedWave.latest_status)}
								variant={statusBadgeVariant(selectedWave.latest_status)}
								size="sm"
							/>
						</div>
						<Button type="button" size="xs" variant="outline" onClick={onInspectWatermarks}>
							核对表水位
						</Button>
					</div>
					{selectedWave.cutoff_status === "overdue" && (
						<p className="mt-1 font-medium text-(--status-warn-fg)">
							{targetData}已到期，尚未就绪。补齐前先按各用途截止日判断。
						</p>
					)}
					{selectedWave.failed_datasets?.length ? (
						<p className="mt-1 wrap-anywhere text-(--status-warn-fg)">
							失败表 {selectedWave.failed_datasets.join("、")}
						</p>
					) : null}
					{!nextRun && (
						<p className="mt-1 text-(--text-secondary)">
							{!health.scheduler
								? "调度状态待核"
								: !health.scheduler.running
									? "调度已停止"
									: !health.scheduler.alive
										? "调度心跳异常"
										: "调度运行中"}{" "}
							· 未取得下次运行时间。刷新后核对心跳与任务记录。
						</p>
					)}
					<div className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 font-data tabular-nums text-(--text-secondary)">
						<div>
							计划 <span className="text-(--text-primary)">{selectedWave.schedule_time_shanghai}</span>
						</div>
						<div>
							就绪{" "}
							<span className="text-(--text-primary)">
								{selectedWave.ready_datasets}/{selectedWave.total_datasets} 表
							</span>
						</div>
						<div>
							最近启动{" "}
							<span className="text-(--text-primary)">{sessionDateTime(selectedWave.last_run_at ?? "") ?? "待核"}</span>
						</div>
						<div>
							表最后成功{" "}
							<span className="text-(--text-primary)">
								{sessionDateTime(selectedWave.last_dataset_success_at ?? "") ?? "暂无记录"}
							</span>
						</div>
						<div>
							下次目标 <span className="text-(--text-primary)">{nextRun ?? "待核"}</span>
						</div>
						<div>
							耗时 <span className="text-(--text-primary)">{formatDurationMs(selectedWave.last_duration_ms)}</span>
						</div>
					</div>
					{selectedWave.cutoff_status === "pending_window" && <p>{targetData}尚未到计划时刻，届时再核对。</p>}
					{selectedWave.cutoff_status === "caught_up" && <p>{targetData}已补齐，请在用途列表核实其他依赖。</p>}
				</section>
			)}

			{/* 2. ADR 0024 3-SQLite Storage + Embedded Scheduler + Daily Backup */}
			<section aria-label="三库存储与调度热备" data-testid="system-runtime-strip" className="space-y-1.5 px-4 py-2">
				{health.databases && health.databases.length > 0 && (
					<div data-testid="system-databases-card">
						<div className="flex items-center justify-between gap-2">
							<h2 className="font-semibold text-(--text-primary)">本地数据存储</h2>
							<StatusBadge
								label={health.databases.every((db) => db.ok) ? "正常" : "异常"}
								variant={health.databases.every((db) => db.ok) ? "healthy" : "critical"}
								size="sm"
							/>
						</div>
						<ul className="mt-1.5 space-y-1 font-data tabular-nums text-(--text-secondary)">
							{health.databases.map((db) => (
								<li key={db.name} className="flex items-center justify-between gap-2">
									<span className="text-(--text-primary)">
										{db.name} (v{db.user_version})
									</span>
									<span>
										{formatMiB(db.size_bytes)} · {db.ok ? "ok" : "err"}
									</span>
								</li>
							))}
						</ul>
						{backupOutlook && (
							<p
								data-testid="system-core-backup-outlook"
								className={
									backupOutlook.free < backupOutlook.required
										? "mt-1.5 font-data text-(--status-danger-fg)"
										: "mt-1.5 font-data text-(--text-tertiary)"
								}
							>
								核心热备预估 {formatMiB(backupOutlook.estimated)} · 需空闲 {formatMiB(backupOutlook.required)} ·
								磁盘可用 {formatMiB(backupOutlook.free)}
							</p>
						)}
					</div>
				)}

				{health.scheduler && (
					<div data-testid="system-scheduler-card" className="border-t border-(--border-subtle) pt-1.5">
						<div className="flex items-center justify-between gap-2">
							<span className="font-semibold text-(--text-primary)">嵌入式调度器 (APScheduler)</span>
							<StatusBadge
								label={!health.scheduler.running ? "已停止" : health.scheduler.alive ? "运行中" : "心跳异常"}
								variant={schedulerRunning ? "healthy" : "critical"}
								size="sm"
							/>
						</div>
						<p className="mt-1 font-data tabular-nums text-(--text-secondary)">
							心跳 {formatIsoShort(health.scheduler.heartbeat_at)} · {health.scheduler.timezone} · 当前{" "}
							{health.scheduler.active_wave ?? "空闲"}
							{health.scheduler.last_catchup_at ? ` · 补跑 ${formatIsoShort(health.scheduler.last_catchup_at)}` : ""}
						</p>
						{health.scheduler.last_alert_summary && (
							<p className="mt-0.5 truncate text-(--status-warn-fg)">最近告警：{health.scheduler.last_alert_summary}</p>
						)}
					</div>
				)}

				{health.latest_backup && (
					<div data-testid="system-backup-card" className="border-t border-(--border-subtle) pt-1.5">
						<div className="flex items-center justify-between gap-2">
							<span className="font-semibold text-(--text-primary)">每日分级热备回执</span>
							<StatusBadge
								label={statusLabelZh(health.latest_backup.status)}
								variant={statusBadgeVariant(health.latest_backup.status)}
								size="sm"
							/>
						</div>
						<p className="mt-1 font-data tabular-nums text-(--text-secondary)">
							档位 {health.latest_backup.profile ?? "—"} · 库{" "}
							{health.latest_backup.included_dbs && health.latest_backup.included_dbs.length > 0
								? health.latest_backup.included_dbs.join(", ")
								: "—"}{" "}
							· {health.latest_backup.compressed_bytes != null ? formatMiB(health.latest_backup.compressed_bytes) : "—"}{" "}
							· 保留 {health.latest_backup.retained_archives ?? 0} 份
						</p>
						{health.latest_backup.error && (
							<p className="mt-0.5 truncate text-(--status-danger-fg)">错误：{health.latest_backup.error}</p>
						)}
						<p className="mt-0.5 text-(--text-tertiary)">注：外部信号目录属用户自管区，不纳入核心热备。</p>
					</div>
				)}

				{health.ingestion_telemetry && (
					<div data-testid="system-ingestion-telemetry" className="border-t border-(--border-subtle) pt-1.5">
						<div className="flex items-center justify-between gap-2">
							<span className="font-semibold text-(--text-primary)">摄取传输遥测（AIMD / 熔断）</span>
							<StatusBadge
								label={
									health.ingestion_telemetry.circuit_breaker_state === "open"
										? "熔断 OPEN"
										: health.ingestion_telemetry.circuit_breaker_state === "half_open"
											? "半开探测"
											: "通道正常"
								}
								variant={
									health.ingestion_telemetry.circuit_breaker_state === "open"
										? "critical"
										: health.ingestion_telemetry.circuit_breaker_state === "half_open"
											? "warning"
											: "healthy"
								}
								size="sm"
							/>
						</div>
						<p className="mt-1 font-data tabular-nums text-(--text-secondary)">
							并发通道 {health.ingestion_telemetry.effective_fetch_lanes}/
							{health.ingestion_telemetry.configured_fetch_lanes} · 24h 重试{" "}
							{health.ingestion_telemetry.last_24h_transient_retries ?? 0} 次 · 回补礼让锁{" "}
							{health.ingestion_telemetry.bootstrap_lock_active ? "占用中" : "空闲"}
						</p>
						{health.ingestion_telemetry.waves_deferred_by_bootstrap &&
							health.ingestion_telemetry.waves_deferred_by_bootstrap.length > 0 && (
								<p className="mt-0.5 font-data text-(--status-warn-fg)">
									已礼让波次：{health.ingestion_telemetry.waves_deferred_by_bootstrap.join(", ")}
								</p>
							)}
					</div>
				)}

				{health.strategy_gate_decisions && health.strategy_gate_decisions.length > 0 && (
					<div data-testid="system-strategy-gate-decisions" className="border-t border-(--border-subtle) pt-1.5">
						<div className="flex items-center justify-between gap-2">
							<span className="font-semibold text-(--text-primary)">
								单策略信号放行矩阵（{health.strategy_gate_decisions.length} 策略）
							</span>
						</div>
						<ul className="mt-1.5 space-y-1 font-data tabular-nums">
							{health.strategy_gate_decisions.map((decision) => (
								<li key={decision.strategy_id} className="flex items-center justify-between gap-2">
									<span className="min-w-0 break-all text-(--text-primary)">
										{decision.strategy_name}
										{decision.blocked_by_datasets && decision.blocked_by_datasets.length > 0
											? ` · 缺 ${decision.blocked_by_datasets.join(",")}`
											: ""}
										<span className="block text-(--text-secondary)">
											{signalOutcome(decision.dispatch)}
											{decision.dispatch && ` · 原定 ${sessionDateTime(decision.dispatch.scheduled_at) ?? "待核"}`}
											{decision.dispatch?.recovered_at &&
												` · 补齐 ${sessionDateTime(decision.dispatch.recovered_at) ?? "待核"}`}
										</span>
									</span>
									<span className="shrink-0 whitespace-nowrap">
										<StatusBadge
											label={
												decision.status === "emitted"
													? "数据已放行"
													: decision.status === "held_pending_recovery"
														? "待 Wave3 补发"
														: "C0 阻断"
											}
											variant={
												decision.status === "emitted"
													? "healthy"
													: decision.status === "held_pending_recovery"
														? "warning"
														: "critical"
											}
											size="sm"
										/>
									</span>
								</li>
							))}
						</ul>
					</div>
				)}
			</section>

			{/* 3. Intraday High-Speed Source & Tier-2 Cache */}
			{intraday && (
				<section aria-label="日内源与缓存配额" data-testid="system-intraday-health-panel" className="px-4 py-2">
					<div className="flex items-center justify-between gap-2">
						<h2 className="font-semibold text-(--text-primary)">日内通道与行情缓存</h2>
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="system-prune-intraday-cache"
							disabled={pruningCache}
							onClick={onPruneIntradayCache}
						>
							{pruningCache ? "清理中…" : "清理日内缓存"}
						</Button>
					</div>
					<div className="mt-2 space-y-1.5">
						{[
							{ role: "主源", source: intraday.primary_source },
							{ role: "备源", source: intraday.fallback_source },
						].map(({ role, source }) => (
							<div key={source.provider} className="flex items-center justify-between gap-2 font-data tabular-nums">
								<span className="min-w-0 truncate text-(--text-primary)">
									{source.provider} ({role}) ·{" "}
									{source.last_latency_ms != null ? `${Math.round(source.last_latency_ms)}ms` : "—"}
								</span>
								<StatusBadge
									label={source.circuit_open ? "熔断打开" : statusLabelZh(source.status)}
									variant={source.circuit_open ? "critical" : statusBadgeVariant(source.status)}
									size="sm"
								/>
							</div>
						))}
						{intraday.primary_source.last_error && (
							<p className="truncate font-data text-(--status-warn-fg)">
								最近错误：{intraday.primary_source.last_error}
							</p>
						)}
					</div>
					<div className="mt-2">
						<div className="flex items-center justify-between font-data tabular-nums text-(--text-secondary)">
							<span>
								缓存 {formatMiB(intraday.cache.total_bytes)} / {formatMiB(intraday.cache.max_total_bytes)} · 命中率{" "}
								{hitRateLabel}
							</span>
							<span>{usagePct.toFixed(1)}%</span>
						</div>
						<svg
							viewBox="0 0 200 6"
							role="img"
							aria-label={`日内缓存配额占用 ${usagePct.toFixed(1)}%`}
							className="mt-1 h-1.5 w-full"
						>
							<rect x={0} y={0} width={200} height={6} rx={3} fill="var(--border-subtle)" />
							<rect
								x={0}
								y={0}
								width={usageBarWidth}
								height={6}
								rx={3}
								fill={usagePct >= 85 ? "var(--status-warn-fg)" : "var(--brand-accent)"}
							/>
						</svg>
					</div>
				</section>
			)}

			{/* 4. Cold-start history bootstrap */}
			<section aria-label="冷启动历史回补" data-testid="system-bootstrap-panel" className="px-4 py-2">
				<div className="flex items-center justify-between gap-2">
					<h2 className="font-semibold text-(--text-primary)">冷启动历史回补</h2>
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="system-bootstrap-start-btn"
						disabled={!bootstrapStatus || bootstrapStatus.status === "running" || invalidRange}
						onClick={onStartBootstrap}
					>
						{bootstrapStatus?.status === "running" ? "回补中…" : bootstrapPending ? "启动中…" : "启动历史回补"}
					</Button>
				</div>
				<div className="mt-2 grid grid-cols-2 gap-2">
					<div className="space-y-1">
						<span className="text-(--text-tertiary)">回补起始日</span>
						<DittoDateInput
							ariaLabel="回补起始日"
							testId="system-bootstrap-start-date"
							value={bootstrapStartDate}
							onChange={onBootstrapStartDateChange}
							onDraftReadyChange={setStartReady}
						/>
					</div>
					<div className="space-y-1">
						<span className="text-(--text-tertiary)">回补截至日（留空至今日）</span>
						<DittoDateInput
							ariaLabel="回补截至日"
							testId="system-bootstrap-end-date"
							value={bootstrapEndDate}
							onChange={onBootstrapEndDateChange}
							onDraftReadyChange={setEndReady}
						/>
					</div>
				</div>
				{invalidRange && <p className="mt-1 text-(--status-warn-fg)">请补全有效日期，起始日不能晚于截至日。</p>}
				{bootstrapIssue ? (
					<div className="mt-2 flex items-center gap-2">
						<p role="alert" className="max-h-20 min-w-0 flex-1 overflow-y-auto text-(--status-warn-fg) wrap-anywhere">
							{bootstrapIssue}
						</p>
						<Button type="button" size="xs" variant="outline" onClick={onRetryBootstrapStatus}>
							重试读取回补进度
						</Button>
					</div>
				) : !bootstrapStatus && !bootstrapPending ? (
					<p role="status">正在核对历史回补进度…</p>
				) : null}
				{bootstrapStatus && (
					<div className="mt-2 space-y-1">
						<p data-testid="system-bootstrap-summary" className="font-data tabular-nums text-(--text-secondary)">
							状态：{statusLabelZh(bootstrapStatus.status)} · {bootstrapStatus.completed_datasets}/
							{bootstrapStatus.total_datasets} 表完成（{bootstrapStatus.progress_pct.toFixed(1)}%）
							{bootstrapStatus.current_dataset ? ` · ${bootstrapStatus.current_dataset}` : ""}
						</p>
						{bootstrapStatus.status !== "idle" && (
							<progress
								aria-label={`${bootstrapStatus.total_datasets} 表历史回补进度`}
								data-testid="system-bootstrap-progress"
								max={100}
								value={Math.max(0, Math.min(100, bootstrapStatus.progress_pct))}
								className="h-1.5 w-full accent-(--brand-accent)"
							/>
						)}
						{bootstrapStatus.error && (
							<p role="alert" className="text-(--status-warn-fg)">
								{bootstrapStatus.error}
							</p>
						)}
					</div>
				)}
			</section>
		</div>
	);
}
