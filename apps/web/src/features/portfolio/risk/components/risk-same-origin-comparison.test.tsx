import { fetchPortfolioRiskOverview } from "../../api/risk";
import "@/test/setup-msw";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import {
	bookSignalPlanLeg,
	confirmSignalPlanLeg,
	type SignalPlanDetailResponse,
	upsertSignalPlan,
} from "@/entities/account";
import { useQueryClockStore } from "@/entities/query-clock";
import { server } from "@/test/setup-msw";
import type { ManualAccountLedger } from "../../api/manual-accounts";
import { signalHref, signalSearch } from "../../signals/model/signal-receipt";
import { RiskPage } from "./risk-page";

function createWrapper(staleTime = 0) {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime } } });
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
		expect(screen.getByTestId("risk-focus")).toHaveTextContent("卖出 · 余 300 股");
		expect(screen.getByTestId("risk-focus")).not.toHaveTextContent("700 股");
		expect(screen.getByRole("button", { pressed: true, name: /卖出 · 余 300 股/ })).toBeVisible();
		expect(section).toHaveTextContent("原计划 700 股");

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
	const view = render(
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
	try {
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-05", "PRE_OPEN"));
		expect(await screen.findByRole("button", { name: "重试风险总览" })).toBeEnabled();
		expect(screen.queryByTestId("risk-scenario-this-leg")).toBeNull();
		expect(screen.getByTestId("risk-basis-revaluation-banner")).not.toHaveTextContent("原回执");
		expect(reads).toBe(1);
	} finally {
		view.unmount();
		useQueryClockStore.getState().reset();
	}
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
const journalHash = "account-ledger:sha256:189c7d3e5f284f55";

function historicalLedger(overrides: Partial<ManualAccountLedger["snapshot"]> = {}) {
	return http.get("/api/v1/portfolio/accounts/manual-a/ledger", ({ request }) => {
		const query = new URL(request.url).searchParams;
		if (query.get("ledger_view") !== "historical") return HttpResponse.error();
		const date = query.get("as_of_date");
		const as_of = query.get("phase") === "PRE_OPEN" ? (date === "2026-06-08" ? "2026-06-07" : "2026-06-04") : date;
		return HttpResponse.json({
			data: {
				snapshot: { account_id: "manual-a", account_kind: "manual", as_of, ledger_hash: journalHash, ...overrides },
			},
		});
	});
}

function planAt(plan: SignalPlanDetailResponse, updated_at = "2026-06-05T09:00:00+08:00") {
	return http.get("/api/v1/portfolio/signal-plans", ({ request }) => {
		if (new URL(request.url).searchParams.get("account_id") !== plan.account_id) return HttpResponse.error();
		return HttpResponse.json({
			data: {
				plans: [{ ...plan, created_at: "2026-06-05T08:45:00+08:00", updated_at }],
				ledger_hash: journalHash,
			},
		});
	});
}

const historicalSignal = {
	signalId: "risk-source-signal",
	signalDate: receipt.signal_date,
	accountId: receipt.account_id,
	planId: "risk-source-plan",
	version: 1,
	date: receipt.signal_date,
	phase: "POST_CLOSE" as const,
	generation: 10,
	historical: true,
};
function seedHistoricalPlan() {
	return upsertSignalPlan({
		...receipt,
		signal_id: historicalSignal.signalId,
		plan_id: historicalSignal.planId,
		instrument_id: 610005,
	});
}

const riskLink = {
	initialPlanId: historicalSignal.planId,
	initialAccountId: historicalSignal.accountId,
	initialSignalDate: historicalSignal.signalDate,
	initialAsOfDate: historicalSignal.date,
	initialPhase: historicalSignal.phase,
	initialGeneration: historicalSignal.generation,
	initialPlanVersion: historicalSignal.version,
	returnTo: signalHref(signalSearch(historicalSignal)),
};

it.each(["2026-06-08", "2026-06-05"])(
	"keeps a historical signal receipt isolated when the shell is live on %s",
	async (liveDate) => {
		useQueryClockStore.getState().setLiveBoundary(liveDate, "POST_CLOSE");
		const plan = await seedHistoricalPlan();
		const simulations: unknown[] = [];
		server.use(
			historicalLedger({ ledger_hash: "before-unrelated-cash-deposit" }),
			planAt(plan),
			http.post("/api/v1/portfolio/signals/batch-simulate", async ({ request }) => {
				simulations.push(await request.clone().json());
			}),
		);
		const view = render(<RiskPage {...riskLink} />, { wrapper: createWrapper(60_000) });
		try {
			await screen.findByText(/与该时点的历史账本不符/);
			expect(screen.getByTestId("risk-historical-readonly-badge")).toHaveTextContent("2026-06-05");
			expect(screen.queryByText(/¥248,000/)).toBeNull();
			expect(screen.queryByTestId("risk-scenario-this-leg")).toBeNull();
			expect(simulations).toHaveLength(0);
			expect(useQueryClockStore.getState().mode).toBe("live");
			fireEvent.click(screen.getByRole("button", { name: "按最新行情重估" }));
			await screen.findByTestId("risk-scenario-this-leg");
			expect(simulations).toMatchObject([
				{ as_of_date: liveDate, phase: "POST_CLOSE", focus_plan_id: historicalSignal.planId },
			]);
			fireEvent.click(screen.getByTestId("risk-restore-basis-btn"));
			await screen.findByText(/与该时点的历史账本不符/);
			expect(screen.queryByTestId("risk-scenario-this-leg")).toBeNull();
			expect(simulations).toHaveLength(1);
		} finally {
			view.unmount();
			useQueryClockStore.getState().reset();
		}
	},
);

it.each([
	["duplicate flag", `${riskLink.returnTo}&historical=1`],
	["malformed flag", riskLink.returnTo.replace("historical=1", "historical=false")],
	["phase conflict", signalHref(signalSearch({ ...historicalSignal, phase: "PRE_OPEN" }))],
	["date conflict", signalHref(signalSearch({ ...historicalSignal, date: "2026-06-08" }))],
	["generation conflict", signalHref(signalSearch({ ...historicalSignal, generation: 11 }))],
] as const)("rejects an inconsistent historical signal source before loading risk (%s)", (_, returnTo) => {
	const view = render(<RiskPage {...riskLink} returnTo={returnTo} />, { wrapper: createWrapper() });
	expect(screen.getByRole("alert")).toHaveTextContent("来源信号回执");
	expect(screen.queryByTestId("risk-revalue-latest-btn")).toBeNull();
	view.unmount();
});

it("holds the historical signal phase through a shell switch and detaches it for a new plan after revaluation", async () => {
	useQueryClockStore.getState().setLiveBoundary("2026-06-08", "POST_CLOSE");
	const plan = await seedHistoricalPlan();
	const next = await upsertSignalPlan({ ...receipt, plan_id: "next", instrument_id: 610006 });
	const onSelectPlan = vi.fn();
	const returnTo = signalHref(signalSearch({ ...historicalSignal, phase: "PRE_OPEN" }));
	server.use(historicalLedger(), planAt(plan, "2026-06-05T09:00:00.000001+08:00"));
	const view = render(
		<RiskPage {...riskLink} initialPhase="PRE_OPEN" returnTo={returnTo} onSelectPlan={onSelectPlan} />,
		{ wrapper: createWrapper() },
	);
	try {
		await screen.findByText(/无法核对该时点的历史计划版本/);
		server.use(planAt(plan));
		fireEvent.click(screen.getByRole("button", { name: "重新读取账户与计划" }));
		await screen.findByTestId("risk-scenario-this-leg");
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-05", "POST_CLOSE"));
		await screen.findByTestId("risk-scenario-this-leg");
		expect(screen.getByTestId("risk-basis-revaluation-banner")).toHaveTextContent("2026-06-05 · 盘前");
		expect(screen.getByTestId("risk-revalue-latest-btn")).not.toBeVisible();
		fireEvent.click(screen.getByRole("button", { name: /#610005 · 买入/ }));
		expect(onSelectPlan).toHaveBeenLastCalledWith(
			expect.objectContaining({ plan_id: plan.plan_id }),
			expect.objectContaining({ phase: "PRE_OPEN", returnTo }),
		);
		act(() => useQueryClockStore.getState().returnToLive());
		server.use(
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({ data: { plans: [plan, next], ledger_hash: journalHash } }),
			),
		);
		fireEvent.click(screen.getByRole("button", { name: "按最新行情重估" }));
		fireEvent.click(await screen.findByRole("button", { name: /#610006 · 买入/ }));
		expect(onSelectPlan).toHaveBeenLastCalledWith(
			expect.objectContaining({ plan_id: next.plan_id }),
			expect.objectContaining({ asOf: "2026-06-08", phase: "POST_CLOSE", returnTo: undefined }),
		);
	} finally {
		view.unmount();
		useQueryClockStore.getState().reset();
	}
});

it("withdraws the cached post-close risk evidence under an earlier shell boundary", async () => {
	useQueryClockStore.getState().setLiveBoundary("2026-06-05", "POST_CLOSE");
	const plan = await seedHistoricalPlan();
	server.use(historicalLedger(), planAt(plan));
	const view = render(<RiskPage {...riskLink} />, { wrapper: createWrapper(60_000) });
	try {
		await screen.findByTestId("risk-scenario-this-leg");
		expect(screen.getByTestId("risk-simulated-120d")).toBeVisible();
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-05", "PRE_OPEN"));
		expect(await screen.findByText(/估值时点超出当前历史快照/)).toBeVisible();
		expect(screen.queryByTestId("risk-scenario-this-leg")).toBeNull();
		expect(screen.queryByTestId("risk-simulated-120d")).toBeNull();
	} finally {
		view.unmount();
		useQueryClockStore.getState().reset();
	}
});

it("withholds a next-day quantity edit and its simulation until the historical cutoff allows it", async () => {
	const plan = await upsertSignalPlan({ ...receipt, plan_id: "late-edit", instrument_id: 610002, planned_shares: 900 });
	const simulations: unknown[] = [];
	server.use(
		historicalLedger(),
		planAt(plan, "2026-06-08T09:00:00.000001+08:00"),
		http.post("/api/v1/portfolio/signals/batch-simulate", async ({ request }) => {
			simulations.push(await request.clone().json());
		}),
	);
	useQueryClockStore.getState().setLiveBoundary("2026-06-08", "POST_CLOSE");
	useQueryClockStore.getState().enterHistorical("2026-06-05", "POST_CLOSE");
	const view = render(<RiskPage initialPlanId={plan.plan_id} initialAccountId="manual-a" />, {
		wrapper: createWrapper(),
	});
	try {
		await screen.findByText(/无法核对该时点的历史计划版本/);
		expect(screen.queryByTestId("risk-same-origin-section")).toBeNull();
		fireEvent.click(screen.getByTestId("risk-scenario-all-pending"));
		expect(screen.getByTestId("risk-pending-scope")).toHaveTextContent("待办清单尚未核实");
		expect(screen.getByTestId("risk-pending-scope")).not.toHaveTextContent("900 股");
		fireEvent.click(screen.getByTestId("risk-scenario-single"));
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-08", "PRE_OPEN"));
		await screen.findByText(/无法核对该时点的历史计划版本/);
		expect(screen.queryByTestId("risk-scenario-this-leg")).toBeNull();
		expect(simulations).toHaveLength(0);
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-08", "POST_CLOSE"));
		await screen.findByTestId("risk-scenario-this-leg");
		expect(screen.getByTestId("risk-same-origin-section")).toHaveTextContent("买入 900 股");
		expect(simulations).toMatchObject([
			{ account_id: "manual-a", as_of_date: "2026-06-08", phase: "POST_CLOSE", items: [{ planned_shares: 900 }] },
		]);
	} finally {
		view.unmount();
		useQueryClockStore.getState().reset();
	}
});

it.each([
	["late booking", { ledger_hash: "before-backfill" }],
	["wrong account", { account_id: "manual-b" }],
	["wrong ledger day", { as_of: "2026-06-05" }],
	["missing hash", { ledger_hash: "" }],
] as const)("requires the historical journal to agree with the risk and plan receipts (%s)", async (_, mismatch) => {
	const plan = await upsertSignalPlan({ ...receipt, plan_id: "late-ledger", instrument_id: 610003 });
	server.use(historicalLedger(mismatch), planAt(plan));
	useQueryClockStore.getState().setLiveBoundary("2026-06-05", "POST_CLOSE");
	useQueryClockStore.getState().enterHistorical("2026-06-05", "PRE_OPEN");
	const view = render(<RiskPage initialPlanId={plan.plan_id} initialAccountId="manual-a" />, {
		wrapper: createWrapper(),
	});
	try {
		const retry = await screen.findByRole("button", { name: "重试风险总览" });
		expect(screen.getByText(/与该时点的历史账本不符/)).toBeVisible();
		expect(screen.queryByText(/¥248,000/)).toBeNull();
		expect(screen.queryByTestId("risk-same-origin-section")).toBeNull();
		server.use(historicalLedger());
		fireEvent.click(retry);
		expect(await screen.findByTestId("risk-scenario-this-leg")).toBeVisible();
	} finally {
		view.unmount();
		useQueryClockStore.getState().reset();
	}
});

it("does not reuse a fresh live simulation when entering history at the same date, phase and version", async () => {
	useQueryClockStore.getState().setLiveBoundary("2026-06-05", "POST_CLOSE");
	const plan = await upsertSignalPlan({ ...receipt, plan_id: "same-clock", instrument_id: 610004 });
	server.use(historicalLedger(), planAt(plan));
	const view = render(<RiskPage initialPlanId={plan.plan_id} initialAccountId="manual-a" />, {
		wrapper: createWrapper(60_000),
	});
	try {
		await screen.findByTestId("risk-scenario-this-leg");
		server.use(
			http.post("/api/v1/portfolio/signals/batch-simulate", () =>
				HttpResponse.json({ detail: "ledger changed" }, { status: 409 }),
			),
		);
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-05", "POST_CLOSE"));
		await screen.findByRole("button", { name: "重新核对" });
		expect(screen.queryByTestId("risk-scenario-this-leg")).toBeNull();
	} finally {
		view.unmount();
		useQueryClockStore.getState().reset();
	}
});

it("suspends the original comparison before its date, then reopens the same day at the snapshot phase", async () => {
	useQueryClockStore.getState().setLiveBoundary("2026-06-05", "POST_CLOSE");
	const plan = await upsertSignalPlan({ ...receipt, plan_id: "time-travel", instrument_id: 610001 });
	server.use(historicalLedger(), planAt(plan));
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
	expect(screen.getByTestId("risk-focus")).toHaveTextContent("买入 · 待登记 300 股");
	expect(screen.getByTestId("risk-focus")).not.toHaveTextContent("700 股");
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
