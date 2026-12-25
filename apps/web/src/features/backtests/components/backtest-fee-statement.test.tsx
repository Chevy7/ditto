import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { mockBacktestReport } from "@/mocks/fixtures/backtest";
import { mapBacktestReport } from "../api/backtests";
import { BacktestDividends } from "./backtest-dividends";
import { BacktestFeeStatementView } from "./backtest-fee-statement";

it("distinguishes an absent legacy bill from an explicitly empty saved bill", () => {
	const { rerender } = render(
		<BacktestFeeStatementView statement={mapBacktestReport(mockBacktestReport).feeStatement} />,
	);
	expect(screen.getByText("本报告未保存逐笔费用账单。")).toBeInTheDocument();
	const report = mapBacktestReport({
		...mockBacktestReport,
		fee_statement: {
			currency: "CNY",
			policy: "已保存研究假设",
			rules_observed_at: "2026-11-09",
			source_ref: "docs/evidence/historical-fees-757.md",
			final_cash: null,
			fills: [],
		},
	});
	rerender(<BacktestFeeStatementView statement={report.feeStatement} />);
	expect(screen.getByText("本次运行没有实际成交。")).toBeInTheDocument();
	expect(screen.getByText(/期末现金：未记录/)).toBeInTheDocument();
});

it("renders saved fractional charges and rates without recalculating or rounding them to cents", () => {
	const report = mapBacktestReport({
		...mockBacktestReport,
		fee_statement: {
			currency: "CNY",
			policy: "研究佣金已剔除中登过户费",
			rules_observed_at: "2026-11-09",
			source_ref: "docs/evidence/historical-fees-757.md",
			final_cash: 8993.9745,
			fills: [
				{
					fill_id: "fill-1",
					order_id: "order-1",
					instrument_id: 1000001,
					symbol: "000001.SZ",
					trade_date: "2015-07-31",
					direction: "sell",
					quantity: 100,
					price: 10,
					commission: 5,
					stamp_duty: 1,
					transfer_fee: 0.0255,
					total_fee: 6.0255,
					schedule: {
						instrument_id: 1000001,
						as_of_date: "2014-01-01",
						commission_rate: 0.0003,
						min_commission: 5,
						stamp_duty_rate: 0.001,
						transfer_fee_rate: 0.0000255,
						transfer_fee_per_share: 0,
					},
				},
			],
		},
	});
	render(<BacktestFeeStatementView statement={report.feeStatement} />);
	expect(screen.getByText("0.0255")).toBeInTheDocument();
	expect(screen.getByText("6.0255")).toBeInTheDocument();
	expect(screen.getByText("2014-01-01 起")).toBeInTheDocument();
	expect(report.feeStatement?.fills[0]).toMatchObject({
		tradeDate: "2015-07-31",
		transferFee: 0.0255,
		totalFee: 6.0255,
	});
});

it("renders BacktestDividends with events, ETF conversions, entries, balances, and positions", () => {
	const { rerender } = render(<BacktestDividends statement={null} />);
	expect(screen.getByText("本报告没有已保存的分红与送转事件。")).toBeInTheDocument();

	rerender(
		<BacktestDividends
			statement={{
				currency: "CNY",
				policy: "个人股息红利差别化税率",
				events: [
					{
						eventId: "div-1",
						symbol: "600519.SH",
						assetClass: "stock",
						announcement: "2024-06-01",
						record: "2024-06-10",
						ex: "2024-06-11",
						pay: "2024-06-12",
						quantity: 100,
						grossPerShare: 20,
						shareRatio: 0.1,
						listing: "2024-06-13",
						taxableShareIncome: 1.0,
						shareTaxBasis: "面值",
						source: "sse",
					},
				],
				conversions: [
					{
						eventId: "conv-1",
						instrumentId: 2,
						symbol: "510300.SH",
						announcement: "2024-07-01",
						effective: "2024-07-05",
						ratio: 2,
						roundingNote: "向下取整",
						source: "sse",
					},
				],
				entries: [
					{
						eventId: "div-1",
						day: "2024-06-12",
						kind: "cash_payment",
						amount: 2000,
						quantity: 100,
						acquired: "2024-01-10",
					},
					{
						eventId: "conv-1",
						day: "2024-07-05",
						kind: "share_conversion",
						amount: 0,
						quantity: 200,
						acquired: "",
					},
				],
				balances: [
					{
						day: "2024-06-12",
						cash: 50000,
						available: 50000,
						receivable: 0,
						tax: 100,
						market: 150000,
						nav: 199900,
						positions: [
							{
								instrumentId: 1,
								symbol: "600519.SH",
								quantity: 110,
								availableQuantity: 100,
								lockedQuantity: 10,
								averageCost: 1363.636364,
								totalCost: 150000,
								marketValue: 150000,
							},
						],
					},
				],
			}}
		/>,
	);
	expect(screen.getByText(/分红与送转账本（2 个事件）/)).toBeInTheDocument();
	expect(screen.getByText("199,900")).toBeInTheDocument();
	expect(screen.getByRole("table", { name: "持仓每日份额与成本" })).toHaveTextContent("600519.SH");
});
