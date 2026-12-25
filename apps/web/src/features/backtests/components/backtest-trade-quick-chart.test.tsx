import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { BacktestTradeRecord } from "../types";
import { buildBacktestTradeQuickChartTarget } from "./backtest-trade-quick-chart";

const SAMPLE_TRADE: BacktestTradeRecord = {
	tradeDate: "2024-11-09",
	instrumentId: 600519,
	symbol: "600519.SH",
	direction: "buy",
	entryDate: "2024-11-01",
	exitDate: "2024-11-09",
	entryPrice: 1500,
	exitPrice: 1560,
	quantity: 100,
	pnl: 5995,
	commission: 5,
	stampDuty: 0,
	transferFee: 0,
	slippage: 1.5,
	totalFee: 5,
};

describe("buildBacktestTradeQuickChartTarget", () => {
	it("maps trade entry/exit markers, priceZones, and fee breakdown metadata", () => {
		const target = buildBacktestTradeQuickChartTarget(SAMPLE_TRADE);
		expect(target.ticker).toBe("600519.SH");
		expect(target.markers).toHaveLength(2);
		expect(target.priceZones).toHaveLength(1);

		render(<div>{target.extraPanels}</div>);
		const meta = screen.getByTestId("backtest-trade-quick-chart-meta");
		expect(meta).toHaveTextContent("+5995.00");
		expect(meta).toHaveTextContent("5.00 / 0.00 / 1.50");
	});
});
