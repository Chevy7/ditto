import { useMemo } from "react";
import type { components } from "@/api/generated/schema";
import { ChartCockpit } from "@/components/chart";
import { heatmapBucket, icSeries, monthlyIcRows, quantileSeries } from "../lib/factor-series-mapping";

const MONTH_LABELS = ["1月", "2月", "3月", "4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月"];

export type FactorEvaluationSeriesPayload = components["schemas"]["FactorEvaluationSeriesResponse"];

/**
 * 已保存因子评价序列图表（票 749）：IC/滚动 IR 双轴、Q1–QN 分位净值 +
 * 多空 spread、月度 IC 热力图。序列来自已保存的评价运行工件（GET 按存储
 * 原样重读），本组件只渲染、不发起查询；前向收益 look-ahead → 仅研究/测试环境。
 */
export function FactorSeriesCharts({
	factorId,
	series,
	sourceNote,
}: {
	readonly factorId: string;
	readonly series: FactorEvaluationSeriesPayload;
	readonly sourceNote: string;
}) {
	const icSpecs = useMemo(() => icSeries(series), [series]);
	const quantileSpecs = useMemo(() => quantileSeries(series), [series]);
	const heatmapRows = useMemo(() => monthlyIcRows(series), [series]);

	if (series.n_dates === 0) {
		return (
			<p data-state="series-empty" className="p-4 text-xs text-(--color-foreground-tertiary)">
				该窗口没有可评估的因子数据（分位/IC 序列为空）。
			</p>
		);
	}

	return (
		<div data-info-level="l2" data-info-unit="factor-series-charts" className="flex flex-col gap-4">
			<div data-testid={`factor-ic-chart-${factorId}`}>
				<ChartCockpit
					chartId={`factor-ic-${factorId}`}
					rangeId={`factor-${factorId}`}
					ariaLabel="Rank IC 时序与滚动 IR 双轴图"
					height={200}
					series={icSpecs}
					identity={{
						dataSourceName: sourceNote,
						knowledgeCutoff: series.period_end,
					}}
					exportName={`factor-ic-${factorId}`}
				/>
			</div>
			<div data-testid={`factor-quantile-chart-${factorId}`}>
				<ChartCockpit
					chartId={`factor-quantile-${factorId}`}
					rangeId={`factor-${factorId}`}
					ariaLabel="Q1 至 Q5 分位分层净值与多空 spread"
					height={260}
					series={quantileSpecs}
					identity={{
						dataSourceName: sourceNote,
						knowledgeCutoff: series.period_end,
					}}
					exportName={`factor-quantile-${factorId}`}
				/>
			</div>
			<section className="overflow-x-auto rounded-(--radius-md) border border-(--color-border-subtle)">
				<table data-testid={`factor-monthly-ic-${factorId}`} className="w-full min-w-[40rem] border-collapse text-xs">
					<caption className="sr-only">月度 Rank IC 热力图（红正绿负，深浅表示幅度）</caption>
					<thead>
						<tr className="bg-(--color-surface-strip) text-(--color-foreground-tertiary)">
							<th scope="col" className="px-2 py-1.5 text-left font-medium">
								年份
							</th>
							{MONTH_LABELS.map((label) => (
								<th key={label} scope="col" className="px-2 py-1.5 text-center font-medium">
									{label}
								</th>
							))}
						</tr>
					</thead>
					<tbody className="font-data tabular-nums">
						{heatmapRows.map((row) => (
							<tr key={row.year} className="border-t border-(--color-border-subtle)">
								<th scope="row" className="px-2 py-1.5 text-left font-medium text-(--color-foreground-secondary)">
									{row.year}
								</th>
								{row.cells.map((cell) => (
									<td
										key={cell.month}
										className="heat-cell px-2 py-1.5 text-center"
										data-heat={heatmapBucket(cell.meanIc)}
										title={
											cell.meanIc === null
												? "无数据"
												: `${row.year}-${cell.month} IC ${cell.meanIc.toFixed(3)}（${cell.days} 日）`
										}
									>
										{cell.meanIc === null ? "—" : cell.meanIc.toFixed(3)}
									</td>
								))}
							</tr>
						))}
					</tbody>
				</table>
			</section>
			<p className="text-xs text-(--color-foreground-muted)">
				窗口 {series.period_start} → {series.period_end} · 序列 {series.dates.length} 个评估日（因子窗口{" "}
				{series.n_dates} 日，尾部持有期无已成熟标签）· 持有期 {series.holding_period} 日 · 分位 {series.n_quantiles}{" "}
				组；{sourceNote}。
			</p>
		</div>
	);
}
