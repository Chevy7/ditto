import { useMemo } from "react";
import { DittoTable, type DittoTableColumn, type StatHeatmapCell, StatHeatmapGrid } from "@/components/data";
import type {
	HoldingLiquidityItemResponse,
	HoldingsCorrelationMatrixResponse,
	IndustryLiquidityItemResponse,
	PortfolioLiquiditySummaryResponse,
} from "../../api/risk";

const LIQUIDITY_STATUS_BADGE: Readonly<
	Record<
		HoldingLiquidityItemResponse["status"],
		{ readonly label: string; readonly symbol: string; readonly cls: string }
	>
> = {
	ok: {
		label: "充足",
		symbol: "●",
		cls: "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)",
	},
	elevated: {
		label: "偏紧",
		symbol: "▲",
		cls: "border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) text-(--risk-medium-fg)",
	},
	critical: {
		label: "退出瓶颈",
		symbol: "■",
		cls: "border-(--risk-critical-fg)/50 bg-(--risk-critical-bg) text-(--risk-critical-fg)",
	},
	missing_adv: {
		label: "缺成交额",
		symbol: "○",
		cls: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)",
	},
};

function fmtDays(value: number | null | undefined): string {
	return value !== null && value !== undefined && Number.isFinite(value)
		? `${value > 0 && value < 0.01 ? "<0.01" : value.toFixed(2)} 天`
		: "—";
}

function fmtMoneyInt(value: number | null | undefined): string {
	if (value === null || value === undefined || !Number.isFinite(value)) return "—";
	return `¥${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(value)}`;
}

function fmtCorr(value: number): string {
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	return `${sign}${Math.abs(value).toFixed(2)}`;
}

function industryRiskBadge(maxDays: number | null): { readonly label: string; readonly cls: string } {
	if (maxDays === null || !Number.isFinite(maxDays)) {
		return {
			label: "缺数据",
			cls: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)",
		};
	}
	if (maxDays >= 5) {
		return {
			label: "退出瓶颈",
			cls: "border-(--risk-critical-fg)/50 bg-(--risk-critical-bg) text-(--risk-critical-fg)",
		};
	}
	if (maxDays >= 2) {
		return {
			label: "偏紧",
			cls: "border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) text-(--risk-medium-fg)",
		};
	}
	return {
		label: "充足",
		cls: "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)",
	};
}

type IndustryCoverage = IndustryLiquidityItemResponse & { covered: number; full: number; sharePct: number | null };
const INDUSTRY_DTL_COLUMNS: readonly DittoTableColumn<IndustryCoverage>[] = [
	{
		id: "industry",
		header: "行业",
		sticky: true,
		alwaysVisible: true,
		sortable: true,
		accessor: (row) => row.industry,
		render: (row) => <span className="font-medium text-(--color-foreground)">{row.industry}</span>,
	},
	{
		id: "max_days",
		header: "最慢退清",
		numeric: true,
		sortable: true,
		accessor: (row) => row.max_days ?? -1,
		render: (row) => {
			const badge = industryRiskBadge(row.max_days);
			if (row.full < row.position_count)
				return (
					<span>
						{fmtDays(row.max_days)} · {row.covered ? "仅已覆盖" : "缺数据"}
					</span>
				);
			return (
				<span className="inline-flex items-center gap-1.5 font-data tabular-nums">
					<span>{fmtDays(row.max_days)}</span>
					<span className={`rounded-(--radius-sm) border px-1.5 py-0.5 font-sans text-xs ${badge.cls}`}>
						{badge.label}
					</span>
				</span>
			);
		},
	},
	{
		id: "weight",
		header: "占比",
		numeric: true,
		sortable: true,
		accessor: (row) => row.sharePct ?? row.total_position_value,
		render: (row) => (row.sharePct !== null ? `${row.sharePct.toFixed(1)}%` : fmtMoneyInt(row.total_position_value)),
	},
	{
		id: "position_count",
		header: "覆盖",
		numeric: true,
		sortable: true,
		accessor: (row) => row.position_count,
		render: (row) => `${row.covered}/${row.position_count} 只`,
	},
];

