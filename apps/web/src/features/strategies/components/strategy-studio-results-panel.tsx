import { Link } from "@tanstack/react-router";
import { ChartCockpit } from "@/components/chart";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { IdentityText } from "@/components/ui/identity-text";
import type { StudioResult } from "../model/studio-result";

export interface StrategyStudioResultsPanelProps {
	readonly selection: StudioResult;
	readonly isResultStale: boolean;
}

export function StrategyStudioResultsPanel({ selection, isResultStale }: StrategyStudioResultsPanelProps) {
	const { inputs, name, full, metrics, dsr, rules, walkForward, capacity, chart } = selection;
	return (
		<section
			aria-label="策略回测验证结果"
			data-testid="strategy-v3-backtest-results"
			className={`space-y-3 border-t-2 pt-3 ${isResultStale ? "border-(--status-warn-fg)" : "border-(--brand-accent)"}`}
		>
			<div className="flex flex-wrap items-center justify-between gap-2 text-xs">
				<div className="flex flex-wrap items-center gap-2">
					<span className="font-semibold text-(--text-primary)">
						{full ? "Track 2 写实事件终验结果" : "Track 1 极速初筛结果"}
					</span>
					{full && (
						<span data-testid="strategy-v3-track2-meta" className="font-data text-(--text-secondary)">
							成交 {full.trades} 笔 · 版本 <IdentityText value={inputs.specHash} />
						</span>
					)}
					{isResultStale && (
						<span
							data-testid="strategy-v3-stale-badge"
							className="rounded-(--radius-xs) bg-(--status-warn-bg) px-2 py-0.5 font-medium text-(--status-warn-fg)"
						>
							配置已变更 · 结果过期（请重新运行验证后再激活）
						</span>
					)}
				</div>
				{full?.runId && (
					<Link
						to="/research/backtests/$id"
						params={{ id: full.runId }}
						data-testid="strategy-v3-persisted-run-link"
						className="inline-flex items-center gap-1 font-medium text-(--brand-accent) underline underline-offset-2"
					>
						打开持久化回测记录
						<DittoIcon name="arrow-right" size={12} />
					</Link>
				)}
			</div>

			<div className="font-data text-xs text-(--text-secondary)">
				{name} v{inputs.version} · 请求 {inputs.start} 至 {inputs.end} · {inputs.asOf}{" "}
				{inputs.phase === "PRE_OPEN" ? "盘前" : "盘后"}
				{inputs.effectiveStart && inputs.effectiveEnd && (
					<>
						{" "}
						· 实际 {inputs.effectiveStart} 至 {inputs.effectiveEnd}
					</>
				)}{" "}
				· 本金 ¥{inputs.capital.toLocaleString("zh-CN")} · 数据代际 {inputs.generation} · 成本{" "}
				<IdentityText value={inputs.costHash} /> · {inputs.priceMode}
				{!full && " · 本次初筛未保存为报告"}
			</div>
			<div className="grid gap-3 border-y border-(--border-subtle) py-2.5 text-xs sm:grid-cols-3 lg:grid-cols-6">
				{metrics.map(([label, val]) => (
					<div key={label}>
						<div className="text-xs text-(--text-tertiary)">{label}</div>
						<div className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--text-primary)">{val}</div>
					</div>
				))}
				<div data-testid="strategy-v3-dsr-card">
					<div className="flex items-center justify-between gap-1 text-xs text-(--text-tertiary)">
						<span>DSR 防过拟合门</span>
						<span
							data-testid="strategy-v3-dsr-badge"
							className={`rounded-xs px-1 py-0.5 text-xs font-medium ${
								dsr.significant
									? "bg-(--model-stable-bg) text-(--model-stable-fg)"
									: "bg-(--status-warn-bg) text-(--status-warn-fg)"
							}`}
						>
							{dsr.significant ? "统计显著" : "过拟合警惕"}
						</span>
					</div>
					<div className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--text-primary)">
						{dsr.probability}
						<span className="ml-1 text-xs font-normal text-(--text-secondary)">({dsr.trials} trials)</span>
					</div>
					<div className="mt-0.5 text-xs text-(--text-secondary)">{dsr.note}</div>
				</div>
			</div>

			{rules && (
				<div
					data-testid="strategy-v3-rule-triggers"
					className="flex flex-wrap items-center gap-2 font-data text-xs text-(--text-secondary)"
				>
					<span className="font-sans font-medium text-(--text-primary)">5 积木与 A 股撮合规则触发计数：</span>
					{rules.map((label, i) => (
						<span key={label}>
							{i > 0 && "· "}
							{label}
						</span>
					))}
				</div>
			)}

			{!chart && <p className="text-xs text-(--text-secondary)">本次暂无净值曲线，至少需要两个有效交易日。</p>}
			{chart && (
				<ChartCockpit
					chartId={chart.id}
					rangeId={chart.id}
					ariaLabel={chart.label}
					series={[
						{
							id: "nav",
							label: "策略净值",
							color: "var(--chart-run-1)",
							bars: chart.bars,
							format: (v) => v.toFixed(4),
						},
					]}
					height={260}
					identity={chart.identity}
				/>
			)}

			{(walkForward || capacity) && (
				<div data-testid="strategy-v3-wf-summary" className="text-xs text-(--text-secondary)">
					{walkForward &&
						(walkForward.notice ? (
							<span className="font-medium text-(--status-warn-fg)">{walkForward.notice}</span>
						) : (
							<>
								Walk-Forward OOS 均值 Sharpe{" "}
								<strong className="font-data text-(--text-primary)">{walkForward.sharpe}</strong> · 样本外正收益折占比{" "}
								<strong className="font-data text-(--text-primary)">{walkForward.positiveRatio}</strong>
							</>
						))}
					{capacity && (
						<>
							{walkForward && " · "}容量曲线 {capacity}
						</>
					)}
				</div>
			)}
		</section>
	);
}
