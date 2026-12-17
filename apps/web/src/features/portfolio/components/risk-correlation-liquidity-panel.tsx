import { useMemo } from "react";
import { DittoTable, type DittoTableColumn, type StatHeatmapCell, StatHeatmapGrid } from "@/components/data";
import type {
	HoldingLiquidityItemResponse,
	HoldingsCorrelationMatrixResponse,
	IndustryLiquidityItemResponse,
	PortfolioLiquiditySummaryResponse,
} from "../api/risk-v2";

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
	return value !== null && value !== undefined && Number.isFinite(value) ? `${value.toFixed(2)} 天` : "—";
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

const INDUSTRY_DTL_COLUMNS: readonly DittoTableColumn<IndustryLiquidityItemResponse>[] = [
	{
		id: "industry",
		header: "申万一级行业",
		sticky: true,
		alwaysVisible: true,
		sortable: true,
		accessor: (row) => row.industry,
		render: (row) => <span className="font-medium text-(--color-foreground)">{row.industry}</span>,
	},
	{
		id: "position_count",
		header: "持仓数",
		numeric: true,
		sortable: true,
		accessor: (row) => row.position_count,
		render: (row) => `${row.position_count} 只`,
	},
	{
		id: "total_value",
		header: "持仓市值",
		numeric: true,
		sortable: true,
		accessor: (row) => row.total_position_value,
		render: (row) => fmtMoneyInt(row.total_position_value),
	},
	{
		id: "weighted_avg_days",
		header: "加权退清天数",
		numeric: true,
		sortable: true,
		accessor: (row) => row.weighted_avg_days ?? -1,
		render: (row) => fmtDays(row.weighted_avg_days),
	},
	{
		id: "max_days",
		header: "最慢退清天数",
		numeric: true,
		sortable: true,
		accessor: (row) => row.max_days ?? -1,
		render: (row) => {
			const badge = industryRiskBadge(row.max_days);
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
		id: "industry",
		header: "申万行业",
		sortable: true,
		accessor: (row) => row.industry,
		render: (row) => <span className="text-(--color-foreground-secondary)">{row.industry}</span>,
	},
	{
		id: "position_value",
		header: "持仓市值",
		numeric: true,
		sortable: true,
		accessor: (row) => row.position_value,
		render: (row) => fmtMoneyInt(row.position_value),
	},
	{
		id: "adv_20_cny",
		header: "20日日均成交额",
		numeric: true,
		sortable: true,
		accessor: (row) => row.adv_20_cny ?? -1,
		render: (row) => fmtMoneyInt(row.adv_20_cny),
	},
	{
		id: "days_to_liquidate",
		header: "退清天数 (10% ADV)",
		numeric: true,
		sortable: true,
		accessor: (row) => row.days_to_liquidate ?? -1,
		render: (row) => <span className="font-data font-semibold tabular-nums">{fmtDays(row.days_to_liquidate)}</span>,
	},
	{
		id: "status",
		header: "流动性评估",
		alwaysVisible: true,
		render: (row) => {
			const meta = LIQUIDITY_STATUS_BADGE[row.status] ?? LIQUIDITY_STATUS_BADGE.missing_adv;
			return (
				<span
					data-testid={`risk-dtl-status-${row.instrument_id}`}
					className={`inline-flex items-center gap-1 rounded-(--radius-sm) border px-2 py-0.5 text-xs font-medium ${meta.cls}`}
				>
					<span aria-hidden="true">{meta.symbol}</span>
					{meta.label}
				</span>
			);
		},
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
				const isHigh = isOffDiag && val !== null && Number.isFinite(val) && Math.abs(val) >= 0.7;
				return {
					value: val,
					displayText: val !== null && Number.isFinite(val) ? fmtCorr(val) : "—",
					detail:
						val === null || !Number.isFinite(val)
							? "有效重叠样本不足"
							: r === c
								? "自身对角线"
								: isHigh
									? "高相关性持仓对（|r| ≥ 0.70），注意隐性同向风险"
									: `${correlationMatrix.symbols[r] ?? ""} vs ${correlationMatrix.symbols[c] ?? ""}`,
					highlighted: isHigh,
				};
			}),
		);
	}, [correlationMatrix]);

	return (
		<div className="grid gap-3">
			{/* 120d Pairwise Holdings Correlation Matrix */}
			<section
				aria-label="120 日持仓两两相关性矩阵"
				data-testid="risk-correlation-matrix-section"
				className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 space-y-3"
			>
				<div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
					<div>
						<h2 className="text-sm font-semibold text-(--color-foreground)">
							{correlationMatrix?.window_days ?? 120} 日持仓两两收益相关性矩阵
						</h2>
						<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
							采用统计发散色阶（Scale 2 OKLCH，深蓝负 · 中性灰 0 · 暖琥珀正，不随红绿习惯翻转）识别隐性同向集中。
						</p>
					</div>
					{correlationMatrix && (
						<span className="font-data text-xs text-(--color-foreground-secondary)">
							有效样本 {correlationMatrix.sample_days} / {correlationMatrix.window_days} 日 ·{" "}
							{correlationMatrix.instrument_ids.length} 只持仓
						</span>
					)}
				</div>

				{!correlationMatrix || correlationMatrix.instrument_ids.length < 2 ? (
					<p className="py-3 text-xs text-(--color-foreground-secondary)">
						当前持仓少于 2 只或有效收益重叠天数不足，暂无法构建 120 日持仓相关性矩阵。
					</p>
				) : (
					<div className="grid gap-3 xl:grid-cols-[minmax(0,1.45fr)_minmax(260px,0.75fr)]">
						<StatHeatmapGrid
							title="持仓日收益 Pearson 相关性热力图"
							ariaLabel="120日持仓两两收益相关性矩阵"
							rowHeaderLabel="持仓"
							rowLabels={labels}
							colLabels={correlationMatrix.symbols}
							cells={heatmapCells}
							maxAbs={1}
							formatValue={fmtCorr}
							legendHint="Scale 2 统计发散色阶（−1 深蓝 · 0 中性灰 · +1 暖琥珀 · 斜线缺失）"
							testId="risk-correlation-heatmap"
						/>

						<aside
							aria-label="最高相关性持仓对 Top-3"
							data-testid="risk-correlation-top-pairs"
							className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-3 space-y-2 text-xs"
						>
							<h3 className="font-semibold text-(--color-foreground)">Top-3 最高相关性持仓对</h3>
							{correlationMatrix.top_pairs.length === 0 ? (
								<p className="text-(--color-foreground-secondary)">暂无可配对的高相关持仓。</p>
							) : (
								<ul className="space-y-2">
									{correlationMatrix.top_pairs.slice(0, 3).map((pair, index) => {
										const highRisk = pair.correlation >= 0.7;
										return (
											<li
												key={`${pair.instrument_id_a}-${pair.instrument_id_b}`}
												className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2 space-y-1"
											>
												<div className="flex items-center justify-between gap-2">
													<span className="font-data font-medium text-(--color-foreground)">
														#{index + 1} {pair.symbol_a} × {pair.symbol_b}
													</span>
													<span
														className={`rounded-(--radius-sm) border px-1.5 py-0.5 font-data font-semibold tabular-nums ${
															highRisk
																? "border-(--risk-critical-fg)/40 bg-(--risk-critical-bg) text-(--risk-critical-fg)"
																: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground)"
														}`}
													>
														r = {fmtCorr(pair.correlation)}
													</span>
												</div>
												<div className="flex items-center justify-between gap-2 text-(--color-foreground-secondary)">
													<span className="truncate">
														{pair.name_a} / {pair.name_b}
													</span>
													<span className="shrink-0 font-data">
														重叠 {pair.overlap_days} 日{highRisk ? " · 高同向集中" : ""}
													</span>
												</div>
											</li>
										);
									})}
								</ul>
							)}
						</aside>
					</div>
				)}
			</section>

			{/* Liquidity Days-to-Liquidate (10% ADV_20) */}
			<section
				aria-label="流动性退清天数（10% ADV_20）"
				data-testid="risk-liquidity-dtl-section"
				className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 space-y-3"
			>
				<div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
					<div>
						<h2 className="text-sm font-semibold text-(--color-foreground)">
							流动性退清天数（{Math.round((liquidity?.participation_rate ?? 0.1) * 100)}% ADV_
							{liquidity?.adv_window_days ?? 20} 参与率）
						</h2>
						<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
							按 持仓市值 ÷（10% × 20 日日均成交额）测算极端行情下的退出流动性瓶颈，按申万行业与单标的分别汇总。
						</p>
					</div>
					{liquidity && (
						<div className="flex flex-wrap items-center gap-2 font-data text-xs tabular-nums">
							<span className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-2 py-0.5 text-(--color-foreground)">
								组合最慢退清：{fmtDays(liquidity.portfolio_max_days)}
							</span>
							<span className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-2 py-0.5 text-(--color-foreground-secondary)">
								组合加权平均：{fmtDays(liquidity.portfolio_weighted_avg_days)}
							</span>
						</div>
					)}
				</div>

				{!liquidity || (liquidity.by_industry.length === 0 && liquidity.holdings.length === 0) ? (
					<p className="py-3 text-xs text-(--color-foreground-secondary)">当前评估日暂无持仓流动性退清天数样本。</p>
				) : (
					<div className="space-y-3">
						<div data-testid="risk-liquidity-by-industry" className="space-y-1.5">
							<h3 className="text-xs font-semibold text-(--color-foreground)">按申万一级行业汇总</h3>
							<DittoTable
								tableId="risk-liquidity-industry-dtl"
								caption="申万一级行业退清天数汇总"
								tableAriaLabel="申万一级行业退清天数汇总"
								rows={liquidity.by_industry}
								columns={INDUSTRY_DTL_COLUMNS}
								getRowKey={(row) => row.industry}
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
