import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { BacktestTradeRecord } from "@/features/backtest";
import type { LinkedQuickChartTarget } from "@/workflows/quick-chart";
import { BacktestDetailWorkflow } from "./backtest-detail-workflow";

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

let capturedTarget: LinkedQuickChartTarget | null = null;

vi.mock("@/features/backtest", () => ({
	BacktestPage: ({
		onOpenTradeQuickChart,
	}: {
		readonly onOpenTradeQuickChart?: (trade: BacktestTradeRecord) => void;
	}) => (
		<button type="button" onClick={() => onOpenTradeQuickChart?.(SAMPLE_TRADE)}>
			触发成交快图
		</button>
	),
}));

vi.mock("@/workflows/quick-chart", () => ({
	LinkedQuickChartWorkflow: ({
		open,
		target,
		onClose,
		children,
	}: {
		readonly open: boolean;
		readonly target: LinkedQuickChartTarget | null;
		readonly onClose: () => void;
		readonly children: React.ReactNode;
	}) => {
		capturedTarget = target;
		return (
			<div>
				{children}
				{open && target && (
					<div data-testid="quick-chart-mock">
						<span>{target.ticker}</span>
						{target.extraPanels}
						<button type="button" onClick={onClose}>
							关闭快图
						</button>
					</div>
				)}
			</div>
		);
	},
}));

describe("BacktestDetailWorkflow", () => {
	it("maps trade entry/exit markers, priceZones, and fee breakdown into LinkedQuickChartWorkflow", () => {
		render(<BacktestDetailWorkflow routeSearch={{ tab: "trades" }} />);
		fireEvent.click(screen.getByRole("button", { name: "触发成交快图" }));

		expect(screen.getByTestId("quick-chart-mock")).toBeInTheDocument();
		expect(screen.getByTestId("backtest-trade-quick-chart-meta")).toHaveTextContent("+5995.00");
		expect(screen.getByTestId("backtest-trade-quick-chart-meta")).toHaveTextContent("5.00 / 0.00 / 1.50");
		expect(capturedTarget?.markers).toHaveLength(2);
		expect(capturedTarget?.priceZones).toHaveLength(1);

		fireEvent.click(screen.getByRole("button", { name: "关闭快图" }));
		expect(screen.queryByTestId("quick-chart-mock")).not.toBeInTheDocument();
	});
});
