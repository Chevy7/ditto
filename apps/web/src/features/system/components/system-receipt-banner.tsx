import { ApiError, diagnosticRequestId, isRejectedWrite } from "@/api/errors";
import { Button } from "@/components/ui/button";
import { IdentityText } from "@/components/ui/identity-text";
import { apiErrorDetail } from "@/lib/api-error-text";
import type {
	BackupSqliteReceipt,
	DoctorActionReceipt,
	FallbackSourceReceipt,
	IntradayCachePruneReceipt,
	RefetchActionReceipt,
	TriggerWaveActionReceipt,
} from "../api/system";
import { formatDurationMs, formatMiB } from "../lib/system-format";

type ActionFailure = {
	readonly kind: "error";
	readonly source?: "bootstrap";
	readonly message: string;
	readonly diagnostic: string;
};

export type ActionReceipt =
	| { readonly kind: "wave"; readonly data: TriggerWaveActionReceipt }
	| { readonly kind: "refetch"; readonly data: RefetchActionReceipt }
	| { readonly kind: "doctor"; readonly data: DoctorActionReceipt }
	| { readonly kind: "backup"; readonly data: BackupSqliteReceipt }
	| { readonly kind: "fallback"; readonly data: FallbackSourceReceipt }
	| { readonly kind: "prune"; readonly data: IntradayCachePruneReceipt }
	| ActionFailure;

export function actionFailure(action: string, check: string, cause: unknown): ActionFailure {
	const denied = cause instanceof ApiError && (cause.status === 401 || cause.status === 403);
	const outcome = denied
		? "无权执行。请确认工作站入口与权限后再试。"
		: isRejectedWrite(cause)
			? "请求被拒绝。请先按诊断详情核对请求条件。"
			: "结果待核。核实前不要重复提交。";
	const requestId = diagnosticRequestId(cause);
	const diagnostic = [
		cause instanceof ApiError && `HTTP ${cause.status}`,
		cause instanceof ApiError && cause.errorCode,
		apiErrorDetail(cause),
		requestId && `请求 ${requestId}`,
	]
		.filter(Boolean)
		.join(" · ");
	return { kind: "error", message: `${action}${outcome}刷新后可只读核对${check}。`, diagnostic };
}

export function SystemReceiptBanner({
	receipt,
	onDismiss,
}: {
	readonly receipt: ActionReceipt;
	readonly onDismiss: () => void;
}) {
	const isError = receipt.kind === "error" || (receipt.kind !== "prune" && !receipt.data.ok);
	return (
		<div
			role={isError ? "alert" : "status"}
			data-testid="system-action-receipt"
			className={`border-b px-4 py-2 text-xs ${
				isError
					? "border-(--feedback-banner-critical-border) bg-(--feedback-banner-critical-bg) text-(--text-primary)"
					: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-primary)"
			}`}
		>
			<div className="flex items-start justify-between gap-3">
				<div className="min-w-0 space-y-1">
					{receipt.kind === "error" && (
						<>
							<p className="font-medium wrap-anywhere">{receipt.message}</p>
							<details key={receipt.diagnostic} className="text-(--text-secondary)">
								<summary className="cursor-pointer">诊断详情</summary>
								<p className="max-h-20 overflow-y-auto wrap-anywhere">{receipt.diagnostic}</p>
							</details>
						</>
					)}
					{receipt.kind === "wave" && (
						<>
							<p className="font-medium">
								手动触发波次回执 · <span className="font-data">{receipt.data.wave}</span> · {receipt.data.status}
							</p>
							<p className="font-data text-(--text-secondary)">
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
							<p className="font-data text-(--text-secondary)">
								拉取 {receipt.data.rows_fetched} 行 · 写入 {receipt.data.rows_written} 行 · 代次{" "}
								{receipt.data.generation_id ?? "—"} · 耗时 {formatDurationMs(receipt.data.duration_ms)}
								{receipt.data.detail ? ` · ${receipt.data.detail}` : ""}
							</p>
						</>
					)}
					{receipt.kind === "doctor" && (
						<>
							<p className="font-medium">
								系统体检回执 · 本地库 {receipt.data.sqlite_integrity} · 检查 {receipt.data.parquet_files_checked} 个
								Parquet 文件 · 耗时 {formatDurationMs(receipt.data.duration_ms)}
							</p>
							<div className="flex flex-wrap gap-2 font-data text-(--text-secondary)">
								{receipt.data.checks.map((check) => (
									<span key={check.name} className="border-r border-(--border-subtle) pr-2 last:border-r-0">
										{check.name}: {check.status} ({check.detail})
									</span>
								))}
							</div>
						</>
					)}
					{receipt.kind === "backup" && (
						<>
							<p className="font-medium">
								本地热备完成 · {receipt.data.integrity_ok ? "完整性校验通过" : "完整性告警"} ·{" "}
								{formatDurationMs(receipt.data.duration_ms)}
							</p>
							<p className="font-data text-(--text-secondary)">
								路径 {receipt.data.backup_path} · 原始 {formatMiB(receipt.data.raw_bytes)} 压缩至{" "}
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
							<p className="font-data text-(--text-secondary)">
								扫描 {receipt.data.scanned_files} 个文件 · 清理前 {formatMiB(receipt.data.total_bytes_before)} 降至{" "}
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
