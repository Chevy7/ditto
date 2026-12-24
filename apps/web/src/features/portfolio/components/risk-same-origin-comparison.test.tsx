import "@/test/setup-msw";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";
import { bookSignalPlanLeg, confirmSignalPlanLeg, upsertSignalPlan } from "@/entities/account";
import { RiskPage } from "./risk-page";

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

describe("RiskPage Stage N3A — Same-Starting-Point Mutually Exclusive Comparison & Uncomputed Honesty", () => {
	it("renders same-starting-point mutually exclusive '本笔 vs 整笔（含本笔）' marked '含已登记' after booking + honest '未重算' badges", async () => {
		await upsertSignalPlan({
			plan_id: "plan-risk-700",
			account_id: "manual-a",
			signal_date: "2026-10-15",
			basis_close_date: "2026-10-14",
			earliest_executable_date: "2026-10-15",
			instrument_id: 1000001,
			side: "sell",
			planned_shares: 700,
			plan_price: 60.0,
			stop_price: 55.0,
		});
		// Book first leg of 400 shares -> remaining 300 shares; starting cash MUST be marked "含已登记"
		await confirmSignalPlanLeg("plan-risk-700", { shares: 400, price: 60.0, executed_at: "10:15:00" });
		await bookSignalPlanLeg("plan-risk-700", {
			actor: "trader",
			trade_date: "2026-10-15",
			settlement_date: "2026-10-15",
		});

		render(
			<RiskPage
				initialPlanId="plan-risk-700"
				initialAccountId="manual-a"
				initialDraftShares={200}
				initialDraftPrice={60.5}
			/>,
			{ wrapper: createWrapper() },
		);

		const section = await screen.findByTestId("risk-same-origin-section");
		// 7-view synced live progress label
		expect(section).toHaveTextContent("已登记 400 / 700 股 · 余 300 股");

		// Starting cash explicitly marked "含已登记" after booking
		await waitFor(() => {
			expect(screen.getByTestId("risk-starting-cash-basis")).toHaveTextContent("含已登记");
		});

		// Mutually exclusive same-origin comparison: "本笔" vs "整笔（含本笔）"
		const compare = screen.getByTestId("risk-mutually-exclusive-compare");
		expect(compare).toHaveTextContent(/互斥/);
		expect(screen.getByTestId("risk-scenario-this-leg")).toHaveTextContent(/本笔/);
		expect(screen.getByTestId("risk-scenario-whole-plan")).toHaveTextContent(/整笔.*含本笔/);

		// Honest "未重算" badges for VaR & stress test on custom unsaved draft
		const honesty = screen.getByTestId("risk-uncomputed-honesty-badges");
		expect(honesty).toHaveTextContent("VaR：未重算");
		expect(honesty).toHaveTextContent("压力测试：未重算");
	});
});
