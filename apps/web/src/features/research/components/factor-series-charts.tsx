import { useMemo } from "react";
import { ChartCockpit } from "@/components/chart";
import { IdentityText } from "@/components/ui/identity-text";
import type { FactorEvaluationRunDetail } from "../api/factor-evaluation-runs";
import { downloadTextBlob } from "../lib/download";
import { toFactorRunSeriesCsv } from "../lib/factor-run-comparison-csv";
import { heatmapBucket, icSeries, monthlyIcRows, quantileSeries } from "../lib/factor-series-mapping";

const MONTH_LABELS = ["1月", "2月", "3月", "4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月"];

export function FactorSeriesCharts({
	factorId,
	detail,
	sourceNote,
}: {
	readonly factorId: string;
	readonly detail: FactorEvaluationRunDetail;
	readonly sourceNote: string;
}) {
	const { series, sample } = detail;
	const gross = series.gross_forward_returns;
	const labelEnds = gross ? `${gross.label_end_dates[0]} → ${gross.label_end_dates.at(-1)}` : "未知";
	const period = `${series.period_start} → ${series.period_end}`;
	const returnDefinition = `收盘到收盘 · ${series.holding_period} 个交易日 · ${detail.adj}`;
	const identity = {
		dataSourceName: `${sourceNote} · ${detail.run_id} · ${period} · ${returnDefinition} · ${detail.label_definition} · 标签终点 ${labelEnds}`,
		snapshotId: detail.input_identity.data_version_id,
		knowledgeCutoff: sample?.knowledge_cutoff ?? null,
		adjustment: detail.adj,
		period,
	};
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
			<div className="space-y-1 text-xs text-(--color-foreground-secondary)">
				<p>
					评估窗口 {period} · 信息截止 {sample?.knowledge_cutoff ?? "未知"} · 标签终点 {labelEnds}
				</p>
				<p>
					{series.n_dates} 个因子评估日 · {series.dates.length} 个有标签交易日 · {returnDefinition}
				</p>
				{sample && gross ? (
					<>
						<p>
							{sample.scope_key} · {sample.instrument_count} 只证券 · 候选 {sample.candidate_count} 个证券日
							{" · "}有限值 {sample.valid_value_count} · 有成熟标签 {sample.labeled_count}
						</p>
						<p>
							未成熟标签 {sample.valid_value_count - sample.labeled_count} · 缺值 {sample.null_value_count}
							{" · "}非有限值 {sample.nonfinite_value_count} · 未进入可用截面 {sample.unaligned_count}
						</p>
						<details>
							<summary>查看样本和来源</summary>
							<p>实际证券：{gross.instruments.join("、")}</p>
							<p>
								物化运行 <IdentityText value={detail.input_identity.factor_run_id} />
							</p>
							<p>
								物化清单 <IdentityText value={detail.input_identity.factor_manifest_hash} />
							</p>
							<p>
								样本摘要 <IdentityText value={sample.sample_hash} />
							</p>
							<p>
								来源 {sample.source} · {sample.source_observations.join("；")}
							</p>
							<p>标签定义 {detail.label_definition}</p>
							<p>{detail.input_identity.data_limitations.join("；")}</p>
							{detail.universe !== sample.scope_key && <p>人工备注：{detail.universe}</p>}
						</details>
						<button
							type="button"
							className="underline"
							onClick={() => downloadTextBlob(toFactorRunSeriesCsv(detail), `factor-evaluation-series-${factorId}.csv`)}
						>
							导出评价明细 CSV
						</button>
					</>
				) : (
					<p>
						历史记录仅有人工样本标签，样本范围与信息截止缺少证据。原填报：{detail.dataset_id} ·{" "}
						{detail.catalog_snapshot_id} · {detail.universe} · {detail.cost_bps} bps。 下方分位图保留历史复利值供审计。
					</p>
				)}
			</div>
			<div data-testid={`factor-ic-chart-${factorId}`}>
				<ChartCockpit
					chartId={`factor-ic-${factorId}`}
					rangeId={`factor-${factorId}`}
					ariaLabel="Rank IC 时序与滚动 IR 双轴图"
					height={200}
					series={icSpecs}
					identity={identity}
					exportName={`factor-ic-${factorId}`}
				/>
			</div>
			<div data-testid={`factor-quantile-chart-${factorId}`}>
				<p className="text-xs text-(--color-foreground-secondary)">
					{gross ? `${series.holding_period} 交易日分位毛前向收益与分位差` : "历史分位复利序列"}
				</p>
				<ChartCockpit
					chartId={`factor-quantile-${factorId}`}
					rangeId={`factor-${factorId}`}
					ariaLabel={gross ? `${series.holding_period} 交易日分位毛前向收益与分位差` : "历史分位复利值与分位差"}
					height={260}
					series={quantileSpecs}
					identity={identity}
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
		</div>
	);
}
