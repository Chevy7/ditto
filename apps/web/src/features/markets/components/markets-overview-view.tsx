import { Link } from "@tanstack/react-router";
import { useMemo } from "react";
import { MacroMiniChart } from "@/components/data/macro-mini-chart";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { FormattedFigure, HairlineBand, HairlineBandCell } from "@/components/layout";
import { Button } from "@/components/ui/button";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { formatSignedPct, pctDirectionClass } from "@/lib/format-market";
import type { MarketContext } from "../api/market-evidence";
import { ETF_BUCKET_LABELS, type ETFRotationItemResponse } from "../api/markets";
import { useEtfRotation, useIndustryHeatmap, useMacroQuadrants } from "../hooks/use-markets";
import type { MarketsViewMode } from "./market-view-contracts";
import type { MarketsQuickChartTarget } from "./markets-industry-view";
import { MarketsLiveGlobalBoard } from "./markets-live-global-board";

export interface MarketsOverviewViewProps {
	readonly context?: MarketContext | undefined;
	readonly onSelectView: (next: MarketsViewMode) => void;
	readonly onToggleQuickChart?: (target: MarketsQuickChartTarget, el: HTMLElement | null) => void;
}

function rebaseTo100(values: readonly (number | null | undefined)[]): readonly (number | null)[] {
	const base = values.find((v): v is number => typeof v === "number" && Number.isFinite(v) && v > 0) ?? null;
	if (base === null) return values.map(() => null);
	return values.map((v) => (typeof v === "number" && Number.isFinite(v) ? (v / base) * 100 : null));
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

function buildVerdict(
	context: MarketContext | undefined,
	advancing: number,
	totalIndustries: number,
	erpPctRank: number | null | undefined,
): { readonly headline: string; readonly summary: string } {
	const breadthText =
		totalIndustries > 0
			? `申万一级 ${advancing}/${totalIndustries} 上涨（宽度 ${Math.round((advancing / totalIndustries) * 100)}%）`
			: "等待申万行业行情截面";
	const erpText =
		erpPctRank !== null && erpPctRank !== undefined
			? `沪深300 ERP 位于近 10 年 ${(erpPctRank * 100).toFixed(0)}% 分位`
			: "ERP 分位待补全";

	if (context?.status === "blocked") {
		return {
			headline: `市场结论已阻断 · 缺 ${context.missing_inputs.length} 项核心输入`,
			summary: `${breadthText} · 系统按 fail-closed 原则不输出伪完整判断。`,
		};
	}
	if (context?.regime_label === "risk_on") {
		return {
			headline: "风险偏好占优 · 顺势跟踪强势行业与动量 ETF",
			summary: `${breadthText} · ${erpText}。`,
		};
	}
	if (context?.regime_label === "risk_off") {
		return {
			headline: "风险规避主导 · 收缩弹性敞口，优先红利与债金防御",
			summary: `${breadthText} · ${erpText}。`,
		};
	}
	if (totalIndustries > 0) {
		const ratio = advancing / totalIndustries;
		if (ratio >= 0.65) {
			return {
				headline: `市场普涨扩散 · ${advancing}/${totalIndustries} 申万行业收红`,
				summary: `${erpText} · 结构偏多，注意拥挤度与单票风险预算。`,
			};
		}
		if (ratio <= 0.35) {
			return {
				headline: `市场承压收缩 · 仅 ${advancing}/${totalIndustries} 行业上涨`,
				summary: `${erpText} · 严守止损位与组合 1R 上限。`,
			};
		}
		return {
			headline: `市场结构分化 · ${advancing}/${totalIndustries} 行业上涨`,
			summary: `${erpText} · 聚焦相对强势板块与高斜率 R² ETF。`,
		};
	}
	return {
		headline: "市场均衡运行 · 跨资产与行业全景同步中",
		summary: `${breadthText} · ${erpText}。`,
	};
}

export function MarketsOverviewView({ context, onSelectView, onToggleQuickChart }: MarketsOverviewViewProps) {
	const macroQuery = useMacroQuadrants(10);
	const industryQuery = useIndustryHeatmap();
	const etfQuery = useEtfRotation();

	const industries = useMemo(
		() => (industryQuery.data?.industries ?? []).filter((g) => g.industry_code !== "UNCLASSIFIED"),
		[industryQuery.data?.industries],
	);
	const advancingCount = useMemo(
		() =>
			industryQuery.data?.advancing_formal_count ?? industries.filter((g) => (g.weighted_change_rate ?? 0) > 0).length,
		[industries, industryQuery.data?.advancing_formal_count],
	);
	const formalCount = industryQuery.data?.effective_formal_count ?? industries.length;
	const expectedFormalCount = industryQuery.data?.expected_formal_count ?? 31;
	const unclassifiedSummary = industryQuery.data?.unclassified_summary ?? null;
	const sortedIndustries = useMemo(
		() =>
			[...industries].sort(
				(a, b) =>
					(b.weighted_change_rate ?? Number.NEGATIVE_INFINITY) - (a.weighted_change_rate ?? Number.NEGATIVE_INFINITY),
			),
		[industries],
	);
	const topIndustry = sortedIndustries[0] ?? null;
	const topIndustryName = industryQuery.data?.top_formal_industry_name ?? topIndustry?.industry_name ?? null;
	const topIndustryRate = industryQuery.data?.top_formal_change_rate ?? topIndustry?.weighted_change_rate ?? null;

	const topEtfs = useMemo<readonly ETFRotationItemResponse[]>(() => {
		const all = (etfQuery.data?.groups ?? []).flatMap((g) => g.items ?? []);
		return [...all]
			.sort((a, b) => (b.return_20d ?? Number.NEGATIVE_INFINITY) - (a.return_20d ?? Number.NEGATIVE_INFINITY))
			.slice(0, 6);
	}, [etfQuery.data]);
	const leadingEtf = topEtfs[0] ?? null;

	const q1 = macroQuery.data?.q1_erp_bands;
	const q3Points = macroQuery.data?.q3_fed_liquidity.points ?? [];
	const q2Points = macroQuery.data?.q2_cn_us_spread.points ?? [];
	const crossAssetSeries = useMemo(() => {
		const gold = rebaseTo100(q3Points.map((p) => p.gold_close));
		const nasdaq = rebaseTo100(q3Points.map((p) => p.nasdaq_close));
		const hasQ3 = gold.some((v) => v !== null) || nasdaq.some((v) => v !== null);
		if (hasQ3 && q3Points.length > 0) {
			return {
				dates: q3Points.map((p) => p.obs_date),
				series: [
					{ id: "gold", label: "黄金（基期=100）", values: gold, color: "var(--chart-run-4)" },
					{ id: "nasdaq", label: "纳指（基期=100）", values: nasdaq, color: "var(--chart-run-1)" },
				],
				subtitle: "近 3 年归一走势（首日 = 100）",
			};
		}
		if (q2Points.length > 0) {
			return {
				dates: q2Points.map((p) => p.obs_date),
				series: [
					{
						id: "cn10y",
						label: "中债 10Y (%)",
						values: q2Points.map((p) => p.cn_10y_yield ?? null),
						color: "var(--chart-run-1)",
					},
					{
						id: "us10y",
						label: "美债 10Y (%)",
						values: q2Points.map((p) => p.us_10y_yield ?? null),
						color: "var(--chart-run-2)",
					},
				],
				subtitle: "中美 10Y 国债收益率对照",
			};
		}
		return null;
	}, [q2Points, q3Points]);

	const verdict = buildVerdict(
		context,
		advancingCount,
		formalCount,
		macroQuery.isLoading ? null : q1?.current_percentile_rank,
	);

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
					label="沪深300 ERP"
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
					<span className="text-sm text-(--text-tertiary)">权益风险溢价 · {q1?.index_code ?? "000300.SH"}</span>
				</HairlineBandCell>

				<HairlineBandCell
					label="行业扩散宽度"
					meta={
						formalCount > 0
							? `${advancingCount}/${formalCount}${formalCount < expectedFormalCount ? `（应有 ${expectedFormalCount}）` : ""}`
							: "—"
					}
				>
					<FormattedFigure
						size="md"
						value={formalCount > 0 ? (advancingCount / formalCount) * 100 : null}
						decimals={0}
						suffix="%"
						className="text-(--text-primary)"
					/>
					<span className="truncate text-sm text-(--text-tertiary)">
						{topIndustryName ? `领涨：${topIndustryName} ${formatSignedPct(topIndustryRate)}` : "等待申万截面"}
						{unclassifiedSummary && unclassifiedSummary.stock_count > 0
							? ` · 未分类 ${unclassifiedSummary.stock_count} 只另列`
							: ""}
					</span>
				</HairlineBandCell>

				<HairlineBandCell
					label="核心 ETF 20D 动量领跑"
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
						{leadingEtf ? `${leadingEtf.name} (${leadingEtf.ticker})` : "等待 ETF 轮动截面"}
					</span>
				</HairlineBandCell>
			</HairlineBand>

			{/* Band 1.5: Tier 2 6-Group Live Global Macro / Crypto Matrix */}
			<MarketsLiveGlobalBoard />

			{/* Band 2: 58/42 Cross-Asset Normalized Trend + Core ETF Rotation */}
			<div className="grid grid-cols-1 divide-y divide-(--border-subtle) border-b border-(--border-subtle) lg:grid-cols-[minmax(0,58fr)_minmax(0,42fr)] lg:divide-x lg:divide-y-0">
				<section aria-label="跨资产归一走势" className="flex min-w-0 flex-col bg-(--surface-panel-base) p-3">
					<div className="mb-2 flex items-center justify-between gap-2">
						<div>
							<h2 className="text-sm font-semibold text-(--text-primary)">跨资产归一走势</h2>
							<p className="text-sm text-(--text-tertiary)">{crossAssetSeries?.subtitle ?? "等待宏观序列加载"}</p>
						</div>
						<Button type="button" size="xs" variant="ghost" onClick={() => onSelectView("macro")}>
							<span className="inline-flex items-center gap-1">
								展开宏观四象限
								<DittoIcon name="arrow-right" size={12} />
							</span>
						</Button>
					</div>
					{macroQuery.isLoading ? (
						<LoadingSkeleton variant="chart" />
					) : crossAssetSeries ? (
						<MacroMiniChart
							title="跨资产归一走势"
							ariaLabel="跨资产归一走势图"
							dates={crossAssetSeries.dates}
							series={crossAssetSeries.series}
							height={196}
						/>
					) : (
						<p className="py-10 text-center text-xs text-(--text-tertiary)">
							当前快照暂无跨资产时序，可切换「宏观四象限」核对明细。
						</p>
					)}
				</section>

				<section aria-label="核心 ETF 轮动速览" className="flex min-w-0 flex-col bg-(--surface-canvas) p-3">
					<div className="mb-2 flex items-center justify-between gap-2">
						<div>
							<h2 className="text-sm font-semibold text-(--text-primary)">核心 ETF 轮动</h2>
							<p className="text-sm text-(--text-tertiary)">按 20D 动量排序 · 点击标的名看图</p>
						</div>
						<Button type="button" size="xs" variant="ghost" onClick={() => onSelectView("etf")}>
							<span className="inline-flex items-center gap-1">
								完整 ETF 矩阵
								<DittoIcon name="arrow-right" size={12} />
							</span>
						</Button>
					</div>
					{etfQuery.isLoading ? (
						<LoadingSkeleton variant="table" />
					) : topEtfs.length === 0 ? (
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
										<th className="py-1.5 pl-2 text-right font-medium">斜率 R²</th>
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
														search={{ tab: "chart" }}
														className="font-medium text-(--text-primary) hover:text-(--text-link)"
													>
														{row.name}
													</Link>
													<span className="font-data text-(--text-tertiary)">{row.ticker}</span>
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
													title="点击快览 K 线"
												>
													{row.slope_r2_20d != null && Number.isFinite(row.slope_r2_20d)
														? row.slope_r2_20d === 0
															? "0"
															: Math.abs(row.slope_r2_20d) < 0.01
																? row.slope_r2_20d.toFixed(6)
																: row.slope_r2_20d.toFixed(4)
														: "—"}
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
							共 {industries.length} 个行业 · 点击进入树图下钻成分股
						</span>
					</div>
					<Button type="button" size="xs" variant="ghost" onClick={() => onSelectView("industry")}>
						<span className="inline-flex items-center gap-1">
							展开行业树图
							<DittoIcon name="arrow-right" size={12} />
						</span>
					</Button>
				</div>
				{industryQuery.isLoading ? (
					<LoadingSkeleton variant="table" />
				) : sortedIndustries.length === 0 ? (
					<p className="py-4 text-center text-xs text-(--text-tertiary)">暂无申万行业热力数据。</p>
				) : (
					<div
						data-testid="markets-overview-industry-heatmap"
						className="grid grid-cols-3 gap-1 sm:grid-cols-5 lg:grid-cols-8"
					>
						{sortedIndustries.slice(0, 24).map((group) => (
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
