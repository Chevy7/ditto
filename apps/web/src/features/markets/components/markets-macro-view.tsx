import { useState } from "react";
import { MacroMiniChart } from "@/components/data/macro-mini-chart";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Panel, PanelBody, PanelHeader, useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { ErrorState } from "@/lib/error-boundary";
import { formatPct, formatSignedPct } from "@/lib/format-market";
import { useMacroQuadrants } from "../hooks/use-markets";

const LOOKBACK_OPTIONS = [3, 5, 10] as const;

function signedNumber(value: number, digits = 1): string {
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	return `${sign}${Math.abs(value).toLocaleString("en-US", { maximumFractionDigits: digits })}`;
}

/** Rebase a positive price series to 100 at its first finite observation for commensurable comparison. */
function rebaseSeriesTo100(values: readonly (number | null | undefined)[]): {
	readonly indexed: readonly (number | null)[];
	readonly base: number | null;
} {
	const base = values.find((v): v is number => typeof v === "number" && Number.isFinite(v) && v > 0) ?? null;
	if (base === null) return { indexed: values.map(() => null), base: null };
	return {
		base,
		indexed: values.map((v) => (typeof v === "number" && Number.isFinite(v) ? (v / base) * 100 : null)),
	};
}

export function MarketsMacroView() {
	const [lookbackYears, setLookbackYears] = useState<number>(10);
	const clockMode = useQueryClockStore((state) => state.mode);
	const clockAsOfDate = useQueryClockStore((state) => state.asOfDate);
	const isHistoricalMode = clockMode === "historical";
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
				description={describeApiError(query.error)}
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
	const q4SentimentSeries = q4.sentiment_series ?? [];
	const q4Vintages = q4.alfred_vintages ?? [];

	const goldRebased = rebaseSeriesTo100(q3Points.map((p) => p.gold_close));
	const nasdaqRebased = rebaseSeriesTo100(q3Points.map((p) => p.nasdaq_close));
	const hasRiskAssetCurves = goldRebased.base !== null || nasdaqRebased.base !== null;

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

			{/* Historical Mode: Non-Same-Window Stage Strip strictly separated outside chart time axes */}
			{isHistoricalMode && (
				<section
					aria-label="非同窗阶段条独立示例"
					data-testid="macro-historical-stage-strip"
					className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-strip) px-3 py-2 text-xs"
				>
					<div className="flex flex-wrap items-center gap-2">
						<span className="rounded-(--radius-2) border border-(--brand-accent) bg-(--brand-accent-subtle) px-1.5 py-0.5 font-medium text-(--brand-accent-stamp-fg)">
							独立示例
						</span>
						<span className="font-medium text-(--text-primary)">非同窗宏观阶段参考条（已移出时间横轴）</span>
						<span className="text-(--text-secondary)">
							快照日 {clockAsOfDate ?? data.clock?.as_of_date ?? "—"} 仅作对照，不与下方时间轴混画同窗坐标
						</span>
					</div>
					<div className="flex flex-wrap items-center gap-1.5 font-data text-(--text-secondary)">
						{["宽松修复", "景气扩张", "滞胀紧缩", "衰退防御"].map((stage, idx) => {
							const pct = q1.current_percentile_rank;
							const activeIdx =
								pct === null || pct === undefined ? -1 : pct >= 0.7 ? 0 : pct >= 0.45 ? 1 : pct >= 0.2 ? 2 : 3;
							const isMatch = idx === activeIdx;
							return (
								<span
									key={stage}
									className={`rounded-(--radius-2) border px-2 py-0.5 ${
										isMatch
											? "border-(--brand-accent) bg-(--interaction-selected-bg) font-medium text-(--text-primary)"
											: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-tertiary)"
									}`}
								>
									{stage}
								</span>
							);
						})}
					</div>
				</section>
			)}

			{/* 2×2 Responsive Quadrant Grid */}
			<div className="grid grid-cols-1 gap-(--section-gap) lg:grid-cols-2">
				{/* Q1: CSI300 ERP 10Y Percentile Bands */}
				<Panel data-testid="macro-quadrant-erp">
					<PanelHeader title="一、沪深300 ERP 历史分位带" subtitle={`${q1.index_code} · 20% / 50% / 80% 分位区`} />
					<PanelBody className="space-y-3 p-3">
						<div className="flex flex-wrap items-baseline justify-between gap-3 text-xs">
							<div className="flex items-baseline gap-2">
								<span className="font-data text-xl font-medium text-(--color-foreground)">
									{formatPct(q1.latest_erp)}
								</span>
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
								<span>中债10Y {formatPct(q1.latest_cn_10y_yield)}</span>
								<span>
									P20/P50/P80 {formatPct(q1.p20, 1)}/{formatPct(q1.p50, 1)}/{formatPct(q1.p80, 1)}
								</span>
								<span>
									有效样本 {q1.effective_obs_count ?? q1Points.length}/{q1.calendar_obs_count ?? q1Points.length}
								</span>
							</div>
						</div>
						<MacroMiniChart
							title={`CSI300 ERP 近 ${lookbackYears} 年历史分位带`}
							ariaLabel={`沪深300 股权风险溢价 ERP 近 ${lookbackYears} 年历史分位带图`}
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
									formatValue: (v) => formatPct(v),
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
								<span>中债10Y {formatPct(q2.latest_cn_10y)}</span>
								<span>美债10Y {formatPct(q2.latest_us_10y)}</span>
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

				{/* Q3: Fed Net Liquidity + 10Y TIPS (dedicated dual-axis) & Gold / Nasdaq (rebased=100 sub-chart) */}
				<Panel data-testid="macro-quadrant-liquidity">
					<PanelHeader
						title="三、美联储净流动性 + 10Y TIPS vs 黄金/纳指"
						subtitle="WALCL − WTREGEN − RRPONTSYD · DFII10 · 黄金/纳指同基归一化"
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
									TIPS {formatPct(q3.latest_real_yield_10y)}
								</span>
							</div>
							<div className="flex flex-wrap gap-3 font-data text-(--color-foreground-tertiary)">
								<span>黄金 {q3.latest_gold_close?.toFixed(1) ?? "—"}</span>
								<span>纳指 {q3.latest_nasdaq_close?.toFixed(1) ?? "—"}</span>
							</div>
						</div>
						<MacroMiniChart
							title="美联储净流动性与 10Y TIPS"
							ariaLabel="美联储净流动性与十年期实际利率双轴走势图"
							dates={q3Points.map((p) => p.obs_date)}
							height={144}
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
									id: "tips",
									label: "TIPS",
									values: q3Points.map((p) =>
										p.real_yield_10y !== null && p.real_yield_10y !== undefined ? p.real_yield_10y * 100 : null,
									),
									color: "var(--chart-run-2)",
									lineStyle: "dashed",
									axis: "right",
									formatValue: (v) => `${v.toFixed(2)}%`,
								},
							]}
						/>
						{hasRiskAssetCurves && (
							<div className="border-t border-(--color-border-subtle) pt-2">
								<div className="mb-1 flex flex-wrap items-center justify-between gap-2 text-xs text-(--color-foreground-tertiary)">
									<span>黄金 / 纳指相对走势（起点 = 100）</span>
									<span data-testid="macro-risk-assets-spot" className="font-data tabular-nums">
										纵轴为归一读数 · 现价：黄金{" "}
										{q3.latest_gold_close !== null && q3.latest_gold_close !== undefined
											? q3.latest_gold_close.toFixed(0)
											: "—"}{" "}
										· 纳指{" "}
										{q3.latest_nasdaq_close !== null && q3.latest_nasdaq_close !== undefined
											? q3.latest_nasdaq_close.toFixed(0)
											: "—"}
									</span>
								</div>
								<MacroMiniChart
									title="黄金与纳指相对走势"
									ariaLabel="黄金与纳指归一化相对走势图"
									dates={q3Points.map((p) => p.obs_date)}
									height={108}
									series={[
										{
											id: "gold",
											label: "黄金",
											values: goldRebased.indexed,
											color: "var(--chart-run-5)",
											lineStyle: "solid",
											formatValue: (v) => v.toFixed(1),
										},
										{
											id: "nasdaq",
											label: "纳指",
											values: nasdaqRebased.indexed,
											color: "var(--chart-run-6)",
											lineStyle: "dashed",
											formatValue: (v) => v.toFixed(1),
										},
									]}
								/>
							</div>
						)}
						<div
							data-testid="macro-copper-gold-raw-reading"
							className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-strip) px-2.5 py-1.5 text-xs"
						>
							<span className="font-medium text-(--text-secondary)">原始读数区 · 铜金比（单点）</span>
							<span className="font-data text-(--text-tertiary) tabular-nums">
								黄金现货{" "}
								{q3.latest_gold_close !== null && q3.latest_gold_close !== undefined
									? q3.latest_gold_close.toFixed(1)
									: "—"}{" "}
								· 铜金比单点移出时间轴，仅展示原始读数（零伪趋势线）
							</span>
						</div>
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
											{formatSignedPct(b.annualized_basis_rate, 1)}
										</span>
									</span>
								))}
							</div>
							<div className="flex flex-wrap gap-3 font-data text-(--color-foreground-tertiary)">
								<span>小盘占比 {formatPct(q4.latest_small_cap_turnover_share, 1)}</span>
								<span className="text-(--color-market-up)">涨停 {q4.latest_limit_up_count}</span>
								<span className="text-(--color-market-down)">跌停 {q4.latest_limit_down_count}</span>
								<span>炸板 {q4.latest_broken_limit_count}</span>
							</div>
						</div>
						<MacroMiniChart
							title="期指年化贴水率"
							ariaLabel="中金所 IM、IC、IF、IH 期指年化贴水率走势图"
							dates={q4BasisSeries.map((p) => p.trade_date)}
							zeroLine
							height={144}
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
								{
									id: "ih",
									label: "IH",
									values: q4BasisSeries.map((p) =>
										p.ih_annualized_basis !== null && p.ih_annualized_basis !== undefined
											? p.ih_annualized_basis * 100
											: null,
									),
									color: "var(--chart-run-3)",
									lineStyle: "dashed",
									formatValue: (v) => `${v.toFixed(1)}%`,
								},
							]}
						/>
						{q4SentimentSeries.length > 0 && (
							<div className="border-t border-(--color-border-subtle) pt-2">
								<p className="mb-1 text-xs text-(--color-foreground-tertiary)">小盘成交占比与涨跌停温度</p>
								<MacroMiniChart
									title="小盘成交占比与涨停家数"
									ariaLabel="小盘成交占比与涨停家数情绪温度走势图"
									dates={q4SentimentSeries.map((p) => p.trade_date)}
									height={108}
									series={[
										{
											id: "small_cap_share",
											label: "小盘占比",
											values: q4SentimentSeries.map((p) =>
												p.small_cap_turnover_share !== null && p.small_cap_turnover_share !== undefined
													? p.small_cap_turnover_share * 100
													: null,
											),
											color: "var(--chart-run-1)",
											lineStyle: "solid",
											axis: "left",
											formatValue: (v) => `${v.toFixed(1)}%`,
										},
										{
											id: "limit_up",
											label: "涨停",
											values: q4SentimentSeries.map((p) => p.limit_up_count),
											color: "var(--chart-series-up)",
											lineStyle: "dashed",
											axis: "right",
											formatValue: (v) => `${Math.round(v)}家`,
										},
									]}
								/>
							</div>
						)}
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
