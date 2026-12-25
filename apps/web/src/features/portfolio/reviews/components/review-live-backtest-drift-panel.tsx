import { useMemo } from "react";
import type {
	DriftDailyPointResponse,
	DriftTradeMismatchResponse,
	LiveBacktestDriftResponse,
} from "../../api/review-cockpit";

const DOMINANT_CAUSE_LABELS: Readonly<
	Record<LiveBacktestDriftResponse["report"]["dominant_cause"], { readonly label: string; readonly cls: string }>
> = {
	aligned: {
		label: "基本对齐",
		cls: "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)",
	},
	data_revision: {
		label: "上游数据修订主导",
		cls: "border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) text-(--risk-medium-fg)",
	},
	fill_price_spread: {
		label: "成交价差主导",
		cls: "border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) text-(--risk-medium-fg)",
	},
	missed_fill_halt_limit: {
		label: "停牌 / 涨跌停漏单主导",
		cls: "border-(--risk-critical-fg)/40 bg-(--risk-critical-bg) text-(--risk-critical-fg)",
	},
	unexplained_residual: {
		label: "未解释残差主导",
		cls: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)",
	},
};

const MISMATCH_CAUSE_LABELS: Readonly<Record<DriftTradeMismatchResponse["cause"], string>> = {
	fill_price_spread: "成交价差",
	missed_fill_halt_limit: "停牌 / 涨跌停漏单",
	unmatched_fill: "未匹配成交",
};

