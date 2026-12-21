import { Link } from "@tanstack/react-router";
import { ChartCockpit } from "@/components/chart";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { shortIdentity } from "@/lib/short-identity";
import type { FastScreenResponse, StrategyFullBacktestResponse, StrategySpecResponse } from "../api/strategy";

export interface StrategyStudioResultsPanelProps {
	readonly strategyId: string;
	readonly draft: StrategySpecResponse;
	readonly endDate: string;
	readonly activeScreen: FastScreenResponse;
	readonly fullResult: StrategyFullBacktestResponse | null;
	readonly isResultStale: boolean;
	readonly navBars: readonly { readonly time: number; readonly close: number; readonly volume: null }[];
}

export function StrategyStudioResultsPanel({
	strategyId,
	draft,
	endDate,
	activeScreen,
	fullResult,
	isResultStale,
	navBars,
}: StrategyStudioResultsPanelProps) {
	return (
		<section
			aria-label="策略回测验证结果"
			data-testid="strategy-v3-backtest-results"
			className={`space-y-3 border-t-2 pt-3 ${isResultStale ? "border-(--status-warn-fg)" : "border-(--brand-accent)"}`}
		>
			<div className="flex flex-wrap items-center justify-between gap-2 text-xs">
				<div className="flex flex-wrap items-center gap-2">
					<span className="font-semibold text-(--text-primary)">
						{fullResult
							? fullResult.engine_track === "track2"
								? "Track 2 写实事件终验结果"
								: "Track 1 初筛结果"
							: "Track 1 极速初筛结果"}
					</span>
					{fullResult && (
						<span data-testid="strategy-v3-track2-meta" className="font-data text-(--text-secondary)">
							成交 {fullResult.total_trades} 笔 · spec_hash {shortIdentity(fullResult.spec_hash)}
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
				{fullResult?.run_id && (
					<Link
						to="/research/backtests/$id"
						params={{ id: fullResult.run_id }}
						data-testid="strategy-v3-persisted-run-link"
						className="inline-flex items-center gap-1 font-medium text-(--brand-accent) underline underline-offset-2"
					>
						打开持久化回测记录
						<DittoIcon name="arrow-right" size={12} />
					</Link>
				)}
			</div>

			<div className="grid gap-3 border-y border-(--border-subtle) py-2.5 text-xs sm:grid-cols-3 lg:grid-cols-6">
				{[
					["累计收益", `${(activeScreen.total_return_rate * 100).toFixed(2)}%`],
					["年化收益", `${(activeScreen.annual_return_rate * 100).toFixed(2)}%`],
					["夏普比率", activeScreen.sharpe.toFixed(2)],
					["最大回撤", `${(activeScreen.max_drawdown_rate * 100).toFixed(2)}%`],
					["总换手", `${activeScreen.total_turnover.toFixed(2)}x`],
				].map(([label, val]) => (
					<div key={label}>
						<div className="text-[11px] text-(--text-tertiary)">{label}</div>
						<div className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--text-primary)">{val}</div>
					</div>
				))}
				<div data-testid="strategy-v3-dsr-card">
					<div className="flex items-center justify-between gap-1 text-[11px] text-(--text-tertiary)">
						<span>DSR 防过拟合门</span>
						<span
							data-testid="strategy-v3-dsr-badge"
							className={`rounded-xs px-1 py-0.5 text-[11px] font-medium ${
								activeScreen.dsr.is_statistically_significant
									? "bg-(--model-stable-bg) text-(--model-stable-fg)"
									: "bg-(--status-warn-bg) text-(--status-warn-fg)"
							}`}
						>
							{activeScreen.dsr.is_statistically_significant ? "统计显著" : "过拟合警惕"}
						</span>
					</div>
					<div className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--text-primary)">
						{(activeScreen.dsr.deflated_sharpe_prob * 100).toFixed(1)}%
						<span className="ml-1 text-xs font-normal text-(--text-secondary)">
							({activeScreen.dsr.n_trials} trials)
						</span>
					</div>
					<div className="mt-0.5 text-[11px] text-(--text-secondary)">
						{activeScreen.dsr.trial_note ??
							(activeScreen.dsr.trial_incremented ? "新参数假设 · 试验计数 +1" : "同参数复跑 · 计数不变")}
					</div>
				</div>
			</div>

			{fullResult?.rule_triggers && (
				<div
					data-testid="strategy-v3-rule-triggers"
					className="flex flex-wrap items-center gap-2 font-data text-xs text-(--text-secondary)"
				>
					<span className="font-sans font-medium text-(--text-primary)">5 积木与 A 股撮合规则触发计数：</span>
					<span>单票裁剪 {fullResult.rule_triggers.single_weight_cap_clips}</span>
					<span>· 宽度降仓 {fullResult.rule_triggers.breadth_de_risk_days} 天</span>
					<span>· 四月空仓 {fullResult.rule_triggers.april_empty_days} 天</span>
					<span>· 一字拦截 {fullResult.rule_triggers.one_word_limit_blocks}</span>
					<span>· 涨跌停拦截 {fullResult.rule_triggers.limit_blocks}</span>
					<span>· 停牌顺延 {fullResult.rule_triggers.suspension_deferrals}</span>
					<span>· 移动止损 {fullResult.rule_triggers.trailing_stop_exits}</span>
					<span>· 目标波动降仓 {fullResult.rule_triggers.vol_target_de_risk_days ?? 0} 天</span>
					<span>· ADV限流 {fullResult.rule_triggers.adv_capped_orders}</span>
				</div>
			)}

			{navBars.length >= 2 && (
				<ChartCockpit
					chartId={`strategy-v3-nav-${strategyId}`}
					rangeId={`strategy-v3-nav-${strategyId}`}
					ariaLabel={`${draft.name} 净值曲线`}
					series={[
						{
							id: "nav",
							label: "策略净值",
							color: "var(--chart-run-1)",
							bars: navBars,
							format: (v) => v.toFixed(4),
						},
					]}
					height={260}
					identity={{
						dataSourceName: `StrategyV3 ${draft.strategy_id}@v${draft.version}`,
						asOfIso: endDate,
						snapshotId: draft.spec_hash,
					}}
				/>
			)}

			{fullResult?.walk_forward && (
				<div data-testid="strategy-v3-wf-summary" className="text-xs text-(--text-secondary)">
					{fullResult.walk_forward.verification_status === "insufficient_window" ? (
						<span className="font-medium text-(--status-warn-fg)">
							Walk-Forward：样本不足 · 未验证（已观测 {fullResult.walk_forward.observed_days ?? 0} 个交易日，至少需要{" "}
							{fullResult.walk_forward.required_min_days ?? 180} 个交易日方可滚动样本外检验）
						</span>
					) : (
						<>
							Walk-Forward OOS 均值 Sharpe{" "}
							<strong className="font-data text-(--text-primary)">
								{fullResult.walk_forward.oos_sharpe_mean.toFixed(2)}
							</strong>{" "}
							· 样本外正收益折占比{" "}
							<strong className="font-data text-(--text-primary)">
								{(fullResult.walk_forward.oos_positive_fold_ratio * 100).toFixed(0)}%
							</strong>
						</>
					)}
					{fullResult.capacity && (
						<>
							{" "}
							· 容量曲线{" "}
							{fullResult.capacity.points
								.map((pt) => `${(pt.capital_cny / 10_000).toFixed(0)}万→${(pt.annual_return_rate * 100).toFixed(1)}%`)
								.join(" / ")}
						</>
					)}
				</div>
			)}
		</section>
	);
}
