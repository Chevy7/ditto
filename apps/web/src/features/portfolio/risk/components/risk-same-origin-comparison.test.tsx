import "@/test/setup-msw";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";
import { bookSignalPlanLeg, confirmSignalPlanLeg, upsertSignalPlan } from "@/entities/account";
import { useQueryClockStore } from "@/entities/query-clock";
import { server } from "@/test/setup-msw";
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

it("restores the original three dates, plan and comparison after a new publication without replaying old prices on it", async () => {
	const id = "risk-freeze";
	useQueryClockStore.getState().setLiveBoundary("2026-12-24", "POST_CLOSE");
	const plan = await upsertSignalPlan({
		plan_id: id,
		account_id: "manual-a",
		signal_date: "2026-06-05",
		basis_close_date: "2026-06-04",
		earliest_executable_date: "2026-06-05",
		instrument_id: 688981,
		side: "buy",
		planned_shares: 200,
		plan_price: 95.64,
	});
	render(
		<RiskPage
			initialPlanId={id}
			initialAccountId="manual-a"
			initialSignalDate="2026-06-05"
			initialAsOfDate="2026-06-05"
			initialPhase="PRE_OPEN"
			initialGeneration={9}
			initialPlanVersion={plan.plan_version}
		/>,
		{ wrapper: createWrapper() },
	);
	const initial = (await screen.findByTestId("risk-scenario-this-leg")).textContent;
	expect(screen.getByTestId("risk-basis-revaluation-banner")).toHaveTextContent("行情代际 9");
	fireEvent.click(screen.getByTestId("risk-revalue-latest-btn"));
	await waitFor(() => expect(screen.getByTestId("risk-basis-revaluation-banner")).toHaveTextContent("行情代际 10"));
	await screen.findByTestId("risk-scenario-this-leg");
	let reads = 0;
	server.use(
		http.get("/api/v1/portfolio/risk/overview", () => {
			reads++;
			return HttpResponse.json({ detail: "generation retired" }, { status: 409 });
		}),
	);
	fireEvent.click(screen.getByTestId("risk-restore-basis-btn"));
	await waitFor(() => expect(screen.getByTestId("risk-basis-revaluation-banner")).toHaveTextContent("原回执"));
	expect(screen.getByTestId("risk-basis-revaluation-banner")).toHaveTextContent("行情代际 9");
	expect(screen.getByTestId("risk-scenario-this-leg").textContent).toBe(initial);
	expect(reads).toBe(0);
});
