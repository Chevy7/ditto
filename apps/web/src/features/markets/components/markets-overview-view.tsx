import { Link } from "@tanstack/react-router";
import { useMemo } from "react";
import { MacroMiniChart } from "@/components/data/macro-mini-chart";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { FormattedFigure, HairlineBand, HairlineBandCell } from "@/components/layout";
import { Button } from "@/components/ui/button";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { useNavigationTrailStore } from "@/features/navigation";
import { describeApiError } from "@/lib/api-error-text";
import { formatSignedPct, pctDirectionClass } from "@/lib/format-market";
import type { MarketContext } from "../api/market-evidence";
import { ETF_BUCKET_LABELS } from "../api/markets";
import { useMarketOverviewQueries } from "../hooks/use-markets";
import { compareAssetPrices } from "../model/cross-asset-prices";
import { buildVerdict, erpObservations, marketObservations, overviewEtfs } from "../model/market-observations";
import { formatSlopeR2, SLOPE_R2_UNIT } from "../model/slope-format";
import type { MarketsViewMode } from "./market-view-contracts";
import type { MarketsQuickChartTarget } from "./markets-industry-view";
import { MarketsLiveGlobalBoard } from "./markets-live-global-board";
import { MarketsObservations } from "./markets-observations";

export interface MarketsOverviewViewProps {
	readonly context?: MarketContext | undefined;
	readonly onSelectView: (next: MarketsViewMode) => void;
	readonly onToggleQuickChart?: (target: MarketsQuickChartTarget, el: HTMLElement | null) => void;
}

function heatBucket(rate: number | null | undefined): string {
	if (rate === null || rate === undefined || !Number.isFinite(rate)) return "none";
	if (rate >= 0.03) return "p3";
	if (rate >= 0.015) return "p2";
	if (rate > 0) return "p1";
	if (rate <= -0.03) return "n3";
	if (rate <= -0.015) return "n2";
	if (rate < 0) return "n1";
	return "0";
}

function OverviewFailure({
	name,
	query,
}: {
	readonly name: string;
	readonly query: {
		readonly error: unknown;
		readonly isError: boolean;
		readonly data: unknown;
		readonly refetch: () => Promise<unknown>;
	};
}) {
	if (!query.isError) return null;
	return (
		<div role="alert" className="flex flex-wrap items-center gap-2 py-2 text-xs text-(--status-danger-fg)">
			<span>
				{name}
				{query.data ? "刷新失败，保留上次结果。" : "暂时无法读取，相关指标待核。"}
			</span>
			<span>{describeApiError(query.error)}</span>
			<Button type="button" size="xs" variant="outline" onClick={() => void query.refetch()}>
				重试{name}
			</Button>
		</div>
	);
}