function fmtSignedPct(val: number): string {
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${(Math.abs(val) * 100).toFixed(2)}%`;
}

function fmtSignedBps(val: number): string {
	const bps = val * 10_000;
	const sign = bps > 0 ? "+" : bps < 0 ? "−" : "";
	return `${sign}${Math.abs(bps).toFixed(1)} bps`;
}

function pnlToneClass(val: number): string {
	if (val > 0) return "text-(--market-up-fg)";
	if (val < 0) return "text-(--market-down-fg)";
	return "text-(--color-foreground-secondary)";
}

function DualNavSvgChart({ points }: { readonly points: readonly DriftDailyPointResponse[] }) {
	const geometry = useMemo(() => {
		if (points.length === 0) return null;
		const width = 640;
		const height = 186;
		const padX = 48;
		const padY = 20;
		const innerW = width - padX * 2;
		const innerH = height - padY * 2;
		const navs = points.flatMap((p) => [p.paper_nav, p.backtest_nav]);
		const minNav = Math.min(...navs);
		const maxNav = Math.max(...navs);
		const span = Math.max(0.002, maxNav - minNav);
		const yMin = minNav - span * 0.1;
		const yMax = maxNav + span * 0.1;

		const toX = (idx: number) =>
			points.length === 1 ? padX + innerW / 2 : padX + (idx / (points.length - 1)) * innerW;
		const toY = (nav: number) => padY + (1 - (nav - yMin) / (yMax - yMin)) * innerH;

		const paperPts = points.map((p, i) => `${toX(i).toFixed(1)},${toY(p.paper_nav).toFixed(1)}`).join(" ");
		const btPts = points.map((p, i) => `${toX(i).toFixed(1)},${toY(p.backtest_nav).toFixed(1)}`).join(" ");
		const markers = points
			.map((p, i) => ({
				date: p.trade_date,
				x: toX(i),
				y: toY(p.paper_nav),
				hasRevision: p.has_data_revision,
				hasMissed: p.has_missed_fill,
			}))
			.filter((m) => m.hasRevision || m.hasMissed);
		return { width, height, padX, padY, yMin, yMax, paperPts, btPts, markers };
	}, [points]);

	if (!geometry) {
		return <p className="py-4 text-xs text-(--color-foreground-secondary)">暂无可对齐的逐日净值曲线。</p>;
	}

	const firstDate = points[0]?.trade_date ?? "";
	const lastDate = points.at(-1)?.trade_date ?? "";

	return (
		<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
			<div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-xs">
				<span className="font-medium text-(--color-foreground)">Paper vs 同窗 Track 2 回测双净值曲线</span>
				<div className="flex flex-wrap items-center gap-3 text-(--color-foreground-secondary)">
					<span className="inline-flex items-center gap-1">
						<span className="inline-block h-2 w-2 rounded-full bg-(--chart-combo-paper)" aria-hidden="true" />
						Paper 实盘模拟净值
					</span>
					<span className="inline-flex items-center gap-1">
						<span className="inline-block h-2 w-2 rounded-full bg-(--chart-combo-model)" aria-hidden="true" />
						Track 2 同参回测净值
					</span>
				</div>
			</div>
			<svg
				data-testid="review-drift-nav-chart"
				role="img"
				aria-label="Paper 与 Track 2 回测对齐双净值曲线"
				viewBox={`0 0 ${geometry.width} ${geometry.height}`}
				className="h-44 w-full"
			>
				<line
					x1={geometry.padX}
					y1={geometry.padY}
					x2={geometry.width - geometry.padX}
					y2={geometry.padY}
					stroke="var(--chart-grid)"
					strokeWidth={1}
				/>
				<line
					x1={geometry.padX}
					y1={geometry.height - geometry.padY}
					x2={geometry.width - geometry.padX}
					y2={geometry.height - geometry.padY}
					stroke="var(--chart-axis-line)"
					strokeWidth={1}
				/>
				<polyline
					fill="none"
					stroke="var(--chart-combo-model)"
					strokeWidth={2}
					strokeDasharray="5 3"
					points={geometry.btPts}
				/>
				<polyline fill="none" stroke="var(--chart-combo-paper)" strokeWidth={2.2} points={geometry.paperPts} />
				{geometry.markers.map((marker) => (
					<circle
						key={marker.date}
						cx={marker.x}
						cy={marker.y}
						r={3.5}
						fill={marker.hasMissed ? "var(--risk-critical-fg)" : "var(--risk-medium-fg)"}
					>
						<title>
							{marker.date}：{marker.hasRevision ? "上游数据修订 " : ""}
							{marker.hasMissed ? "停牌/涨跌停漏单" : ""}
						</title>
					</circle>
				))}
				<text x={4} y={geometry.padY + 4} fill="var(--chart-axis-text)" fontSize={12}>
					{geometry.yMax.toFixed(3)}
				</text>
				<text x={4} y={geometry.height - geometry.padY} fill="var(--chart-axis-text)" fontSize={12}>
					{geometry.yMin.toFixed(3)}
				</text>
				<text x={geometry.padX} y={geometry.height - 4} fill="var(--chart-axis-text)" fontSize={12}>
					{firstDate}
				</text>
				<text
					x={geometry.width - geometry.padX}
					y={geometry.height - 4}
					textAnchor="end"
					fill="var(--chart-axis-text)"
					fontSize={12}
				>
					{lastDate}
				</text>
			</svg>
		</div>
	);
}

export interface ReviewLiveBacktestDriftPanelProps {
	readonly drift: LiveBacktestDriftResponse;
}

/**
 * Lazy-loaded Live/Paper vs Track 2 Backtest Daily Drift Reconciliation panel:
 * Dual NAV alignment + 3-way drift decomposition (data revision, fill price spread, missed fill halt/limit).
 */
export function ReviewLiveBacktestDriftPanel({ drift }: ReviewLiveBacktestDriftPanelProps) {
	const { report } = drift;
	const causeMeta = DOMINANT_CAUSE_LABELS[report.dominant_cause] ?? DOMINANT_CAUSE_LABELS.unexplained_residual;

	return (
		<section
			aria-label="实盘/Paper vs 回测逐日漂移对账"
			data-testid="review-live-backtest-drift-panel"
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 space-y-3 text-sm"
		>
			<div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
				<div className="flex flex-wrap items-center gap-2">
					<h2 className="text-sm font-semibold text-(--color-foreground)">
						Live / Paper vs Track 2 回测同窗逐日漂移对账
					</h2>
					<span className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-2 py-0.5 font-data text-(--color-foreground-secondary)">
						{drift.backtest_source === "isolated_track2" ? "隔离重跑 Track 2" : "已持久回测"}
					</span>
					<span className={`rounded-(--radius-sm) border px-2 py-0.5 font-medium ${causeMeta.cls}`}>
						{causeMeta.label}
					</span>
				</div>
				<span className="font-data tabular-nums text-(--color-foreground-secondary)" title={drift.spec_hash}>
					Paper `{drift.paper_account_id}` · 策略 `{drift.strategy_id}` v{drift.strategy_version} · 对齐{" "}
					{report.aligned_days} 日
				</span>
			</div>

			{/* Cumulative Return vs Total Drift Strip */}
			<div className="grid gap-2 sm:grid-cols-3 font-data tabular-nums">
				<div className="rounded-(--radius-sm) border border-(--chart-combo-paper)/40 bg-(--color-surface-strip) p-2.5">
					<div className="font-sans text-(--color-foreground-secondary)">Paper 累计收益</div>
					<div className={`mt-0.5 text-sm font-semibold ${pnlToneClass(report.paper_cumulative_return)}`}>
						{fmtSignedPct(report.paper_cumulative_return)}
					</div>
				</div>
				<div className="rounded-(--radius-sm) border border-(--chart-combo-model)/40 bg-(--color-surface-strip) p-2.5">
					<div className="font-sans text-(--color-foreground-secondary)">同窗 Track 2 回测收益</div>
					<div className={`mt-0.5 text-sm font-semibold ${pnlToneClass(report.backtest_cumulative_return)}`}>
						{fmtSignedPct(report.backtest_cumulative_return)}
					</div>
				</div>
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
					<div className="font-sans text-(--color-foreground-secondary)">累计总漂移（Paper − 回测）</div>
					<div className={`mt-0.5 text-sm font-semibold ${pnlToneClass(report.total_cumulative_drift)}`}>
						{fmtSignedPct(report.total_cumulative_drift)}
					</div>
					<div className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
						Carino 闭合误差 {fmtSignedBps(report.identity_error)}
					</div>
				</div>
			</div>

			{/* 3-Way Drift Decomposition Cards */}
			<div
				data-testid="review-drift-decomposition"
				className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4 font-data tabular-nums"
			>
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5">
					<div className="font-sans text-(--color-foreground-secondary)">1. 上游数据修订</div>
					<div className={`mt-0.5 text-sm font-semibold ${pnlToneClass(report.data_revision_drift)}`}>
						{fmtSignedPct(report.data_revision_drift)}
					</div>
					<div className="mt-0.5 font-sans text-xs text-(--color-foreground-tertiary)">
						重叠修订事件 {report.revision_events.length} 条
					</div>
				</div>
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5">
					<div className="font-sans text-(--color-foreground-secondary)">2. 成交价差</div>
					<div className={`mt-0.5 text-sm font-semibold ${pnlToneClass(report.fill_price_spread_drift)}`}>
						{fmtSignedPct(report.fill_price_spread_drift)}
					</div>
					<div className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
						{fmtSignedBps(report.fill_price_spread_drift)}
					</div>
				</div>
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5">
					<div className="font-sans text-(--color-foreground-secondary)">3. 停牌 / 涨跌停漏单</div>
					<div className={`mt-0.5 text-sm font-semibold ${pnlToneClass(report.missed_fill_drift)}`}>
						{fmtSignedPct(report.missed_fill_drift)}
					</div>
					<div className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
						{fmtSignedBps(report.missed_fill_drift)}
					</div>
				</div>
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5">
					<div className="font-sans text-(--color-foreground-secondary)">4. 未解释残差</div>
					<div className={`mt-0.5 text-sm font-semibold ${pnlToneClass(report.unexplained_residual)}`}>
						{fmtSignedPct(report.unexplained_residual)}
					</div>
					<div className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
						{fmtSignedBps(report.unexplained_residual)}
					</div>
				</div>
			</div>

			{/* Aligned Paper vs Track 2 Backtest Dual NAV SVG Chart */}
			<DualNavSvgChart points={report.daily_points} />

			{/* Trade Mismatches & Upstream Data Revisions Evidence */}
			{(report.trade_mismatches.length > 0 || report.revision_events.length > 0) && (
				<div className="grid gap-3 lg:grid-cols-2">
					{report.trade_mismatches.length > 0 && (
						<div className="space-y-1.5">
							<h3 className="font-semibold text-(--color-foreground)">成交价差与漏单明细</h3>
							<div className="overflow-x-auto rounded-(--radius-sm) border border-(--color-border-subtle)">
								<table aria-label="漂移成交差异明细" className="w-full border-collapse text-sm">
									<thead>
										<tr className="border-b border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)">
											<th scope="col" className="px-2 py-1 text-left font-medium">
												日期 / 标的
											</th>
											<th scope="col" className="px-2 py-1 text-left font-medium">
												归因
											</th>
											<th scope="col" className="px-2 py-1 text-right font-medium">
												Paper / 回测价
											</th>
											<th scope="col" className="px-2 py-1 text-right font-medium">
												漂移估算
											</th>
										</tr>
									</thead>
									<tbody className="divide-y divide-(--color-border-subtle) font-data tabular-nums">
										{report.trade_mismatches.map((m) => (
											<tr key={`${m.trade_date}-${m.instrument_id}-${m.side}-${m.cause}`}>
												<td className="px-2 py-1">
													<div className="font-medium text-(--color-foreground)">{m.ticker}</div>
													<div className="text-(--color-foreground-tertiary)">{m.trade_date}</div>
												</td>
												<td className="px-2 py-1 font-sans">
													<div>{MISMATCH_CAUSE_LABELS[m.cause] ?? m.cause}</div>
													<div className="text-(--color-foreground-tertiary)">{m.detail_note}</div>
												</td>
												<td className="px-2 py-1 text-right text-(--color-foreground-secondary)">
													{m.paper_price !== null ? m.paper_price.toFixed(2) : "未成"} /{" "}
													{m.backtest_price !== null ? m.backtest_price.toFixed(2) : "—"}
												</td>
												<td className={`px-2 py-1 text-right font-medium ${pnlToneClass(m.estimated_drift_impact)}`}>
													{fmtSignedPct(m.estimated_drift_impact)}
												</td>
											</tr>
										))}
									</tbody>
								</table>
							</div>
						</div>
					)}

					{report.revision_events.length > 0 && (
						<div className="space-y-1.5">
							<h3 className="font-semibold text-(--color-foreground)">上游历史数据修订日志</h3>
							<ul className="space-y-1.5">
								{report.revision_events.map((rev) => (
									<li
										key={rev.drift_id}
										className="rounded-(--radius-sm) border border-(--risk-medium-fg)/30 bg-(--color-surface-strip) px-2.5 py-2"
									>
										<div className="flex items-center justify-between gap-2 font-data">
											<span className="font-medium text-(--color-foreground)">
												{rev.dataset_key} · 分区 {rev.partition_key}
											</span>
											<span className="text-(--color-foreground-secondary)">
												{rev.business_date_min ?? "—"} ~ {rev.business_date_max ?? "—"}
											</span>
										</div>
										<p className="mt-0.5 font-data text-(--color-foreground-secondary)">
											新增 {rev.rows_added} / 修订 {rev.rows_modified} / 删除 {rev.rows_removed}
											{rev.sample_keys.length > 0 ? ` · 样例 ${rev.sample_keys.slice(0, 2).join(", ")}` : ""}
										</p>
									</li>
								))}
							</ul>
						</div>
					)}
				</div>
			)}
		</section>
	);
}
