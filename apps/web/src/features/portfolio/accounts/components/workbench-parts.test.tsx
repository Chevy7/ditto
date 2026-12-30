import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { RiskExposureRuler } from "../../risk/components/risk-exposure-ruler";
import { SignalsEmptyState } from "../../signals/components/signals-empty-state";

describe("V15 Portfolio Workbench Subcomponents", () => {
	it("toggles SignalsEmptyState standalone 1R calculator and updates fields cleanly", () => {
		const onToggle = vi.fn();
		const onCapital = vi.fn();
		const onRiskPct = vi.fn();
		const onUpdateField = vi.fn();
		const basePlan = { entry: "100", stop: "95", target: "115" };

		const { rerender } = render(
			<SignalsEmptyState
				signalDate="2026-10-15"
				accounts={[]}
				liveDate={undefined}
				reason={{ label: "原因待核", strategyAction: "核对策略" }}
				standaloneCalcOpen={false}
				onToggleStandaloneCalc={onToggle}
				capital="100000"
				onCapitalChange={onCapital}
				riskPct="1"
				onRiskPctChange={onRiskPct}
				standalonePlan={basePlan}
				onUpdatePlanField={onUpdateField}
			/>,
		);

		expect(screen.getByTestId("signals-empty-1r-collapsed")).toBeInTheDocument();
		fireEvent.click(screen.getByRole("button", { name: "展开独立 1R 试算" }));
		expect(onToggle).toHaveBeenCalledWith(true);

		rerender(
			<SignalsEmptyState
				signalDate="2026-10-15"
				accounts={[]}
				liveDate={undefined}
				reason={{ label: "原因待核", strategyAction: "核对策略" }}
				standaloneCalcOpen={true}
				onToggleStandaloneCalc={onToggle}
				capital="100000"
				onCapitalChange={onCapital}
				riskPct="1"
				onRiskPctChange={onRiskPct}
				standalonePlan={basePlan}
				onUpdatePlanField={onUpdateField}
			/>,
		);

		fireEvent.click(screen.getByRole("button", { name: "收起独立 1R 试算" }));
		expect(onToggle).toHaveBeenCalledWith(false);
	});

	it("renders RiskExposureRuler breach ticks, ADV liquidation days, and sector expansion", () => {
		render(
			<RiskExposureRuler
				title="行业暴露标尺"
				limitPct={30}
				scaleMaxPct={50}
				items={[
					{ label: "食品饮料", weight: 0.36, market_value: 360000, position_count: 2 },
					{ label: "电子", weight: 0.12, market_value: 120000, position_count: 1 },
				]}
				liquidityByIndustry={[
					{
						industry: "食品饮料",
						position_count: 2,
						total_position_value: 360000,
						max_days: 1.4,
						weighted_avg_days: 1.1,
					},
				]}
				holdingsLiquidity={[
					{
						instrument_id: 600519,
						symbol: "600519.SH",
						name: "贵州茅台",
						industry: "食品饮料",
						position_value: 260000,
						adv_sample_days: 20,
						adv_20_cny: 100000000,
						days_to_liquidate: 0.85,
						status: "ok",
					},
					{
						instrument_id: 858,
						symbol: "000858.SZ",
						name: "五粮液",
						industry: "食品饮料",
						position_value: 100000,
						adv_sample_days: 0,
						adv_20_cny: null,
						days_to_liquidate: null,
						status: "missing_adv",
					},
				]}
			/>,
		);

		expect(screen.getByText("36.0%")).toBeInTheDocument();
		expect(screen.getByText("已覆盖部分 · 退清 1.4 天")).toBeInTheDocument();
		const sectorBtn = screen.getByRole("button", { name: /食品饮料/ });
		fireEvent.click(sectorBtn);
		expect(screen.getByText("600519.SH 贵州茅台")).toBeInTheDocument();
		expect(screen.getByText(/0\.85 天/)).toBeInTheDocument();
		expect(screen.getByText(/缺成交额/)).toBeInTheDocument();

		fireEvent.click(sectorBtn);
		expect(screen.queryByText("600519.SH 贵州茅台")).not.toBeInTheDocument();
	});

	it("renders empty exposure message when no holdings exist", () => {
		render(<RiskExposureRuler title="行业暴露标尺" items={[]} />);
		expect(screen.getByText("当前评估日暂无持仓暴露。")).toBeInTheDocument();
	});
});
