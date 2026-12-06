import { useQuery } from "@tanstack/react-query";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { Panel, PanelBody, PanelHeader } from "@/features/shell";
import { fetchH10Rates, H10_RATE_COLUMNS } from "../api/market-evidence";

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
					<div className="overflow-x-auto">
						<table className="w-full whitespace-nowrap text-sm" aria-label="美联储 H.10 汇率">
							<thead className="text-xs text-(--color-foreground-secondary)">
								<tr>
									<th scope="col" className="px-4 py-2 text-left font-medium">
										观测日期
									</th>
									{H10_RATE_COLUMNS.map(({ code, label }) => (
										<th key={code} scope="col" className="px-4 py-2 text-right font-medium">
											{label}
										</th>
									))}
								</tr>
							</thead>
							<tbody>
								{rates.data.map(({ date, values }) => (
									<tr key={date} className="border-t border-(--color-border-subtle)">
										<th scope="row" className="px-4 py-2 text-left font-data font-normal tabular-nums">
											{date}
										</th>
										{H10_RATE_COLUMNS.map(({ code }, index) => (
											<td key={code} className="px-4 py-2 text-right font-data tabular-nums">
												{values[index]?.toFixed(4) ?? (
													<>
														<span aria-hidden="true">—</span>
														<span className="sr-only">缺值</span>
													</>
												)}
											</td>
										))}
									</tr>
								))}
							</tbody>
						</table>
					</div>
				)}
			</PanelBody>
		</Panel>
	);
}
