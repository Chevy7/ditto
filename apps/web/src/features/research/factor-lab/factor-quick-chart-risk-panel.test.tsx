import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { FactorQuickChartSelection } from "./factor-quadrant-diagnostics";
import { FactorQuickChartRiskPanel } from "./factor-quick-chart-risk-panel";

const SAMPLE_SELECTION: FactorQuickChartSelection = {
	instrumentId: 510300,
	tsCode: "510300.SH",
	name: "沪深300ETF",
	factorValue: 1.425,
	industry: "宽基ETF",
	circMv: 120_000_000_000,
	close: 4.12,
	pctChange: 0.015,
	latestDate: "2024-11-15",
};

describe("FactorQuickChartRiskPanel", () => {
	it("renders signed factor score, industry label, and formatted float market cap", () => {
		render(<FactorQuickChartRiskPanel selection={SAMPLE_SELECTION} />);
		const panel = screen.getByTestId("factor-quick-chart-risk-panel");
		expect(panel).toHaveTextContent("+1.425");
		expect(panel).toHaveTextContent("宽基ETF");
		expect(panel).toHaveTextContent("1200.0 亿");
	});
});
