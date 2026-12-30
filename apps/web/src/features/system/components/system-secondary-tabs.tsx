import { useState } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import type { SystemDataHealth } from "../api/system";
import { formatIsoShort, statusBadgeVariant, statusLabelZh } from "../lib/system-format";

export interface SystemWatermarksTabProps {
	readonly datasets: SystemDataHealth["datasets"];
	readonly targetDate: string;
	readonly refetchPending: boolean;
	readonly refetchingKey: string | null;
	readonly onTargetDateChange: (next: string) => void;
	readonly onRefetchDataset: (datasetKey: string, wave?: string) => void;
}

export function SystemWatermarksTab({
	datasets,
	targetDate,
	refetchPending,
	refetchingKey,
	onTargetDateChange,
	onRefetchDataset,
}: SystemWatermarksTabProps) {
	const [dateReady, setDateReady] = useState(true);
	return (
		<section
			aria-label="Tier 1 黄金湖表水位矩阵"
			data-info-level="l1"
			data-info-unit="lake-watermarks"
			className="flex h-full flex-col overflow-hidden"
		>
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) px-4 py-2 text-xs">
				<div>
					<h2 className="font-semibold text-(--text-primary)">Tier 1 黄金湖表水位矩阵（{datasets.length} 表）</h2>
					<p className="text-(--text-tertiary)">物理 Parquet 表最新业务日、行数、代次与真实定点重拉</p>
				</div>
				<div className="flex items-center gap-2">
					<span className="text-(--text-secondary)">{dateReady ? "重拉目标日" : "请补全有效日期"}</span>
					<DittoDateInput
						ariaLabel="重拉目标日"
						testId="system-refetch-date"
						value={targetDate}
						onChange={onTargetDateChange}
						onDraftReadyChange={setDateReady}
						className="w-36"
					/>
				</div>
			</div>
			<div className="min-h-0 flex-1 overflow-auto">
				<DittoTable
					tableId="system-watermarks"
					caption="Tier 1 黄金湖表水位矩阵"
					tableAriaLabel="Tier 1 黄金湖表水位矩阵"
					tableTestId="system-watermarks-table"
					rows={datasets}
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
									<div className="flex items-center gap-1.5">
										<StatusBadge
											label={d.criticality_tier ?? "C2"}
											variant={
												d.criticality_tier === "C0"
													? "critical"
													: d.criticality_tier === "C1"
														? "warning"
														: d.criticality_tier === "C3"
															? "idle"
															: "default"
											}
											size="sm"
										/>
										<span className="font-data font-medium text-(--text-primary)">{d.dataset_key}</span>
									</div>
								),
							},
							{
								id: "family",
								header: "数据域",
								sortable: true,
								sortKey: "family",
								render: (d) => <span className="text-(--text-secondary)">{d.family}</span>,
							},
							{
								id: "wave",
								header: "波次",
								sortable: true,
								sortKey: "wave",
								render: (d) => <span className="font-data text-(--text-secondary)">{d.wave}</span>,
							},
							{
								id: "latest_business_date",
								header: "最新业务日 / 新鲜度",
								sortable: true,
								sortKey: "latest_business_date",
								render: (d) => {
									const stale = d.staleness_days;
									const maxStale = d.max_staleness_days;
									const isOverStale = stale != null && maxStale != null && stale > maxStale;
									return (
										<div className="flex flex-col font-data tabular-nums">
											<span className="text-(--text-primary)">{d.latest_business_date ?? "—"}</span>
											{stale != null && maxStale != null && (
												<span className={isOverStale ? "text-(--status-danger-fg)" : "text-(--text-tertiary)"}>
													滞后 {stale}d / ≤{maxStale}d
												</span>
											)}
										</div>
									);
								},
							},
							{
								id: "completeness",
								header: "日历完备度",
								render: (d) => {
									const holes = d.missing_session_count ?? 0;
									const ratio = d.calendar_coverage_ratio;
									if (holes > 0) {
										return (
											<div className="flex flex-col font-data tabular-nums">
												<StatusBadge
													label={`缺 ${holes} 日`}
													variant={d.criticality_tier === "C0" || d.criticality_tier === "C1" ? "critical" : "warning"}
													size="sm"
												/>
												{ratio != null && <span className="text-(--text-tertiary)">{(ratio * 100).toFixed(2)}%</span>}
											</div>
										);
									}
									return (
										<span className="font-data tabular-nums text-(--text-secondary)">
											{ratio != null ? `${(ratio * 100).toFixed(1)}%` : "—"}
										</span>
									);
								},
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
								render: (d) => <span className="font-data text-(--text-secondary)">g{d.lake_generation_id}</span>,
							},
							{
								id: "source",
								header: "血统来源",
								sortKey: "source",
								render: (d) => {
									const prov = d.data_provenance ?? d.source;
									const isEmergency = prov === "eltdx_emergency" || prov === "fuyao_fallback";
									return isEmergency ? (
										<StatusBadge label={prov} variant="warning" size="sm" />
									) : (
										<span className="font-data text-(--text-secondary)">{prov}</span>
									);
								},
							},
							{
								id: "status",
								header: "状态 / 依赖",
								sortable: true,
								sortKey: "status",
								render: (d) => (
									<div className="flex flex-wrap items-center gap-1.5">
										<StatusBadge label={statusLabelZh(d.status)} variant={statusBadgeVariant(d.status)} size="sm" />
										{d.blocked_by_upstream && d.blocked_by_upstream.length > 0 && (
											<StatusBadge label={`上游阻断:${d.blocked_by_upstream.join(",")}`} variant="critical" size="sm" />
										)}
										{d.promoted_by_strategies && d.promoted_by_strategies.length > 0 && (
											<span className="font-data text-(--text-tertiary)">
												策略提升:{d.promoted_by_strategies.length}
											</span>
										)}
										{d.degraded_reason && <span className="text-(--text-secondary)">{d.degraded_reason}</span>}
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
										disabled={refetchPending || !dateReady}
										onClick={() => onRefetchDataset(d.dataset_key, d.wave)}
									>
										{refetchingKey === d.dataset_key ? "重拉中…" : "定点重拉"}
									</Button>
								),
							},
						] satisfies readonly DittoTableColumn<(typeof datasets)[number]>[]
					}
					getRowKey={(d) => d.dataset_key}
					showPresetBar={false}
					emptyMessage="当前尚无已登记的数据湖表水位记录"
				/>
			</div>
		</section>
	);
}

