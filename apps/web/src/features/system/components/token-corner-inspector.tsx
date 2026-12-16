import { useState } from "react";
import { useUIPreferences } from "@/features/shell";

const HEATMAP_CELLS = [
	{ key: "n3", label: "−3%", bg: "bg-(--hm-n3)", fg: "text-(--hm-n3-fg)" },
	{ key: "n2", label: "−2%", bg: "bg-(--hm-n2)", fg: "text-(--hm-n2-fg)" },
	{ key: "n1", label: "−1%", bg: "bg-(--hm-n1)", fg: "text-(--hm-n1-fg)" },
	{ key: "0", label: "0%", bg: "bg-(--hm-0)", fg: "text-(--hm-0-fg)" },
	{ key: "p1", label: "+1%", bg: "bg-(--hm-p1)", fg: "text-(--hm-p1-fg)" },
	{ key: "p2", label: "+2%", bg: "bg-(--hm-p2)", fg: "text-(--hm-p2-fg)" },
	{ key: "p3", label: "+3%", bg: "bg-(--hm-p3)", fg: "text-(--hm-p3-fg)" },
] as const;

const STAT_CELLS = [
	{ key: "n4", label: "−4", bg: "bg-(--st-n4)", fg: "text-(--st-n4-fg)" },
	{ key: "n3", label: "−3", bg: "bg-(--st-n3)", fg: "text-(--st-n3-fg)" },
	{ key: "n2", label: "−2", bg: "bg-(--st-n2)", fg: "text-(--st-n2-fg)" },
	{ key: "n1", label: "−1", bg: "bg-(--st-n1)", fg: "text-(--st-n1-fg)" },
	{ key: "0", label: "0", bg: "bg-(--st-0)", fg: "text-(--st-0-fg)" },
	{ key: "p1", label: "+1", bg: "bg-(--st-p1)", fg: "text-(--st-p1-fg)" },
	{ key: "p2", label: "+2", bg: "bg-(--st-p2)", fg: "text-(--st-p2-fg)" },
	{ key: "p3", label: "+3", bg: "bg-(--st-p3)", fg: "text-(--st-p3-fg)" },
	{ key: "p4", label: "+4", bg: "bg-(--st-p4)", fg: "text-(--st-p4-fg)" },
] as const;

/**
 * V15 Live Token & De-colorized Corner Inspector (collapsible inside /system/settings;
 * zero extra production route). Reacts live to Mist/Carbon × CN/Intl × Density changes.
 */
