import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { CashFlowDecomposition } from "../api/manual-accounts";
import { ManualCashFlowPanel } from "./manual-cash-flow-panel";

/**
 * 手算样例（票 771）：期初 100000；买入 100@10 费 5（净 -1005）、卖出 50@12
 * 费 3 税 2（净 +595）→ 交易净现金流 -410，已实现损益 595 - 502.50 = 92.50；
 * 存入 50000、取出 20000、独立费用 30、独立税费 12、利息 8.50、分红 500；
 * 证券转入/转出各 1 笔（现金 0），拆分 1 笔（不产生损益）。
 * 100000 + 50000 - 20000 - 30 - 12 + 8.50 + 500 - 410 = 130056.50。
 */
const decomposition: CashFlowDecomposition = {
	opening_cash: "100000.00",
	external_inflows: "50000.00",
	external_outflows: "-20000.00",
	fees: "-30.00",
	taxes: "-12.00",
	interest: "8.50",
	dividends: "500.00",
	trade_net_cash: "-410.00",
	security_transfer_count: 2,
	corporate_action_count: 1,
	derived_cash_total: "130056.50",
	snapshot_cash_total: "130056.50",
	reconciles: true,
};

function renderPanel(overrides: Partial<CashFlowDecomposition> = {}) {
	return render(
		<ManualCashFlowPanel
			decomposition={{ ...decomposition, ...overrides }}
			realizedPnl="92.50"
			unrealizedPnl="40.00"
		/>,
	);
}

describe("ManualCashFlowPanel", () => {
	it("renders every hand-computed cash bucket and ties out to the snapshot", () => {
		renderPanel();

		const section = screen.getByRole("region", { name: "资金构成与来源" });
		expect(section).toBeInTheDocument();
		expect(screen.getByText("期初现金")).toBeInTheDocument();
		expect(screen.getByText("100,000.00")).toBeInTheDocument();
		expect(screen.getByText("外部资金流入（存入）")).toBeInTheDocument();
		expect(screen.getByText("+50,000.00")).toBeInTheDocument();
		expect(screen.getByText("外部资金流出（取出）")).toBeInTheDocument();
		expect(screen.getByText("-20,000.00")).toBeInTheDocument();
		expect(screen.getByText("独立费用事件")).toBeInTheDocument();
		expect(screen.getByText("-30.00")).toBeInTheDocument();
		expect(screen.getByText("-12.00")).toBeInTheDocument();
		expect(screen.getByText("+8.50")).toBeInTheDocument();
		expect(screen.getByText("+500.00")).toBeInTheDocument();
		expect(screen.getByText("交易净现金流（买入-卖出）")).toBeInTheDocument();
		expect(screen.getByText("-410.00")).toBeInTheDocument();
		expect(screen.getByText("2 笔 · 现金影响 0")).toBeInTheDocument();
		expect(screen.getByText("1 笔 · 不产生交易损益")).toBeInTheDocument();
		expect(screen.getByText("推导期末现金（以上合计）")).toBeInTheDocument();
		expect(screen.getByText("账面现金（账本快照）")).toBeInTheDocument();
		// 推导期末现金与账面现金同值：对平的两个落点。
		expect(screen.getAllByText("130,056.50")).toHaveLength(2);
		expect(screen.getByText("现金构成对平")).toBeInTheDocument();
	});

	it("shows investment P&L separately and never counts the deposit as a return", () => {
		renderPanel();

		// 投资损益单列：已实现 92.50、未实现 40.00，与现金来源分开解释。
		expect(screen.getByText("投资损益（单列，不属于现金来源）")).toBeInTheDocument();
		expect(screen.getByText("已实现损益")).toBeInTheDocument();
		expect(screen.getByText("92.50")).toBeInTheDocument();
		expect(screen.getByText("40.00")).toBeInTheDocument();
		expect(
			screen.getByText(/入金与取出只改变现金来源，不计入投资损益/u),
		).toBeInTheDocument();
		// 入金 50,000 只出现在外部资金流入桶，绝不出现在投资损益里。
		expect(screen.queryByText("50,092.50")).toBeNull();
		expect(screen.queryByText("50,040.00")).toBeNull();
	});

	it("reports an honest mismatch badge when the decomposition does not tie out", () => {
		renderPanel({ derived_cash_total: "150056.50", reconciles: false });

		expect(screen.getByText("现金构成不一致")).toBeInTheDocument();
		expect(screen.getByText("150,056.50")).toBeInTheDocument();
	});
});
