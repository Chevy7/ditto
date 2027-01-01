import { DittoTable, type DittoTableColumn } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { describeApiError } from "@/lib/api-error-text";
import { instrumentDisplayLabel } from "@/lib/instrument-label";
import { useBacktestAudit } from "../hooks";
import type { BacktestAuditRecord } from "../types";

import { BacktestEvidence } from "./backtest-evidence";

const AUDIT_RECORD_TYPE_LABELS: Readonly<Record<string, string>> = {
	pre_trade_decision: "交易前风控核验",
	risk_scan: "风控扫描",
	"execution.fill": "成交执行",
	"backtest.completed": "回测完成",
};

function formatAuditRecordTypeZh(recordType: string): string | null {
	return AUDIT_RECORD_TYPE_LABELS[recordType] ?? null;
}

const AUDIT_COLUMNS: readonly DittoTableColumn<BacktestAuditRecord>[] = [
	{
		id: "id",
		header: "编号",
		sticky: true,
		alwaysVisible: true,
		sortable: true,
		sortKey: "id",
		render: (row) => <span className="font-data text-(--color-foreground-secondary)">#{row.id}</span>,
	},
	{
		id: "recordType",
		header: "记录类型",
		alwaysVisible: true,
		sortable: true,
		sortKey: "recordType",
		render: (row) => {
			const label = formatAuditRecordTypeZh(row.recordType);
			return (
				<span className="inline-flex flex-wrap items-baseline gap-1">
					{label && <span className="font-medium text-(--color-foreground)">{label}</span>}
					<span
						className={
							label
								? "font-data text-xs text-(--color-foreground-tertiary)"
								: "font-data font-medium text-(--color-foreground)"
						}
					>
						{row.recordType}
					</span>
				</span>
			);
		},
	},
	{
		id: "tradeDate",
		header: "成交日",
		sortable: true,
		sortKey: "tradeDate",
		render: (row) => <span className="font-data text-(--color-foreground-secondary)">{row.tradeDate || "—"}</span>,
	},
	{
		id: "instrument",
		header: "标的",
		sortable: true,
		sortKey: "instrumentId",
		render: (row) => (
			<span className="font-data text-(--color-foreground-secondary)">
				{row.instrumentId === null ? "—" : instrumentDisplayLabel(row.instrumentId)}
			</span>
		),
	},
	{
		id: "payload",
		header: "记录时间 / 载荷",
		render: (row) => (
			<div className="min-w-0">
				<p className="font-data text-(--color-foreground-secondary)">{row.createdAt || "—"}</p>
				<details className="mt-1">
					<summary className="cursor-pointer text-(--color-foreground-secondary)">查看明细</summary>
					<div className="mt-2 rounded-(--radius-sm) bg-(--color-surface-strip) p-2 text-xs">
						<BacktestEvidence key={row.runId} fields={row.payload} />
					</div>
				</details>
			</div>
		),
	},
];

export function BacktestAuditView({ jobId }: { readonly jobId: string }) {
	const query = useBacktestAudit(jobId);
	if (query.isLoading) return <LoadingSkeleton variant="table" rows={6} />;
	if (query.error) {
		const message = describeApiError(query.error);
		return (
			<div className="rounded-(--radius-md) border border-(--color-led-danger) bg-(--color-surface-1) p-4 text-xs">
				<p role="alert" className="text-(--color-led-danger)">
					{message}
				</p>
				<Button size="sm" variant="outline" className="mt-3" onClick={() => void query.refetch()}>
					重试审计证据
				</Button>
			</div>
		);
	}
	const rows = query.data ?? [];
	return (
		<DittoTable
			tableId="backtest-audit-log"
			caption="回测审计证据"
			tableAriaLabel="回测审计证据"
			rows={rows}
			columns={AUDIT_COLUMNS}
			getRowKey={(row) => String(row.id)}
			showPresetBar={false}
			emptyMessage="当前运行没有审计记录。"
		/>
	);
}
