import { formatLevelPrice } from "@/lib/format-market";

export interface BootstrapCi95ViewModel {
	readonly point_estimate: number;
	readonly lower: number;
	readonly upper: number;
	readonly sample_size: number;
}

export interface SessionTimeBucketViewModel {
	readonly bucket_key: string;
	readonly label: string;
	readonly trade_count: number;
	readonly equal_weighted_vs_vwap_bps?: number | null | undefined;
	readonly value_weighted_vs_vwap_bps?: number | null | undefined;
	readonly vs_vwap_ci95?: BootstrapCi95ViewModel | null | undefined;
	readonly win_rate?: number | null | undefined;
	readonly expectancy_r?: number | null | undefined;
	readonly avg_t0_lockin_mae_r?: number | null | undefined;
	readonly insufficient_sample_warning: boolean;
}

export interface TradeIntradayTcaViewModel {
	readonly trade_id: string;
	readonly instrument_id: number;
	readonly ticker: string;
	readonly name: string;
	readonly side: "buy" | "sell";
	readonly trade_date: string;
	readonly executed_at?: string | null | undefined;
	readonly has_exact_timestamp: boolean;
	readonly session_bucket: string;
	readonly fill_price: number;
	readonly day_vwap?: number | null | undefined;
	readonly vwap_caliber: "tick_exact" | "bar_5m_typical" | "unavailable";
	readonly timing_vs_vwap_bps?: number | null | undefined;
	readonly price_diff_cny?: number | null | undefined;
	readonly fees_cny: number;
	readonly net_excess_cny?: number | null | undefined;
	readonly t0_lockin_mae_r?: number | null | undefined;
	readonly t0_lockin_mfe_r?: number | null | undefined;
	readonly fill_va_position: "below_val" | "inside_va" | "above_vah" | "unavailable";
}

export interface IntradayTcaViewModel {
	readonly account_id: string;
	readonly start_date: string;
	readonly end_date: string;
	readonly total_trades: number;
	readonly with_executed_at_count: number;
	readonly missing_executed_at_count: number;
	readonly executed_at_coverage_ratio: number;
	readonly vwap_sample_count: number;
	readonly insufficient_sample_warning: boolean;
	readonly insufficient_sample_message?: string | null | undefined;
	readonly equal_weighted_vs_vwap_bps?: number | null | undefined;
	readonly equal_weighted_net_excess_bps?: number | null | undefined;
	readonly equal_weighted_vs_vwap_ci95?: BootstrapCi95ViewModel | null | undefined;
	readonly value_weighted_vs_vwap_bps?: number | null | undefined;
	readonly value_weighted_net_excess_bps?: number | null | undefined;
	readonly value_weighted_vs_vwap_ci95?: BootstrapCi95ViewModel | null | undefined;
	readonly avg_overnight_gap_bps?: number | null | undefined;
	readonly avg_timing_vs_open_bps?: number | null | undefined;
	readonly avg_t0_lockin_mae_rate?: number | null | undefined;
	readonly avg_t0_lockin_mae_r?: number | null | undefined;
	readonly avg_t0_lockin_mfe_rate?: number | null | undefined;
	readonly avg_t0_lockin_mfe_r?: number | null | undefined;
	readonly t0_lockin_sample_count: number;
	readonly total_price_diff_cny: number;
	readonly total_fees_cny: number;
	readonly total_net_excess_cny: number;
	readonly orthogonality_note: string;
	readonly time_buckets?: readonly SessionTimeBucketViewModel[] | undefined;
	readonly trades?: readonly TradeIntradayTcaViewModel[] | undefined;
}

export interface IntradayTcaCardProps {
	readonly tca: IntradayTcaViewModel;
	readonly onSelectTrade?: ((tradeId: string, trigger: HTMLButtonElement) => void) | undefined;
	readonly activeTagFilter?: string | null | undefined;
	readonly highlightedTradeId?: string | null | undefined;
	readonly tradeTagsById?: Readonly<Record<string, readonly string[]>> | undefined;
	readonly onClearTagFilter?: (() => void) | undefined;
	readonly onReturnToTag?: ((tag: string, tradeId: string | null) => void) | undefined;
}

