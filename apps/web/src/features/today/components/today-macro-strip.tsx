import { Link } from "@tanstack/react-router";
import { useNavigationTrailStore } from "@/features/navigation";
import { formatCnyCompact, formatPct } from "@/lib/format-market";
import type { MacroSentimentPulseResponse } from "../api/today-summary";

export interface TodayMacroStripProps {
	readonly tradeDate: string | null;
	readonly phase: "PRE_OPEN" | "POST_CLOSE";
	readonly pulse: MacroSentimentPulseResponse;
}

function formatLiquidityTrillion(bnUsd: number | null | undefined): string {
	if (bnUsd === null || bnUsd === undefined || !Number.isFinite(bnUsd)) return "—";
	return `$${(bnUsd / 1000).toFixed(2)}T`;
}

export function TodayMacroStrip({ tradeDate, phase, pulse }: TodayMacroStripProps) {
	const phaseText = phase === "PRE_OPEN" ? "PRE_OPEN · 较前收" : "POST_CLOSE · 收盘口径";
	const metrics = [
		{ label: "中债10Y", value: formatPct(pulse.cn_10y_yield) },
		{ label: "美债10Y", value: formatPct(pulse.us_10y_yield) },
		{ label: "CSI300 ERP", value: formatPct(pulse.csi300_erp) },
		{ label: "美联储净流动性", value: formatLiquidityTrillion(pulse.fed_net_liquidity_bn_usd) },
		{ label: "A股成交额", value: formatCnyCompact(pulse.a_share_turnover_cny) },
		{ label: "涨跌停比", value: `${pulse.limit_up_count} / ${pulse.limit_down_count}` },
	] as const;

	return (
		<div
			data-info-level="l1"
			data-info-unit="today-dateline-macro-pulse"
			className="flex flex-wrap items-center justify-between gap-x-6 gap-y-1.5 border-b border-(--border-subtle) px-4 py-1.5"
		>
			<div className="flex flex-wrap items-center gap-3">
				<span data-testid="today-dateline" className="font-data text-xs text-(--text-secondary)">
					{tradeDate ?? "等待业务日"} · {phaseText}
				</span>
				<Link
					to="/markets"
					search={{ view: "industry" }}
					data-testid="today-industry-heatmap-link"
					onClick={() =>
						useNavigationTrailStore.getState().pushFrame({
							route: "/",
							label: "今日驾驶舱",
							selectionKey: "markets-industry",
							focusSelector: '[data-testid="today-industry-heatmap-link"]',
						})
					}
					className="text-xs font-medium text-(--text-link) hover:underline"
				>
					申万行业热力图
				</Link>
			</div>

			<Link
				to="/markets"
				search={{ view: "macro" }}
				data-testid="today-macro-pulse-strip"
				aria-label="查看全球宏观与情绪四象限仪表"
				className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-(--radius-sm) px-1.5 py-0.5 text-xs transition-colors hover:bg-(--interaction-hover-subtle-bg)"
			>
				{metrics.map((metric) => (
					<span key={metric.label} className="inline-flex items-baseline gap-1.5 whitespace-nowrap">
						<span className="text-(--text-tertiary)">{metric.label}</span>
						<span className="font-data font-medium text-(--text-primary)">{metric.value}</span>
					</span>
				))}
			</Link>
		</div>
	);
}
