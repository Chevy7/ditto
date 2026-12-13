import { ApiError } from "@/api/errors";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { useBacktestAudit } from "../hooks";
import type { BacktestAuditRecord } from "../types";

const AUDIT_COLUMNS: readonly DittoTableColumn<BacktestAuditRecord>[] = [
	{
		id: "id",
		header: "ID",
		sticky: true,
		alwaysVisible: true,
		sortable: true,
		sortKey: "id",
		render: (row) => <span className="font-data text-(--color-foreground-secondary)">#{row.id}</span>,
	},
	{
		id: "recordType",
		header: "Record type",
		alwaysVisible: true,
		sortable: true,
		sortKey: "recordType",
		render: (row) => <span className="font-data font-medium text-(--color-foreground)">{row.recordType}</span>,
	},
	{
		id: "tradeDate",
		header: "Trade date",
		sortable: true,
		sortKey: "tradeDate",
		render: (row) => <span className="font-data text-(--color-foreground-secondary)">{row.tradeDate || "—"}</span>,
	},
	{
		id: "instrument",
		header: "Instrument",
		sortable: true,
		sortKey: "instrumentId",
		render: (row) => (
			<span className="font-data text-(--color-foreground-secondary)">
				{row.instrumentId === null ? "—" : `Instrument #${row.instrumentId}`}
			</span>
		),
	},
	{
		id: "payload",
		header: "Created / payload",
		render: (row) => (
			<div className="min-w-0">
				<p className="font-data text-(--color-foreground-secondary)">{row.createdAt || "—"}</p>
				<details className="mt-1">
					<summary className="cursor-pointer text-(--color-foreground-secondary)">查看载荷</summary>
					<pre className="mt-2 overflow-x-auto rounded-(--radius-sm) bg-(--color-surface-strip) p-2 text-xs">
						{JSON.stringify(row.payload, null, 2)}
					</pre>
				</details>
			</div>
		),
	},
];

export function BacktestAuditView({ jobId }: { readonly jobId: string }) {
	const query = useBacktestAudit(jobId);
	if (query.isLoading) return <LoadingSkeleton variant="table" rows={6} />;
	if (query.error) {
		const message =
			query.error instanceof ApiError
				? `${query.error.status} ${query.error.errorCode ?? "BACKTEST_AUDIT_ERROR"}: ${query.error.message}`
				: query.error.message;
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