function fmtSignedBps(val: number | null | undefined): string {
	if (val == null || !Number.isFinite(val)) return "—";
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${Math.abs(val).toFixed(1)} bps`;
}

function fmtSignedCny(val: number | null | undefined): string {
	if (val == null || !Number.isFinite(val)) return "—";
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}¥${Math.abs(val).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function fmtSignedPct(val: number | null | undefined): string {
	if (val == null || !Number.isFinite(val)) return "—";
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${(Math.abs(val) * 100).toFixed(2)}%`;
}

function fmtSignedR(val: number | null | undefined): string {
	if (val == null || !Number.isFinite(val)) return "—";
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${Math.abs(val).toFixed(2)}R`;
}

function fmtCi(ci: BootstrapCi95ViewModel | null | undefined): string {
	if (!ci) return "CI 样本不足";
	return `95% CI [${ci.lower.toFixed(1)}, ${ci.upper.toFixed(1)}]`;
}

function renderBucketDirection(bps: number | null, maxAbsBps: number, tradeCount: number) {
	if (bps == null) return tradeCount > 0 ? "无可用基准" : "—";
	if (bps === 0) return "持平";
	const width = Math.max(1.5, (Math.abs(bps) / maxAbsBps) * 48);
	return (
		<svg
			width={88}
			height={12}
			viewBox="0 0 100 12"
			aria-hidden="true"
			className="block rounded-(--radius-2) bg-(--surface-canvas)"
		>
			<line x1={50} y1={0} x2={50} y2={12} stroke="var(--border-strong)" strokeWidth={1} />
			<rect
				x={bps > 0 ? 50 : 50 - width}
				y={2}
				width={width}
				height={8}
				rx={1.5}
				fill={bps > 0 ? "var(--brand-accent)" : "var(--status-warn-fg)"}
			/>
		</svg>
	);
}

const VA_LABEL: Readonly<Record<TradeIntradayTcaViewModel["fill_va_position"], string>> = {
	below_val: "低于 VAL",
	inside_va: "价值区内",
	above_vah: "高于 VAH",
	unavailable: "—",
};

const VWAP_LABEL: Readonly<Record<TradeIntradayTcaViewModel["vwap_caliber"], string>> = {
	tick_exact: "分笔估算",
	bar_5m_typical: "5 分钟典型价估算",
	unavailable: "无可用基准",
};

/**
 * A-share T+1 Dual-Caliber Intraday TCA Card:
 * - Orthogonal Overnight Gap / vs-Open / Value- & Equal-Weighted vs Estimated VWAP
 * - Bootstrap 95% CI + N<20 warning + `with_executed_at_count / total_trades` coverage
 * - T+0 lock-in 5m MAE/MFE (% & R) + 5 session buckets + 3-part cost breakdown + orthogonality note
 */
export function IntradayTcaCard({
	tca,
	onSelectTrade,
	activeTagFilter = null,
	highlightedTradeId = null,
	tradeTagsById = {},
	onClearTagFilter,
	onReturnToTag,
}: IntradayTcaCardProps) {
	const buckets = (tca.time_buckets ?? []).map((bucket) => {
		const bps = bucket.value_weighted_vs_vwap_bps ?? bucket.equal_weighted_vs_vwap_bps;
		return { bucket, bps: bucket.trade_count > 0 && bps != null && Number.isFinite(bps) ? bps : null };
	});
	const allTcaTrades = tca.trades ?? [];
	const trades = activeTagFilter
		? allTcaTrades.filter((tr) => {
				const tags = tradeTagsById[tr.trade_id];
				return tags?.includes(activeTagFilter) === true;
			})
		: allTcaTrades;
	const maxBucketAbsBps = Math.max(10, ...buckets.flatMap(({ bps }) => (bps == null ? [] : [Math.abs(bps)])));

	return (
		<section
			aria-label="日内执行 TCA 分析"
			data-testid="intraday-tca-card"
			className="space-y-3 rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-3 text-xs"
		>
			<header className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2">
				<div>
					<h3 className="text-sm font-semibold text-(--text-primary)">日内执行 TCA（VWAP 估算）</h3>
					<p className="mt-0.5 font-data text-xs text-(--text-tertiary)">
						区间 {tca.start_date} ~ {tca.end_date} · VWAP 样本 {tca.vwap_sample_count}/{tca.total_trades} ·{" "}
						<strong className="text-(--text-primary)">
							{tca.with_executed_at_count}/{tca.total_trades} 笔含成交时刻
						</strong>
						{tca.missing_executed_at_count > 0
							? `（${tca.missing_executed_at_count} 笔旧单缺时刻，未以录入时间冒充）`
							: ""}
					</p>
				</div>
				<div className="font-data tabular-nums text-(--text-secondary)">
					{tca.vwap_sample_count > 0 ? (
						<>
							VWAP 样本价差 <strong>{fmtSignedCny(tca.total_price_diff_cny)}</strong> − 样本费用{" "}
							<strong>¥{tca.total_fees_cny.toFixed(2)}</strong> = 费后超额{" "}
							<strong className={tca.total_net_excess_cny >= 0 ? "text-(--market-up-fg)" : "text-(--market-down-fg)"}>
								{fmtSignedCny(tca.total_net_excess_cny)}
							</strong>
						</>
					) : (
						"无可用 VWAP 样本，无法汇总费后超额"
					)}
				</div>
			</header>

			{activeTagFilter && (
				<div
					data-testid="intraday-tca-active-tag-pill"
					className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--brand-accent) bg-(--brand-accent-subtle) px-2.5 py-1.5 text-xs text-(--text-primary)"
				>
					<span>
						已联动纪律标签：<strong>{activeTagFilter}</strong>（共 {trades.length} 笔关联执行）
					</span>
					<div className="flex items-center gap-2">
						{onReturnToTag && (
							<button
								type="button"
								data-testid="tca-return-to-discipline-tag"
								onClick={() =>
									onReturnToTag(
										activeTagFilter,
										trades.find((tr) => tr.trade_id === highlightedTradeId)?.trade_id ?? null,
									)
								}
								className="font-medium text-(--brand-accent) hover:underline"
							>
								← 返回纪律标签原行
							</button>
						)}
						{onClearTagFilter && (
							<button
								type="button"
								onClick={onClearTagFilter}
								className="text-(--text-secondary) hover:text-(--text-primary) hover:underline"
							>
								清除联动
							</button>
						)}
					</div>
				</div>
			)}

			{/* Orthogonality & N<20 Warnings */}
			<div className="space-y-1.5">
				<p
					data-testid="intraday-tca-orthogonality-note"
					className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) px-2.5 py-1.5 text-xs text-(--text-secondary)"
				>
					ℹ {tca.orthogonality_note}
				</p>
				{(tca.insufficient_sample_warning || tca.vwap_sample_count < 20) && (
					<p
						role="status"
						data-testid="intraday-tca-sample-warning"
						className="rounded-(--radius-3) border border-(--feedback-banner-warning-border) bg-(--status-warn-bg) px-2.5 py-1.5 text-xs text-(--status-warn-fg)"
					>
						⚠ {tca.insufficient_sample_message ?? `样本不足（N=${tca.vwap_sample_count} < 20），仅供个案复核`}
					</p>
				)}
			</div>

			{/* Orthogonal KPI Strip */}
			<div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-5">
				<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5">
					<p className="text-xs text-(--text-tertiary)">隔夜跳空（均值）</p>
					<p className="mt-1 font-data text-base font-semibold tabular-nums text-(--text-primary)">
						{fmtSignedBps(tca.avg_overnight_gap_bps)}
					</p>
					<p className="mt-0.5 text-xs text-(--text-tertiary)">昨收 → 当日开盘</p>
				</div>
				<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5">
					<p className="text-xs text-(--text-tertiary)">相对开盘择时</p>
					<p className="mt-1 font-data text-base font-semibold tabular-nums text-(--text-primary)">
						{fmtSignedBps(tca.avg_timing_vs_open_bps)}
					</p>
					<p className="mt-0.5 text-xs text-(--text-tertiary)">开盘价 → 成交价</p>
				</div>
				<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5">
					<p className="text-xs text-(--text-tertiary)">金额加权 vs 估算 VWAP</p>
					<p className="mt-1 font-data text-base font-semibold tabular-nums text-(--brand-accent)">
						{fmtSignedBps(tca.value_weighted_vs_vwap_bps)}
					</p>
					<p className="mt-0.5 font-data text-xs text-(--text-tertiary)">
						{fmtCi(tca.value_weighted_vs_vwap_ci95)} · 费后 {fmtSignedBps(tca.value_weighted_net_excess_bps)}
					</p>
				</div>
				<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5">
					<p className="text-xs text-(--text-tertiary)">等权 vs 估算 VWAP</p>
					<p className="mt-1 font-data text-base font-semibold tabular-nums text-(--text-primary)">
						{fmtSignedBps(tca.equal_weighted_vs_vwap_bps)}
					</p>
					<p className="mt-0.5 font-data text-xs text-(--text-tertiary)">
						{fmtCi(tca.equal_weighted_vs_vwap_ci95)} · 费后 {fmtSignedBps(tca.equal_weighted_net_excess_bps)}
					</p>
				</div>
				<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5">
					<p className="text-xs text-(--text-tertiary)">T+0 锁仓期 5m MAE / MFE</p>
					<p className="mt-1 font-data text-sm font-semibold tabular-nums text-(--text-primary)">
						<span className="text-(--market-down-fg)">{fmtSignedPct(tca.avg_t0_lockin_mae_rate)}</span>
						{" / "}
						<span className="text-(--market-up-fg)">{fmtSignedPct(tca.avg_t0_lockin_mfe_rate)}</span>
					</p>
					<p className="mt-0.5 font-data text-xs text-(--text-tertiary)">
						{fmtSignedR(tca.avg_t0_lockin_mae_r)} / {fmtSignedR(tca.avg_t0_lockin_mfe_r)} (N=
						{tca.t0_lockin_sample_count})
					</p>
				</div>
			</div>

			{/* 5 A-Share Session Time Buckets */}
			{buckets.length > 0 && (
				<div className="space-y-1.5">
					<h4 className="text-xs font-medium text-(--text-secondary)">5 个 A 股交易时段归因矩阵</h4>
					<div className="overflow-x-auto rounded-(--radius-3) border border-(--border-subtle)">
						<table className="w-full border-collapse text-xs">
							<caption className="px-2.5 py-1.5 text-left text-(--text-secondary)">
								按成交时刻分组，无 VWAP 基准的成交也计入笔数。价差仅统计有基准的成交。
								方向条优先按金额加权，缺失时用等权。
							</caption>
							<thead>
								<tr className="border-b border-(--border-subtle) bg-(--surface-canvas) text-(--text-tertiary)">
									<th className="px-2.5 py-1.5 text-left font-medium">时段</th>
									<th className="px-2 py-1.5 text-right font-medium">成交笔数</th>
									<th className="px-2 py-1.5 text-right font-medium">金额加权价差</th>
									<th className="px-2 py-1.5 text-right font-medium">等权价差</th>
									<th className="px-2 py-1.5 text-left font-medium">方向条</th>
									<th className="px-2 py-1.5 text-right font-medium">等权 Bootstrap 95% CI</th>
									<th className="px-2 py-1.5 text-right font-medium">T+0 MAE(R)</th>
								</tr>
							</thead>
							<tbody className="divide-y divide-(--border-subtle) font-data tabular-nums">
								{buckets.map(({ bucket, bps }) => (
									<tr key={bucket.bucket_key}>
										<td className="px-2.5 py-1.5 font-sans text-(--text-primary)">{bucket.label}</td>
										<td className="px-2 py-1.5 text-right text-(--text-secondary)">{bucket.trade_count}</td>
										<td className="px-2 py-1.5 text-right text-(--text-primary)">
											{fmtSignedBps(bucket.value_weighted_vs_vwap_bps)}
										</td>
										<td className="px-2 py-1.5 text-right text-(--text-secondary)">
											{fmtSignedBps(bucket.equal_weighted_vs_vwap_bps)}
										</td>
										<td className="px-2 py-1.5 text-(--text-secondary)">
											{renderBucketDirection(bps, maxBucketAbsBps, bucket.trade_count)}
										</td>
										<td className="px-2 py-1.5 text-right text-(--text-tertiary)">{fmtCi(bucket.vs_vwap_ci95)}</td>
										<td className="px-2 py-1.5 text-right text-(--text-secondary)">
											{fmtSignedR(bucket.avg_t0_lockin_mae_r)}
										</td>
									</tr>
								))}
							</tbody>
						</table>
					</div>
				</div>
			)}

			{/* Per-Trade 3-Part Breakdown */}
			{trades.length > 0 && (
				<div className="space-y-1.5">
					<h4 className="text-xs font-medium text-(--text-secondary)">逐笔三段分解（成交价差 − 费用 = 费后超额）</h4>
					<div className="overflow-x-auto rounded-(--radius-3) border border-(--border-subtle)">
						<table className="w-full border-collapse text-xs">
							<thead>
								<tr className="border-b border-(--border-subtle) bg-(--surface-canvas) text-(--text-tertiary)">
									<th className="px-2.5 py-1.5 text-left font-medium">标的</th>
									<th className="px-2 py-1.5 text-left font-medium">成交时刻</th>
									<th className="px-2 py-1.5 text-right font-medium">成交价 / VWAP</th>
									<th className="px-2 py-1.5 text-right font-medium">成交价差</th>
									<th className="px-2 py-1.5 text-right font-medium">交易费用</th>
									<th className="px-2 py-1.5 text-right font-medium">费后超额</th>
									<th className="px-2 py-1.5 text-right font-medium">价值区</th>
								</tr>
							</thead>
							<tbody className="divide-y divide-(--border-subtle) font-data tabular-nums">
								{trades.map((trade) => {
									const isHighlighted = highlightedTradeId === trade.trade_id;
									const linkedTags = tradeTagsById[trade.trade_id] ?? [];
									return (
										<tr
											key={trade.trade_id}
											data-testid={`tca-trade-row-${trade.trade_id}`}
											data-highlighted={isHighlighted ? "true" : "false"}
											className={
												isHighlighted
													? "border-l-2 border-(--brand-accent) bg-(--interaction-selected-bg)"
													: "hover:bg-(--interaction-hover-subtle-bg)"
											}
										>
											<td className="px-2.5 py-1.5 font-sans">
												<div className="flex flex-wrap items-center gap-1.5">
													{onSelectTrade ? (
														<button
															type="button"
															onClick={(event) => onSelectTrade(trade.trade_id, event.currentTarget)}
															className="text-left font-medium text-(--brand-accent) underline-offset-2 hover:underline"
														>
															{trade.ticker} {trade.name}
														</button>
													) : (
														<span className="font-medium text-(--text-primary)">
															{trade.ticker} {trade.name}
														</span>
													)}
													{onReturnToTag &&
														linkedTags.map((tag) => (
															<button
																key={tag}
																type="button"
																onClick={() => onReturnToTag(tag, trade.trade_id)}
																className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-1 py-0.5 text-xs text-(--text-secondary) hover:border-(--brand-accent) hover:text-(--brand-accent)"
															>
																#{tag}
															</button>
														))}
												</div>
											</td>
											<td className="px-2 py-1.5 text-(--text-secondary)">
												{trade.trade_date} {trade.has_exact_timestamp && trade.executed_at ? trade.executed_at : "缺失"}
											</td>
											<td className="px-2 py-1.5 text-right text-(--text-primary)">
												{formatLevelPrice(trade.fill_price, 2)} /{" "}
												{trade.vwap_caliber === "unavailable" ? "—" : (trade.day_vwap?.toFixed(4) ?? "—")}{" "}
												<span className="block text-(--text-secondary)">
													{VWAP_LABEL[trade.day_vwap == null ? "unavailable" : trade.vwap_caliber]}
												</span>
											</td>
											<td className="px-2 py-1.5 text-right text-(--text-primary)">
												{fmtSignedCny(trade.price_diff_cny)}
											</td>
											<td className="px-2 py-1.5 text-right text-(--text-tertiary)">¥{trade.fees_cny.toFixed(2)}</td>
											<td
												className={`px-2 py-1.5 text-right font-medium ${
													trade.net_excess_cny == null
														? "text-(--text-secondary)"
														: trade.net_excess_cny >= 0
															? "text-(--market-up-fg)"
															: "text-(--market-down-fg)"
												}`}
											>
												{trade.net_excess_cny == null ? "无法估算" : fmtSignedCny(trade.net_excess_cny)}
											</td>
											<td className="px-2 py-1.5 text-right font-sans text-(--text-tertiary)">
												{VA_LABEL[trade.fill_va_position]}
											</td>
										</tr>
									);
								})}
							</tbody>
						</table>
					</div>
				</div>
			)}
		</section>
	);
}