export function TokenCornerInspector() {
	const [expanded, setExpanded] = useState(false);
	const [grayscale, setGrayscale] = useState(false);
	const theme = useUIPreferences((state) => state.theme);
	const marketRegion = useUIPreferences((state) => state.marketRegion);
	const density = useUIPreferences((state) => state.density);

	const densityRowCount = density === "compact" ? 6 : density === "relaxed" ? 4 : 5;

	return (
		<div
			data-testid="settings-token-inspector"
			className="rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) lg:col-span-2"
		>
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) px-3 py-2">
				<div className="min-w-0">
					<p className="text-sm font-medium text-(--text-primary)">
						V15 活体令牌与去色边角检视台
						{import.meta.env.DEV && (
							<span className="ml-2 rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs text-(--brand-accent-stamp-fg)">
								DEV
							</span>
						)}
					</p>
					<p className="text-xs text-(--text-tertiary)">
						实时核验 {theme === "mist" ? "冰川银雾 (Mist)" : "纯炭 (Carbon)"} ×{" "}
						{marketRegion === "cn" ? "A 股红涨" : "国际绿涨"} 四向对比度、色盲去色层次与极端边角样例
					</p>
				</div>
				<div className="flex items-center gap-2">
					{expanded && (
						<button
							type="button"
							data-testid="token-inspector-grayscale-toggle"
							aria-pressed={grayscale}
							onClick={() => setGrayscale((prev) => !prev)}
							className={[
								"h-7 rounded-(--radius-3) border px-2.5 text-xs font-medium transition-colors duration-(--duration-fast)",
								grayscale
									? "border-(--action-primary-bg) bg-(--action-primary-bg) text-(--action-primary-fg)"
									: "border-(--border-strong) bg-(--surface-panel-base) text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg)",
							].join(" ")}
						>
							{grayscale ? "恢复色彩" : "去色检查"}
						</button>
					)}
					<button
						type="button"
						data-testid="settings-token-inspector-toggle"
						aria-expanded={expanded}
						onClick={() => setExpanded((prev) => !prev)}
						className="h-7 rounded-(--radius-3) border border-(--border-strong) bg-(--surface-panel-base) px-2.5 text-xs font-medium text-(--text-secondary) transition-colors duration-(--duration-fast) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary)"
					>
						{expanded ? "收起检视台" : "展开活体检视"}
					</button>
				</div>
			</div>

			{expanded && (
				<div
					data-testid="token-inspector-canvas"
					className={["grid grid-cols-1 gap-4 p-4 lg:grid-cols-2", grayscale ? "grayscale" : ""]
						.filter(Boolean)
						.join(" ")}
				>
					{/* Left Column: Surfaces, 4-Way Heatmap, 9-Step Statistical Ramp, Locked Accounts */}
					<div className="space-y-4">
						<div>
							<p className="mb-1.5 text-xs font-medium text-(--text-tertiary)">表面层级与非彩色 CTA</p>
							<div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
								<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-chrome) p-2">
									<div className="font-data text-xs text-(--text-primary)">chrome</div>
									<div className="text-xs text-(--text-tertiary)">导轨/顶栏</div>
								</div>
								<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2">
									<div className="font-data text-xs text-(--text-primary)">canvas</div>
									<div className="text-xs text-(--text-tertiary)">底板带</div>
								</div>
								<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) p-2">
									<div className="font-data text-xs text-(--text-primary)">panel</div>
									<div className="text-xs text-(--text-tertiary)">主工作面</div>
								</div>
								<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--interaction-selected-bg) p-2">
									<div className="font-data text-xs text-(--text-primary)">selected</div>
									<div className="text-xs text-(--text-muted-on-selected)">选行次文</div>
								</div>
							</div>
						</div>

						<div>
							<p className="mb-1.5 text-xs font-medium text-(--text-tertiary)">
								行情热图（Scale 1 · 随 CN/Intl 成对翻色，PF-1 已根治）
							</p>
							<div className="grid grid-cols-7 gap-1">
								{HEATMAP_CELLS.map((cell) => (
									<div
										key={cell.key}
										className={`rounded-(--radius-2) py-1.5 text-center font-data text-xs font-medium ${cell.bg} ${cell.fg}`}
									>
										{cell.label}
									</div>
								))}
							</div>
						</div>

						<div>
							<p className="mb-1.5 text-xs font-medium text-(--text-tertiary)">
								统计发散（Scale 2 · 钢蓝 ↔ 灰 ↔ 赭石，永不随区域翻色）
							</p>
							<div className="grid grid-cols-9 gap-1">
								{STAT_CELLS.map((cell) => (
									<div
										key={cell.key}
										className={`rounded-(--radius-2) py-1.5 text-center font-data text-xs font-medium ${cell.bg} ${cell.fg}`}
									>
										{cell.label}
									</div>
								))}
							</div>
						</div>

						<div>
							<p className="mb-1.5 text-xs font-medium text-(--text-tertiary)">三账户锁定身份色（Scale 3）与克制印章</p>
							<div className="flex flex-wrap items-center gap-2 text-xs">
								<span className="rounded-(--radius-2) bg-(--account-model-bg) px-2 py-0.5 font-medium text-(--account-model-fg)">
									Model 目标组合
								</span>
								<span className="rounded-(--radius-2) bg-(--account-paper-bg) px-2 py-0.5 font-medium text-(--account-paper-fg)">
									Paper 模拟盘
								</span>
								<span className="rounded-(--radius-2) bg-(--account-manual-bg) px-2 py-0.5 font-medium text-(--account-manual-fg)">
									Manual 实盘
								</span>
								<span className="rounded-(--radius-2) bg-(--market-up-stamp-bg) px-2 py-0.5 font-data font-medium text-(--market-up-fg)">
									▲ 涨 +2.48%
								</span>
								<span className="rounded-(--radius-2) bg-(--market-down-stamp-bg) px-2 py-0.5 font-data font-medium text-(--market-down-fg)">
									▼ 跌 −1.62%
								</span>
								<span className="rounded-(--radius-2) bg-(--status-warn-bg) px-2 py-0.5 font-medium text-(--status-warn-fg)">
									⚠ 偏离警示
								</span>
								<span className="rounded-(--radius-2) bg-(--status-danger-bg) px-2 py-0.5 font-medium text-(--status-danger-fg)">
									✕ 停牌拦截
								</span>
								<span className="rounded-(--radius-2) bg-(--action-primary-bg) px-2 py-0.5 font-medium text-(--action-primary-fg)">
									非彩色主行动
								</span>
							</div>
						</div>
					</div>

					{/* Right Column: Edge Corner Cases & Tri-state Grammar */}
					<div className="space-y-3 border-t border-(--border-subtle) pt-3 lg:border-t-0 lg:border-l lg:pt-0 lg:pl-4">
						<div className="flex flex-wrap items-center justify-between gap-2">
							<span className="text-xs font-medium text-(--text-tertiary)">
								三态决策符号 · 币符/小数降权 · 密度预览（220px 可见 {densityRowCount} 行）
							</span>
							<span className="font-data text-lg font-semibold text-(--text-primary)">
								<span className="num-currency">¥</span>
								253,038
								<span className="num-decimal">.40</span>
							</span>
						</div>

						<div className="flex flex-wrap gap-3 border-y border-(--border-subtle) py-2 text-xs">
							<span className="font-data text-(--brand-accent)">○ 原计划 94.80</span>
							<span className="font-data text-(--status-warn-fg)">◇ 当前试算 96.45</span>
							<span className="font-data font-semibold text-(--text-primary)">● 成交事实 96.40</span>
						</div>

						<div className="overflow-x-auto rounded-(--radius-3) border border-(--border-subtle)">
							<table className="w-full border-collapse text-xs">
								<thead>
									<tr className="border-b border-(--border-subtle) bg-(--surface-canvas) text-(--text-tertiary)">
										<th className="px-2.5 py-1.5 text-left font-medium">标的与边角状态</th>
										<th className="px-2.5 py-1.5 text-right font-medium">现价 / 涨跌</th>
										<th className="px-2.5 py-1.5 text-right font-medium">偏离 / 约束</th>
									</tr>
								</thead>
								<tbody className="divide-y divide-(--border-subtle)">
									<tr data-row-selected="true">
										<td className="px-2.5 py-2">
											<div className="font-medium text-(--text-primary)">纳斯达克 100 ETF</div>
											<div className="font-data text-(--text-muted-on-selected)">513100.SH · 选行保对比</div>
										</td>
										<td className="px-2.5 py-2 text-right font-data">
											<span className="text-(--text-primary)">1.624</span>{" "}
											<span className="text-(--market-up-sel-fg)">+1.82%</span>
										</td>
										<td className="px-2.5 py-2 text-right font-data text-(--brand-accent)">调入 · 买入</td>
									</tr>
									<tr>
										<td className="px-2.5 py-2">
											<div className="font-medium text-(--text-primary)">韦尔股份</div>
											<div className="font-data text-(--text-tertiary)">603501.SH · 近零资金缺口</div>
										</td>
										<td className="px-2.5 py-2 text-right font-data">
											<span className="text-(--text-primary)">96.45</span>{" "}
											<span className="text-(--market-down-fg)">−0.74%</span>
										</td>
										<td className="px-2.5 py-2 text-right font-data text-(--status-warn-fg)">缺口 ¥2,310</td>
									</tr>
									<tr>
										<td className="px-2.5 py-2">
											<div className="font-medium text-(--text-primary)">海光信息</div>
											<div className="font-data text-(--text-tertiary)">688041.SH · 停牌样例</div>
										</td>
										<td className="px-2.5 py-2 text-right font-data text-(--status-warn-fg)">停牌 · 无报价</td>
										<td className="px-2.5 py-2 text-right font-data text-(--text-tertiary)">昨收 132.40</td>
									</tr>
								</tbody>
							</table>
						</div>
					</div>
				</div>
			)}
		</div>
	);
}
