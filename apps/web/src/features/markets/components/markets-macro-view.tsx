import { useState } from "react";
import { MacroMiniChart } from "@/components/data/macro-mini-chart";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Panel, PanelBody, PanelHeader } from "@/features/shell";
import { ErrorState } from "@/lib/error-boundary";
import { useMacroQuadrants } from "../hooks/use-markets-v2";

const LOOKBACK_OPTIONS = [3, 5, 10] as const;

function pct(value: number | null | undefined, digits = 2): string {
	if (value === null || value === undefined || !Number.isFinite(value)) return "—";
	return `${(value * 100).toFixed(digits)}%`;
}

function signedPct(value: number | null | undefined, digits = 2): string {
	if (value === null || value === undefined || !Number.isFinite(value)) return "—";
	const p = value * 100;
	const sign = p > 0 ? "+" : p < 0 ? "−" : "";
	return `${sign}${Math.abs(p).toFixed(digits)}%`;
}

function signedNumber(value: number, digits = 1): string {
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	return `${sign}${Math.abs(value).toLocaleString("en-US", { maximumFractionDigits: digits })}`;
}

export function MarketsMacroView() {
	const [lookbackYears, setLookbackYears] = useState<number>(10);
	const query = useMacroQuadrants(lookbackYears);

	if (query.isLoading) {
		return (
			<div className="grid grid-cols-1 gap-(--section-gap) lg:grid-cols-2">
				<LoadingSkeleton variant="chart" />
				<LoadingSkeleton variant="chart" />
				<LoadingSkeleton variant="chart" />
				<LoadingSkeleton variant="chart" />
			</div>
		);
	}

	if (query.isError) {
		return (
			<ErrorState
				title="宏观四象限数据加载失败"
				description={query.error instanceof Error ? query.error.message : "未知错误"}
				onRetry={() => void query.refetch()}
			/>
		);
	}

	const data = query.data;
	if (!data) return null;

	const { q1_erp_bands: q1, q2_cn_us_spread: q2, q3_fed_liquidity: q3, q4_futures_sentiment: q4 } = data;
	const q1Points = q1.points ?? [];
	const q2Points = q2.points ?? [];
	const q3Points = q3.points ?? [];
	const q4LatestBasis = q4.latest_basis ?? [];
	const q4BasisSeries = q4.basis_series ?? [];
	const q4Vintages = q4.alfred_vintages ?? [];

	return (
		<div data-info-level="l1" data-info-unit="markets-macro-quadrants" className="space-y-(--section-gap)">
			{/* Lookback & PIT header */}
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) pb-2 text-xs">
				<div className="flex flex-wrap items-center gap-3 text-(--color-foreground-secondary)">
					<span className="font-medium text-(--color-foreground)">宏观四象限实战仪表</span>
					<span className="font-data text-(--color-foreground-tertiary)">
						时点 {data.clock ? `${data.clock.as_of_date} ${data.clock.phase}` : "等待数据"}
					</span>
					{!data.data_available && (
						<span className="text-(--text-warning)">当前黄金湖宏观序列为空或部分缺失，零伪造填补</span>
					)}
				</div>
				<div className="inline-flex overflow-hidden rounded-(--radius-sm) border border-(--color-border)">
					{LOOKBACK_OPTIONS.map((yr) => (
						<button
							key={yr}
							type="button"
							aria-pressed={lookbackYears === yr}
							data-testid={`macro-lookback-${yr}y`}
							onClick={() => setLookbackYears(yr)}
							className={
								lookbackYears === yr
									? "bg-(--interaction-selected-bg) px-2.5 py-1 text-xs font-medium text-(--color-foreground)"
									: "bg-(--color-surface-1) px-2.5 py-1 text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
							}
						>
							{yr} 年
						</button>
					))}
				</div>
			</div>

			{/* 2×2 Responsive Quadrant Grid */}
			<div className="grid grid-cols-1 gap-(--section-gap) lg:grid-cols-2">
				{/* Q1: CSI300 ERP 10Y Percentile Bands */}
				<Panel data-testid="macro-quadrant-erp">
					<PanelHeader title="一、沪深300 ERP 历史分位带" subtitle={`${q1.index_code} · 20% / 50% / 80% 分位区`} />
					<PanelBody className="space-y-3 p-3">
						<div className="flex flex-wrap items-baseline justify-between gap-3 text-xs">
							<div className="flex items-baseline gap-2">
								<span className="font-data text-xl font-medium text-(--color-foreground)">{pct(q1.latest_erp)}</span>
								<span className="text-(--color-foreground-tertiary)">
									历史分位{" "}
									<strong className="font-data text-(--color-foreground)">
										{q1.current_percentile_rank !== null && q1.current_percentile_rank !== undefined
											? `${(q1.current_percentile_rank * 100).toFixed(0)}%`
											: "—"}
									</strong>
								</span>
							</div>
							<div className="flex flex-wrap gap-3 font-data text-(--color-foreground-tertiary)">
								<span>PE_TTM {q1.latest_pe_ttm?.toFixed(2) ?? "—"}</span>
								<span>中债10Y {pct(q1.latest_cn_10y_yield)}</span>
								<span>
									P20/P50/P80 {pct(q1.p20, 1)}/{pct(q1.p50, 1)}/{pct(q1.p80, 1)}
								</span>
							</div>
						</div>
						<MacroMiniChart
							title="CSI300 ERP 历史分位带"
							ariaLabel="沪深300 股权风险溢价 ERP 十年历史分位带图"
							dates={q1Points.map((p) => p.trade_date)}
							band={
								q1.p20 !== null && q1.p20 !== undefined && q1.p80 !== null && q1.p80 !== undefined
									? { low: q1.p20, mid: q1.p50 ?? null, high: q1.p80, label: "20%/50%/80%" }
									: null
							}
							series={[
								{
									id: "erp",
									label: "ERP",
									values: q1Points.map((p) => p.erp),
									color: "var(--chart-run-1)",
									lineStyle: "solid",
									formatValue: (v) => pct(v),
								},
							]}
						/>
					</PanelBody>
				</Panel>

				{/* Q2: CN-US 10Y Spread vs USDCNY */}
				<Panel data-testid="macro-quadrant-spread">
					<PanelHeader
						title="二、中美 10Y 利差 vs 人民币汇率"
						subtitle={`中债10Y − 美债10Y · ${q2.fx_symbol ?? "USDCNY"}`}
					/>
					<PanelBody className="space-y-3 p-3">
						<div className="flex flex-wrap items-baseline justify-between gap-3 text-xs">
							<div className="flex items-baseline gap-2">
								<span className="font-data text-xl font-medium text-(--color-foreground)">
									{q2.latest_spread !== null && q2.latest_spread !== undefined
										? `${Math.round(q2.latest_spread * 10000)} bp`
										: "—"}
								</span>
								<span className="font-data text-(--color-foreground-secondary)">
									汇率 {q2.latest_usdcny?.toFixed(3) ?? "—"}
								</span>
							</div>
							<div className="flex flex-wrap gap-3 font-data text-(--color-foreground-tertiary)">
								<span>中债10Y {pct(q2.latest_cn_10y)}</span>
								<span>美债10Y {pct(q2.latest_us_10y)}</span>
							</div>
						</div>
						<MacroMiniChart
							title="中美 10Y 利差 vs 汇率"
							ariaLabel="中美十年期国债利差与人民币汇率双轴走势图"
							dates={q2Points.map((p) => p.obs_date)}
							zeroLine
							series={[
								{
									id: "spread",
									label: "利差",
									values: q2Points.map((p) =>
										p.cn_us_10y_spread !== null && p.cn_us_10y_spread !== undefined ? p.cn_us_10y_spread * 100 : null,
									),
									color: "var(--chart-run-1)",
									lineStyle: "solid",
									axis: "left",
									formatValue: (v) => `${v.toFixed(2)}%`,
								},
								{
									id: "usdcny",
									label: "汇率",
									values: q2Points.map((p) => p.usdcny ?? null),
									color: "var(--chart-run-6)",
									lineStyle: "dashed",
									axis: "right",
									formatValue: (v) => v.toFixed(3),
								},
							]}
						/>
					</PanelBody>
				</Panel>

				{/* Q3: Fed Net Liquidity + 10Y TIPS vs Gold / Nasdaq */}
				<Panel data-testid="macro-quadrant-liquidity">
					<PanelHeader
						title="三、美联储净流动性 + 10Y TIPS vs 黄金/纳指"
						subtitle="WALCL − WTREGEN − RRPONTSYD · DFII10"
					/>
					<PanelBody className="space-y-3 p-3">
						<div className="flex flex-wrap items-baseline justify-between gap-3 text-xs">
							<div className="flex items-baseline gap-2">
								<span className="font-data text-xl font-medium text-(--color-foreground)">
									{q3.latest_fed_net_liquidity_bn_usd !== null && q3.latest_fed_net_liquidity_bn_usd !== undefined
										? `$${q3.latest_fed_net_liquidity_bn_usd.toLocaleString("en-US", { maximumFractionDigits: 1 })}B`
										: "—"}
								</span>
								<span className="font-data text-(--color-foreground-secondary)">
									TIPS {pct(q3.latest_real_yield_10y)}
								</span>
							</div>
							<div className="flex flex-wrap gap-3 font-data text-(--color-foreground-tertiary)">
								<span>黄金 {q3.latest_gold_close?.toFixed(1) ?? "—"}</span>
								<span>纳指 {q3.latest_nasdaq_close?.toFixed(1) ?? "—"}</span>
							</div>
						</div>
						<MacroMiniChart
							title="美联储净流动性与全球资产"
							ariaLabel="美联储净流动性、十年期实际利率与黄金纳指关系图"
							dates={q3Points.map((p) => p.obs_date)}
							series={[
								{
									id: "fed_liq",
									label: "净流$B",
									values: q3Points.map((p) => p.fed_net_liquidity_bn_usd ?? null),
									color: "var(--chart-run-1)",
									lineStyle: "solid",
									axis: "left",
									formatValue: (v) => v.toFixed(0),
								},
								{
									id: "gold",
									label: "黄金",
									values: q3Points.map((p) => p.gold_close ?? null),
									color: "var(--chart-run-5)",
									lineStyle: "dashed",
									axis: "right",
									formatValue: (v) => v.toFixed(0),
								},
								{
									id: "tips",
									label: "TIPS",
									values: q3Points.map((p) =>
										p.real_yield_10y !== null && p.real_yield_10y !== undefined ? p.real_yield_10y * 100 : null,
									),
									color: "var(--chart-run-2)",
									lineStyle: "dotted",
									axis: "right",
									formatValue: (v) => `${v.toFixed(2)}%`,
								},
							]}
						/>
					</PanelBody>
				</Panel>

				{/* Q4: Small-Cap Crowding (IM/IC/IF/IH Basis + Small-Cap Share + Limit Temperature) */}
				<Panel data-testid="macro-quadrant-sentiment">
					<PanelHeader
						title="四、小盘拥挤度与期指贴水温度计"
						subtitle="IM / IC / IF / IH 年化基差率 · 小盘成交占比 · 涨跌停"
					/>
					<PanelBody className="space-y-3 p-3">
						<div className="flex flex-wrap items-center justify-between gap-2 text-xs">
							<div className="flex flex-wrap gap-2">
								{q4LatestBasis.map((b) => (
									<span
										key={b.product}
										className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-muted) px-2 py-0.5 font-data"
									>
										<strong className="text-(--color-foreground)">{b.product}</strong>{" "}
										<span
											className={
												(b.annualized_basis_rate ?? 0) < 0 ? "text-(--color-market-down)" : "text-(--color-market-up)"
											}
										>
											{signedPct(b.annualized_basis_rate, 1)}
										</span>
									</span>
								))}
							</div>
							<div className="flex flex-wrap gap-3 font-data text-(--color-foreground-tertiary)">
								<span>小盘占比 {pct(q4.latest_small_cap_turnover_share, 1)}</span>
								<span className="text-(--color-market-up)">涨停 {q4.latest_limit_up_count}</span>
								<span className="text-(--color-market-down)">跌停 {q4.latest_limit_down_count}</span>
								<span>炸板 {q4.latest_broken_limit_count}</span>
							</div>
						</div>
						<MacroMiniChart
							title="期指年化贴水与情绪"
							ariaLabel="中金所 IM、IC、IF 期指年化贴水率与小盘拥挤度走势图"
							dates={q4BasisSeries.map((p) => p.trade_date)}
							zeroLine
							series={[
								{
									id: "im",
									label: "IM",
									values: q4BasisSeries.map((p) =>
										p.im_annualized_basis !== null && p.im_annualized_basis !== undefined
											? p.im_annualized_basis * 100
											: null,
									),
									color: "var(--chart-run-6)",
									lineStyle: "solid",
									formatValue: (v) => `${v.toFixed(1)}%`,
								},
								{
									id: "ic",
									label: "IC",
									values: q4BasisSeries.map((p) =>
										p.ic_annualized_basis !== null && p.ic_annualized_basis !== undefined
											? p.ic_annualized_basis * 100
											: null,
									),
									color: "var(--chart-run-1)",
									lineStyle: "dashed",
									formatValue: (v) => `${v.toFixed(1)}%`,
								},
								{
									id: "if",
									label: "IF",
									values: q4BasisSeries.map((p) =>
										p.if_annualized_basis !== null && p.if_annualized_basis !== undefined
											? p.if_annualized_basis * 100
											: null,
									),
									color: "var(--chart-series-neutral)",
									lineStyle: "dotted",
									formatValue: (v) => `${v.toFixed(1)}%`,
								},
							]}
						/>
					</PanelBody>
				</Panel>
			</div>

			{/* ALFRED Revision Annotations (PIT Vintage Transparency) */}
			<Panel data-testid="macro-alfred-vintages" data-info-level="l2" data-info-unit="markets-alfred-vintages">
				<PanelHeader
					title="ALFRED 宏观修订注记（PIT 当时可知口径）"
					subtitle="切回历史 QueryClock 自动读取该时点已公布的初值/修订值，严禁使用未来重述值"
					count={q4Vintages.length}
				/>
				<PanelBody className="p-3">
					{q4Vintages.length === 0 ? (
						<p className="text-xs text-(--color-foreground-tertiary)">
							当前 QueryClock 截至日内暂无新增 ALFRED 宏观修订记录。
						</p>
					) : (
						<div className="divide-y divide-(--color-border-subtle) text-xs">
							{q4Vintages.map((v) => (
								<div
									key={`${v.series_id}-${v.obs_date}-${v.realtime_start}`}
									className="flex flex-wrap items-center justify-between gap-2 py-2"
								>
									<div className="flex flex-wrap items-center gap-2">
										<span className="font-code font-medium text-(--color-foreground)">{v.series_id}</span>
										<span className="text-(--color-foreground-tertiary)">观测期 {v.obs_date}</span>
										<span className="font-data text-(--color-foreground-tertiary)">
											发布 {v.previous_realtime_start} → {v.realtime_start}
										</span>
									</div>
									<div className="flex items-center gap-3 font-data">
										<span className="text-(--color-foreground-secondary)">
											{v.previous_value.toLocaleString("en-US")} → {v.revised_value.toLocaleString("en-US")}{" "}
											{v.unit ?? ""}
										</span>
										<span className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-muted) px-1.5 py-0.5 text-(--color-foreground)">
											修订 {signedNumber(v.revision_delta)}
										</span>
									</div>
								</div>
							))}
						</div>
					)}
				</PanelBody>
			</Panel>
		</div>
	);
}
