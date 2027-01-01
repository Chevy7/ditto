import { FatTailHistogram } from "@/components/data/vis-primitives/fat-tail-histogram";
import type { PortfolioRiskOverviewResponse } from "../../api/risk";
import { fmtRatePctOrDash } from "../model/risk-view-model";

export interface RiskTailSectionProps {
	readonly overview: PortfolioRiskOverviewResponse;
}

export function RiskTailSection({ overview }: RiskTailSectionProps) {
	const sim = overview.current_holdings_simulated_120d_risk;
	const dailyReturns = sim.daily_return_rates ?? [];
	const hasHistogramData = dailyReturns.length === sim.sample_days && dailyReturns.length >= 5;
	const insufficient = sim.sample_days === 0 || sim.sample_days < sim.min_days;
	const missing = [];
	if (sim.sample_days < sim.moments_min_days) missing.push(`偏度与峰度至少 ${sim.moments_min_days} 日`);
	if (sim.sample_days < sim.adjustment_min_days) missing.push(`修正 VaR 至少 ${sim.adjustment_min_days} 日`);
	if (sim.sample_days >= sim.moments_min_days && sim.return_skewness == null)
		missing.push(
			sim.annualized_volatility_rate === 0 ? "收益无波动，偏度、峰度与修正 VaR 不适用" : "偏度或峰度缺测，无法修正 VaR",
		);

	return (
		<section
			aria-label="现仓回推 120 日模拟尾险"
			data-testid="risk-simulated-120d"
			className="border-b border-(--border-subtle) px-4 py-2 text-xs"
		>
			<div className="flex flex-wrap items-baseline justify-between gap-2">
				<h2 className="ditto-sec-title text-(--text-primary)">
					现仓回推 {sim.window_days} 日模拟尾险（静态持仓历史估算）
				</h2>
				<span className="font-tabular text-(--text-tertiary)">
					共同收益 {sim.sample_days} / {sim.window_days} 段{sim.sample_days < sim.window_days && " · 窗口未满"}
				</span>
			</div>
			{insufficient ? (
				<p className="mt-1.5 text-(--text-tertiary)">
					{overview.account_state === "missing_account"
						? "未建账"
						: overview.account_state === "empty_positions"
							? "空仓，无现仓回推"
							: overview.account_state === "missing_valuation"
								? "持仓缺估值，尾险待核"
								: "样本不足"}
					{overview.account_state !== "missing_account" &&
						overview.account_state !== "missing_valuation" &&
						sim.min_days != null &&
						` · 模拟回撤、波动与分位值至少 ${sim.min_days} 段`}
				</p>
			) : (
				<div className="mt-1.5 space-y-2">
					<div className="grid grid-cols-2 gap-x-4 gap-y-2 border-t border-(--border-subtle)/60 pt-2 font-tabular sm:grid-cols-3">
						<div>
							<div className="font-sans text-(--text-tertiary)">模拟最大回撤</div>
							<div className="font-semibold text-(--text-primary)">{fmtRatePctOrDash(sim.max_drawdown_rate, 2)}</div>
						</div>
						<div>
							<div className="font-sans text-(--text-tertiary)">年化波动率</div>
							<div className="font-semibold text-(--text-primary)">
								{fmtRatePctOrDash(sim.annualized_volatility_rate, 2)}
							</div>
						</div>
						<div>
							<div className="font-sans text-(--text-tertiary)">95% VaR / CVaR</div>
							<div data-testid="risk-fat-tail-cvar95" className="font-semibold text-(--text-primary)">
								{fmtRatePctOrDash(sim.var_95_daily_rate, 2)} / {fmtRatePctOrDash(sim.cvar_95_daily_rate, 2)}
							</div>
						</div>
						<div>
							<div className="font-sans text-(--text-tertiary)">99% VaR / CVaR</div>
							<div data-testid="risk-fat-tail-cvar99" className="font-semibold text-(--text-primary)">
								{fmtRatePctOrDash(sim.var_99_daily_rate, 2)} / {fmtRatePctOrDash(sim.cvar_99_daily_rate, 2)}
							</div>
						</div>
						<div>
							<div className="font-sans text-(--text-tertiary)">Cornish-Fisher VaR</div>
							<div data-testid="risk-fat-tail-cf-var" className="font-semibold text-(--text-primary)">
								{fmtRatePctOrDash(sim.cornish_fisher_var_95_rate, 2)}
							</div>
						</div>
						<div>
							<div className="font-sans text-(--text-tertiary)">偏度 / 超额峰度</div>
							<div data-testid="risk-fat-tail-moments" className="font-semibold text-(--text-primary)">
								{sim.return_skewness != null ? sim.return_skewness.toFixed(2) : "—"} /{" "}
								{sim.return_excess_kurtosis != null ? sim.return_excess_kurtosis.toFixed(2) : "—"}
							</div>
						</div>
					</div>
					{missing.length > 0 && <p className="text-sm text-(--text-secondary)">{missing.join(" · ")}</p>}
					{dailyReturns.length !== sim.sample_days && (
						<p className="text-sm">分布明细仅 {dailyReturns.length} 日，未绘制</p>
					)}
					{hasHistogramData && (
						<FatTailHistogram
							returns={dailyReturns}
							var95={sim.var_95_daily_rate ?? null}
							cvar99={sim.cvar_99_daily_rate ?? null}
							cornishFisherVar95={sim.cornish_fisher_var_95_rate ?? null}
							height={136}
						/>
					)}
				</div>
			)}

			{(overview.crowding_alerts?.length ?? 0) > 0 && (
				<div data-testid="risk-crowding-alerts" className="mt-2.5 space-y-1 border-t border-(--border-subtle)/60 pt-2">
					{(overview.crowding_alerts ?? []).map((alert) => (
						<div
							key={`${alert.code}-${alert.title}`}
							className={alert.severity === "critical" ? "text-(--status-danger-fg)" : "text-(--status-warn-fg)"}
						>
							<span className="font-semibold">{alert.title}：</span>
							<span>{alert.detail}</span>
						</div>
					))}
				</div>
			)}
		</section>
	);
}