const HOLDING_DTL_COLUMNS: readonly DittoTableColumn<HoldingLiquidityItemResponse>[] = [
	{
		id: "symbol",
		header: "标的",
		sticky: true,
		alwaysVisible: true,
		sortable: true,
		accessor: (row) => row.symbol,
		render: (row) => (
			<div className="flex flex-col">
				<span className="font-data font-medium text-(--color-foreground)">{row.symbol}</span>
				<span className="text-xs text-(--color-foreground-secondary)">{row.name}</span>
			</div>
		),
	},
	{
		id: "days_to_liquidate",
		header: "退清",
		numeric: true,
		sortable: true,
		accessor: (row) => row.days_to_liquidate ?? -1,
		render: (row) => <span className="font-data font-semibold tabular-nums">{fmtDays(row.days_to_liquidate)}</span>,
	},
	{
		id: "status",
		header: "评估",
		alwaysVisible: true,
		render: (row) => {
			if (row.status !== "missing_adv" && (row.adv_sample_days ?? 0) < 20)
				return <span data-testid={`risk-dtl-status-${row.instrument_id}`}>窗口未满</span>;
			const meta = LIQUIDITY_STATUS_BADGE[row.status] ?? LIQUIDITY_STATUS_BADGE.missing_adv;
			return (
				<span
					data-testid={`risk-dtl-status-${row.instrument_id}`}
					className={`inline-flex items-center gap-1 rounded-(--radius-sm) border px-1.5 py-0.5 text-xs font-medium ${meta.cls}`}
				>
					<span aria-hidden="true">{meta.symbol}</span>
					{meta.label}
				</span>
			);
		},
	},
	{
		id: "coverage",
		header: "覆盖",
		numeric: true,
		sortable: true,
		accessor: (row) => row.adv_sample_days ?? -1,
		render: (row) => <span className="font-tabular text-xs">{row.adv_sample_days ?? "—"}/20 日</span>,
	},
];

export interface RiskCorrelationLiquidityPanelProps {
	readonly correlationMatrix: HoldingsCorrelationMatrixResponse | null | undefined;
	readonly liquidity: PortfolioLiquiditySummaryResponse | null | undefined;
}

/**
 * Lazy-loaded Stage N4 Portfolio Risk sub-panel:
 * 1) 120d Pairwise Holdings Correlation Matrix (Scale 2 CN/Intl-invariant OKLCH diverging heatmap + Top-3 pairs)
 * 2) Liquidity Days-to-Liquidate (10% ADV_20) by Shenwan L1 industry & individual holding bottlenecks.
 */