export function SystemDqAnomaliesTab({ anomalies }: { readonly anomalies: SystemDataHealth["anomalies"] }) {
	return (
		<section
			aria-label="DQ 质量隔离表"
			data-info-level="l2"
			data-info-unit="dq-anomalies"
			className="flex h-full flex-col overflow-hidden"
		>
			<div className="border-b border-(--border-subtle) px-4 py-2 text-xs">
				<h2 className="font-semibold text-(--text-primary)">DQ 质量隔离记录（{anomalies.length} 条）</h2>
				<p className="text-(--text-tertiary)">L1 拒写 / L2 行隔离 / L3 降级披露（绝不静默丢弃或用假数据填充）</p>
			</div>
			<div className="min-h-0 flex-1 overflow-auto">
				<DittoTable
					tableId="system-dq-anomalies"
					caption="DQ 质量隔离表"
					tableAriaLabel="DQ 质量隔离表"
					tableTestId="system-anomalies-table"
					rows={anomalies}
					columns={
						[
							{
								id: "severity",
								header: "级别",
								alwaysVisible: true,
								sortable: true,
								sortKey: "severity",
								render: (a) => <StatusBadge label={a.severity} variant={statusBadgeVariant(a.severity)} size="sm" />,
							},
							{
								id: "dataset_key",
								header: "数据集",
								alwaysVisible: true,
								sortable: true,
								sortKey: "dataset_key",
								render: (a) => <span className="font-data text-(--text-primary)">{a.dataset_key}</span>,
							},
							{
								id: "instrument",
								header: "标的",
								accessor: (a) => a.ticker ?? (a.instrument_id ? `#${a.instrument_id}` : ""),
								render: (a) => (
									<span className="font-data text-(--text-secondary)">
										{a.ticker ?? (a.instrument_id ? `#${a.instrument_id}` : "—")}
									</span>
								),
							},
							{
								id: "trade_date",
								header: "交易日",
								sortable: true,
								sortKey: "trade_date",
								render: (a) => (
									<span className="font-data tabular-nums text-(--text-secondary)">{a.trade_date ?? "—"}</span>
								),
							},
							{
								id: "rule_code",
								header: "规则码",
								sortKey: "rule_code",
								render: (a) => <span className="font-data text-(--text-secondary)">{a.rule_code}</span>,
							},
							{
								id: "reason",
								header: "原因",
								render: (a) => <span className="text-(--text-primary)">{a.reason}</span>,
							},
							{
								id: "disposition",
								header: "处置状态",
								sortKey: "disposition",
								render: (a) => <span className="font-data text-(--text-secondary)">{a.disposition}</span>,
							},
						] satisfies readonly DittoTableColumn<(typeof anomalies)[number]>[]
					}
					getRowKey={(a) => String(a.anomaly_id)}
					showPresetBar={false}
					emptyMessage="当前无未处理的数据质量隔离记录"
				/>
			</div>
		</section>
	);
}

