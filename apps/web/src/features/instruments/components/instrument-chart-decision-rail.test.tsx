import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import { InstrumentChartDecisionRail, type InstrumentChartDecisionRailProps } from "./instrument-chart-decision-rail";

it("sizes the same 5 yuan loss from the bound Manual, explicit Paper or independent equity", async () => {
	const query = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	server.use(
		http.get("/api/v1/portfolio/accounts", () =>
			HttpResponse.json({ data: { accounts: [{ account_id: "m", account_name: "手工甲" }] } }),
		),
		http.get("/api/v1/portfolio/accounts/m/ledger", () =>
			HttpResponse.json({
				data: {
					snapshot: {
						account_id: "m",
						account_kind: "manual",
						as_of: "2026-06-05",
						valuation_complete: true,
						total_value: "250000",
					},
				},
			}),
		),
		http.get("/api/v1/portfolio/paper/accounts", () =>
			HttpResponse.json({ data: { accounts: [{ account_id: "p", account_name: "纸面乙" }] } }),
		),
		http.get("/api/v1/portfolio/paper/accounts/p/ledger", () =>
			HttpResponse.json({
				data: {
					snapshot: {
						account_id: "p",
						account_kind: "paper",
						as_of: "2026-06-05",
						valuation_complete: true,
						total_value: "500000",
					},
				},
			}),
		),
	);
	const base: InstrumentChartDecisionRailProps = {
		numericInstrumentId: 688981,
		ticker: "688981.SH",
		name: "中芯国际",
		anchoredEndDate: "2026-06-05",
		clockMode: "live",
		hasRouter: false,
		activeObjectMode: "today_plan",
		dualContext: {
			instrument_id: 688981,
			name: "中芯国际",
			ticker: "688981.SH",
			asset_class: "stock",
			is_suspended: false,
			clock: { as_of_date: "2026-06-05", phase: "POST_CLOSE" },
			is_trading_day: true,
			next_trading_date: null,
			candidate_object: null,
			has_both_objects: false,
			today_plan_object: null,
		},
		activeTodayPlanProgress: null,
		activeTodayPlanMeta: { account_id: "m", plan_version: 2, plan_price: 50, stop_price: 45, side: "buy" },
		activeTodayPlanAccountId: "m",
		draftHref: "",
		observationNote: "",
		onObservationNoteChange: vi.fn(),
		onSaveObservation: vi.fn(),
		savingObservation: false,
		observationFeedback: null,
		observations: [],
		watchlistItems: [],
		activeMicroItem: undefined,
		liveMicroActive: false,
		trialEntry: 50,
		trialStop: 45,
		observationState: "06-05 盘后候选已确认",
		observationReady: true,
		quoteDigits: 2,
	};
	const rail = (changes: Partial<InstrumentChartDecisionRailProps> = {}) => (
		<QueryClientProvider client={query}>
			<InstrumentChartDecisionRail {...base} {...changes} />
		</QueryClientProvider>
	);
	const { rerender } = render(rail());
	expect(await screen.findByText("500 股")).toBeVisible();
	expect(screen.getByTestId("chart-trial-1r-card")).toHaveTextContent("手工甲");
	const owner = () => screen.getByTestId("chart-plan-owner");
	expect(owner()).toHaveTextContent("手工甲 · m · v2");
	rerender(rail({ clockMode: "historical" }));
	expect(owner()).toHaveTextContent("手工甲 · m · v2");
	rerender(
		rail({ activeTodayPlanMeta: { account_id: "m2", plan_version: 2, plan_price: 50, stop_price: 45, side: "buy" } }),
	);
	expect(owner()).toHaveTextContent("账户 m2 · v2");
	rerender(rail());
	fireEvent.click(screen.getByRole("button", { name: "假设本金" }));
	expect(await screen.findByText("2000 股")).toBeVisible();
	fireEvent.change(screen.getByTestId("chart-trial-capital-input"), { target: { value: "" } });
	expect(screen.getByText("待核对")).toBeVisible();
	fireEvent.click(screen.getByRole("button", { name: "Paper 账户" }));
	const select = await screen.findByLabelText("选取 Paper 账户权益");
	expect(screen.getByText("待核对")).toBeVisible();
	fireEvent.change(select, { target: { value: "p" } });
	expect(await screen.findByText("1000 股")).toBeVisible();
	expect(screen.getByTestId("chart-trial-1r-card")).toHaveTextContent("纸面乙");
	expect(owner()).toHaveTextContent("账户 m · v2");
	fireEvent.click(screen.getByRole("button", { name: "自动(实盘优先)" }));
	rerender(rail({ trialEntry: 95.64, trialStop: 83.125 }));
	expect(await screen.findByText("0 股")).toBeVisible();
	expect(screen.getByTestId("chart-trial-1r-card")).toHaveTextContent("95.64 / 83.125");
	rerender(rail({ activeTodayPlanAccountId: "removed" }));
	await waitFor(() => expect(screen.getByTestId("chart-trial-1r-card")).toHaveTextContent(/removed 已失效/));
	expect(screen.queryByText("500 股")).toBeNull();
});
