import { useState } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { IdentityText } from "@/components/ui/identity-text";
import { OpsConsoleLayout, Panel, PanelBody, PanelHeader } from "@/features/shell";
import type {
	BackupSqliteReceipt,
	DoctorActionReceipt,
	FallbackSourceReceipt,
	IntradayCachePruneReceipt,
	IntradaySystemHealth,
	RefetchActionReceipt,
	SystemDataHealth,
	TriggerWaveActionReceipt,
	TriggerWaveActionRequest,
	WaveHealthSummary,
} from "../api/system-v2";
import { readDataHealthOutlook } from "../api/system-v2";
import {
	usePruneIntradayCacheMutation,
	useSystemBackupSqliteMutation,
	useSystemBootstrapMutation,
	useSystemBootstrapStatus,
	useSystemDataHealth,
	useSystemDoctorMutation,
	useSystemFallbackSourceMutation,
	useSystemRefetchMutation,
	useSystemTriggerWaveMutation,
} from "../hooks/use-system-data-health";
import { type ParsedRecoveryAction, parseRecoveryAction } from "../lib/recovery-action";

type ActionReceipt =
	| { readonly kind: "wave"; readonly data: TriggerWaveActionReceipt }
	| { readonly kind: "refetch"; readonly data: RefetchActionReceipt }
	| { readonly kind: "doctor"; readonly data: DoctorActionReceipt }
	| { readonly kind: "backup"; readonly data: BackupSqliteReceipt }
	| { readonly kind: "fallback"; readonly data: FallbackSourceReceipt }
	| { readonly kind: "prune"; readonly data: IntradayCachePruneReceipt }
	| { readonly kind: "error"; readonly message: string };