export function RiskCorrelationLiquidityPanel({ correlationMatrix, liquidity }: RiskCorrelationLiquidityPanelProps) {
	const industries = useMemo(() => {
		if (!liquidity) return [];
		const coverage = new Map<string, { covered: number; full: number }>();
		for (const holding of liquidity.holdings) {
			if (holding.days_to_liquidate == null) continue;
			const counts = coverage.get(holding.industry) ?? { covered: 0, full: 0 };
			counts.covered++;
			if (holding.adv_sample_days === liquidity.adv_window_days) counts.full++;
			coverage.set(holding.industry, counts);
		}
		const totalValue = liquidity.by_industry.reduce((sum, row) => sum + Math.max(0, row.total_position_value), 0);
		return liquidity.by_industry.map((row) => ({
			...row,
			...(coverage.get(row.industry) ?? { covered: 0, full: 0 }),
			sharePct: totalValue > 0 ? (row.total_position_value / totalValue) * 100 : null,
		}));
	}, [liquidity]);
	const covered = liquidity?.holdings.filter((row) => row.days_to_liquidate != null).length ?? 0;
	const complete = liquidity?.holdings.every(
		(row) => row.days_to_liquidate != null && row.adv_sample_days === liquidity.adv_window_days,
	);
	const labels = useMemo(() => {
		if (!correlationMatrix) return [];
		return correlationMatrix.symbols.map((sym, idx) => {
			const name = correlationMatrix.names[idx];
			return name ? `${sym} ${name}` : sym;
		});
	}, [correlationMatrix]);

	const heatmapCells = useMemo<readonly (readonly (StatHeatmapCell | null)[])[]>(() => {
		if (!correlationMatrix) return [];
		return correlationMatrix.matrix.map((row, r) =>
			row.map((val, c) => {
				const isOffDiag = r !== c;
				const n = correlationMatrix.overlap_days?.[r]?.[c];
				const isHigh = isOffDiag && val !== null && Number.isFinite(val) && Math.abs(val) >= 0.7;
				return {
					value: val,
					displayText: val !== null && Number.isFinite(val) ? fmtCorr(val) : "—",
					detail:
						`共同收益 ${n ?? "—"} / ${correlationMatrix.window_days} 日 · ` +
						(val === null || !Number.isFinite(val)
							? n == null
								? "样本待核"
								: n < correlationMatrix.min_overlap_days
									? "有效重叠样本不足"
									: "无有效波动"
							: r === c
								? "自身对角线"
								: isHigh
									? "高相关性持仓对（|r| ≥ 0.70），注意隐性同向风险"
									: `${correlationMatrix.symbols[r] ?? ""} vs ${correlationMatrix.symbols[c] ?? ""}`),
					highlighted: isHigh,
				};
			}),
		);
	}, [correlationMatrix]);

	return (
		<div className="divide-y divide-(--border-subtle)">
			{/* 120d Pairwise Holdings Correlation Matrix */}
			<section
				aria-label="120 日持仓两两相关性矩阵"
				data-testid="risk-correlation-matrix-section"
				className="space-y-1.5 px-4 py-2"
			>
				<div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1 border-b border-(--border-subtle) pb-1">
					<div>
						<h2 className="ditto-sec-title text-(--text-primary)">
							{correlationMatrix?.window_days ?? 120} 日持仓两两相关性矩阵
						</h2>
						{correlationMatrix && correlationMatrix.instrument_ids.length >= 2 && (
							<p className="mt-0.5 text-xs text-(--text-tertiary)">
								深蓝为负 · 中性灰为 0 · 暖琥珀为正，识别隐性同向集中。
							</p>
						)}
					</div>
					{correlationMatrix && (
						<span className="font-tabular text-xs text-(--text-secondary)">
							收益日期并集 {correlationMatrix.sample_days} / {correlationMatrix.window_days} 日
							{correlationMatrix.min_overlap_days != null && ` · 每对至少重合 ${correlationMatrix.min_overlap_days} 日`}{" "}
							· {correlationMatrix.instrument_ids.length} 只持仓
						</span>
					)}
				</div>

				{!correlationMatrix || correlationMatrix.instrument_ids.length < 2 ? (
					<p className="text-xs text-(--text-secondary)">
						{correlationMatrix ? "持仓不足 2 只，无法计算两两相关性。" : "未取得相关性数据，请核对持仓与收益重叠天数。"}
					</p>
				) : (
					<div className="space-y-2">
						<aside
							aria-label="最高相关性持仓对 Top-3"
							data-testid="risk-correlation-top-pairs"
							className="space-y-1.5 text-xs"
						>
							<h3 className="font-semibold text-(--text-primary)">相关性最高的三组 (120 日)</h3>
							{correlationMatrix.top_pairs.length === 0 ? (
								<p className="text-(--text-secondary)">暂无可配对的高相关持仓。</p>
							) : (
								<ul className="divide-y divide-(--border-subtle) border-y border-(--border-subtle)">
									{correlationMatrix.top_pairs.slice(0, 3).map((pair, index) => {
										const highRisk = pair.correlation >= 0.7;
										return (
											<li
												key={`${pair.instrument_id_a}-${pair.instrument_id_b}`}
												className="flex flex-wrap items-center justify-between gap-2 py-1.5"
											>
												<div className="min-w-0">
													<span className="font-data font-medium text-(--text-primary)">
														#{index + 1} {pair.symbol_a} × {pair.symbol_b}
													</span>
													<span className="ml-2 text-(--text-tertiary)">
														{pair.name_a} / {pair.name_b}
													</span>
												</div>
												<div className="flex items-center gap-2 font-tabular">
													<span className="text-(--text-tertiary)">
														重叠 {pair.overlap_days} 日{highRisk ? " · 高同向集中" : ""}
													</span>
													<span
														className={`rounded-(--radius-2) px-1.5 py-0.5 font-semibold ${
															highRisk
																? "bg-(--risk-critical-bg) text-(--risk-critical-fg)"
																: "bg-(--surface-panel-base) text-(--text-primary)"
														}`}
													>
														r = {fmtCorr(pair.correlation)}
													</span>
												</div>
											</li>
										);
									})}
								</ul>
							)}
						</aside>

						<StatHeatmapGrid
							title="持仓日收益 Pearson 相关性热力图"
							ariaLabel="120日持仓两两收益相关性矩阵"
							rowHeaderLabel="持仓"
							rowLabels={labels}
							colLabels={correlationMatrix.symbols}
							cells={heatmapCells}
							maxAbs={1}
							formatValue={fmtCorr}
							legendHint="−1 深蓝 · 0 中性灰 · +1 暖琥珀 · 斜线为缺失"
							testId="risk-correlation-heatmap"
						/>
					</div>
				)}
			</section>

			{/* Liquidity Days-to-Liquidate (10% ADV_20) */}
			<section
				aria-label="流动性退清天数（10% ADV_20）"
				data-testid="risk-liquidity-dtl-section"
				className="space-y-1.5 px-4 py-2"
			>
				<div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1 border-b border-(--border-subtle) pb-1">
					<div>
						<h2 className="ditto-sec-title text-(--text-primary)">
							流动性退清天数（{Math.round((liquidity?.participation_rate ?? 0.1) * 100)}% ADV_
							{liquidity?.adv_window_days ?? 20}）
						</h2>
					</div>
					{liquidity && (
						<div className="flex flex-wrap items-center gap-3 font-tabular text-xs">
							<span>
								覆盖 {covered}/{liquidity.holdings.length} 只{!complete ? " · 仅已覆盖部分，见实取日数" : ""}
							</span>
							<span className="text-(--text-primary)">最慢：{fmtDays(liquidity.portfolio_max_days)}</span>
							<span className="text-(--text-secondary)">加权：{fmtDays(liquidity.portfolio_weighted_avg_days)}</span>
						</div>
					)}
				</div>

				{!liquidity || (liquidity.by_industry.length === 0 && liquidity.holdings.length === 0) ? (
					<p className="py-3 text-xs text-(--color-foreground-secondary)">当前评估日暂无持仓流动性退清天数样本。</p>
				) : (
					<div className="space-y-2">
						<div data-testid="risk-liquidity-by-industry" className="space-y-1.5">
							<h3 className="text-xs font-semibold text-(--color-foreground)">按申万一级行业汇总</h3>
							<DittoTable
								tableId="risk-liquidity-industry-dtl"
								caption="申万一级行业退清天数汇总"
								tableAriaLabel="申万一级行业退清天数汇总"
								rows={industries}
								columns={INDUSTRY_DTL_COLUMNS}
								getRowKey={(row) => row.industry}
								renderExpandedRow={(row) => (
									<div className="flex flex-wrap gap-x-6 gap-y-1 font-tabular text-xs text-(--color-foreground-secondary)">
										<span>持仓市值：{fmtMoneyInt(row.total_position_value)}</span>
										<span>加权退清天数：{fmtDays(row.weighted_avg_days)}</span>
										<span>
											覆盖：{row.covered}/{row.position_count} 只（满窗 {row.full} 只）
										</span>
									</div>
								)}
								showPresetBar={false}
								emptyMessage="暂无行业退清天数汇总。"
							/>
						</div>

						<div data-testid="risk-liquidity-holdings" className="space-y-1.5">
							<h3 className="text-xs font-semibold text-(--color-foreground)">单标的流动性退清明细</h3>
							<DittoTable
								tableId="risk-liquidity-holdings-dtl"
								caption="单标的 10% ADV_20 退清天数明细"
								tableAriaLabel="单标的 10% ADV_20 退清天数明细"
								rows={liquidity.holdings}
								columns={HOLDING_DTL_COLUMNS}
								getRowKey={(row) => String(row.instrument_id)}
								renderExpandedRow={(row) => (
									<div className="flex flex-wrap gap-x-6 gap-y-1 font-tabular text-xs text-(--color-foreground-secondary)">
										<span>申万行业：{row.industry}</span>
										<span>持仓市值：{fmtMoneyInt(row.position_value)}</span>
										<span>
											日均成交额：{fmtMoneyInt(row.adv_20_cny)}（{row.adv_sample_days ?? "—"}/20 日）
										</span>
									</div>
								)}
								getRowClassName={(row) =>
									row.status === "critical"
										? "bg-(--risk-critical-bg)"
										: row.status === "elevated"
											? "bg-(--risk-medium-bg)"
											: undefined
								}
								showPresetBar={false}
								emptyMessage="暂无单标的退清明细。"
							/>
						</div>
					</div>
				)}
			</section>
		</div>
	);
}