export function SystemDriftLogTab({ driftLogs }: { readonly driftLogs: SystemDataHealth["drift_logs"] }) {
	return (
		<section
			aria-label="历史漂移审计日志"
			data-testid="system-drift-panel"
			className="flex h-full flex-col overflow-hidden"
		>
			<div className="border-b border-(--border-subtle) px-4 py-2 text-xs">
				<h2 className="font-semibold text-(--text-primary)">历史漂移审计（{driftLogs.length} 条）</h2>
				<p className="text-(--text-tertiary)">记录上游对历史分区静默改写或修订的精确行数差异</p>
			</div>
			<div className="min-h-0 flex-1 overflow-auto">
				<DittoTable
					tableId="system-drift-logs"
					caption="历史漂移审计"
					tableAriaLabel="历史漂移审计"
					rows={driftLogs}
					columns={
						[
							{
								id: "dataset_key",
								header: "数据集",
								sticky: true,
								alwaysVisible: true,
								sortable: true,
								sortKey: "dataset_key",
								render: (d) => <span className="font-data text-(--text-primary)">{d.dataset_key}</span>,
							},
							{
								id: "partition_key",
								header: "分区",
								sortKey: "partition_key",
								render: (d) => <span className="font-data text-(--text-secondary)">{d.partition_key}</span>,
							},
							{
								id: "range",
								header: "业务日范围",
								sortKey: "business_date_min",
								render: (d) => (
									<span className="font-data tabular-nums text-(--text-secondary)">
										{d.business_date_min ?? "—"} 至 {d.business_date_max ?? "—"}
									</span>
								),
							},
							{
								id: "diff",
								header: "新增 / 删除 / 改写",
								numeric: true,
								render: (d) => (
									<span className="font-data tabular-nums text-(--text-primary)">
										+{d.rows_added} / −{d.rows_removed} / ~{d.rows_modified}
									</span>
								),
							},
							{
								id: "sample_keys",
								header: "样例键",
								render: (d) => (
									<span className="font-data text-(--text-secondary)">{d.sample_keys?.join(", ") || "—"}</span>
								),
							},
							{
								id: "recorded_at",
								header: "记录时间",
								sortable: true,
								sortKey: "recorded_at",
								render: (d) => (
									<span className="font-data text-(--text-secondary)">{formatIsoShort(d.recorded_at)}</span>
								),
							},
						] satisfies readonly DittoTableColumn<(typeof driftLogs)[number]>[]
					}
					getRowKey={(d) => String(d.drift_id)}
					showPresetBar={false}
					emptyMessage="近期未检测到上游历史分区静默漂移"
				/>
			</div>
		</section>
	);
}