function formatMiB(bytes: number): string {
	return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

function formatDurationMs(ms: number | null | undefined): string {
	if (ms == null) return "—";
	return ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${Math.round(ms)}ms`;
}

function formatIsoShort(value: string | null | undefined): string {
	if (!value) return "—";
	const date = new Date(value);
	if (Number.isNaN(date.getTime())) return value;
	return new Intl.DateTimeFormat("zh-CN", {
		month: "2-digit",
		day: "2-digit",
		hour: "2-digit",
		minute: "2-digit",
		hour12: false,
	}).format(date);
}

function statusBadgeVariant(status: string): "healthy" | "warning" | "critical" | "idle" {
	if (
		status === "healthy" ||
		status === "ready" ||
		status === "success" ||
		status === "pass" ||
		status === "completed" ||
		status === "skipped_unchanged"
	) {
		return "healthy";
	}
	if (
		status === "critical" ||
		status === "failed" ||
		status === "fail" ||
		status === "blocked" ||
		status === "L1_REJECT_WRITE"
	) {
		return "critical";
	}
	if (
		status === "degraded" ||
		status === "not_initialized" ||
		status === "warn" ||
		status === "L2_QUARANTINE_ROW" ||
		status === "L3_DEGRADE_WITH_BADGE"
	) {
		return "warning";
	}
	return "idle";
}

const CLOCK_AXIS_START_MIN = 8 * 60;
const CLOCK_AXIS_END_MIN = 23 * 60;
const CLOCK_AXIS_SPAN_MIN = CLOCK_AXIS_END_MIN - CLOCK_AXIS_START_MIN;

const WAVE_DEFAULT_MINUTES: Readonly<Record<string, number>> = {
	wave4: 8 * 60 + 45,
	wave1: 17 * 60 + 30,
	wave2: 20 * 60 + 15,
	wave3: 22 * 60 + 15,
};

function parseScheduleMinutes(schedule: string, waveKey: string): number {
	const match = /(\d{1,2}):(\d{2})/.exec(schedule);
	if (match) {
		const mins = Number(match[1]) * 60 + Number(match[2]);
		if (mins >= CLOCK_AXIS_START_MIN && mins <= CLOCK_AXIS_END_MIN) return mins;
	}
	return WAVE_DEFAULT_MINUTES[waveKey] ?? 12 * 60;
}

function buildBusinessStatusHero(health: SystemDataHealth): {
	readonly headline: string;
	readonly detail: string;
	readonly tone: "healthy" | "warning" | "critical";
} {
	if (health.service_alive === false) {
		return {
			headline: "后端服务离线，当前仅可浏览本地缓存界面",
			detail: "请检查本地 FastAPI 进程与 SQLite 锁状态后刷新。",
			tone: "critical",
		};
	}
	if (health.lake_initialized === false) {
		return {
			headline: "数据湖尚未初始化，完成一键初始化后即可看盘与回测",
			detail: "偏好配置与手工账户管理已可用；点击下方「立即初始化」拉取首批日线数据。",
			tone: "warning",
		};
	}
	const readyLabels = (health.use_readiness ?? []).filter((u) => u.status === "ready").map((u) => u.label);
	const blockedLabels = (health.use_readiness ?? []).filter((u) => u.status !== "ready").map((u) => u.label);
	const intradayOpen = health.intraday?.primary_source.circuit_open === true;
	const planDate = health.latest_available_date ?? health.current_clock.as_of_date;

	if (readDataHealthOutlook(health).tone === "healthy") {
		return {
			headline: "看盘、选股、核对信号与深度复盘全链路就绪",
			detail: `计划基准交易日 ${planDate} · 盘中源 ${health.intraday?.primary_source.provider ?? "待命"} 正常 · 收盘后 4 波次自动同步。`,
			tone: "healthy",
		};
	}
	const readyPart = readyLabels.length > 0 ? `可正常使用：${readyLabels.join(" / ")}` : "基础历史查询可用";
	const blockedPart = blockedLabels.length > 0 ? ` · 待补齐：${blockedLabels.join(" / ")}` : "";
	const intradayPart = intradayOpen ? " · 日内主源熔断，自动降级至备源或日线（不影响收盘计划）" : "";
	return {
		headline: `${readyPart}${blockedPart}`,
		detail: `计划基准交易日 ${planDate}${intradayPart}。`,
		tone: health.overall_status === "critical" ? "critical" : "warning",
	};
}

function ProportionalWaveClockAxis({ waves }: { readonly waves: readonly WaveHealthSummary[] }) {
	const toX = (mins: number) =>
		Math.max(12, Math.min(888, ((mins - CLOCK_AXIS_START_MIN) / CLOCK_AXIS_SPAN_MIN) * 900));
	const morningStart = toX(9 * 60 + 30);
	const morningEnd = toX(11 * 60 + 30);
	const afternoonStart = toX(13 * 60);
	const afternoonEnd = toX(15 * 60);
	const axisTicks = [
		{ label: "08:00", mins: 8 * 60 },
		{ label: "08:45", mins: 8 * 60 + 45 },
		{ label: "09:30", mins: 9 * 60 + 30 },
		{ label: "11:30", mins: 11 * 60 + 30 },
		{ label: "13:00", mins: 13 * 60 },
		{ label: "15:00", mins: 15 * 60 },
		{ label: "17:30", mins: 17 * 60 + 30 },
		{ label: "20:15", mins: 20 * 60 + 15 },
		{ label: "22:15", mins: 22 * 60 + 15 },
		{ label: "23:00", mins: 23 * 60 },
	];

	return (
		<div
			data-testid="system-proportional-clock-axis"
			className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) px-3 py-2.5"
		>
			<div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-xs">
				<span className="font-medium text-(--text-primary)">08:00–23:00 等比例每日时钟轴（Asia/Shanghai）</span>
				<span className="font-data text-(--text-tertiary)">
					盘前 Wave 4 → 连续交易 09:30–15:00 → 盘后 Wave 1 / 2 / 3
				</span>
			</div>
			<svg
				viewBox="0 0 900 66"
				role="img"
				aria-label="08:00 至 23:00 每日四波次与交易时段比例时钟轴"
				className="h-16 w-full"
			>
				{/* Base rail */}
				<rect x={0} y={28} width={900} height={4} rx={2} fill="var(--border-subtle)" />
				{/* Trading session bands */}
				<rect
					x={morningStart}
					y={22}
					width={morningEnd - morningStart}
					height={16}
					rx={3}
					fill="var(--brand-accent-subtle)"
				/>
				<rect
					x={afternoonStart}
					y={22}
					width={afternoonEnd - afternoonStart}
					height={16}
					rx={3}
					fill="var(--brand-accent-subtle)"
				/>
				{/* Wave nodes */}
				{waves.map((wave) => {
					const mins = parseScheduleMinutes(wave.schedule_time_shanghai, wave.wave);
					const cx = toX(mins);
					const variant = statusBadgeVariant(wave.latest_status);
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
							<line x1={cx} y1={14} x2={cx} y2={38} stroke={fill} strokeWidth={1.5} />
							<circle cx={cx} cy={30} r={5} fill={fill} />
							<text x={cx} y={12} textAnchor="middle" fill="var(--text-primary)" fontSize={12} fontWeight={600}>
								{wave.wave.toUpperCase()}
							</text>
						</g>
					);
				})}
				{/* Time ticks */}
				{axisTicks.map((tick) => {
					const x = toX(tick.mins);
					return (
						<g key={tick.label}>
							<line x1={x} y1={34} x2={x} y2={42} stroke="var(--border-strong)" strokeWidth={1} />
							<text x={x} y={58} textAnchor="middle" fill="var(--text-tertiary)" fontSize={12}>
								{tick.label}
							</text>
						</g>
					);
				})}
			</svg>
		</div>
	);
}

function IntradayHealthPanel({
	intraday,
	pruning,
	onPrune,
}: {
	readonly intraday: IntradaySystemHealth;
	readonly pruning: boolean;
	readonly onPrune: () => void;
}) {
	const sources = [
		{ roleLabel: "主源 (Primary)", source: intraday.primary_source },
		{ roleLabel: "备源 (Fallback)", source: intraday.fallback_source },
	];
	const usagePct = Math.max(0, Math.min(100, intraday.cache.usage_ratio * 100));
	const usageBarWidth = Math.round((usagePct / 100) * 200);
	const hitRateLabel =
		intraday.cache.hit_rate != null && Number.isFinite(intraday.cache.hit_rate)
			? `${(intraday.cache.hit_rate * 100).toFixed(1)}%`
			: "—";

	return (
		<Panel data-testid="system-intraday-health-panel" className="shrink-0">
			<PanelHeader
				title="日内高速通道与 Tier-2 缓存配额"
				subtitle={`口径 ${intraday.freshness_semantics} · 主备延时、熔断器与 Parquet 配额治理`}
				actions={
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="system-prune-intraday-cache"
						disabled={pruning}
						onClick={onPrune}
					>
						{pruning ? "清理中…" : "清理日内缓存"}
					</Button>
				}
			/>
			<PanelBody scrollable={false} className="grid grid-cols-1 gap-(--density-gutter) p-3 md:grid-cols-3">
				{sources.map(({ roleLabel, source }) => (
					<article
						key={source.provider}
						className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) p-3 text-xs"
					>
						<div className="flex items-center justify-between gap-2">
							<span className="font-data font-semibold text-(--text-primary)">
								{source.provider} · {roleLabel}
							</span>
							<StatusBadge
								label={source.circuit_open ? "熔断打开" : source.status}
								variant={source.circuit_open ? "critical" : statusBadgeVariant(source.status)}
								size="sm"
							/>
						</div>
						<div className="mt-2 space-y-1 font-data tabular-nums text-(--text-secondary)">
							<p>
								延时 {source.last_latency_ms != null ? `${Math.round(source.last_latency_ms)} ms` : "—"} · 连接池{" "}
								{source.connected_clients}
							</p>
							<p>
								连续失败 {source.consecutive_failures} 次
								{source.cooldown_remaining_seconds > 0
									? ` · 冷却剩余 ${Math.ceil(source.cooldown_remaining_seconds)}s`
									: " · 电路闭合"}
							</p>
							{source.last_error && <p className="truncate text-(--status-warn-fg)">最近错误：{source.last_error}</p>}
						</div>
					</article>
				))}

				<article className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) p-3 text-xs">
					<div className="flex items-center justify-between gap-2">
						<span className="font-semibold text-(--text-primary)">Tier-2 日内缓存占用</span>
						<span className="font-data tabular-nums text-(--text-secondary)">{usagePct.toFixed(1)}%</span>
					</div>
					<svg
						viewBox="0 0 200 8"
						role="img"
						aria-label={`日内缓存配额占用 ${usagePct.toFixed(1)}%`}
						className="mt-2 h-2 w-full"
					>
						<rect x={0} y={0} width={200} height={8} rx={4} fill="var(--surface-canvas)" />
						<rect
							x={0}
							y={0}
							width={usageBarWidth}
							height={8}
							rx={4}
							fill={usagePct >= 85 ? "var(--status-warn-fg)" : "var(--brand-accent)"}
						/>
					</svg>
					<div className="mt-2 space-y-1 font-data tabular-nums text-(--text-secondary)">
						<p>
							占用 {formatMiB(intraday.cache.total_bytes)} / {formatMiB(intraday.cache.max_total_bytes)}
						</p>
						<p>
							分钟文件 {intraday.cache.bars_file_count} · 逐笔文件 {intraday.cache.ticks_file_count} · 命中率{" "}
							{hitRateLabel}
						</p>
					</div>
				</article>
			</PanelBody>
		</Panel>
	);
}

function ReceiptBanner({ receipt, onDismiss }: { readonly receipt: ActionReceipt; readonly onDismiss: () => void }) {
	const isError = receipt.kind === "error" || (receipt.kind !== "prune" && !receipt.data.ok);
	return (
		<div
			role={isError ? "alert" : "status"}
			data-testid="system-action-receipt"
			className={`rounded-md border p-3 text-xs ${
				isError
					? "border-(--feedback-banner-critical-border) bg-(--feedback-banner-critical-bg) text-(--color-foreground)"
					: "border-(--color-border-strong) bg-(--color-surface-2) text-(--color-foreground)"
			}`}
		>
			<div className="flex items-start justify-between gap-3">
				<div className="min-w-0 space-y-1">
					{receipt.kind === "error" && <p className="font-medium">运维动作执行失败：{receipt.message}</p>}
					{receipt.kind === "wave" && (
						<>
							<p className="font-medium">
								手动触发波次回执 · <span className="font-data">{receipt.data.wave}</span> · {receipt.data.status}
							</p>
							<p className="font-data text-(--color-foreground-secondary)">
								业务日 {receipt.data.target_date} · 耗时 {formatDurationMs(receipt.data.duration_ms)}
								{receipt.data.backup_status ? ` · 热备 ${receipt.data.backup_status}` : ""}
								{receipt.data.detail ? ` · ${receipt.data.detail}` : ""}
							</p>
						</>
					)}
					{receipt.kind === "refetch" && (
						<>
							<p className="font-medium">
								定点重拉回执 · <span className="font-data">{receipt.data.dataset_key}</span> · {receipt.data.status}
							</p>
							<p className="font-data text-(--color-foreground-secondary)">
								拉取 {receipt.data.rows_fetched} 行 · 写入 {receipt.data.rows_written} 行 · 代次{" "}
								{receipt.data.generation_id ?? "—"} · 耗时 {formatDurationMs(receipt.data.duration_ms)}
								{receipt.data.detail ? ` · ${receipt.data.detail}` : ""}
							</p>
						</>
					)}
					{receipt.kind === "doctor" && (
						<>
							<p className="font-medium">
								ditto data doctor 体检回执 · SQLite {receipt.data.sqlite_integrity} · 检查{" "}
								{receipt.data.parquet_files_checked} 个 Parquet 文件 · 耗时 {formatDurationMs(receipt.data.duration_ms)}
							</p>
							<div className="flex flex-wrap gap-2 font-data text-(--color-foreground-secondary)">
								{receipt.data.checks.map((check) => (
									<span
										key={check.name}
										className="rounded border border-(--color-border) bg-(--color-surface-1) px-1.5 py-0.5"
									>
										{check.name}: {check.status} ({check.detail})
									</span>
								))}
							</div>
						</>
					)}
					{receipt.kind === "backup" && (
						<>
							<p className="font-medium">
								SQLite 热备完成 · {receipt.data.integrity_ok ? "完整性校验通过" : "完整性告警"} ·{" "}
								{formatDurationMs(receipt.data.duration_ms)}
							</p>
							<p className="font-data text-(--color-foreground-secondary)">
								路径 {receipt.data.backup_path} · {formatMiB(receipt.data.raw_bytes)} →{" "}
								{formatMiB(receipt.data.compressed_bytes)} ({receipt.data.compression}) · sha256{" "}
								<IdentityText value={receipt.data.sha256} />
							</p>
						</>
					)}
					{receipt.kind === "fallback" && (
						<p className="font-medium">
							fuyao 应急切源回执 · 当前活跃源 <span className="font-data">{receipt.data.active_source}</span>（
							{receipt.data.enabled ? "已接管" : "已恢复主源"}）
							{receipt.data.reason ? ` · 原因：${receipt.data.reason}` : ""}
						</p>
					)}
					{receipt.kind === "prune" && (
						<>
							<p className="font-medium">
								日内缓存清理完成 · 淘汰 <span className="font-data">{receipt.data.evicted_count}</span> 个文件 · 释放{" "}
								<span className="font-data">{formatMiB(receipt.data.bytes_reclaimed)}</span>
							</p>
							<p className="font-data text-(--color-foreground-secondary)">
								扫描 {receipt.data.scanned_files} 个文件 · 清理前 {formatMiB(receipt.data.total_bytes_before)} → 清理后{" "}
								{formatMiB(receipt.data.total_bytes_after)}
								{receipt.data.skipped_due_to_lock ? " · 已跳过正在写入的文件" : ""}
							</p>
						</>
					)}
				</div>
				<Button type="button" size="xs" variant="outline" onClick={onDismiss}>
					关闭回执
				</Button>
			</div>
		</div>
	);
}

export function SystemPage() {
	const healthQuery = useSystemDataHealth();
	const triggerWaveMutation = useSystemTriggerWaveMutation();
	const refetchMutation = useSystemRefetchMutation();
	const doctorMutation = useSystemDoctorMutation();
	const backupMutation = useSystemBackupSqliteMutation();
	const fallbackMutation = useSystemFallbackSourceMutation();
	const pruneCacheMutation = usePruneIntradayCacheMutation();
	const bootstrapStatusQuery = useSystemBootstrapStatus();
	const bootstrapMutation = useSystemBootstrapMutation();
	const [bootstrapStartDate, setBootstrapStartDate] = useState("2025-01-01");
	const [bootstrapEndDate, setBootstrapEndDate] = useState("");

	const [targetDate, setTargetDate] = useState("");
	const [receipt, setReceipt] = useState<ActionReceipt | null>(null);
	const [refetchingKey, setRefetchingKey] = useState<string | null>(null);
	const [triggeringWave, setTriggeringWave] = useState<string | null>(null);
	const [pendingFallbackConfirm, setPendingFallbackConfirm] = useState(false);

	const health = healthQuery.data;
	const backupOutlook =
		health?.core_backup_estimated_bytes != null &&
		health.core_backup_required_free_bytes != null &&
		health.disk_free_bytes != null
			? {
					estimated: health.core_backup_estimated_bytes,
					required: health.core_backup_required_free_bytes,
					free: health.disk_free_bytes,
				}
			: null;
	const fuyaoSource = health?.upstream_sources.find(
		(source) => source.provider === "fuyao" || source.provider === "fuyao_fallback",
	);
	const fuyaoActive = Boolean(fuyaoSource?.active);
	const canToggleFallback =
		!healthQuery.isLoading &&
		!healthQuery.isError &&
		!healthQuery.isFetching &&
		!fallbackMutation.isPending &&
		Boolean(health);

	const handleTriggerWave = (wave: string) => {
		if (triggerWaveMutation.isPending) return;
		const validWave: TriggerWaveActionRequest["wave"] | null =
			wave === "wave4" ||
			wave === "wave1" ||
			wave === "wave2" ||
			wave === "wave3" ||
			wave === "weekly" ||
			wave === "monthly"
				? wave
				: null;
		if (!validWave) return;
		setTriggeringWave(validWave);
		triggerWaveMutation.mutate(
			{
				wave: validWave,
				...(targetDate ? { target_date: targetDate } : {}),
			},
			{
				onSuccess: (data) => setReceipt({ kind: "wave", data }),
				onError: (err) => setReceipt({ kind: "error", message: err instanceof Error ? err.message : "波次触发失败" }),
				onSettled: () => setTriggeringWave(null),
			},
		);
	};

	const handleDoctor = () => {
		doctorMutation.mutate(undefined, {
			onSuccess: (data) => setReceipt({ kind: "doctor", data }),
			onError: (err) => setReceipt({ kind: "error", message: err instanceof Error ? err.message : "体检失败" }),
		});
	};

	const handleBackup = () => {
		backupMutation.mutate(undefined, {
			onSuccess: (data) => setReceipt({ kind: "backup", data }),
			onError: (err) => setReceipt({ kind: "error", message: err instanceof Error ? err.message : "热备失败" }),
		});
	};

	const handlePruneIntradayCache = () => {
		pruneCacheMutation.mutate(
			{ blocking: true },
			{
				onSuccess: (data) => setReceipt({ kind: "prune", data }),
				onError: (err) =>
					setReceipt({ kind: "error", message: err instanceof Error ? err.message : "清理日内缓存失败" }),
			},
		);
	};

	const handleConfirmFallbackToggle = () => {
		if (!canToggleFallback) return;
		const nextEnabled = !fuyaoActive;
		setPendingFallbackConfirm(false);
		fallbackMutation.mutate(
			{ enabled: nextEnabled, reason: nextEnabled ? "operator manual emergency failover" : "restore primary source" },
			{
				onSuccess: (data) => setReceipt({ kind: "fallback", data }),
				onError: (err) => setReceipt({ kind: "error", message: err instanceof Error ? err.message : "切源失败" }),
			},
		);
	};

	const handleDatasetRefetch = (datasetKey: string, wave?: string) => {
		if (refetchMutation.isPending) return;
		setRefetchingKey(datasetKey);
		const validWave =
			wave === "wave4" ||
			wave === "wave1" ||
			wave === "wave2" ||
			wave === "wave3" ||
			wave === "weekly" ||
			wave === "monthly"
				? wave
				: undefined;
		refetchMutation.mutate(
			{
				dataset_key: datasetKey,
				...(targetDate ? { target_date: targetDate } : {}),
				...(validWave ? { wave: validWave } : {}),
			},
			{
				onSuccess: (data) => setReceipt({ kind: "refetch", data }),
				onError: (err) => setReceipt({ kind: "error", message: err instanceof Error ? err.message : "重拉失败" }),
				onSettled: () => setRefetchingKey(null),
			},
		);
	};

	const recommendedRecovery = parseRecoveryAction(health?.recommended_action);

	const handleRecoveryAction = (parsed: ParsedRecoveryAction) => {
		if (parsed.kind === "trigger_wave") {
			handleTriggerWave(parsed.wave);
			return;
		}
		if (parsed.kind === "refetch") {
			const matchedWave = health?.datasets.find((d) => d.dataset_key === parsed.datasetKey)?.wave;
			handleDatasetRefetch(parsed.datasetKey, matchedWave);
			return;
		}
		if (parsed.kind === "restore_primary" && canToggleFallback) {
			setPendingFallbackConfirm(true);
		}
	};

	const isRecoveryPending = (parsed: ParsedRecoveryAction): boolean => {
		if (parsed.kind === "trigger_wave") return triggerWaveMutation.isPending;
		if (parsed.kind === "refetch") return refetchMutation.isPending;
		if (parsed.kind === "restore_primary") return !canToggleFallback;
		return true;
	};

	return (
		<OpsConsoleLayout
			health={
				<div role="status" className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs">
					<div className="flex flex-wrap items-center gap-3">
						<span className="font-semibold text-(--color-foreground)">数据湖与 4 波次运维台</span>
						{health && (
							<>
								<StatusBadge
									label={health.overall_status}
									variant={statusBadgeVariant(health.overall_status)}
									size="sm"
								/>
								<span className="font-data text-(--color-foreground-secondary)">
									QueryClock {health.current_clock.as_of_date} {health.current_clock.phase}
								</span>
								<span className="font-data text-(--color-foreground-secondary)">
									控制库 ditto.sqlite {formatMiB(health.sqlite_size_bytes)} / {formatMiB(health.sqlite_budget_bytes)}
								</span>
							</>
						)}
					</div>
					<div className="flex flex-wrap items-center gap-1.5">
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="system-action-doctor"
							disabled={doctorMutation.isPending}
							onClick={handleDoctor}
						>
							{doctorMutation.isPending ? "体检中…" : "运行 doctor 体检"}
						</Button>
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="system-action-backup"
							disabled={backupMutation.isPending}
							onClick={handleBackup}
						>
							{backupMutation.isPending ? "热备中…" : "SQLite 立即热备"}
						</Button>
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="system-action-fallback"
							disabled={!canToggleFallback}
							onClick={() => setPendingFallbackConfirm((open) => !open)}
						>
							{fuyaoActive ? "切回主源 (关闭 fuyao)" : "fuyao 应急切源"}
						</Button>
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="system-refresh"
							onClick={() => void healthQuery.refetch()}
						>
							刷新状态
						</Button>
					</div>
				</div>
			}
			main={
				<section
					aria-label="数据湖与 4 波次运维总览"
					className="flex h-full flex-col gap-(--section-gap) overflow-y-auto p-(--density-panel-padding)"
				>
					{pendingFallbackConfirm && (
						<div
							role="alertdialog"
							aria-label="确认切换应急数据源"
							data-testid="system-fallback-confirm"
							className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg) p-3 text-xs text-(--color-foreground)"
						>
							<p className="font-medium">
								{fuyaoActive
									? "确认关闭 fuyao 应急源并恢复 Tushare 主源？"
									: "高风险运维操作：确认切换至 fuyao 应急降级数据源？切换期间将标注 L3 降级来源。"}
							</p>
							<div className="flex shrink-0 items-center gap-2">
								<Button
									type="button"
									size="xs"
									variant="default"
									data-testid="system-fallback-confirm-submit"
									disabled={!canToggleFallback}
									onClick={handleConfirmFallbackToggle}
								>
									确认执行
								</Button>
								<Button
									type="button"
									size="xs"
									variant="outline"
									data-testid="system-fallback-confirm-cancel"
									onClick={() => setPendingFallbackConfirm(false)}
								>
									取消
								</Button>
							</div>
						</div>
					)}
					{receipt && <ReceiptBanner receipt={receipt} onDismiss={() => setReceipt(null)} />}

					{healthQuery.isLoading ? (
						<Panel>
							<PanelBody className="p-4" role="status" aria-label="正在加载数据健康状态">
								<LoadingSkeleton variant="table" rows={6} />
							</PanelBody>
						</Panel>
					) : healthQuery.isError ? (
						<Panel>
							<PanelBody className="p-4">
								<p role="alert" className="text-sm text-(--color-risk-critical-fg)">
									无法加载数据健康状态：{healthQuery.error instanceof Error ? healthQuery.error.message : "未知错误"}
								</p>
								<Button
									type="button"
									size="xs"
									variant="outline"
									className="mt-3"
									onClick={() => void healthQuery.refetch()}
								>
									重试
								</Button>
							</PanelBody>
						</Panel>
					) : health ? (
						<>
							{/* Unified V15 Hairline Status Hero (merges duplicate business-status & affected-uses banners) */}
							{(() => {
								const hero = buildBusinessStatusHero(health);
								return (
									<section
										aria-label="系统与用途就绪总览"
										data-testid="system-affected-banner"
										className={`hairline-band rounded-(--radius-card) border p-3 ${
											hero.tone === "critical"
												? "border-(--feedback-banner-critical-border) bg-(--feedback-banner-critical-bg)"
												: hero.tone === "warning" || health.overall_status !== "healthy"
													? "border-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg)"
													: "border-(--border-subtle) bg-(--surface-panel-base)"
										}`}
									>
										<div data-testid="system-business-status-hero">
											<div className="flex flex-wrap items-center justify-between gap-2">
												<div className="flex flex-wrap items-center gap-2">
													<span className="text-xs font-semibold text-(--text-secondary)">现在能做什么</span>
													<h1 className="text-sm font-semibold text-(--color-foreground)">
														{health.lake_initialized === false
															? "数据湖尚未完成初始化"
															: health.overall_status === "healthy"
																? "全链路数据就绪"
																: "当前存在降级或隔离项"}
													</h1>
													<StatusBadge
														label={health.overall_status}
														variant={statusBadgeVariant(health.overall_status)}
														size="sm"
													/>
													<StatusBadge
														label={health.service_alive === false ? "service:down" : "service:alive"}
														variant={health.service_alive === false ? "critical" : "healthy"}
														size="sm"
													/>
												</div>
												<span className="font-data text-xs text-(--color-foreground-secondary)">
													最近可用日 {health.latest_available_date ?? "—"} · {health.datasets.length} 张数据湖表 ·{" "}
													{health.anomalies.length} 条隔离记录 · {health.drift_logs.length} 条漂移日志
												</span>
											</div>
											<p className="mt-1 text-sm font-semibold text-(--text-primary)">{hero.headline}</p>
											<p className="mt-0.5 text-xs text-(--text-secondary)">{hero.detail}</p>
										</div>
										{recommendedRecovery && (
											<div
												data-testid="system-recommended-action"
												className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-(--radius-2) border border-(--color-border-subtle) bg-(--color-surface-1) px-2.5 py-1.5 text-xs"
											>
												<span className="text-(--color-foreground)">建议修复：{recommendedRecovery.description}</span>
												{recommendedRecovery.buttonLabel && (
													<Button
														type="button"
														size="xs"
														variant="default"
														data-testid="system-recommended-action-btn"
														disabled={isRecoveryPending(recommendedRecovery)}
														onClick={() => handleRecoveryAction(recommendedRecovery)}
													>
														{recommendedRecovery.buttonLabel}
													</Button>
												)}
											</div>
										)}
										{health.affected_uses && health.affected_uses.length > 0 ? (
											<ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-(--color-foreground)">
												{health.affected_uses.map((item) => (
													<li key={item}>{item}</li>
												))}
											</ul>
										) : (
											<p className="mt-1.5 text-xs text-(--color-foreground-secondary)">
												当前全链路可用，无受影响研究或行情用途。
											</p>
										)}
										{health.use_readiness && health.use_readiness.length > 0 && (
											<div
												data-testid="system-use-readiness"
												className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-5"
											>
												{health.use_readiness.map((useItem) => (
													<article
														key={useItem.use_key}
														data-testid={`system-use-${useItem.use_key}`}
														className="rounded-(--radius-2) border border-(--color-border-subtle) bg-(--color-surface-1) p-2 text-xs"
													>
														<div className="flex items-center justify-between gap-1.5">
															<span className="font-semibold text-(--color-foreground)">{useItem.label}</span>
															<StatusBadge
																label={useItem.status}
																variant={statusBadgeVariant(useItem.status)}
																size="sm"
															/>
														</div>
														<p className="mt-1 font-data text-(--color-foreground-secondary)">
															可用日 {useItem.latest_available_date ?? "—"}
														</p>
														{useItem.missing_datasets && useItem.missing_datasets.length > 0 && (
															<p className="mt-0.5 truncate font-data text-(--color-risk-warning-fg)">
																缺：{useItem.missing_datasets.join(", ")}
															</p>
														)}
														{(() => {
															const useRecovery = parseRecoveryAction(useItem.recovery_action);
															if (!useRecovery) return null;
															return useRecovery.buttonLabel ? (
																<div className="mt-1.5">
																	<Button
																		type="button"
																		size="xs"
																		variant="outline"
																		data-testid={`system-use-recover-${useItem.use_key}`}
																		disabled={isRecoveryPending(useRecovery)}
																		onClick={() => handleRecoveryAction(useRecovery)}
																	>
																		{useRecovery.buttonLabel}
																	</Button>
																</div>
															) : (
																<p className="mt-0.5 truncate font-data text-(--color-foreground-tertiary)">
																	修复：{useRecovery.description}
																</p>
															);
														})()}
													</article>
												))}
											</div>
										)}
									</section>
								);
							})()}

							{/* 单进程运行时状态：嵌入式调度器、3 库迁移状态与最近分级热备回执 */}
							{(health.scheduler || health.latest_backup || (health.databases && health.databases.length > 0)) && (
								<section
									aria-label="单进程运行时与热备状态"
									data-testid="system-runtime-strip"
									className="grid grid-cols-1 gap-(--density-gutter) md:grid-cols-3"
								>
									{health.scheduler && (
										<article
											data-testid="system-scheduler-card"
											className="rounded-md border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs"
										>
											<div className="flex items-center justify-between gap-2">
												<span className="font-semibold text-(--color-foreground)">嵌入式调度器 (APScheduler)</span>
												<StatusBadge
													label={health.scheduler.alive ? "running" : "stopped"}
													variant={health.scheduler.alive ? "healthy" : "critical"}
													size="sm"
												/>
											</div>
											<div className="mt-2 space-y-1 font-data text-(--color-foreground-secondary)">
												<p>
													心跳 {formatIsoShort(health.scheduler.heartbeat_at)} · 时区 {health.scheduler.timezone}
												</p>
												<p>
													活动波次 {health.scheduler.active_wave ?? "空闲"}
													{health.scheduler.last_catchup_at
														? ` · 补跑 ${formatIsoShort(health.scheduler.last_catchup_at)}`
														: ""}
												</p>
												{health.scheduler.last_alert_summary && (
													<p className="truncate text-(--color-risk-warning-fg)">
														最近告警：{health.scheduler.last_alert_summary}
													</p>
												)}
											</div>
										</article>
									)}

									{health.latest_backup && (
										<article
											data-testid="system-backup-card"
											className="rounded-md border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs"
										>
											<div className="flex items-center justify-between gap-2">
												<span className="font-semibold text-(--color-foreground)">每日分级热备回执</span>
												<StatusBadge
													label={health.latest_backup.status}
													variant={statusBadgeVariant(health.latest_backup.status)}
													size="sm"
												/>
											</div>
											<div className="mt-2 space-y-1 font-data text-(--color-foreground-secondary)">
												<p>
													档位 {health.latest_backup.profile ?? "—"} · 库{" "}
													{health.latest_backup.included_dbs && health.latest_backup.included_dbs.length > 0
														? health.latest_backup.included_dbs.join(", ")
														: "—"}
												</p>
												<p>
													巡检 {formatIsoShort(health.latest_backup.checked_at)} · 体积{" "}
													{health.latest_backup.compressed_bytes != null
														? formatMiB(health.latest_backup.compressed_bytes)
														: "—"}{" "}
													· 保留 {health.latest_backup.retained_archives ?? 0} 份
												</p>
												{health.latest_backup.error && (
													<p className="truncate text-(--color-risk-critical-fg)">错误：{health.latest_backup.error}</p>
												)}
											</div>
										</article>
									)}

									{health.databases && health.databases.length > 0 && (
										<article
											data-testid="system-databases-card"
											className="rounded-md border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs"
										>
											<div className="flex items-center justify-between gap-2">
												<span className="font-semibold text-(--color-foreground)">SQLite 三库探针</span>
												<StatusBadge
													label={health.databases.every((db) => db.ok) ? "healthy" : "critical"}
													variant={health.databases.every((db) => db.ok) ? "healthy" : "critical"}
													size="sm"
												/>
											</div>
											<ul className="mt-2 space-y-1 font-data text-(--color-foreground-secondary)">
												{health.databases.map((db) => (
													<li key={db.name} className="flex items-center justify-between gap-2">
														<span className="text-(--color-foreground)">
															{db.name}.sqlite (v{db.user_version})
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
															? "mt-2 font-data text-(--color-risk-critical-fg)"
															: "mt-2 font-data text-(--color-foreground-secondary)"
													}
												>
													核心热备预估 {formatMiB(backupOutlook.estimated)} · 需空闲 {formatMiB(backupOutlook.required)}{" "}
													· 磁盘可用 {formatMiB(backupOutlook.free)}
												</p>
											)}
										</article>
									)}
								</section>
							)}

							{/* 第 2 层：4 波次调度时间轴（含 08:00–23:00 等比例时钟轴） */}
							<Panel data-testid="system-waves-timeline" className="shrink-0">
								<PanelHeader
									title="4 波次调度时间轴"
									subtitle="按上海时区解耦调度（Wave 4 盘前 · Wave 1 盘后行情 · Wave 2 晚间信号 · Wave 3 稽核与热备）"
								/>
								<PanelBody scrollable={false} className="space-y-3 p-3">
									<ProportionalWaveClockAxis waves={health.waves} />
									<div className="grid grid-cols-1 gap-(--density-gutter) md:grid-cols-2 xl:grid-cols-4">
										{health.waves.map((wave) => (
											<article
												key={wave.wave}
												data-testid={`system-wave-${wave.wave}`}
												className="rounded-md border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
											>
												<div className="flex items-center justify-between gap-2">
													<span className="text-xs font-semibold text-(--color-foreground)">{wave.label}</span>
													<StatusBadge
														label={wave.latest_status}
														variant={statusBadgeVariant(wave.latest_status)}
														size="sm"
													/>
												</div>
												<div className="mt-2 flex items-baseline justify-between font-data text-xs text-(--color-foreground-secondary)">
													<span>计划 {wave.schedule_time_shanghai}</span>
													<span className="text-(--color-foreground)">
														{wave.ready_datasets}/{wave.total_datasets} 就绪
													</span>
												</div>
												<div className="mt-1 flex items-center justify-between font-data text-xs text-(--color-foreground-tertiary)">
													<span>最近 {formatIsoShort(wave.last_run_at)}</span>
													<span>耗时 {formatDurationMs(wave.last_duration_ms)}</span>
												</div>
												<div className="mt-1.5 flex items-center justify-between gap-2 font-data text-xs text-(--color-foreground-tertiary)">
													<span>下次 {formatIsoShort(wave.next_run_at)}</span>
													<Button
														type="button"
														size="xs"
														variant="outline"
														data-testid={`system-trigger-wave-${wave.wave}`}
														disabled={triggerWaveMutation.isPending}
														onClick={() => handleTriggerWave(wave.wave)}
													>
														{triggeringWave === wave.wave ? "触发中…" : "手动触发"}
													</Button>
												</div>
												{wave.failed_datasets && wave.failed_datasets.length > 0 && (
													<p className="mt-1.5 truncate font-data text-xs text-(--color-risk-warning-fg)">
														异常：{wave.failed_datasets.join(", ")}
													</p>
												)}
											</article>
										))}
									</div>
								</PanelBody>
							</Panel>

							{/* 日内数据源延时、熔断器与缓存配额治理 */}
							{health.intraday && (
								<IntradayHealthPanel
									intraday={health.intraday}
									pruning={pruneCacheMutation.isPending}
									onPrune={handlePruneIntradayCache}
								/>
							)}

							{/* 26 表冷启动一键历史回补与实时进度面板 (Stage A3B / local-199) */}
							<Panel data-testid="system-bootstrap-panel" className="shrink-0">
								<PanelHeader
									title="冷启动 26 表全量历史回补"
									subtitle="按注册的 26 张 Parquet 黄金湖表逐表回补历史区间，并实时汇报完成进度与单表状态"
								/>
								<PanelBody scrollable={false} className="space-y-3 p-3 text-xs">
									<div className="flex flex-wrap items-end gap-2">
										<label className="grid gap-1 text-(--text-secondary)">
											回补起始日
											<input
												aria-label="回补起始日"
												data-testid="system-bootstrap-start-date"
												type="date"
												value={bootstrapStartDate}
												onChange={(e) => setBootstrapStartDate(e.currentTarget.value)}
												className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) px-2 py-1 font-data text-xs text-(--text-primary)"
											/>
										</label>
										<label className="grid gap-1 text-(--text-secondary)">
											回补截至日（留空至今日）
											<input
												aria-label="回补截至日"
												data-testid="system-bootstrap-end-date"
												type="date"
												value={bootstrapEndDate}
												onChange={(e) => setBootstrapEndDate(e.currentTarget.value)}
												className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) px-2 py-1 font-data text-xs text-(--text-primary)"
											/>
										</label>
										<Button
											type="button"
											size="sm"
											data-testid="system-bootstrap-start-btn"
											disabled={
												bootstrapMutation.isPending ||
												bootstrapStatusQuery.data?.status === "running" ||
												!bootstrapStartDate
											}
											onClick={() => {
												bootstrapMutation.mutate({
													start_date: bootstrapStartDate,
													end_date: bootstrapEndDate || null,
													run_async: true,
												});
											}}
										>
											{bootstrapStatusQuery.data?.status === "running"
												? "回补运行中…"
												: bootstrapMutation.isPending
													? "启动中…"
													: "启动 26 表历史回补"}
										</Button>
										{bootstrapStatusQuery.data && (
											<span
												data-testid="system-bootstrap-summary"
												className="font-data tabular-nums text-(--text-secondary)"
											>
												状态：{bootstrapStatusQuery.data.status} · {bootstrapStatusQuery.data.completed_datasets}/
												{bootstrapStatusQuery.data.total_datasets} 表完成（
												{bootstrapStatusQuery.data.progress_pct.toFixed(1)}%）
												{bootstrapStatusQuery.data.current_dataset
													? ` · 当前：${bootstrapStatusQuery.data.current_dataset}`
													: ""}
											</span>
										)}
									</div>
									{bootstrapStatusQuery.data && bootstrapStatusQuery.data.status !== "idle" && (
										<div className="space-y-1.5">
											<progress
												aria-label="26 表历史回补进度"
												data-testid="system-bootstrap-progress"
												max={100}
												value={Math.max(0, Math.min(100, bootstrapStatusQuery.data.progress_pct))}
												className="h-2 w-full accent-(--brand-accent)"
											/>
											{bootstrapStatusQuery.data.error && (
												<p role="alert" className="text-(--status-warn-fg)">
													{bootstrapStatusQuery.data.error}
												</p>
											)}
										</div>
									)}
								</PanelBody>
							</Panel>

							{/* 第 3 层：黄金湖表水位矩阵 + 真·定点重拉 */}
							<Panel data-info-level="l1" data-info-unit="lake-watermarks" className="shrink-0">
								<PanelHeader
									title="Tier 1 黄金湖表水位矩阵"
									subtitle="每张物理 Parquet 表的最新业务日、行数、代次与真实定点重拉入口"
									actions={
										<label className="flex items-center gap-1.5 text-xs text-(--color-foreground-secondary)">
											<span>重拉目标日</span>
											<input
												type="date"
												data-testid="system-refetch-date"
												value={targetDate}
												onChange={(event) => setTargetDate(event.target.value)}
												className="rounded border border-(--color-border) bg-(--color-surface-1) px-2 py-0.5 font-data text-xs text-(--color-foreground)"
											/>
										</label>
									}
								/>
								<PanelBody>
									<DittoTable
										tableId="system-watermarks"
										caption="Tier 1 黄金湖表水位矩阵"
										tableAriaLabel="Tier 1 黄金湖表水位矩阵"
										tableTestId="system-watermarks-table"
										rows={health.datasets}
										columns={
											[
												{
													id: "dataset_key",
													header: "数据集",
													sticky: true,
													alwaysVisible: true,
													sortable: true,
													sortKey: "dataset_key",
													render: (d) => (
														<span className="font-data font-medium text-(--color-foreground)">{d.dataset_key}</span>
													),
												},
												{
													id: "family",
													header: "数据域",
													sortable: true,
													sortKey: "family",
													render: (d) => <span className="text-(--color-foreground-secondary)">{d.family}</span>,
												},
												{
													id: "wave",
													header: "波次",
													sortable: true,
													sortKey: "wave",
													render: (d) => (
														<span className="font-data text-(--color-foreground-secondary)">{d.wave}</span>
													),
												},
												{
													id: "latest_business_date",
													header: "最新业务日",
													sortable: true,
													sortKey: "latest_business_date",
													render: (d) => (
														<span className="font-data tabular-nums text-(--color-foreground)">
															{d.latest_business_date ?? "—"}
														</span>
													),
												},
												{
													id: "row_count",
													header: "行数",
													numeric: true,
													sortable: true,
													sortKey: "row_count",
													render: (d) => d.row_count.toLocaleString("en-US"),
												},
												{
													id: "lake_generation_id",
													header: "代次",
													numeric: true,
													sortable: true,
													sortKey: "lake_generation_id",
													render: (d) => (
														<span className="font-data text-(--color-foreground-secondary)">
															g{d.lake_generation_id}
														</span>
													),
												},
												{
													id: "source",
													header: "来源",
													sortKey: "source",
													render: (d) => (
														<span className="font-data text-(--color-foreground-secondary)">{d.source}</span>
													),
												},
												{
													id: "status",
													header: "状态",
													sortable: true,
													sortKey: "status",
													render: (d) => (
														<div className="flex flex-wrap items-center gap-1.5">
															<StatusBadge label={d.status} variant={statusBadgeVariant(d.status)} size="sm" />
															{d.degraded_reason && (
																<span className="text-(--color-foreground-secondary)">{d.degraded_reason}</span>
															)}
														</div>
													),
												},
												{
													id: "action",
													header: "操作",
													numeric: true,
													render: (d) => (
														<Button
															type="button"
															size="xs"
															variant="outline"
															data-testid={`system-refetch-${d.dataset_key}`}
															disabled={refetchMutation.isPending}
															onClick={() => handleDatasetRefetch(d.dataset_key, d.wave)}
														>
															{refetchingKey === d.dataset_key ? "重拉中…" : "定点重拉"}
														</Button>
													),
												},
											] satisfies readonly DittoTableColumn<(typeof health.datasets)[number]>[]
										}
										getRowKey={(d) => d.dataset_key}
										showPresetBar={false}
										emptyMessage="当前尚无已登记的数据湖表水位记录"
									/>
								</PanelBody>
							</Panel>

							{/* 第 4 层：dq_anomalies 隔离表 */}
							<Panel data-info-level="l2" data-info-unit="dq-anomalies" className="shrink-0">
								<PanelHeader
									title="dq_anomalies 质量隔离表"
									subtitle="L1 拒写 / L2 行隔离 / L3 降级披露（绝不静默丢弃或用假数据填充）"
								/>
								<PanelBody>
									<DittoTable
										tableId="system-dq-anomalies"
										caption="dq_anomalies 质量隔离表"
										tableAriaLabel="dq_anomalies 质量隔离表"
										tableTestId="system-anomalies-table"
										rows={health.anomalies}
										columns={
											[
												{
													id: "severity",
													header: "级别",
													alwaysVisible: true,
													sortable: true,
													sortKey: "severity",
													render: (a) => (
														<StatusBadge label={a.severity} variant={statusBadgeVariant(a.severity)} size="sm" />
													),
												},
												{
													id: "dataset_key",
													header: "数据集",
													alwaysVisible: true,
													sortable: true,
													sortKey: "dataset_key",
													render: (a) => <span className="font-data text-(--color-foreground)">{a.dataset_key}</span>,
												},
												{
													id: "instrument",
													header: "标的",
													accessor: (a) => a.ts_code ?? (a.instrument_id ? `#${a.instrument_id}` : ""),
													render: (a) => (
														<span className="font-data text-(--color-foreground-secondary)">
															{a.ts_code ?? (a.instrument_id ? `#${a.instrument_id}` : "—")}
														</span>
													),
												},
												{
													id: "trade_date",
													header: "交易日",
													sortable: true,
													sortKey: "trade_date",
													render: (a) => (
														<span className="font-data tabular-nums text-(--color-foreground-secondary)">
															{a.trade_date ?? "—"}
														</span>
													),
												},
												{
													id: "rule_code",
													header: "规则码",
													sortKey: "rule_code",
													render: (a) => (
														<span className="font-data text-(--color-foreground-secondary)">{a.rule_code}</span>
													),
												},
												{
													id: "reason",
													header: "原因",
													render: (a) => <span className="text-(--color-foreground)">{a.reason}</span>,
												},
												{
													id: "disposition",
													header: "处置状态",
													sortKey: "disposition",
													render: (a) => (
														<span className="font-data text-(--color-foreground-secondary)">{a.disposition}</span>
													),
												},
											] satisfies readonly DittoTableColumn<(typeof health.anomalies)[number]>[]
										}
										getRowKey={(a) => String(a.anomaly_id)}
										showPresetBar={false}
										emptyMessage="当前无未处理的数据质量隔离记录"
									/>
								</PanelBody>
							</Panel>

							{/* 第 5 层：historical_drift_log 面板 */}
							<Panel data-testid="system-drift-panel" className="shrink-0">
								<PanelHeader
									title="historical_drift_log 历史漂移审计"
									subtitle="记录上游对历史分区静默改写或修订的精确行数差异"
								/>
								<PanelBody>
									<DittoTable
										tableId="system-drift-logs"
										caption="historical_drift_log 历史漂移审计"
										tableAriaLabel="historical_drift_log 历史漂移审计"
										rows={health.drift_logs}
										columns={
											[
												{
													id: "dataset_key",
													header: "数据集",
													sticky: true,
													alwaysVisible: true,
													sortable: true,
													sortKey: "dataset_key",
													render: (d) => <span className="font-data text-(--color-foreground)">{d.dataset_key}</span>,
												},
												{
													id: "partition_key",
													header: "分区",
													sortKey: "partition_key",
													render: (d) => (
														<span className="font-data text-(--color-foreground-secondary)">{d.partition_key}</span>
													),
												},
												{
													id: "range",
													header: "业务日范围",
													sortKey: "business_date_min",
													render: (d) => (
														<span className="font-data tabular-nums text-(--color-foreground-secondary)">
															{d.business_date_min ?? "—"} → {d.business_date_max ?? "—"}
														</span>
													),
												},
												{
													id: "diff",
													header: "新增 / 删除 / 改写",
													numeric: true,
													render: (d) => (
														<span className="font-data tabular-nums text-(--color-foreground)">
															+{d.rows_added} / −{d.rows_removed} / ~{d.rows_modified}
														</span>
													),
												},
												{
													id: "sample_keys",
													header: "样例键",
													render: (d) => (
														<span className="font-data text-(--color-foreground-secondary)">
															{d.sample_keys?.join(", ") || "—"}
														</span>
													),
												},
												{
													id: "recorded_at",
													header: "记录时间",
													sortable: true,
													sortKey: "recorded_at",
													render: (d) => (
														<span className="font-data text-(--color-foreground-secondary)">
															{formatIsoShort(d.recorded_at)}
														</span>
													),
												},
											] satisfies readonly DittoTableColumn<(typeof health.drift_logs)[number]>[]
										}
										getRowKey={(d) => String(d.drift_id)}
										showPresetBar={false}
										emptyMessage="近期未检测到上游历史分区静默漂移"
									/>
								</PanelBody>
							</Panel>
						</>
					) : null}
				</section>
			}
		/>
	);
}
