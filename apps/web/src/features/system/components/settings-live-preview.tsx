import { useState } from "react";
import { StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import type { Density, MarketRegion, Theme } from "@/features/shell";
import { TokenCornerInspector } from "./token-corner-inspector";

export interface SettingsLivePreviewProps {
	readonly theme: Theme;
	readonly density: Density;
	readonly marketRegion: MarketRegion;
}

const PREVIEW_ROWS = [
	{
		code: "512880.SH",
		name: "国泰中证全指证券公司交易型开放式指数证券投资基金 ETF",
		note: "长名称",
		price: "1.184",
		change: "+2.15%",
		up: true,
		status: "选中保对比",
		statusTone: "accent" as const,
		selected: true,
	},
	{
		code: "600519.SH",
		name: "贵州茅台",
		note: "核心底仓 · 100 股",
		price: "1,682.00",
		change: "+1.26%",
		up: true,
		status: "正常持仓",
		statusTone: "ok" as const,
		selected: false,
	},
	{
		code: "603501.SH",
		name: "韦尔股份",
		note: "三买资金缺口",
		price: "96.45",
		change: "−0.74%",
		up: false,
		status: "缺口 ¥2,310",
		statusTone: "warn" as const,
		selected: false,
	},
	{
		code: "688981.SH",
		name: "中芯国际",
		note: "电子行业超限",
		price: "88.20",
		change: "+0.96%",
		up: true,
		status: "超限 9.1 个百分点",
		statusTone: "danger" as const,
		selected: false,
	},
	{
		code: "688256.SH",
		name: "寒武纪",
		note: "科创板 200 股起步",
		price: "324.80",
		change: "+1.40%",
		up: true,
		status: "200 股起步",
		statusTone: "neutral" as const,
		selected: false,
	},
	{
		code: "688041.SH",
		name: "海光信息",
		note: "停牌样例 · 昨收 132.40",
		price: "停牌",
		change: "无报价",
		up: null,
		status: "停牌冻结",
		statusTone: "warn" as const,
		selected: false,
	},
	{
		code: "示例甲",
		name: "近零变动",
		note: "比较时保留原始精度",
		price: "1.000",
		change: "+0.003536%",
		up: true,
		status: "微涨",
		statusTone: "neutral",
		selected: false,
	},
	{
		code: "示例乙",
		name: "价格未到",
		note: "无有效收盘价",
		price: "—",
		change: "—",
		up: null,
		status: "报价缺测",
		statusTone: "warn",
		selected: false,
	},
] as const;

export function SettingsLivePreview({ theme, density, marketRegion }: SettingsLivePreviewProps) {
	const [focused, setFocused] = useState<(typeof PREVIEW_ROWS)[number]>(PREVIEW_ROWS[0]);
	const [devDiagnosticsOpen, setDevDiagnosticsOpen] = useState(false);

	const densityMeta =
		density === "ultra-compact"
			? { label: "极密 (28px)", rowHeight: "h-[28px]" }
			: density === "compact"
				? { label: "紧凑 (35px)", rowHeight: "h-[35px]" }
				: density === "relaxed"
					? { label: "宽松 (50px)", rowHeight: "h-[50px]" }
					: { label: "标准 (42px)", rowHeight: "h-[42px]" };

	return (
		<div className="flex flex-col divide-y divide-(--border-subtle) text-sm">
			{/* Persistent V15 Live Preview */}
			<section
				aria-label="界面密度与可读性预览"
				data-testid="settings-live-corner-preview"
				className="space-y-3 px-4 py-3"
			>
				<div className="flex flex-wrap items-center justify-between gap-2">
					<h2 className="text-md font-semibold text-(--text-primary)">界面密度与可读性预览</h2>
					<span className="font-data text-(--text-tertiary)">
						{theme === "mist" ? "银雾" : "纯炭"} · {marketRegion === "cn" ? "A 股红涨绿跌" : "国际绿涨红跌"} ·{" "}
						{densityMeta.label}
					</span>
				</div>

				{/* 34px Hero Figure + Drawdown Sample */}
				<div className="flex flex-wrap items-end justify-between gap-4 border-y border-(--border-subtle) py-3 font-data tabular-nums">
					<div>
						<div className="text-(--text-tertiary)">当日浮盈示例</div>
						<div className="ditto-figure mt-0.5 text-(--market-up-fg)">
							+<span className="num-currency">¥</span>8,530<span className="num-decimal">.00</span>
						</div>
					</div>
					<div className="text-right">
						<div className="text-(--text-tertiary)">最大回撤样例</div>
						<div className="mt-0.5 text-lg font-semibold text-(--market-down-fg)">
							−<span className="num-currency">¥</span>3,215<span className="num-decimal">.20</span>
						</div>
					</div>
				</div>

				{/* Each row uses the selected density, with a shared full-name line. */}
				<div className="overflow-x-auto border-b border-(--border-subtle)">
					<table className="w-full table-fixed border-collapse text-sm">
						<colgroup>
							<col />
							<col className="w-44" />
							<col className="w-36" />
						</colgroup>
						<thead>
							<tr className="border-b border-(--border-subtle) text-(--text-tertiary)">
								<th className="py-1.5 pr-2 text-left font-medium">标的与代码</th>
								<th className="px-2 py-1.5 text-right font-medium">报价 / 涨跌</th>
								<th className="py-1.5 pl-2 text-right font-medium">状态</th>
							</tr>
						</thead>
						<tbody className="divide-y divide-(--border-subtle)">
							{PREVIEW_ROWS.map((row) => (
								<tr
									key={row.code}
									data-row-selected={row.selected ? "true" : undefined}
									className={`${densityMeta.rowHeight} ${row.selected ? "bg-(--interaction-selected-bg)" : ""}`}
								>
									<td className="pr-1 align-middle">
										<button
											type="button"
											aria-controls="settings-row-detail"
											data-testid={`preview-name-${row.code}`}
											className="flex w-full items-center gap-2 text-left focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-(--border-focus)"
											onFocus={() => setFocused(row)}
											onClick={() => setFocused(row)}
										>
											<span className="min-w-0 truncate font-medium text-(--text-primary)">{row.name}</span>
											<span className="shrink-0 font-data text-(--text-secondary)">{row.code}</span>
										</button>
									</td>
									<td className="whitespace-nowrap px-1 align-middle text-right font-data tabular-nums">
										<span className={row.up === null ? "text-(--status-warn-fg)" : "text-(--text-primary)"}>
											{row.price}
										</span>{" "}
										<span
											className={
												row.up === null
													? "text-(--status-warn-fg)"
													: row.up
														? row.selected
															? "text-(--market-up-sel-fg)"
															: "text-(--market-up-fg)"
														: "text-(--market-down-fg)"
											}
										>
											{row.change}
										</span>
									</td>
									<td
										className={`pl-2 align-middle text-right font-data ${
											row.statusTone === "accent"
												? "text-(--brand-accent)"
												: row.statusTone === "warn"
													? "text-(--status-warn-fg)"
													: row.statusTone === "danger"
														? "text-(--status-danger-fg)"
														: row.statusTone === "ok"
															? "text-(--status-ok-fg)"
															: "text-(--text-secondary)"
										}`}
									>
										{row.status}
									</td>
								</tr>
							))}
						</tbody>
					</table>
				</div>

				<p id="settings-row-detail" data-testid="settings-row-detail" className="min-h-10 text-(--text-secondary)">
					<strong className="text-(--text-primary)">{focused.name}</strong> · {focused.code} · {focused.note}
				</p>

				{/* Semantic Status & Contrast Samples */}
				<div className="flex flex-wrap items-center justify-between gap-2 pt-1">
					<span className="text-(--text-tertiary)">状态示例</span>
					<div className="flex flex-wrap items-center gap-1.5">
						<StatusBadge label="就绪 / 对平" variant="healthy" size="sm" />
						<StatusBadge label="L2 隔离 / 临界" variant="warning" size="sm" />
						<StatusBadge label="熔断 / 拒写" variant="critical" size="sm" />
						<StatusBadge label="休市待命" variant="idle" size="sm" />
					</div>
				</div>
			</section>

			{/* Collapsible Developer Token & Grayscale Inspector */}
			<section aria-label="开发者视觉令牌检视" data-testid="settings-dev-diagnostics" className="px-4 py-3">
				<div className="flex items-center justify-between gap-2">
					<div>
						<h2 className="font-semibold text-(--text-primary)">开发者视觉令牌与去色检视</h2>
						<p className="text-(--text-tertiary)">仅用于视觉回归与色盲安全自检，默认折叠</p>
					</div>
					<Button
						type="button"
						size="xs"
						variant="outline"
						aria-expanded={devDiagnosticsOpen}
						data-testid="settings-dev-diagnostics-toggle"
						onClick={() => setDevDiagnosticsOpen((prev) => !prev)}
					>
						{devDiagnosticsOpen ? "收起诊断工具" : "展开令牌检视"}
					</Button>
				</div>
				{devDiagnosticsOpen && (
					<div className="mt-3">
						<TokenCornerInspector />
					</div>
				)}
			</section>
		</div>
	);
}
