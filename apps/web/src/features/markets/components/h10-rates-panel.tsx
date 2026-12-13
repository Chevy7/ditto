import { useQuery } from "@tanstack/react-query";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { Panel, PanelBody, PanelHeader } from "@/features/shell";
import { fetchH10Rates, H10_RATE_COLUMNS } from "../api/market-evidence";

interface H10RateRow {
	readonly date: string;
	readonly values: readonly (number | null | undefined)[];
}

const H10_COLUMNS: readonly DittoTableColumn<H10RateRow>[] = [
	{
		id: "date",
		header: "观测日期",
		sticky: true,
		alwaysVisible: true,
		sortable: true,
		sortKey: "date",
		render: (row) => <span className="font-data tabular-nums">{row.date}</span>,
	},
	...H10_RATE_COLUMNS.map(
		({ code, label }, index): DittoTableColumn<H10RateRow> => ({
			id: code,
			header: label,
			numeric: true,
			sortable: true,
			accessor: (r) => r.values[index] ?? null,
			render: (row) =>
				row.values[index]?.toFixed(4) ?? (
					<>
						<span aria-hidden="true">—</span>
						<span className="sr-only">缺值</span>
					</>
				),
		}),
	),
];

export function H10RatesPanel({ startDate, endDate }: { readonly startDate: string; readonly endDate: string }) {
	const rates = useQuery({
		queryKey: ["h10-rates", startDate, endDate],
		queryFn: () => fetchH10Rates(startDate, endDate),
		staleTime: 300_000,
	});
	return (
		<Panel data-info-level="l2" data-info-unit="h10-rates">
			<PanelHeader title="H.10 汇率" subtitle="美联储 · 最新可用" />
			<PanelBody>
				{rates.isLoading && <LoadingSkeleton variant="table" rows={4} />}
				{rates.isError && (
					<div className="flex items-center justify-between gap-3 px-4 py-3">
						<p role="alert" className="text-sm text-(--color-foreground-secondary)">
							汇率读取失败
						</p>
						<Button variant="outline" size="sm" onClick={() => void rates.refetch()} disabled={rates.isFetching}>
							重试汇率
						</Button>
					</div>
				)}
				{rates.data?.length === 0 && (
					<p className="px-4 py-3 text-sm text-(--color-foreground-secondary)">近四周暂无汇率数据</p>
				)}
				{rates.data && rates.data.length > 0 && (
					<DittoTable
						tableId="markets-h10-rates"
						caption="美联储 H.10 汇率"
						tableAriaLabel="美联储 H.10 汇率"
						rows={rates.data}
						columns={H10_COLUMNS}
						getRowKey={(row) => row.date}
						showPresetBar={false}
					/>
				)}
			</PanelBody>
		</Panel>
	);
}
