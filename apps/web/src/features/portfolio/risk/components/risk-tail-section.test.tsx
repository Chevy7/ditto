import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { PortfolioRiskOverviewResponse } from "../../api/risk";
import { RiskTailSection } from "./risk-tail-section";

function buildOverview(dailyReturns: number[], sampleDays: number): PortfolioRiskOverviewResponse {
	return {
		as_of_date: "2026-06-05",
		account_id: "manual-main",
		account_state: "ready",
		total_equity: 250_000,
		cash_weight: 0.25,
		position_count: 4,
		top1_weight: 0.25,
		top3_weight: 0.6,
		top5_weight: 0.75,
		hhi: 0.19,
		scenario_var_status: "uncomputed",
		funding_state: "funded_positive_cash",
		ledger_event_count: 5,
		ledger_hash: "mock-ledger-hash",
		realized_drawdown_min_days: 20,
		realized_account_max_drawdown_rate: -0.06,
		realized_account_observation_days: 90,
		max_drawdown_rate: -0.06,
		annualized_volatility_rate: 0.174,
		var_95_daily_rate: -0.019,
		industry_exposures: [],
		market_cap_exposures: [],
		factor_health: [],
		crowding_alerts: [
			{
				code: "CROWDING_CORR",
				severity: "warning",
				title: "高相关性集中",
				detail: "前两大持仓 120 日相关系数 0.84",
				metric_value: 0.84,
				threshold: 0.8,
			},
		],
		current_holdings_simulated_120d_risk: {
			label: "120日现仓回推",
			window_days: 120,
			sample_days: sampleDays,
			max_drawdown_rate: -0.082,
			annualized_volatility_rate: 0.174,
			var_95_daily_rate: -0.019,
			cvar_95_daily_rate: -0.026,
			var_99_daily_rate: -0.031,
			cvar_99_daily_rate: -0.038,
			cornish_fisher_var_95_rate: -0.022,
			return_skewness: -0.35,
			return_excess_kurtosis: 1.42,
			daily_return_rates: dailyReturns,
		},
	};
}

describe("RiskTailSection", () => {
	it("renders real FatTailHistogram when backend provides >= 5 daily_return_rates", () => {
		const returns = [-0.035, -0.022, -0.014, -0.008, -0.002, 0.003, 0.007, 0.012, 0.018, 0.025];
		render(<RiskTailSection overview={buildOverview(returns, 120)} />);
		expect(screen.getByTestId("risk-simulated-120d")).toHaveTextContent("120 / 120 日");
		expect(screen.getByTestId("fat-tail-histogram")).toBeInTheDocument();
		expect(screen.getByTestId("risk-crowding-alerts")).toHaveTextContent("高相关性集中");
	});

	it("omits FatTailHistogram when sample_days is 0 and never synthesizes fake returns", () => {
		render(<RiskTailSection overview={buildOverview([], 0)} />);
		expect(screen.getByTestId("risk-simulated-120d")).toHaveTextContent("样本不足");
		expect(screen.queryByTestId("fat-tail-histogram")).toBeNull();
	});
});