export function MarketsOverviewView({ context, onSelectView, onToggleQuickChart }: MarketsOverviewViewProps) {
	const { hasClock, macroQuery, industryQuery, etfQuery } = useMarketOverviewQueries(10);

	const currentIndustry = industryQuery.isError ? undefined : industryQuery.data;
	const currentEtf = etfQuery.isError ? undefined : etfQuery.data;
	const currentMacro = macroQuery.isError ? undefined : macroQuery.data;
	const sortedIndustries = industryQuery.data?.industries ?? [];
	const advancingCount = currentIndustry?.advancing_formal_count ?? null;
	const formalCount = currentIndustry?.effective_formal_count ?? 0;
	const expectedFormalCount = currentIndustry?.expected_formal_count ?? 31;
	const unclassifiedSummary = currentIndustry?.unclassified_summary ?? null;
	const topIndustry =
		currentIndustry && Number.isFinite(sortedIndustries[0]?.weighted_change_rate) ? sortedIndustries[0] : null;
	const topIndustryName = currentIndustry?.top_formal_industry_name ?? topIndustry?.industry_name ?? null;
	const topIndustryRate = currentIndustry?.top_formal_change_rate ?? topIndustry?.weighted_change_rate ?? null;

	const { items: topEtfs, leader, tied } = useMemo(() => overviewEtfs(etfQuery.data), [etfQuery.data]);
	const leadingEtf = currentEtf ? leader : null;

	const q1 = currentMacro?.q1_erp_bands;
	const crossAssetSeries = useMemo(() => {
		const data = macroQuery.data;
		if (!data?.data_available) return null;
		const prices = compareAssetPrices(data.price_points, data.clock, 3);
		if (!prices) return null;
		return {
			dates: prices.dates,
			subtitle: [prices.caption, data.gold_symbol, data.nasdaq_symbol].filter(Boolean).join(" · "),
			series: [
				{ id: "gold", label: "黄金（基期=100）", values: prices.gold, color: "var(--chart-run-4)" },
				{ id: "nasdaq", label: "纳指（基期=100）", values: prices.nasdaq, color: "var(--chart-run-1)" },
			],
		};
	}, [macroQuery.data]);

	if (!hasClock) {
		return (
			<div data-testid="markets-overview-view" className="flex min-h-0 flex-1 flex-col bg-(--surface-panel-base)">
				<p role="status">等待业务时钟 · 暂停读取市场总览</p>
				<MarketsLiveGlobalBoard key="live" />
			</div>
		);
	}
	const verdict = buildVerdict(context, currentIndustry?.trade_date, advancingCount, formalCount);

	return (
		<div data-testid="markets-overview-view" className="flex min-h-0 flex-1 flex-col bg-(--surface-panel-base)">
			{/* Band 1: ~100px Conclusion + 3 Core Macro/Breadth KPIs */}
			<HairlineBand
				testId="markets-overview-hero"
				className="grid-cols-1 lg:grid-cols-[minmax(0,2.2fr)_repeat(3,minmax(0,1fr))]"
			>
				<HairlineBandCell className="justify-center py-3">
					<p data-testid="markets-verdict-headline" className="ditto-verdict text-(--text-primary)">
						{verdict.headline}
					</p>
					<p className="mt-1 text-sm text-(--text-secondary)">{verdict.summary}</p>
				</HairlineBandCell>

				<HairlineBandCell
					label="沪深300 ERP · 近 10 年"
					meta={
						q1?.current_percentile_rank != null ? `${(q1.current_percentile_rank * 100).toFixed(0)}% 分位` : "待补全"
					}
				>
					<FormattedFigure
						size="md"
						value={q1?.latest_erp != null ? q1.latest_erp * 100 : null}
						decimals={2}
						suffix="%"
						className="text-(--text-primary)"
					/>
					<span className="text-sm text-(--text-tertiary)">
						权益风险溢价 · {macroQuery.isError ? "暂不可用" : (q1?.latest_date ?? "日期待核")}
						{q1 && erpObservations(q1).warning}
					</span>
				</HairlineBandCell>

				<HairlineBandCell
					label="行业上涨占比"
					meta={formalCount > 0 ? `有效 ${formalCount} / 应有 ${expectedFormalCount}` : "—"}
				>
					<FormattedFigure
						size="md"
						value={formalCount > 0 && advancingCount != null ? (advancingCount / formalCount) * 100 : null}
						decimals={0}
						suffix="%"
						className="text-(--text-primary)"
					/>
					<span className="text-sm text-(--text-tertiary)">
						{topIndustryName
							? `领涨：${topIndustryName} ${formatSignedPct(topIndustryRate)}`
							: industryQuery.isError
								? "行业暂不可用"
								: "等待申万截面"}
						{unclassifiedSummary && unclassifiedSummary.stock_count > 0
							? ` · 未分类单列 ${unclassifiedSummary.stock_count} 只`
							: ""}
					</span>
				</HairlineBandCell>

				<HairlineBandCell
					label={leadingEtf ? (tied ? "核心 ETF 20D 动量并列领跑" : "核心 ETF 20D 动量领跑") : "核心 ETF 20D 动量"}
					meta={leadingEtf ? ETF_BUCKET_LABELS[leadingEtf.asset_class_group] : "—"}
				>
					<FormattedFigure
						size="md"
						signed
						value={leadingEtf?.return_20d != null ? leadingEtf.return_20d * 100 : null}
						decimals={2}
						suffix="%"
						className={pctDirectionClass(leadingEtf?.return_20d)}
					/>
					<span className="truncate text-sm text-(--text-tertiary)">
						{leadingEtf
							? `${leadingEtf.name} (${leadingEtf.ticker})`
							: etfQuery.isError
								? "ETF 轮动暂不可用"
								: topEtfs.length > 0
									? "暂无可比较的 20 日收益"
									: "等待 ETF 轮动截面"}
					</span>
				</HairlineBandCell>
			</HairlineBand>
			<MarketsObservations
				model={marketObservations({
					context,
					industry: currentIndustry,
					etf: currentEtf,
					macro: currentMacro,
				})}
			/>

			{/* Band 1.5: Tier 2 6-Group Live Global Macro / Crypto Matrix */}
			<MarketsLiveGlobalBoard key="live" />

			{/* Band 2: 58/42 Cross-Asset Normalized Trend + Core ETF Rotation */}
			<div className="grid grid-cols-1 divide-y divide-(--border-subtle) border-b border-(--border-subtle) lg:grid-cols-[minmax(0,58fr)_minmax(0,42fr)] lg:divide-x lg:divide-y-0">
				<section aria-label="跨资产归一走势" className="flex min-w-0 flex-col bg-(--surface-panel-base) p-3">
					<div className="mb-2 flex items-center justify-between gap-2">
						<div>
							<h2 className="text-sm font-semibold text-(--text-primary)">跨资产归一走势</h2>
							<p className="text-sm text-(--text-tertiary)">
								{crossAssetSeries?.subtitle ??
									(macroQuery.isPending
										? "等待宏观序列加载"
										: macroQuery.isError
											? "跨资产行情待核"
											: "近 3 年 · 暂无可比走势")}
							</p>
						</div>
						<Button type="button" size="xs" variant="ghost" onClick={() => onSelectView("macro")}>
							<span className="inline-flex items-center gap-1">
								展开宏观四象限
								<DittoIcon name="arrow-right" size={12} />
							</span>
						</Button>
					</div>
					<OverviewFailure name="宏观总览" query={macroQuery} />
					{macroQuery.isPending ? (
						<LoadingSkeleton variant="chart" />
					) : macroQuery.isError && !macroQuery.data ? null : crossAssetSeries ? (
						<MacroMiniChart
							title="跨资产归一走势"
							ariaLabel="跨资产归一走势图"
							dates={crossAssetSeries.dates}
							series={crossAssetSeries.series}
							height={196}
						/>
					) : (
						<p className="py-10 text-center text-xs text-(--text-tertiary)">
							没有共同有效的基准日或后续报价不足，可展开宏观四象限核对。
						</p>
					)}
				</section>

				<section aria-label="核心 ETF 轮动速览" className="flex min-w-0 flex-col bg-(--surface-canvas) p-3">
					<div className="mb-2 flex items-center justify-between gap-2">
						<div>
							<h2 className="text-sm font-semibold text-(--text-primary)">核心 ETF 轮动</h2>
							<p className="text-sm text-(--text-tertiary)">
								按 20D 动量排序 ·{" "}
								{currentEtf?.target_date && currentEtf.raw_candidate_count > 0
									? `目标日 ${currentEtf.target_date} · 入榜 ${currentEtf.ranked_count}/${currentEtf.raw_candidate_count}`
									: "点击标的名看图"}
							</p>
						</div>
						<Button type="button" size="xs" variant="ghost" onClick={() => onSelectView("etf")}>
							<span className="inline-flex items-center gap-1">
								完整 ETF 矩阵
								<DittoIcon name="arrow-right" size={12} />
							</span>
						</Button>
					</div>
					<OverviewFailure name="ETF 轮动" query={etfQuery} />
					{etfQuery.isPending ? (
						<LoadingSkeleton variant="table" />
					) : etfQuery.isError && !etfQuery.data ? null : topEtfs.length === 0 ? (
						<p className="py-8 text-center text-sm text-(--text-tertiary)">暂无 ETF 轮动数据。</p>
					) : (
						<div className="overflow-x-auto">
							<table className="w-full border-collapse text-sm">
								<thead>
									<tr className="border-b border-(--border-subtle) text-left text-(--text-tertiary)">
										<th className="py-1.5 pr-2 font-medium">标的</th>
										<th className="py-1.5 px-2 font-medium">类别</th>
										<th className="py-1.5 px-2 text-right font-medium">当日</th>
										<th className="py-1.5 px-2 text-right font-medium">20D</th>
										<th className="py-1.5 pl-2 text-right font-medium" title={SLOPE_R2_UNIT}>
											斜率 R²
										</th>
									</tr>
								</thead>
								<tbody className="divide-y divide-(--border-subtle)">
									{topEtfs.map((row) => (
										<tr key={row.instrument_id} className="hover:bg-(--interaction-hover-subtle-bg)">
											<td className="py-1.5 pr-2">
												<div className="flex items-baseline gap-1.5">
													<Link
														to="/instruments/$id"
														params={{ id: String(row.instrument_id) }}
														search={{
															tab: "chart",
															...(row.trade_date ? { observeDate: row.trade_date } : {}),
														}}
														onClick={() =>
															useNavigationTrailStore.getState().pushFrame({
																route: "/markets",
																destination: `/instruments/${row.instrument_id}`,
																search: { view: "overview" },
																label: "市场全景",
																selectionKey: String(row.instrument_id),
															})
														}
														className="font-medium text-(--text-primary) hover:text-(--text-link)"
													>
														{row.name}
													</Link>
													<span className="shrink-0 whitespace-nowrap font-data text-(--text-tertiary)">
														{row.ticker}
													</span>
												</div>
											</td>
											<td className="py-1.5 px-2 text-(--text-secondary)">
												{ETF_BUCKET_LABELS[row.asset_class_group]}
											</td>
											<td className={`py-1.5 px-2 text-right font-tabular ${pctDirectionClass(row.change_rate)}`}>
												{formatSignedPct(row.change_rate)}
											</td>
											<td
												className={`py-1.5 px-2 text-right font-tabular font-medium ${pctDirectionClass(row.return_20d)}`}
											>
												{formatSignedPct(row.return_20d)}
											</td>
											<td className="py-1.5 pl-2 text-right font-tabular text-(--text-secondary)">
												<button
													type="button"
													onClick={(e) =>
														onToggleQuickChart?.(
															{
																instrumentId: row.instrument_id,
																ticker: row.ticker,
																name: row.name,
																observeDate: row.trade_date ?? null,
															},
															e.currentTarget,
														)
													}
													className="underline decoration-dotted underline-offset-2 hover:text-(--text-primary)"
													title={`点击快览 K 线 · 单位：${SLOPE_R2_UNIT}`}
												>
													{formatSlopeR2(row.slope_r2_20d)}
												</button>
											</td>
										</tr>
									))}
								</tbody>
							</table>
						</div>
					)}
				</section>
			</div>

			{/* Band 3: Bottom SW-L1 Industry Momentum Diffusion Heatmap */}
			<section aria-label="申万一级行业动量热力图" className="bg-(--surface-panel-base) p-3">
				<div className="mb-2 flex items-center justify-between gap-2">
					<div className="flex items-baseline gap-2">
						<h2 className="text-sm font-semibold text-(--text-primary)">申万一级行业动量扩散</h2>
						<span className="text-sm text-(--text-tertiary)">
							共 {industryQuery.data?.formal_industry_count ?? "—"} 个行业 · 点击进入树图下钻成分股
						</span>
					</div>
					<Button type="button" size="xs" variant="ghost" onClick={() => onSelectView("industry")}>
						<span className="inline-flex items-center gap-1">
							展开行业树图
							<DittoIcon name="arrow-right" size={12} />
						</span>
					</Button>
				</div>
				<OverviewFailure name="行业热力图" query={industryQuery} />
				{industryQuery.isPending ? (
					<LoadingSkeleton variant="table" />
				) : industryQuery.isError && !industryQuery.data ? null : sortedIndustries.length === 0 ? (
					<p className="py-4 text-center text-xs text-(--text-tertiary)">暂无申万行业热力数据。</p>
				) : (
					<div
						data-testid="markets-overview-industry-heatmap"
						className="grid grid-cols-3 gap-1 sm:grid-cols-5 lg:grid-cols-8"
					>
						{sortedIndustries.map((group) => (
							<button
								key={group.industry_code}
								type="button"
								data-heat={heatBucket(group.weighted_change_rate)}
								onClick={() => onSelectView("industry")}
								className="heat-cell flex items-center justify-between gap-1 rounded-(--radius-2) border border-(--border-subtle) px-2 py-1.5 text-left text-sm transition-opacity hover:opacity-90"
							>
								<span className="truncate font-medium">{group.industry_name}</span>
								<span className="shrink-0 font-tabular">{formatSignedPct(group.weighted_change_rate)}</span>
							</button>
						))}
					</div>
				)}
			</section>
		</div>
	);
}
