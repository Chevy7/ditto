import { fetchPortfolioRiskOverview } from "../../api/risk";
import "@/test/setup-msw";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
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
		const more = screen.getByText(/组合明细.*因子健康/);
		const health = screen.getByText("激活因子健康（滚动 Rank IC）");
		expect(health).not.toBeVisible();
		fireEvent.click(more);
		expect(health).toBeVisible();
		expect(section).toBeVisible();
		fireEvent.click(more);
		expect(health).not.toBeVisible();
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

const receipt = {
	account_id: "manual-a",
	signal_date: "2026-06-05",
	basis_close_date: "2026-06-04",
	earliest_executable_date: "2026-06-05",
	side: "buy" as const,
	planned_shares: 700,
	plan_price: 60,
};
it("suspends the original comparison before its date, then reopens the same day at the snapshot phase", async () => {
	useQueryClockStore.getState().setLiveBoundary("2026-06-05", "POST_CLOSE");
	const plan = await upsertSignalPlan({ ...receipt, plan_id: "time-travel", instrument_id: 610001 });
	const view = render(
		<RiskPage
			initialPlanId={plan.plan_id}
			initialAccountId="manual-a"
			initialAsOfDate="2026-06-05"
			initialPhase="POST_CLOSE"
		/>,
		{ wrapper: createWrapper() },
	);
	try {
		await screen.findByTestId("risk-scenario-this-leg");
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-04", "POST_CLOSE"));
		expect(await screen.findByText(/估值时点超出当前历史快照/)).toBeVisible();
		expect(screen.queryByTestId("risk-scenario-this-leg")).toBeNull();
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-05", "PRE_OPEN"));
		await screen.findByTestId("risk-scenario-this-leg");
		expect(screen.getByTestId("risk-basis-revaluation-banner")).toHaveTextContent("盘前");
		expect(screen.getByTestId("risk-historical-readonly-badge")).toBeInTheDocument();
	} finally {
		view.unmount();
		useQueryClockStore.getState().returnToLive();
	}
});

it("requires explicit selection after a stale list, retries failed comparisons and switches to confirmed shares", async () => {
	const first = await upsertSignalPlan({ ...receipt, plan_id: "explicit-first", instrument_id: 620001 });
	const second = await upsertSignalPlan({ ...receipt, plan_id: "explicit-second", instrument_id: 620002 });
	await confirmSignalPlanLeg(second.plan_id, { shares: 300, price: 61, executed_at: "10:10:00" });
	server.use(
		http.get(
			"/api/v1/portfolio/signal-plans",
			() => HttpResponse.json({ data: { plans: [first], ledger_hash: "outdated" } }),
			{ once: true },
		),
		http.post(
			"/api/v1/portfolio/signals/batch-simulate",
			() => HttpResponse.json({ detail: "ledger changed" }, { status: 409 }),
			{ once: true },
		),
	);
	render(<RiskPage initialAsOfDate="2026-06-05" initialPhase="PRE_OPEN" initialAccountId="manual-a" />, {
		wrapper: createWrapper(),
	});
	const retry = await screen.findByRole("button", { name: "重新读取账户与计划" });
	expect(screen.queryByTestId("risk-same-origin-section")).toBeNull();
	fireEvent.click(retry);
	const choose = await screen.findByRole("button", { name: /#620001 · 买入/ });
	expect(screen.queryByTestId("risk-scenario-this-leg")).toBeNull();
	fireEvent.click(choose);
	const retryComparison = await screen.findByRole("button", { name: "重新核对" });
	expect(screen.queryByTestId("risk-scenario-this-leg")).toBeNull();
	fireEvent.click(retryComparison);
	await screen.findByTestId("risk-scenario-this-leg");
	fireEvent.click(screen.getByRole("button", { name: /#620002 ·/ }));
	await waitFor(() =>
		expect(screen.getByRole("button", { name: /#620002 ·/ })).toHaveAttribute("aria-pressed", "true"),
	);
	expect(await screen.findByTestId("risk-same-origin-section")).toHaveTextContent("待登记 300 股");
	expect(await screen.findByTestId("risk-scenario-this-leg")).toBeVisible();
});

it("hands off the exact selected plan and valuation instead of silently changing local focus", async () => {
	const plan = await upsertSignalPlan({ ...receipt, plan_id: "navigation", instrument_id: 630001 });
	const onSelectPlan = vi.fn();
	render(
		<RiskPage
			initialAccountId="manual-a"
			initialAsOfDate="2026-06-05"
			initialPhase="PRE_OPEN"
			initialGeneration={0}
			onSelectPlan={onSelectPlan}
		/>,
		{ wrapper: createWrapper() },
	);
	fireEvent.click(await screen.findByRole("button", { name: /#630001 · 买入/ }));
	expect(onSelectPlan).toHaveBeenCalledWith(expect.objectContaining({ plan_id: plan.plan_id }), {
		asOf: "2026-06-05",
		phase: "PRE_OPEN",
		generation: 0,
	});
	expect(screen.queryByTestId("risk-scenario-this-leg")).toBeNull();
});

it("rejects a successful overview with a different phase before it can supply cash", async () => {
	server.use(
		http.get("/api/v1/portfolio/risk/overview", () =>
			HttpResponse.json({
				data: {
					account_id: "manual-a",
					as_of_date: "2026-06-05",
					phase: "POST_CLOSE",
					lake_generation_id: 9,
					available_cash_cny: 123456,
				},
			}),
		),
	);
	await expect(
		fetchPortfolioRiskOverview({ accountId: "manual-a", asOfDate: "2026-06-05", phase: "PRE_OPEN", generation: 9 }),
	).rejects.toThrow("时相或行情代际不符");
});
