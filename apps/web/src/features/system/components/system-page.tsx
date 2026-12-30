import { useEffect, useMemo, useState } from "react";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { WorkspaceSplitLayout } from "@/components/layout";
import { StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { SegmentedControl, type SegmentedOption } from "@/components/ui/segmented-control";
import { describeApiError } from "@/lib/api-error-text";
import type { TriggerWaveActionRequest } from "../api/system";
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
import { useWaveInspection } from "../hooks/use-wave-inspection";
import type { ParsedRecoveryAction } from "../lib/recovery-action";
import { formatMiB, type SystemTab, statusBadgeVariant, statusLabelZh } from "../lib/system-format";
import { useUnconfirmedWaves } from "../stores/wave-inspection-store";
import { SystemOverviewLeft } from "./system-overview-left";
import { SystemOverviewRight } from "./system-overview-right";
import { type ActionReceipt, actionFailure, SystemReceiptBanner } from "./system-receipt-banner";
import { SystemDqAnomaliesTab, SystemDriftLogTab, SystemWatermarksTab } from "./system-secondary-tabs";
import { schedulerEvidence } from "./wave-evidence";

export interface SystemPageProps {
	readonly activeTab?: SystemTab | undefined;
	readonly onTabChange?: ((tab: SystemTab) => void) | undefined;
}

export function SystemPage({ activeTab: controlledTab, onTabChange }: SystemPageProps = {}) {
	const healthQuery = useSystemDataHealth();
	const triggerWaveMutation = useSystemTriggerWaveMutation();
	const refetchMutation = useSystemRefetchMutation();
	const doctorMutation = useSystemDoctorMutation();
	const backupMutation = useSystemBackupSqliteMutation();
	const fallbackMutation = useSystemFallbackSourceMutation();
	const pruneCacheMutation = usePruneIntradayCacheMutation();
	const bootstrapStatusQuery = useSystemBootstrapStatus();
	const bootstrapMutation = useSystemBootstrapMutation();
	const refreshSystem = () => {
		void healthQuery.refetch();
		if (!bootstrapMutation.isPending) void bootstrapStatusQuery.refetch();
	};
	const bootstrapIssue = bootstrapStatusQuery.isPaused
		? "连接暂停，历史回补进度待核。"
		: bootstrapStatusQuery.isError
			? `历史回补进度${describeApiError(bootstrapStatusQuery.error)}`
			: null;
	// A cached idle state cannot authorize another start while the current job is being checked.
	const bootstrapStatus =
		bootstrapIssue ||
		bootstrapMutation.isPending ||
		(bootstrapStatusQuery.isFetching && bootstrapStatusQuery.data?.status !== "running")
			? undefined
			: bootstrapStatusQuery.data;

	const [internalTab, setInternalTab] = useState<SystemTab>(controlledTab ?? "overview");
	const activeTab = controlledTab ?? internalTab;
	const handleTabChange = (next: SystemTab) => {
		setInternalTab(next);
		onTabChange?.(next);
	};

	const [bootstrapStartDate, setBootstrapStartDate] = useState("2025-01-01");
	const [bootstrapEndDate, setBootstrapEndDate] = useState("");
	const [targetDate, setTargetDate] = useState("");
	const [receipt, setReceipt] = useState<ActionReceipt | null>(null);
	const [refetchingKey, setRefetchingKey] = useState<string | null>(null);
	const [triggeringWave, setTriggeringWave] = useState<string | null>(null);
	const [pendingFallbackConfirm, setPendingFallbackConfirm] = useState(false);

	// A failed refetch retains data in the query cache. Never present those readings as current.
	const health = healthQuery.isError || healthQuery.isPaused ? undefined : healthQuery.data;
	useEffect(() => {
		if (!health) setPendingFallbackConfirm(false);
	}, [health]);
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

	const { selected: selectedWave, selectWave, changed, context } = useWaveInspection(health);

	const tabOptions = useMemo<readonly SegmentedOption<SystemTab>[]>(
		() => [
			{ value: "overview", label: "运行总览", testId: "system-tab-overview" },
			{
				value: "watermarks",
				label: "表水位矩阵",
				badge: health ? health.datasets.length : undefined,
				testId: "system-tab-watermarks",
			},
			{
				value: "dq",
				label: "DQ 隔离",
				badge: health ? (health.total_unresolved_count ?? health.anomalies.length) : undefined,
				testId: "system-tab-dq",
			},
			{
				value: "drift",
				label: "漂移日志",
				badge: health ? health.drift_logs.length : undefined,
				testId: "system-tab-drift",
			},
		],
		[health],
	);

	const unconfirmed = useUnconfirmedWaves();
	const [checkedWave, setCheckedWave] = useState<{ wave: string; day: string | null } | null>(null);
	const waveBlocked = (wave: string) =>
		triggerWaveMutation.isPending || unconfirmed.includes(wave) || health?.scheduler?.active_wave === wave;
	const handleTriggerWave = (wave: string) => {
		if (waveBlocked(wave)) return;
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
			{ wave: validWave },
			{
				onSuccess: (data) => setReceipt({ kind: "wave", data }),
				onError: (err) => setReceipt(actionFailure(`触发波次（${validWave}）`, "表水位矩阵与波次记录", err)),
				onSettled: () => setTriggeringWave(null),
			},
		);
	};

	const handleDoctor = () => {
		doctorMutation.mutate(undefined, {
			onSuccess: (data) => setReceipt({ kind: "doctor", data }),
			onError: (err) => setReceipt(actionFailure("系统体检", "运行总览的本地数据存储", err)),
		});
	};

	const handleBackup = () => {
		backupMutation.mutate(undefined, {
			onSuccess: (data) => setReceipt({ kind: "backup", data }),
			onError: (err) => setReceipt(actionFailure("本地热备", "运行总览的每日分级热备回执与备份目录", err)),
		});
	};

	const handlePruneIntradayCache = () => {
		pruneCacheMutation.mutate(
			{ blocking: true },
			{
				onSuccess: (data) => setReceipt({ kind: "prune", data }),
				onError: (err) => setReceipt(actionFailure("清理日内缓存", "运行总览的日内通道与行情缓存", err)),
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
				onError: (err) => setReceipt(actionFailure(nextEnabled ? "应急切源" : "切回主源", "设置中的「数据连接」", err)),
			},
		);
	};

	const handleDatasetRefetch = (datasetKey: string, wave?: string, date?: string) => {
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
				...(date ? { target_date: date } : {}),
				...(validWave ? { wave: validWave } : {}),
			},
			{
				onSuccess: (data) => setReceipt({ kind: "refetch", data }),
				onError: (err) =>
					setReceipt(
						actionFailure(`定点重拉（${datasetKey}${date ? ` · ${date}` : ""}）`, "表水位矩阵的业务日和代次", err),
					),
				onSettled: () => setRefetchingKey(null),
			},
		);
	};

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
		if (parsed.kind === "trigger_wave") return waveBlocked(parsed.wave);
		if (parsed.kind === "refetch") return refetchMutation.isPending;
		if (parsed.kind === "restore_primary") return !canToggleFallback;
		return true;
	};

	const header = (
		<div className="flex flex-col">
			<div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-xs">
				<div className="flex flex-wrap items-center gap-3">
					<h1 className="ditto-page-title font-semibold text-(--text-primary)">数据与调度</h1>
					<SegmentedControl
						ariaLabel="数据与调度视图切换"
						size="xs"
						options={tabOptions}
						value={activeTab}
						onValueChange={handleTabChange}
						testId="system-tab-switcher"
					/>
					{health && (
						<div className="hidden items-center gap-2 xl:flex">
							<StatusBadge
								label={statusLabelZh(health.overall_status)}
								variant={statusBadgeVariant(health.overall_status)}
								size="sm"
							/>
							<span className="font-data tabular-nums text-(--text-tertiary)">
								本地库 {formatMiB(health.sqlite_size_bytes)} / {formatMiB(health.sqlite_budget_bytes)}
							</span>
						</div>
					)}
				</div>
				<div className="flex flex-wrap items-center gap-1.5">
					<Button type="button" size="xs" variant="secondary" data-testid="system-refresh" onClick={refreshSystem}>
						只读刷新
					</Button>
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="system-action-doctor"
						disabled={doctorMutation.isPending}
						onClick={handleDoctor}
					>
						{doctorMutation.isPending ? "体检中…" : "doctor 体检"}
					</Button>
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="system-action-backup"
						disabled={backupMutation.isPending}
						onClick={handleBackup}
					>
						{backupMutation.isPending ? "热备中…" : "立即热备"}
					</Button>
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="system-action-fallback"
						disabled={!canToggleFallback}
						onClick={() => setPendingFallbackConfirm((open) => !open)}
					>
						{fuyaoActive ? "切回主源" : "应急切源"}
					</Button>
				</div>
			</div>
			{health && (changed || (activeTab === "watermarks" && context)) && (
				<p role="status" className="px-4 pb-1 text-sm font-medium text-(--text-primary)">
					{changed ?? `正在核对 ${context}`}
				</p>
			)}
			{pendingFallbackConfirm && health && (
				<div
					role="alertdialog"
					aria-label="确认切换应急数据源"
					data-testid="system-fallback-confirm"
					className="flex flex-wrap items-center justify-between gap-3 border-t border-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg) px-4 py-2 text-xs text-(--text-primary)"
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
			{unconfirmed.map((wave) => {
				const current = health?.waves?.find((entry) => entry.wave === wave);
				const canRelease =
					checkedWave?.wave === wave &&
					selectedWave?.wave === wave &&
					checkedWave.day === (selectedWave.expected_business_date ?? null) &&
					selectedWave.latest_status !== "running" &&
					schedulerEvidence(health?.scheduler).verified &&
					health?.scheduler?.active_wave === null;
				return (
					<div key={wave} className="flex flex-wrap items-center gap-2 px-4 py-1 text-sm text-(--status-warn-fg)">
						<span>{current?.label ?? wave} 回执待核，暂停重复执行。请核对运行记录和表水位，待调度空闲后确认。</span>
						<Button
							type="button"
							size="xs"
							variant="outline"
							disabled={healthQuery.isFetching}
							onClick={async () => {
								setCheckedWave(null);
								selectWave(wave);
								handleTabChange("overview");
								const result = await healthQuery.refetch();
								if (result.isSuccess && !result.isPaused && current) {
									setCheckedWave({ wave, day: current.expected_business_date ?? null });
								}
							}}
						>
							核对 {wave} 进度
						</Button>
						{canRelease && (
							<Button
								type="button"
								size="xs"
								variant="outline"
								disabled={healthQuery.isFetching}
								onClick={() => {
									setCheckedWave(null);
									useUnconfirmedWaves.setState((waves) => waves.filter((key) => key !== wave), true);
								}}
							>
								已核实 {wave} 未在执行
							</Button>
						)}
					</div>
				);
			})}
			{receipt && <SystemReceiptBanner receipt={receipt} onDismiss={() => setReceipt(null)} />}
		</div>
	);

	if (healthQuery.isLoading) {
		return (
			<section aria-label="数据与调度" className="flex h-full flex-col bg-(--surface-panel-base)">
				<div className="border-b border-(--border-subtle)">{header}</div>
				<div className="p-(--density-panel-padding)" role="status" aria-label="正在加载数据健康状态">
					<LoadingSkeleton variant="table" rows={6} />
				</div>
			</section>
		);
	}

	if (!health) {
		return (
			<section aria-label="数据与调度" className="flex h-full flex-col bg-(--surface-panel-base)">
				<div className="border-b border-(--border-subtle)">{header}</div>
				<div className="p-(--density-panel-padding)">
					<p role="alert" className="text-sm text-(--status-danger-fg)">
						无法加载数据健康状态，暂时无法确认数据截止日和调度进度。
					</p>
					<p className="mt-2 max-w-prose text-sm text-(--text-secondary)">
						仍可核对已下载的报告。确认本地服务可用后重试，再到「表水位矩阵」核对业务日。重试只读取状态，不会启动补跑。
					</p>
					<details className="mt-2 max-w-prose text-xs text-(--text-secondary)">
						<summary className="cursor-pointer">诊断详情</summary>
						<p className="mt-1 wrap-anywhere">
							{healthQuery.isPaused
								? "连接暂停，恢复后重新读取。"
								: describeApiError(healthQuery.error, "请检查本地后端服务")}
						</p>
					</details>
					<Button type="button" size="xs" variant="outline" className="mt-3" onClick={refreshSystem}>
						重试
					</Button>
				</div>
			</section>
		);
	}

	if (activeTab === "overview") {
		return (
			<WorkspaceSplitLayout
				header={header}
				splitColumns="58fr 42fr"
				left={
					<SystemOverviewLeft
						health={health}
						selectedWaveKey={selectedWave?.wave ?? null}
						triggeringWave={triggeringWave}
						waveBlocked={waveBlocked}
						onSelectWave={selectWave}
						onTriggerWave={handleTriggerWave}
						onRecoveryAction={handleRecoveryAction}
						isRecoveryPending={isRecoveryPending}
					/>
				}
				right={
					<SystemOverviewRight
						health={health}
						selectedWave={selectedWave}
						onInspectWatermarks={() => {
							if (selectedWave) selectWave(selectedWave.wave);
							handleTabChange("watermarks");
						}}
						pruningCache={pruneCacheMutation.isPending}
						bootstrapStatus={bootstrapStatus}
						bootstrapIssue={bootstrapIssue}
						onRetryBootstrapStatus={() => void bootstrapStatusQuery.refetch()}
						bootstrapStartDate={bootstrapStartDate}
						bootstrapEndDate={bootstrapEndDate}
						bootstrapPending={bootstrapMutation.isPending}
						onBootstrapStartDateChange={setBootstrapStartDate}
						onBootstrapEndDateChange={setBootstrapEndDate}
						onStartBootstrap={() => {
							bootstrapMutation.mutate(
								{
									start_date: bootstrapStartDate,
									end_date: bootstrapEndDate || null,
									run_async: true,
								},
								{
									onSuccess: () => {
										setReceipt((current) =>
											current === receipt && current?.kind === "error" && current.source === "bootstrap"
												? null
												: current,
										);
									},
									onError: (err) => {
										setReceipt({ ...actionFailure("历史回补", "运行总览的历史回补进度", err), source: "bootstrap" });
									},
								},
							);
						}}
						onPruneIntradayCache={handlePruneIntradayCache}
					/>
				}
			/>
		);
	}

	return (
		<section aria-label="数据与调度" className="flex h-full flex-col overflow-hidden bg-(--surface-panel-base)">
			<div className="shrink-0 border-b border-(--border-subtle)">{header}</div>
			<div className="min-h-0 flex-1 overflow-hidden">
				{activeTab === "watermarks" && (
					<SystemWatermarksTab
						datasets={health.datasets}
						targetDate={targetDate}
						refetchPending={refetchMutation.isPending}
						refetchingKey={refetchingKey}
						onTargetDateChange={setTargetDate}
						onRefetchDataset={(datasetKey, wave) => handleDatasetRefetch(datasetKey, wave, targetDate)}
					/>
				)}
				{activeTab === "dq" && <SystemDqAnomaliesTab anomalies={health.anomalies} />}
				{activeTab === "drift" && <SystemDriftLogTab driftLogs={health.drift_logs} />}
			</div>
		</section>
	);
}
