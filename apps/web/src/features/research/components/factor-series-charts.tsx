import { useMemo } from "react";
import { ChartCockpit } from "@/components/chart";
import { IdentityText } from "@/components/ui/identity-text";
import type { FactorEvaluationRunDetail } from "../api/factor-evaluation-runs";
import { useFactorEvaluationExport } from "../hooks/use-factor-evaluation-runs";
import { downloadTextBlob } from "../lib/download";
import { toFactorRunSeriesCsv } from "../lib/factor-run-comparison-csv";
import {
	decisionDayGroups,
	heatmapBucket,
	icSeries,
	monthlyIcRows,
	quantileSeries,
} from "../lib/factor-series-mapping";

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
	const { recheck, isPending, error } = useFactorEvaluationExport(factorId);
	const beforeExport = async () => (await recheck([detail.runId])) !== null;

	async function exportSeries(): Promise<void> {
		const fresh = (await recheck([detail.runId]))?.[0];
		if (fresh) downloadTextBlob(toFactorRunSeriesCsv(fresh), `factor-evaluation-series-${factorId}.csv`);
	}

	const gross = series.grossForwardReturns;
	const countedQuantiles = gross?.quantiles.filter(({ sampleCounts }) => sampleCounts != null) ?? [];
	const grouped = decisionDayGroups(series);
	const sumOf = (counts: ReadonlyArray<number> | null | undefined) =>
		counts?.reduce((sum, count) => sum + count, 0) ?? 0;
	const assigned = gross?.quantiles.reduce((sum, { expectedCounts }) => sum + sumOf(expectedCounts), 0) ?? 0;
	const priced = countedQuantiles.reduce((sum, { sampleCounts }) => sum + sumOf(sampleCounts), 0);
	const labeledDays = countedQuantiles.length
		? series.dates.filter((_, index) => countedQuantiles.some(({ sampleCounts }) => (sampleCounts?.[index] ?? 0) > 0))
				.length
		: null;
	const labelEnds = gross ? `${gross.labelEndDates[0]} → ${gross.labelEndDates.at(-1)}` : "未知";
	const period = `${detail.periodStart} → ${detail.periodEnd}`;
	const returnDefinition = `收盘到收盘 · ${detail.holdingPeriod} 个交易日 · ${detail.adj}`;
	const identity = {
		dataSourceName: `${sourceNote} · ${detail.runId} · ${period} · ${returnDefinition} · ${detail.labelDefinition} · 标签终点 ${labelEnds}`,
		snapshotId: detail.inputIdentity.dataVersionId,
		knowledgeCutoff: sample?.knowledgeCutoff ?? null,
		adjustment: detail.adj,
		period,
	};
	const icSpecs = useMemo(() => icSeries(series), [series]);
	const quantileSpecs = useMemo(() => quantileSeries(series), [series]);
	const heatmapRows = useMemo(() => monthlyIcRows(series), [series]);

	if (detail.nDates === 0) {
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
					评估窗口 {period} · 信息截止 {sample?.knowledgeCutoff ?? "未知"} · 标签终点 {labelEnds}
				</p>
				<p>
					{detail.nDates} 个因子评估日 · {series.dates.length} 个交易日标签已到期
					{labeledDays != null && ` · ${labeledDays} 个有标签交易日`} · {returnDefinition}
				</p>
				{detail.correctsRunId && (
					<p>
						重算原报告 <IdentityText value={detail.correctsRunId} />
					</p>
				)}
				{sample?.eligibleCount == null && <p>历史截面口径可能受池外迟到数据影响，合格分母和整行缺失未知。</p>}

				{sample && gross ? (
					<>
						{sample.unpricedLabelCount != null && (
							<p>
								Rank IC 每日最少 3 个有效样本 · {detail.icSummary.validDays ?? 0} 个有效交易日
								{detail.icSummary.pValue == null
									? " · 显著性不可评估"
									: detail.holdingPeriod > 1 && ` · Newey–West 滞后 ${detail.holdingPeriod - 1} 个交易日`}
							</p>
						)}
						<p>
							{sample.scopeKey} · {sample.instrumentCount} 只证券 · 已观测 {sample.candidateCount} 个证券日
							{" · "}有限值 {sample.validValueCount} · 有成熟标签 {sample.labeledCount}
						</p>
						<p>
							未成熟标签 {sample.immatureLabelCount ?? sample.validValueCount - sample.labeledCount}
							{sample.unpricedLabelCount != null && ` · 不可定价 ${sample.unpricedLabelCount}`} · 缺值{" "}
							{sample.nullValueCount}
							{" · "}非有限值 {sample.nonfiniteValueCount} · 未进入可用截面 {sample.unalignedCount}
						</p>
						<p>
							合格 {sample.eligibleCount ?? "未知"} 个证券日 · 整行缺失 {sample.missingRowCount ?? "未知"}
						</p>
						{grouped && (
							<p data-testid="factor-run-group-coverage">
								决策日分组应有 {assigned} · 可定价 {priced} · 到期缺价 {assigned - priced}
							</p>
						)}
						{detail.dailyCoverage && (
							<details>
								<summary>查看逐日 Rank IC 样本{grouped && "与分组人数"}</summary>
								<div className="max-h-64 overflow-auto">
									<table className="w-full text-left tabular-nums">
										<thead>
											<tr>
												<th>交易日</th>
												<th>有效配对</th>
												<th>候选证券</th>
												{grouped &&
													countedQuantiles.map(({ quantile }) => <th key={quantile}>Q{quantile} 可定价/应有</th>)}
											</tr>
										</thead>
										<tbody>
											{detail.dailyCoverage.map((day) => {
												const index = series.dates.indexOf(day.tradeDate);
												// Off the mature axis: labels still growing, or nothing to group.
												const offAxis = day.immatureLabelCount > 0 ? "未到期" : "—";
												return (
													<tr key={day.tradeDate}>
														<td>{day.tradeDate}</td>
														<td>{day.labeledCount}</td>
														<td>{day.candidateCount}</td>
														{grouped &&
															countedQuantiles.map(({ quantile, sampleCounts, expectedCounts }) => (
																<td key={quantile}>
																	{index < 0
																		? offAxis
																		: `${sampleCounts?.[index] ?? 0}/${expectedCounts?.[index] ?? 0}`}
																</td>
															))}
													</tr>
												);
											})}
										</tbody>
									</table>
								</div>
							</details>
						)}
						<details>
							<summary>查看样本和来源</summary>
							<p>候选证券：{gross.instruments.join("、")}</p>
							<p>
								物化运行 <IdentityText value={detail.inputIdentity.factorRunId} />
							</p>
							<p>
								物化清单 <IdentityText value={detail.inputIdentity.factorManifestHash} />
							</p>
							<p>
								样本摘要 <IdentityText value={sample.sampleHash} />
							</p>
							<p>
								来源 {sample.source} · {sample.sourceObservations.join("；")}
							</p>
							<p>标签定义 {detail.labelDefinition}</p>
							<p>{detail.inputIdentity.dataLimitations.join("；")}</p>
							{detail.universe !== sample.scopeKey && <p>人工备注：{detail.universe}</p>}
						</details>
						<button type="button" className="underline" disabled={isPending} onClick={() => void exportSeries()}>
							导出评价明细 CSV
						</button>
					</>
				) : (
					<p>
						历史记录仅有人工样本标签，样本范围与信息截止缺少证据。原填报：{detail.datasetId} ·{" "}
						{detail.catalogSnapshotId} · {detail.universe} · {detail.costBps} bps。 下方分位图保留历史复利值供审计。
					</p>
				)}
				{error ? (
					<p role="alert" className="text-(--color-led-danger)">
						{error.message}
					</p>
				) : null}
			</div>
			<div data-testid={`factor-ic-chart-${factorId}`}>
				<ChartCockpit
					chartId={`factor-ic-${factorId}`}
					rangeId={`factor-${factorId}`}
					ariaLabel="Rank IC 时序与滚动 IR 双轴图"
					height={200}
					series={icSpecs}
					identity={identity}
					hideCsvExport={Boolean(gross)}
					beforeExport={beforeExport}
					exportName={`factor-ic-${factorId}`}
				/>
			</div>
			<div data-testid={`factor-quantile-chart-${factorId}`}>
				<p className="text-xs text-(--color-foreground-secondary)">
					{gross ? `${detail.holdingPeriod} 交易日分位毛前向收益与分位差` : "历史分位复利序列"}
				</p>
				<p className="text-xs text-(--color-foreground-secondary)">
					{grouped
						? "分位在决策日按当日全部有限因子值固定分组，再接入未来标签；未来缺价只减少该组的可定价数，不改变任何证券的组别。"
						: "历史口径：分位按有可用未来收益标签的样本事后分组，未来缺价的证券不参与划界；与决策日分组的新报告不可直接比较。"}
				</p>
				<ChartCockpit
					chartId={`factor-quantile-${factorId}`}
					rangeId={`factor-${factorId}`}
					ariaLabel={gross ? `${detail.holdingPeriod} 交易日分位毛前向收益与分位差` : "历史分位复利值与分位差"}
					height={260}
					series={quantileSpecs}
					identity={identity}
					hideCsvExport={Boolean(gross)}
					beforeExport={beforeExport}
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
