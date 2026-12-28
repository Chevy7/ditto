import { Link } from "@tanstack/react-router";
import { useNavigationTrailStore } from "@/features/navigation";
import type { MacroSentimentPulseResponse } from "../api/today-summary";
import { macroReadings } from "../model/macro-readings";

export interface TodayMacroStripProps {
	readonly tradeDate: string | null;
	readonly phase: "PRE_OPEN" | "POST_CLOSE";
	readonly pulse: MacroSentimentPulseResponse;
	readonly generation?: number | null;
}

export function TodayMacroStrip({ tradeDate, phase, pulse, generation }: TodayMacroStripProps) {
	const phaseText = phase === "PRE_OPEN" ? "盘前 · 较前收" : "盘后 · 收盘口径";
	const { metrics, dates, china, us } = macroReadings(pulse);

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
			<details data-testid="today-macro-evidence" className="text-xs text-(--text-secondary)">
				<summary className="w-fit cursor-pointer">核对宏观观察日</summary>
				<div className="space-y-1 py-1">
					<p>
						{dates} · 读取代际 {generation ?? "待核"}
					</p>
					<p>{china}</p>
					<p>{us}</p>
				</div>
			</details>
		</div>
	);
}
