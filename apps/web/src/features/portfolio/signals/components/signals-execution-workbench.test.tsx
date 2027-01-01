import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, onTestFinished, vi } from "vitest";
import {
	batchSimulateSignals,
	bookSignalPlanLeg,
	confirmSignalPlanLeg,
	signalPlanKeys,
	undoLastSignalPlanLeg,
	upsertSignalPlan,
	withdrawSignalPlanConfirm,
} from "@/entities/account";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { useSignalsBatchBasket } from "../hooks/use-signals-batch-basket";
import { useSignalsWorkbench } from "../hooks/use-signals-workbench";
import { readBasketReview, saveBasketReview } from "../model/basket-review";
import { buildPlanComparisonMatrix } from "../model/signals-view-model";
import { SignalBatchSimulationPanel } from "./signal-batch-simulation-panel";
import { SignalsPage } from "./signals-page";

function captureDrafts(requests: unknown[]) {
	return http.post("/api/v1/portfolio/order-draft-batches", async ({ request }) => {
		const input = await request.json();
		if (!input || typeof input !== "object") throw new Error("invalid order draft");
		requests.push(input);
		const time = "2026-12-15T01:00:00Z";
		return HttpResponse.json({ data: { ...input, created_at: time, updated_at: time } }, { status: 201 });
	});
}

function createWrapper(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

const EXIT_SIGNAL = {
	signal_id: "sig-exit-700",
	strategy_id: "strat-v3-1",
	strategy_name: "核心动量 v3",
	signal_date: "2026-10-15",
	intended_trade_date: "2026-10-15",
	instrument_id: 1000001,
	ticker: "600519.SH",
	name: "贵州茅台",
	industry: "食品饮料",
	direction: "sell" as const,
	rank: 35,
	score: 0.21,
	target_weight: 0,
	paper_current_weight: 0.15,
	manual_current_weight: 0.15,
	weight_delta_vs_manual: -0.15,
	reference_price: 60.0,
	is_suspended: false,
	is_one_word_limit: false,
	has_recent_unlock_30d: false,
	is_vetoed: false,
	veto_reason_code: null,
};

const BUY_SMIC_SIGNAL = {
	signal_id: "sig-buy-smic",
	price_increment: 0.01,
	asset_class: "stock",
	manual_industry_weight: 0.314896,
	strategy_id: "strat-v3-1",
	strategy_name: "核心动量 v3",
	signal_date: "2026-10-15",
	intended_trade_date: "2026-10-15",
	instrument_id: 1000002,
	ticker: "688981.SH",
	name: "中芯国际",
	industry: "电子",
	direction: "buy" as const,
	rank: 4,
	score: 0.94,
	target_weight: 0.2,
	paper_current_weight: 0,
	manual_current_weight: 0,
	weight_delta_vs_manual: 0.2,
	reference_price: 95.64,
	is_suspended: false,
	is_one_word_limit: false,
	has_recent_unlock_30d: false,
	is_vetoed: false,
	veto_reason_code: null,
};

afterEach(() => {
	server.resetHandlers();
	useQueryClockStore.getState().returnToLive();
});

describe("Reopening a dated signal", () => {
	const origin = {
		signalId: BUY_SMIC_SIGNAL.signal_id,
		signalDate: BUY_SMIC_SIGNAL.signal_date,
		accountId: "manual-a",
		strategy: BUY_SMIC_SIGNAL.strategy_id,
	};
	const today = (signals: readonly (typeof EXIT_SIGNAL | typeof BUY_SMIC_SIGNAL)[]) =>
		http.get("/api/v1/portfolio/signals/today", () =>
			HttpResponse.json({
				data: {
					signal_date: origin.signalDate,
					active_strategy_count: 1,
					veto_count: 0,
					lake_generation_id: 18,
					signals,
				},
			}),
		);

	it.each([
		["zero", "2026-10-15", "0.00", "CNY", "manual-a"],
		["future", "2026-10-16", "253038.00", "CNY", "manual-a"],
		["wrong account", "2026-10-15", "253038.00", "CNY", "manual-b"],
		["missing", "2026-10-15", "", "CNY", "manual-a"],
		["sub-cent", "2026-10-15", "253038.001", "CNY", "manual-a"],
		["wrong currency", "2026-10-15", "253038.00", "USD", "manual-a"],
	])(
		"keeps the pending buy independent of unavailable or foreign cash (%s)",
		async (example, as_of, available, currency, account_id) => {
			useQueryClockStore.getState().setLiveBoundary("2026-10-16", "PRE_OPEN");
			onTestFinished(() => useQueryClockStore.getState().reset());
			const plan = await upsertSignalPlan({
				plan_id: "charge-precision",
				signal_id: origin.signalId,
				account_id: origin.accountId,
				signal_date: origin.signalDate,
				basis_close_date: "2026-10-14",
				earliest_executable_date: origin.signalDate,
				instrument_id: BUY_SMIC_SIGNAL.instrument_id,
				side: "buy",
				planned_shares: 200,
				plan_price: 1,
			});
			await confirmSignalPlanLeg(plan.plan_id, { shares: 1, price: "1.00495", executed_at: "10:10:00" });
			server.use(
				today([BUY_SMIC_SIGNAL]),
				http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
					HttpResponse.json({
						data: {
							snapshot: {
								account_id,
								account_kind: "manual",
								as_of,
								currency,
								ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
								cash: { available },
								valuation_complete: false,
								positions: [],
							},
							events: [],
						},
					}),
				),
			);
			render(<SignalsPage receipt={origin} />, { wrapper: createWrapper() });
			const action = await screen.findByTestId("plan-book-leg-btn");
			await waitFor(() => expect(action).toHaveAccessibleDescription(/本笔净额 −¥1.01/));
			if (example === "zero") {
				expect(action).toHaveAccessibleDescription(/账本日 2026-10-15.*账本可用 ¥0.00.*本笔缺口 ¥1.01/);
			} else {
				expect(action).toHaveAccessibleDescription(/账本可用现金待核/);
				expect(action).not.toHaveAccessibleDescription(/若登记后|253,038/);
			}
		},
	);

	it.each(["direct", "plan", "tiny", "missing-price", "opposite", "replacement", "removed", "created"] as const)(
		"binds veto evidence to the original trade and plan (%s)",
		async (example) => {
			const signal = {
				...EXIT_SIGNAL,
				manual_current_weight: example === "tiny" ? 0.00003 : 0.15,
				weight_delta_vs_manual: example === "tiny" ? -0.00003 : example === "opposite" ? 0.15 : -0.15,
				reference_price: example === "missing-price" ? 0 : 60,
			};
			const first = await upsertSignalPlan({
				plan_id: "veto-original",
				signal_id: signal.signal_id,
				account_id: origin.accountId,
				signal_date: origin.signalDate,
				basis_close_date: "2026-10-14",
				earliest_executable_date: origin.signalDate,
				instrument_id: signal.instrument_id,
				side: "sell",
				planned_shares: 200,
				plan_price: 95.64,
			});

			let plans = ["plan", "replacement", "removed"].includes(example) ? [first] : [];
			const sent: unknown[] = [];
			const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
			server.use(
				today([signal]),
				http.get("/api/v1/portfolio/signal-plans", () =>
					HttpResponse.json({ data: { plans, ledger_hash: "account-ledger:sha256:189c7d3e5f284f55" } }),
				),
				http.post(/[/]portfolio[/](signals|signal-plans[/][^/]+)[/]veto$/, async ({ request }) => {
					sent.push(await request.json());
					return HttpResponse.json({ detail: "拒绝写入" }, { status: 409 });
				}),
			);
			render(<SignalsPage receipt={{ ...origin, signalId: signal.signal_id }} />, { wrapper: createWrapper(client) });
			const open = await screen.findByTestId("signal-veto-btn-sig-exit-700");
			await waitFor(() => expect(open).toBeEnabled());
			fireEvent.click(open);
			const submit = await screen.findByTestId("signal-veto-submit");

			if (["replacement", "removed", "created"].includes(example)) {
				plans = example === "removed" ? [] : [{ ...first, plan_id: "new-plan" }];
				await act(async () => {
					await client.refetchQueries({ type: "active" });
				});
			}
			await waitFor(() => expect(submit).toBeEnabled());
			fireEvent.click(submit);
			if (["plan", "direct", "tiny"].includes(example)) {
				await waitFor(() => expect(sent).toHaveLength(1));
				expect(sent[0]).toMatchObject({ signal_weight: example === "tiny" ? 0.00003 : 0.15 });
			} else {
				await screen.findByText(/否决.*(变化|价格|权重|方向|失败)/);
				expect(sent).toEqual([]);
			}
		},
	);
	it("opens the saved 700-share sell for verification even with incomplete valuation", async () => {
		const signal = { ...EXIT_SIGNAL, reference_price: 106.9 };
		await upsertSignalPlan({
			plan_id: "original-sell",
			account_id: origin.accountId,
			signal_id: signal.signal_id,
			signal_date: signal.signal_date,
			basis_close_date: "2026-10-14",
			earliest_executable_date: signal.signal_date,
			instrument_id: signal.instrument_id,
			side: "sell",
			planned_shares: 700,
			plan_price: 106.9,
			stop_price: 106.89,
		});
		server.use(today([BUY_SMIC_SIGNAL, signal]));
		serveFillLedger("original-sell", signal, [], false);
		render(<SignalsPage initialViewMode="browse" receipt={origin} />, { wrapper: createWrapper() });
		const action = await screen.findByTestId("signal-fill-btn-sig-exit-700");
		await waitFor(() => expect(action).toBeEnabled());
		fireEvent.click(action);
		expect(screen.queryByTestId("signal-manual-fill-panel")).toBeNull();
		const panel = await screen.findByTestId("signal-plan-execution-panel");
		expect(within(panel).getByLabelText("本笔成交股数")).toHaveValue(700);
		expect(within(panel).getByLabelText("本笔成交价")).toHaveValue(106.9);
		expect(panel).toHaveTextContent("理论止损 ¥106.89 · 目标 未设");
		fireEvent.click(within(panel).getByRole("button", { name: "1R 试算" }));
		expect(screen.getByText(/独立买入试算，不改变原计划/)).toBeVisible();
		expect(screen.queryByText(/带入实盘录单/)).toBeNull();
	});

	it("retires an unplanned manual draft when a matching plan arrives on refresh", async () => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		server.use(today([BUY_SMIC_SIGNAL]));
		render(<SignalsPage receipt={origin} />, { wrapper: createWrapper(client) });
		const action = await screen.findByTestId("signal-fill-btn-sig-buy-smic");
		await waitFor(() => expect(action).toBeEnabled());
		fireEvent.click(action);
		expect(screen.getByTestId("signal-fill-submit")).toBeEnabled();
		await upsertSignalPlan({
			plan_id: "new-buy",
			account_id: origin.accountId,
			signal_id: origin.signalId,
			signal_date: origin.signalDate,
			basis_close_date: "2026-10-14",
			earliest_executable_date: origin.signalDate,
			instrument_id: BUY_SMIC_SIGNAL.instrument_id,
			side: "buy",
			planned_shares: 200,
			plan_price: 95.64,
		});
		await act(() => client.refetchQueries({ type: "active" }));
		await waitFor(() => expect(action).toHaveTextContent("核对原计划"));
		expect(screen.queryByTestId("signal-fill-submit")).toBeNull();
		expect(screen.getByTestId("signals-feedback")).toHaveTextContent("已关闭独立录单");
		fireEvent.click(action);
		expect(screen.queryByTestId("signal-manual-fill-panel")).toBeNull();
		expect(screen.getByTestId("signal-plan-execution-panel")).toHaveTextContent("理论止损 未设 · 目标 未设");
		expect(screen.queryByText(/带入实盘录单/)).toBeNull();
	});

	it("retires the browse draft when the original signal leaves the package as its plan arrives", async () => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		server.use(today([BUY_SMIC_SIGNAL, EXIT_SIGNAL]));
		render(<SignalsPage initialViewMode="browse" receipt={origin} />, { wrapper: createWrapper(client) });
		const open = await screen.findByTestId("signal-fill-btn-sig-buy-smic");
		await waitFor(() => expect(open).toBeEnabled());
		fireEvent.click(open);
		expect(screen.getByTestId("signal-fill-submit")).toBeEnabled();
		await upsertSignalPlan({
			plan_id: "removed-buy",
			account_id: origin.accountId,
			signal_id: origin.signalId,
			signal_date: origin.signalDate,
			basis_close_date: "2026-10-14",
			earliest_executable_date: origin.signalDate,
			instrument_id: BUY_SMIC_SIGNAL.instrument_id,
			side: "buy",
			planned_shares: 200,
			plan_price: 95.64,
		});
		server.use(today([EXIT_SIGNAL]));
		await act(() => client.refetchQueries({ type: "active" }));
		await waitFor(() => expect(screen.getByTestId("signals-feedback")).toHaveTextContent("已关闭独立录单"));
		expect(screen.queryByTestId("signal-fill-btn-sig-buy-smic")).toBeNull();
		expect(screen.queryByTestId("signal-fill-submit")).toBeNull();
	});

	async function openBrowseDraft() {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const writes = vi.fn();
		server.use(
			today([BUY_SMIC_SIGNAL]),
			http.post("/api/v1/portfolio/accounts/manual-a/events", () => {
				writes();
				return HttpResponse.json({ detail: "unexpected ledger event" }, { status: 409 });
			}),
		);
		const { result } = renderHook(() => useSignalsWorkbench("browse", undefined, origin), {
			wrapper: createWrapper(client),
		});
		await waitFor(() => expect(result.current.factsPending).toBe(false));
		const row = result.current.selectedSignal;
		if (!row) throw new Error("missing initial signal");
		act(() => result.current.openFillDraftFromRow(row));
		const draft = result.current.fillDraft;
		if (!draft) throw new Error("missing initial draft");
		return { result, draft, writes, refresh: () => act(() => client.refetchQueries({ type: "active" })) };
	}

	it.each([
		["instrument", [{ ...BUY_SMIC_SIGNAL, instrument_id: EXIT_SIGNAL.instrument_id }]],
		["date", [{ ...BUY_SMIC_SIGNAL, signal_date: "2026-10-14" }]],
		["strategy", [{ ...BUY_SMIC_SIGNAL, strategy_id: "another-strategy" }]],
		["direction", [{ ...BUY_SMIC_SIGNAL, direction: "sell" }]],
		["duplicate", [BUY_SMIC_SIGNAL, { ...BUY_SMIC_SIGNAL, strategy_id: "another-strategy" }]],
	] as const)("blocks reopening and submitting a stale draft after a signal ID collision (%s)", async (_, rows) => {
		const { result, draft, writes, refresh } = await openBrowseDraft();
		server.use(today(rows));
		await refresh();
		await waitFor(() => expect(result.current.fillDraft).toBeNull());
		act(() => result.current.openFillDraftFromRow(draft.row));
		expect(result.current.fillDraft).toBeNull();
		await act(async () => {
			await expect(result.current.recordFillMutation.mutateAsync(draft)).rejects.toThrow();
		});
		expect(writes).not.toHaveBeenCalled();
	});

	it("keeps the draft read-only across a failed plan lookup and rechecks the full package on retry", async () => {
		const { result, draft, writes, refresh } = await openBrowseDraft();
		server.use(
			today([]),
			http.get("/api/v1/portfolio/signal-plans", () => HttpResponse.error(), { once: true }),
		);
		await refresh();
		await waitFor(() => expect(result.current.factsError).toBeTruthy());
		expect(result.current.fillDraft).toEqual(draft);
		await act(async () => {
			await expect(result.current.recordFillMutation.mutateAsync(draft)).rejects.toThrow();
		});
		expect(writes).not.toHaveBeenCalled();
		act(() => result.current.setStrategyFilter("other-strategy"));
		server.use(today([BUY_SMIC_SIGNAL]));
		await refresh();
		await waitFor(() => expect([result.current.factsError, result.current.factsPending]).toEqual([null, false]));
		expect(result.current.signals).toHaveLength(0);
		expect(result.current.fillDraft).toEqual(draft);
	});

	it("finds the original partially booked sell from the empty live queue without guessing its date or account", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-16", "POST_CLOSE");
		const signal = EXIT_SIGNAL;
		const plan = await upsertSignalPlan({
			plan_id: "prior-sell",
			account_id: "manual-b",
			signal_id: signal.signal_id,
			signal_date: signal.signal_date,
			basis_close_date: "2026-10-14",
			earliest_executable_date: signal.signal_date,
			instrument_id: signal.instrument_id,
			side: "sell",
			planned_shares: 700,
			plan_price: 60,
		});
		await confirmSignalPlanLeg(plan.plan_id, { shares: 300, price: 60, executed_at: "10:15:00" });
		const booked = await bookSignalPlanLeg(plan.plan_id);
		server.use(
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: ["manual-a", "manual-b"].map((id) => ({
							account_id: id,
							account_name: id === "manual-a" ? "甲账户" : "乙账户",
							kind: "manual",
						})),
					},
				}),
			),
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: { signal_date: "2026-10-16", signals: [], active_strategy_count: 1, has_package: false },
				}),
			),
			http.get("/api/v1/portfolio/signal-plans", ({ request }) =>
				HttpResponse.json({
					data: {
						plans: new URL(request.url).searchParams.has("account_id")
							? []
							: [
									booked.plan,
									{
										...booked.plan,
										plan_id: "stopped",
										progress: {
											...booked.plan.progress,
											actionable_remaining_shares: 0,
											stopped_remaining_shares: 400,
										},
									},
									{
										...booked.plan,
										plan_id: "pending",
										progress: {
											...booked.plan.progress,
											remaining_shares: 0,
											actionable_remaining_shares: 0,
											confirmed_pending_shares: 400,
										},
									},
								],
						ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
					},
				}),
			),
		);
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(<SignalsPage />, { wrapper: createWrapper(client) });
		const link = await screen.findByRole("link", { name: /乙账户.*2026-10-15.*卖出.*已登记 300.*余 400 股/ });
		expect(screen.getByRole("region", { name: "跨日计划" })).toHaveTextContent("2 笔");
		expect(screen.getByRole("link", { name: /待登记 400 股/ })).toHaveAttribute(
			"href",
			expect.stringContaining("plan_id=pending"),
		);
		expect(link).toHaveAttribute("href", expect.stringContaining("account_id=manual-b"));
		expect(link).toHaveAttribute("href", expect.stringContaining("plan_id=prior-sell"));
		expect(link).toHaveAttribute("href", expect.stringContaining(`plan_version=${booked.plan.plan_version}`));
		const online = onlineManager.isOnline();
		try {
			onlineManager.setOnline(false);
			await act(() => client.invalidateQueries());
			await screen.findByText(/跨日计划核对已暂停/);
			expect(screen.queryByRole("link", { name: /乙账户.*已登记/ })).toBeNull();
		} finally {
			onlineManager.setOnline(online);
		}
		act(() => useQueryClockStore.getState().enterHistorical("2026-10-15", "PRE_OPEN"));
		expect(screen.queryByRole("link", { name: /乙账户.*已登记/ })).toBeNull();
	});

	it("never assigns one unlabelled plan to two strategies after filtering", async () => {
		await upsertSignalPlan({
			plan_id: "lone-legacy",
			account_id: origin.accountId,
			signal_date: origin.signalDate,
			basis_close_date: "2026-10-14",
			earliest_executable_date: origin.signalDate,
			instrument_id: BUY_SMIC_SIGNAL.instrument_id,
			side: "buy",
			planned_shares: 200,
			plan_price: 95.64,
			stop_price: 83,
			status: "pending",
		});
		server.use(today([BUY_SMIC_SIGNAL, { ...BUY_SMIC_SIGNAL, strategy_id: "other", signal_id: "other-row" }]));
		render(<SignalsPage receipt={{ ...origin, planId: "lone-legacy", version: 1 }} />, { wrapper: createWrapper() });
		expect(await screen.findByTestId("signal-receipt-changed")).toHaveTextContent("归属");
		expect(screen.queryByTestId("signal-plan-execution-panel")).toBeNull();
	});

	it.each(["auction", "netted"] as const)("can clear a restored %s filter after all matches disappear", async (key) => {
		server.use(today([BUY_SMIC_SIGNAL]));
		render(<SignalsPage receipt={{ ...origin, [key]: true, strategy: undefined }} />, { wrapper: createWrapper() });
		await screen.findByTestId("signal-receipt-changed");
		fireEvent.click(
			screen.getByTestId(key === "auction" ? "signals-auction-anomaly-filter" : "signals-netted-only-toggle"),
		);
		expect(await screen.findByTestId("signal-plan-execution-panel")).toHaveTextContent("688981");
	});
	it.each(["2026-10-15", "2026-10-16"])("rejects a receipt beyond an active history boundary %s", async (date) => {
		const reads: string[] = [];
		useQueryClockStore.getState().enterHistorical("2026-10-15", "PRE_OPEN");
		server.use(
			http.get("/api/v1/portfolio/signals/today", ({ request }) => {
				reads.push(request.url);
			}),
		);
		render(<SignalsPage receipt={{ ...origin, date, phase: "POST_CLOSE", historical: true }} />, {
			wrapper: createWrapper(),
		});
		expect(await screen.findByRole("alert")).toHaveTextContent("超出当前历史时点");
		expect(screen.queryByTestId("signal-plan-execution-panel")).toBeNull();
		expect(reads).toEqual([]);
	});
	it.each(["next live day", "historical receipt"])("isolates pending booking charges on the %s", async (change) => {
		const day = "2026-10-16";
		useQueryClockStore.getState().setLiveBoundary(day, "POST_CLOSE");
		const plan = await upsertSignalPlan({
			plan_id: "prior-pending",
			account_id: origin.accountId,
			signal_id: origin.signalId,
			signal_date: origin.signalDate,
			basis_close_date: "2026-10-14",
			earliest_executable_date: origin.signalDate,
			instrument_id: BUY_SMIC_SIGNAL.instrument_id,
			side: "buy",
			planned_shares: 200,
			plan_price: 95.64,
		});
		const pending = await confirmSignalPlanLeg(plan.plan_id, { shares: 100, price: 94, executed_at: "10:15:00" });
		server.use(
			today([BUY_SMIC_SIGNAL]),
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({
					data: { plans: [{ ...pending, plan_version: 2 }], ledger_hash: "account-ledger:sha256:189c7d3e5f284f55" },
				}),
			),
		);
		const receipt = { ...origin, planId: plan.plan_id, version: 2 };
		const first = render(<SignalsPage receipt={receipt} />, { wrapper: createWrapper() });
		fireEvent.change(await screen.findByLabelText("本笔费用（元）"), { target: { value: "5.00" } });
		fireEvent.change(screen.getByLabelText("本笔税额（元）"), { target: { value: "6.01" } });
		fireEvent.change(screen.getByTestId("plan-executed-at-input"), { target: { value: "10:41:00" } });
		first.unmount();

		if (change === "next live day") useQueryClockStore.getState().setLiveBoundary("2026-10-19", "POST_CLOSE");
		const reopened = render(
			<SignalsPage
				receipt={
					change === "next live day" ? receipt : { ...receipt, date: day, phase: "POST_CLOSE", historical: true }
				}
			/>,
			{ wrapper: createWrapper() },
		);
		expect(await screen.findByLabelText("本笔费用（元）")).toHaveValue("");
		expect(screen.getByLabelText("本笔税额（元）")).toHaveValue("");
		expect(screen.getByTestId("plan-executed-at-input")).toHaveValue("10:15:00");
		expect(screen.getByText(/计划版本或业务时点已变/)).toBeVisible();
		expect(screen.getByTestId("plan-book-leg-btn")).toBeDisabled();
		reopened.unmount();

		useQueryClockStore.getState().setLiveBoundary(day, "POST_CLOSE");
		render(<SignalsPage receipt={receipt} />, { wrapper: createWrapper() });
		expect(await screen.findByLabelText("本笔费用（元）")).toHaveValue("5.00");
		expect(screen.getByLabelText("本笔税额（元）")).toHaveValue("6.01");
		expect(screen.getByTestId("plan-executed-at-input")).toHaveValue("10:41:00");
	});
	it.each(["reopen", "replace", "remove", "withdraw"])(
		"isolates an old draft after another plan takes the same signal and version (%s)",
		async (scenario) => {
			const first = await upsertSignalPlan({
				plan_id: `deleted-plan-${scenario}`,
				signal_id: origin.signalId,
				account_id: origin.accountId,
				signal_date: origin.signalDate,
				basis_close_date: "2026-10-14",
				earliest_executable_date: origin.signalDate,
				instrument_id: BUY_SMIC_SIGNAL.instrument_id,
				side: "buy",
				planned_shares: 200,
				plan_price: 95.64,
			});
			let current: typeof first | null = first;
			server.use(
				today([BUY_SMIC_SIGNAL]),
				http.get("/api/v1/portfolio/signal-plans", () =>
					HttpResponse.json({
						data: { plans: current ? [current] : [], ledger_hash: "account-ledger:sha256:189c7d3e5f284f55" },
					}),
				),
			);
			if (scenario === "withdraw") {
				const confirmed = await confirmSignalPlanLeg(first.plan_id, {
					shares: 100,
					price: 94,
					executed_at: "14:56:30",
				});
				current = confirmed;
				const cleared = await withdrawSignalPlanConfirm(first.plan_id, {
					account_id: origin.accountId,
					expected_plan_version: confirmed.plan_version,
				});
				server.use(
					http.post("/api/v1/portfolio/signal-plans/:id/withdraw-confirm", () => {
						current = { ...cleared.plan, plan_id: "replacement-with-same-version" };
						return HttpResponse.json({ data: cleared });
					}),
				);
			}
			const page = <SignalsPage receipt={origin} />;
			const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
			const before = render(page, { wrapper: createWrapper(client) });
			const time = await screen.findByTestId("plan-executed-at-input");
			const input = screen.getByTestId("plan-draft-shares-input");
			if (scenario === "withdraw") {
				await userEvent.click(await screen.findByTestId("plan-withdraw-confirm-btn"));
				await waitFor(() => expect(screen.queryByTestId("plan-withdraw-confirm-btn")).toBeNull());
			} else {
				await waitFor(() => expect(input).toHaveValue(200));
				fireEvent.change(input, { target: { value: "113" } });
				fireEvent.change(time, { target: { value: "14:56:30" } });
				expect(input).toHaveValue(113);
				expect(time).toHaveValue("14:56:30");
				current = scenario === "remove" ? null : { ...first, plan_id: "new-plan" };
				if (scenario === "reopen") {
					before.unmount();
					render(page, { wrapper: createWrapper() });
				} else {
					await act(() => client.invalidateQueries());
				}
			}
			// A refetch can finish before React updates the already-visible input.
			await waitFor(() => {
				const updatedTime = screen.getByTestId("plan-executed-at-input");
				expect(updatedTime).toBeVisible();
				if (scenario !== "reopen") expect(updatedTime).toBe(time);
				expect(updatedTime).toHaveValue("10:15:00");
				if (scenario !== "remove") expect(screen.getByTestId("plan-draft-shares-input")).toHaveValue(200);
				if (scenario === "reopen")
					expect(screen.getByTestId("signal-plan-draft-warning")).toHaveTextContent(/2026-10-15.*v1.*未自动套用/);
			});
		},
	);
	it.each(["account", "day"])("isolates risk and fees on %s switch", async (axis) => {
		server.use(
			today([BUY_SMIC_SIGNAL]),
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: ["manual-a", "manual-b"].map((id) => ({ account_id: id, account_name: id, kind: "manual" })),
					},
				}),
			),
		);
		const { result } = renderHook(() => useSignalsWorkbench("batch", undefined, origin), { wrapper: createWrapper() });
		await waitFor(() => expect(result.current.factsPending).toBe(false));
		act(() => {
			result.current.setRiskPctStr("2");
			result.current.setFeePercent("0");
			result.current.toggleBatchSelection(origin.signalId);
		});
		expect(result.current.riskPctStr).toBe("2");
		expect(result.current.feePercent).toBe("0");
		act(() =>
			axis === "account" ? result.current.setManualAccountId("manual-b") : result.current.setSignalDate("2026-10-16"),
		);
		expect(result.current.batchSelectedIds).toEqual([]);
		act(() => result.current.toggleBatchSelection(origin.signalId));
		expect([result.current.riskPctStr, result.current.feePercent]).toEqual(["1", "0.03"]);
	});
	it.each([false, true])(
		"retains unplanned sizing inputs when reopening a basket from a chart (hypothetical %s)",
		async (hypothetical) => {
			server.use(today([BUY_SMIC_SIGNAL]));
			const first = renderHook(() => useSignalsWorkbench("batch", undefined, origin), { wrapper: createWrapper() });
			await waitFor(() => expect(first.result.current.factsPending).toBe(false));
			act(() => {
				if (hypothetical) first.result.current.setCapitalOverride({ accountId: origin.accountId, value: "500000" });
				first.result.current.setRiskPctStr("2");
				first.result.current.setFeePercent("0");
				first.result.current.updateActivePlanField("entry", "80");
				first.result.current.updateActivePlanField("stop", "75");
				first.result.current.toggleBatchSelection(origin.signalId);
			});
			const snapshot = first.result.current;
			expect(snapshot.selectedBatchItems[0]).toMatchObject({ plan_price: 80, stop_price: 75 });
			const back = { ...origin, selectedIds: snapshot.batchSelectedIds, reviewKey: snapshot.reviewKey };
			snapshot.saveReview(back);
			first.unmount();
			const { result } = renderHook(() => useSignalsWorkbench("batch", undefined, back), { wrapper: createWrapper() });
			await waitFor(() => expect(result.current.factsPending).toBe(false));
			expect(result.current.reviewError).toBeNull();
			expect(result.current.selectedBatchItems).toEqual(snapshot.selectedBatchItems);
			expect(result.current.riskPctStr).toBe("2");
			expect(result.current.hypothetical).toBe(hypothetical);
			expect(result.current.effectiveCapitalNum).toBe(snapshot.effectiveCapitalNum);
			expect(result.current.feePercent).toBe("0");
		},
	);
	it.each(["replaced", "replaced at same size", "removed", "resized", "replaced during selection"])(
		"blocks a freshly checked plan when it is %s under the same signal",
		async (change) => {
			const original = await createBasketPlan("manual-a", 700);
			const size = change === "replaced at same size" ? 700 : 500;
			const replacement = {
				...original,
				plan_id: change.startsWith("replaced") ? "replacement" : original.plan_id,
				plan_version: change === "resized" ? original.plan_version + 1 : original.plan_version,
				planned_shares: size,
				progress: {
					...original.progress,
					planned_shares: size,
					remaining_shares: size,
					actionable_remaining_shares: size,
				},
			};
			let current: typeof original | null = original;
			let checks = 0;
			const delayed = change === "replaced during selection";
			let release: () => void = () => {};
			const refresh = new Promise<void>((resolve) => {
				release = resolve;
			});
			server.use(
				today([basketSignal]),
				http.get("/api/v1/portfolio/signal-plans", async () => {
					if (delayed && current !== original) await refresh;
					return HttpResponse.json({
						data: { plans: current ? [current] : [], ledger_hash: "account-ledger:sha256:189c7d3e5f284f55" },
					});
				}),
				http.post("/api/v1/portfolio/signals/batch-simulate", () => {
					checks++;
					return undefined;
				}),
			);
			const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
			render(<SignalsPage initialViewMode="batch" receipt={{ ...origin, signalId: basketSignal.signal_id }} />, {
				wrapper: createWrapper(client),
			});
			const select = await screen.findByTestId("signal-batch-check-waiting");
			await waitFor(() => expect(screen.getByTestId("signal-plan-execution-panel")).toBeVisible());
			if (!delayed) {
				fireEvent.click(select);
				await waitFor(() => expect(screen.getByTestId("signals-order-check")).toHaveTextContent("700 × 50.00"));
			}
			const before = checks;
			current = change === "removed" ? null : replacement;
			const reading = client.invalidateQueries({ queryKey: signalPlanKeys.all });
			if (delayed) {
				await screen.findByText("正在更新账户和计划…");
				fireEvent.click(select);
				expect(select).toBeChecked();
				release();
			}
			await act(() => reading);
			const reselect = await screen.findByRole("button", { name: "清除旧试算并重选" });
			expect(screen.getByTestId("signal-plan-execution-panel")).toBeVisible();
			expect(screen.getByTestId("signals-batch-compare-btn")).toBeDisabled();
			expect(screen.getByTestId("signals-save-batch-draft-btn")).toBeDisabled();
			expect(screen.getByTestId("signals-basket-export-csv-btn")).toBeDisabled();
			expect(screen.getByTestId("signals-basket-copy-btn")).toBeDisabled();
			expect(checks).toBe(before);
			fireEvent.click(reselect);
			expect(select).not.toBeChecked();
			if (current) {
				fireEvent.click(select);
				await waitFor(() => expect(screen.getByTestId("signals-order-check")).toHaveTextContent(`${size} × 50.00`));
			}
		},
	);
	function unplannedReview(generation: number) {
		const back = { ...origin, generation, selectedIds: [origin.signalId], reviewKey: crypto.randomUUID() };
		const line = {
			signalId: origin.signalId,
			instrumentId: BUY_SMIC_SIGNAL.instrument_id,
			planId: null,
			version: null,
			proposal: null,
			excluded: false,
			localPlan: { entry: "80", stop: "75", target: "100" },
		};
		expect(saveBasketReview(back, [line], "0", { riskPct: "2", capitalOverride: null })).toBe(true);
		return back;
	}
	it.each(["row", "quick chart"])("blocks an old generation basket after selecting the same %s", async (action) => {
		let requests = 0;
		server.use(
			today([BUY_SMIC_SIGNAL]),
			http.post("/api/v1/portfolio/signals/batch-simulate", () => {
				requests++;
				return undefined;
			}),
		);
		render(<SignalsPage initialViewMode="batch" receipt={unplannedReview(17)} />, { wrapper: createWrapper() });
		expect(await screen.findByTestId("signal-receipt-changed")).toHaveTextContent("行情代际已变化");
		const row = screen.getByTestId("ditto-table-row");
		if (action === "row") fireEvent.click(row);
		else fireEvent.keyDown(row, { key: " " });
		expect(screen.getByTestId("signals-batch-compare-btn")).toBeDisabled();
		expect(screen.getByTestId("signals-save-batch-draft-btn")).toBeDisabled();
		expect(screen.getByTestId("signals-basket-export-csv-btn")).toBeDisabled();
		fireEvent.click(screen.getByRole("button", { name: "清除旧试算并重选" }));
		expect(screen.getByTestId(`signal-batch-check-${origin.signalId}`)).not.toBeChecked();
		expect(screen.getByLabelText("指令预估费率百分比")).toHaveValue(0.03);
		fireEvent.click(row);
		expect(await screen.findByLabelText("计划入场价")).toHaveValue(BUY_SMIC_SIGNAL.reference_price);
		expect(screen.getByLabelText("单笔风险比例")).toHaveValue(1);
		expect(requests).toBe(0);
	});
	it("preserves matching generation basket through a paused first load", async () => {
		const online = onlineManager.isOnline();
		server.use(today([BUY_SMIC_SIGNAL]));
		const back = unplannedReview(18);
		onTestFinished(() => onlineManager.setOnline(online));
		onlineManager.setOnline(false);
		const view = renderHook(() => useSignalsWorkbench("batch", undefined, back), { wrapper: createWrapper() });
		await waitFor(() => expect(view.result.current.factsPaused).toBe(true));
		expect(view.result.current.batchSelectedIds).toEqual([origin.signalId]);
		onlineManager.setOnline(online);
		await waitFor(() => expect(view.result.current.factsPending).toBe(false));
		expect(view.result.current.reviewError).toBeNull();
		expect(view.result.current.selectedBatchItems[0]).toMatchObject({ plan_price: 80, stop_price: 75 });
		expect(view.result.current.riskPctStr).toBe("2");
		expect(view.result.current.feePercent).toBe("0");
	});
	it("stops old unplanned baskets missing the original sizing inputs", async () => {
		server.use(today([BUY_SMIC_SIGNAL]));
		const back = { ...origin, selectedIds: [origin.signalId], reviewKey: crypto.randomUUID() };
		const line = {
			signalId: origin.signalId,
			instrumentId: BUY_SMIC_SIGNAL.instrument_id,
			planId: null,
			version: null,
			excluded: false,
			proposal: null,
		};
		expect(saveBasketReview(back, [line])).toBe(true);
		render(<SignalsPage initialViewMode="batch" receipt={back} />, { wrapper: createWrapper() });
		await screen.findByRole("button", { name: "清除旧试算并重选" });
		expect(screen.getByTestId("signals-batch-compare-btn")).toBeDisabled();
		expect(screen.getByTestId("signals-save-batch-draft-btn")).toBeDisabled();
		expect(screen.getByTestId("signals-basket-export-csv-btn")).toBeDisabled();
	});
	it("distinguishes a cold paused read from a missing signal package", async () => {
		const online = onlineManager.isOnline();
		try {
			onlineManager.setOnline(false);
			render(<SignalsPage initialViewMode="browse" receipt={origin} />, { wrapper: createWrapper() });
			await screen.findByText(/离线，核对已暂停/);
			expect(screen.queryByText(/当前信号日未见信号包/)).toBeNull();
		} finally {
			onlineManager.setOnline(online);
		}
	});
	function observePrechecks() {
		const posted: unknown[] = [];
		server.use(
			http.post("/api/v1/portfolio/signals/pre-open-check", async ({ request }) => {
				posted.push(await request.clone().json());
			}),
		);
		return posted;
	}

	it("blocks prechecks for a deleted receipt account until a manual account is chosen", async () => {
		const posted = observePrechecks();
		server.use(today([BUY_SMIC_SIGNAL]));
		render(<SignalsPage receipt={{ ...origin, accountId: "manual-deleted" }} />, { wrapper: createWrapper() });
		await screen.findByText(/原实盘账户已不可用/);
		await screen.findByTestId("signal-fill-btn-sig-buy-smic");
		const check = screen.getByTestId("signals-pre-open-check-btn");
		expect.soft(check).toBeDisabled();
		await userEvent.click(check);
		expect(posted).toEqual([]);

		await userEvent.selectOptions(screen.getByLabelText("对照 Manual 账户"), origin.accountId);
		await waitFor(() => expect(check).toBeEnabled());
		expect(posted).toEqual([]);
		await userEvent.click(check);
		await waitFor(() => expect(posted).toMatchObject([{ account_id: origin.accountId }]));
	});

	it.each(["online", "paused", "virtual"])(
		"always checks the latest plan after a second tab writes into a warm return (%s)",
		async (mode) => {
			const posted = observePrechecks();
			const others =
				mode === "virtual"
					? Array.from({ length: 99 }, (_, index) => ({
							...BUY_SMIC_SIGNAL,
							signal_id: `other-${index}`,
							instrument_id: 1010000 + index,
							rank: index + 5,
						}))
					: [];
			server.use(today([...others, BUY_SMIC_SIGNAL]));
			const plan = {
				plan_id: "warm",
				signal_id: origin.signalId,
				account_id: origin.accountId,
				signal_date: origin.signalDate,
				basis_close_date: "2026-10-14",
				earliest_executable_date: origin.signalDate,
				instrument_id: BUY_SMIC_SIGNAL.instrument_id,
				side: "buy" as const,
				planned_shares: 200,
				plan_price: 95.64,
				stop_price: 83,
				status: "pending" as const,
			};
			await upsertSignalPlan(plan);
			const wrapper = createWrapper();
			const page = <SignalsPage receipt={{ ...origin, planId: "warm", version: 1 }} />;
			const first = render(page, { wrapper });
			await waitFor(() => expect(screen.getByTestId("signal-plan-execution-panel")).toBeVisible());
			first.unmount();
			await upsertSignalPlan({ ...plan, planned_shares: 400 });
			const online = onlineManager.isOnline();
			try {
				if (mode === "paused") onlineManager.setOnline(false);
				render(page, { wrapper });
				if (mode === "paused") {
					await screen.findByText(/离线，核对已暂停/);
					expect(screen.queryByTestId("signal-plan-execution-panel")).not.toBeVisible();
				}
			} finally {
				onlineManager.setOnline(online);
			}
			const conflict = await screen.findByTestId("signal-receipt-changed");
			expect(conflict).toHaveTextContent("计划版本已变化（进入时 v1，当前 v2）");
			expect(conflict).toHaveTextContent("浏览、取消或切户均不会自动接纳新版，重读仅刷新数据。");
			expect(screen.queryByTestId("signal-plan-execution-panel")).toBeNull();
			const check = screen.getByTestId("signals-pre-open-check-btn");
			expect.soft(check).toBeDisabled();

			if (mode === "virtual") {
				expect(document.querySelector('[data-row-key="sig-buy-smic"]')).toBeNull();
				await userEvent.click(within(conflict).getByRole("button", { name: "重读原笔" }));
				await waitFor(() => expect(document.querySelector('[data-row-key="sig-buy-smic"]')).toHaveFocus());
				expect(screen.getByTestId("signal-receipt-changed")).toHaveTextContent("进入时 v1，当前 v2");
				expect(check).toBeDisabled();
			}
			await upsertSignalPlan({ ...plan, planned_shares: 600 });
			await userEvent.click(within(conflict).getByRole("button", { name: "重读原笔" }));
			await waitFor(() => expect(screen.getByTestId("signal-receipt-changed")).toHaveTextContent("进入时 v1，当前 v3"));
			expect(screen.queryByTestId("signal-plan-execution-panel")).toBeNull();
			const row = await waitFor(() => {
				const target = document.querySelector('[data-row-key="sig-buy-smic"]');
				if (!target) throw new Error("missing updated signal");
				expect(target).toHaveFocus();
				return target;
			});
			expect(screen.getByTestId("signal-fill-btn-sig-buy-smic")).toBeDisabled();

			expect.soft(check).toBeDisabled();
			await userEvent.click(check);
			expect(posted).toEqual([]);

			expect(row).toHaveTextContent("新版 v3 · 按 Enter 核对");
			expect(row).not.toHaveAttribute("data-selected", "true");
			await userEvent.keyboard("{Enter}");
			expect(await screen.findByTestId("signal-plan-execution-panel")).toHaveTextContent("600");
			expect(screen.queryByTestId("signal-receipt-changed")).toBeNull();
			expect(check).toBeEnabled();
			expect(posted).toEqual([]);
			await userEvent.click(check);
			await waitFor(() =>
				expect(posted).toMatchObject([
					{
						account_id: origin.accountId,
						items:
							mode === "virtual"
								? others.slice(0, 50).map(({ instrument_id }) => ({ instrument_id }))
								: [{ instrument_id: BUY_SMIC_SIGNAL.instrument_id, planned_order_cny: 57_384 }],
					},
				]),
			);
		},
	);
	it("never saves the visible subset when a selected row disappeared", async () => {
		server.use(today([BUY_SMIC_SIGNAL]));
		render(<SignalsPage initialViewMode="batch" receipt={{ ...origin, selectedIds: [origin.signalId, "missing"] }} />, {
			wrapper: createWrapper(),
		});
		await screen.findByRole("button", { name: "清除旧试算并重选" });
		expect(screen.getByTestId("signals-save-batch-draft-btn")).toBeDisabled();
		expect(screen.getByTestId("signals-batch-compare-btn")).toBeDisabled();
	});

	it("distinguishes returning to the original risk scenario from reviewing the active selection", async () => {
		server.use(today([BUY_SMIC_SIGNAL]));
		const receipt = { ...origin, selectedIds: [origin.signalId], returnTo: "/portfolio/risk?account=manual-a" };
		render(<SignalsPage initialViewMode="batch" receipt={receipt} />, { wrapper: createWrapper() });
		const link = await screen.findByRole("link", { name: "返回组合风险" });
		expect(link).toHaveAttribute("href", receipt.returnTo);
		expect(link).toHaveAccessibleDescription(/原情景.*核对/);
		await userEvent.setup().click(screen.getByTestId("signals-mode-verify"));
		expect(link).not.toHaveAccessibleDescription(/原情景/);
		expect(screen.getByTestId(`signal-batch-check-${origin.signalId}`)).toBeChecked();
	});

	function draftSnapshot() {
		const item = {
			instrument_id: 600519,
			plan_price: 60,
			stop_price: 55,
			ticker: "600519.SH",
			name: "贵州茅台",
			plan_id: "p",
			expected_plan_version: 2,
			expected_stopped_shares: 0,
			planned_shares: 700,
			confirmed_pending_shares: 300,
			remaining_unconfirmed_shares: 400,
			exclude_unconfirmed_remaining: false,
		};
		const props = {
			reviewError: null,
			accountId: origin.accountId,
			accountName: "账户乙",
			signalDate: origin.signalDate,
			selectedCount: 1,
			simulation: null,
			isSimulating: false,
			awaitingReceipt: false,
			isHistoricalReadOnly: false,
			batchLines: [{ signalId: "s", strategy: "策略", availableShares: 400 }],
			onFeedback: vi.fn(),
			onRunCompare: vi.fn(),
		};
		return { item, props };
	}

	it("labels the queue's intraday price as a reference in batch mode", async () => {
		const clock = vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-10-15T10:05:00+08:00"));
		try {
			server.use(today([BUY_SMIC_SIGNAL]));
			render(<SignalsPage initialViewMode="batch" />, { wrapper: createWrapper() });
			await screen.findByTestId(`signal-batch-check-${origin.signalId}`);
			expect(screen.getByRole("columnheader", { name: /盘中参考（元）/ })).toBeVisible();
		} finally {
			clock.mockRestore();
		}
	});

	it("keeps a confirmed trade price separate from the proposed quantity at plan price", async () => {
		const { item, props } = draftSnapshot();
		const buy = {
			...item,
			side: "buy" as const,
			confirmed_pending_price: 95.25,
			plan_price: 96.45,
			proposed_shares: 200,
		};
		const simulation = await batchSimulateSignals({ starting_cash: 250000, total_equity: 300000, items: [buy] });
		const view = render(<SignalBatchSimulationPanel {...props} simulation={simulation} batchItems={[buy]} />, {
			wrapper: createWrapper(),
		});
		expect(screen.getByTestId("batch-scope")).toHaveTextContent(
			"待登记 300 股 × 95.25 = ¥28,575.00 · 试算 200 股 × 96.45 = ¥19,290.00",
		);
		view.rerender(
			<SignalBatchSimulationPanel {...props} simulation={simulation} batchItems={[{ ...buy, plan_id: "another" }]} />,
		);
		expect(screen.getByTestId("batch-scope")).not.toHaveTextContent("×");
	});

	it.each([
		[253038, 300, 4, false, "先买缺口 ¥2,310.00", "当前范围 ¥72,520.00"],
		[285108, 0, 4, false, "先买后余 ¥29,760.00", "当前范围 ¥72,520.00"],
		[285108, 0, 2, false, "先买后余 ¥130,788.00", "当前范围 ¥173,548.00"],
		[253038, 300, 4, true, "先买缺口 ¥2,310.00", "当前范围 · 试算可用 ¥29,760.00"],
		[285108, 0, 2, true, "先买后余 ¥130,788.00", "当前范围 · 试算可用 ¥130,788.00"],
		[285108, 0, 4, true, "先买后余 ¥29,760.00", "当前范围 · 试算可用 ¥29,760.00"],
	] as const)(
		"reads %i cash with %i pending and %i rows (exclude remaining=%s) before hypothetical sale proceeds",
		async (cash, pending, count, excluded, balance, total) => {
			const { props } = draftSnapshot();
			const account = pending ? "manual-b" : "manual-d";
			const items = [
				{
					instrument_id: 603501,
					name: "韦尔股份",
					ticker: "603501.SH",
					side: "sell" as const,
					plan_price: 106.9,
					plan_id: "sale",
					expected_plan_version: pending ? 2 : 3,
					planned_shares: 700,
					booked_shares: 300 - pending,
					confirmed_pending_shares: pending,
					confirmed_pending_price: pending ? 106.9 : null,
					remaining_unconfirmed_shares: 400,
				},
				{
					instrument_id: 688981,
					name: "中芯国际",
					ticker: "688981.SH",
					side: "buy" as const,
					plan_price: 96.45,
					planned_shares: 1600,
				},
				{
					instrument_id: 300750,
					name: "宁德时代",
					ticker: "300750.SZ",
					side: "buy" as const,
					plan_price: 150.4,
					planned_shares: 300,
				},
				{
					instrument_id: 510300,
					name: "沪深300ETF",
					ticker: "510300.SH",
					side: "buy" as const,
					plan_price: 6.212,
					planned_shares: 9000,
				},
			]
				.slice(0, count)
				.map((item) => ({ ...item, exclude_unconfirmed_remaining: item.side === "sell" && excluded }));
			const simulation = await batchSimulateSignals({
				starting_cash: cash,
				total_equity: 350000,
				starting_cash_includes_booked: !pending,
				items,
			});
			render(
				<SignalBatchSimulationPanel
					{...props}
					accountId={account}
					accountName={pending ? "账户乙" : "账户丁"}
					simulation={{ ...simulation, account_id: account, as_of_date: "2026-12-15", phase: "PRE_OPEN" }}
					selectedCount={count}
					batchItems={items}
					batchLines={items.map((item) => ({
						signalId: item.ticker,
						strategy: "策略",
						availableShares: item.remaining_unconfirmed_shares ?? item.planned_shares,
					}))}
				/>,
				{ wrapper: createWrapper() },
			);
			const panel = screen.getByTestId("signals-batch-panel");
			expect(panel).toHaveTextContent(balance);
			expect(panel).toHaveTextContent(total);
			const scope = screen.getByTestId("batch-scope");
			expect(scope).toHaveTextContent("中芯国际买入 · 试算 1,600 股 × 96.45 = ¥154,320.00");
			if (count === 4) expect(scope).toHaveTextContent("沪深300ETF买入 · 试算 9,000 股 × 6.212 = ¥55,908.00");
			if (!excluded) expect(scope).toHaveTextContent("试算 400 股 × 106.9 = ¥42,760.00");
			else expect(scope).not.toHaveTextContent("试算 400 股");
			if (pending) expect(scope).toHaveTextContent("待登记 300 股 × 106.9 = ¥32,070.00");
			else expect(scope).not.toHaveTextContent("待登记 300 股");
			expect(panel).toHaveTextContent(pending ? /账户乙.*12-15 盘前.*账本可用/ : /账户丁.*12-15 盘前.*账本可用/);
			expect(panel).toHaveTextContent(pending ? /韦尔股份.*v2.*待登记 300 股/ : /韦尔股份.*v3.*已登记 300 股/);
			expect(panel).toHaveTextContent(/账本可用.*先买.*当前范围/);
			if (excluded) {
				expect(panel).toHaveTextContent(`已勾选 ${count} 笔`);
				expect(screen.getByTestId("shared-zero-cash-axis")).toHaveTextContent(
					`按当前范围执行后 · 计入 ${pending ? count : count - 1} 笔`,
				);
				if (!pending) expect(scope).toHaveTextContent("韦尔股份卖出 · 不计入");
				expect(screen.getByTestId("signals-save-batch-draft-btn")).toBeDisabled();
				expect(panel).toHaveTextContent("已暂不计入 400 股");
				expect(screen.getByTestId("batch-headline")).toHaveTextContent(pending ? / · 含假设卖款$/ : / · 不含假设卖款$/);
			} else {
				expect(panel).toHaveTextContent("未应用预览");
				expect(screen.getByTestId("batch-headline")).toHaveTextContent(pending ? / · 含假设卖款$/ : / · 不含假设卖款$/);
			}
		},
	);

	it.each([
		[285108, "285,108.00", "试算可用 ¥130,788.00"],
		[154320, "154,320.00", "试算可用 ¥0.00"],
		[0, "0.00", "试算缺口 ¥154,320.00"],
	] as const)("never labels independent cash %i as a ledger balance or assumed sales", async (cash, amount, result) => {
		const { props } = draftSnapshot();
		const items = [
			{
				instrument_id: 688981,
				name: "中芯国际",
				ticker: "688981.SH",
				side: "buy" as const,
				plan_price: 96.45,
				planned_shares: 1600,
				exclude_unconfirmed_remaining: false,
			},
		];
		const simulation = await batchSimulateSignals({ starting_cash: cash, total_equity: 350000, items });
		render(
			<SignalBatchSimulationPanel
				{...props}
				accountId=""
				accountName="未选择 Manual 账户"
				batchItems={items}
				simulation={simulation}
			/>,
			{ wrapper: createWrapper() },
		);
		const panel = screen.getByTestId("signals-batch-panel");
		expect(panel).toHaveTextContent(`假设资金 · 试算起点 ¥${amount}`);
		expect(screen.getByTestId("batch-headline")).toHaveTextContent(result);
		expect(panel).not.toHaveTextContent("假设卖款");
		expect(panel).not.toHaveTextContent("账本可用");
		expect(screen.getByTestId("signals-save-batch-draft-btn")).toBeDisabled();
	});

	it("locates a missing fourth price without inventing a 10 yuan fill or permitting a partial basket", async () => {
		const rows = [12, 24, 30, 0].map((price, index) => ({
			...BUY_SMIC_SIGNAL,
			signal_id: `row-${index}`,
			instrument_id: index + 1000400,
			ticker: `60040${index}.SH`,
			reference_price: price,
		}));
		server.use(today(rows));
		render(
			<SignalsPage
				initialViewMode="batch"
				receipt={{ ...origin, signalId: "row-0", selectedIds: rows.map((r) => r.signal_id) }}
			/>,
			{ wrapper: createWrapper() },
		);
		await waitFor(() =>
			expect(screen.getByTestId("signals-order-check")).toHaveTextContent("第 4 行 600403.SH 缺少有效申报价"),
		);
		expect(screen.getByTestId("signals-basket-export-csv-btn")).toBeDisabled();
		expect(screen.getByTestId("signals-save-batch-draft-btn")).toBeDisabled();
		expect(screen.getByTestId("signals-batch-compare-btn")).toBeDisabled();
	});

	it("captures the clicked draft while offline without queueing the next selection", async () => {
		const { item, props } = draftSnapshot();
		const requests: unknown[] = [];
		server.use(captureDrafts(requests));
		const view = render(<SignalBatchSimulationPanel {...props} batchItems={[item]} />, { wrapper: createWrapper() });
		const online = onlineManager.isOnline();
		try {
			onlineManager.setOnline(false);
			await userEvent.click(screen.getByTestId("signals-save-batch-draft-btn"));
			view.rerender(
				<SignalBatchSimulationPanel
					{...props}
					batchItems={[{ ...item, plan_id: "replacement", planned_shares: 800 }]}
				/>,
			);
			await waitFor(() =>
				expect(requests[0]).toMatchObject({
					account_id: origin.accountId,
					items: [{ plan_id: "p", planned_shares: 700 }],
				}),
			);
		} finally {
			onlineManager.setOnline(online);
		}
		await waitFor(() => expect(props.onFeedback).toHaveBeenCalledWith(expect.objectContaining({ kind: "ok" })));
		expect(requests).toHaveLength(1);
	});

	it("does not claim an unsaved draft after POST when session storage becomes unreadable", async () => {
		const { item, props } = draftSnapshot();
		const endpoint = "/api/v1/portfolio/order-draft-batches";
		const slot = `ditto.pending-batch:${JSON.stringify([origin.accountId, origin.signalDate])}`;
		let sent = false;
		const getItem = Storage.prototype.getItem;
		const read = vi.spyOn(Storage.prototype, "getItem").mockImplementation(function (this: Storage, key) {
			if (sent && key === slot) throw new Error("denied");
			return getItem.call(this, key);
		});
		onTestFinished(() => {
			read.mockRestore();
			sessionStorage.removeItem(slot);
		});
		server.use(
			http.post(endpoint, () => {
				sent = true;
				return HttpResponse.error();
			}),
			http.get(endpoint, () => HttpResponse.json({ data: { batches: [] } })),
		);
		render(<SignalBatchSimulationPanel {...props} batchItems={[item]} />, { wrapper: createWrapper() });
		await userEvent.click(screen.getByTestId("signals-save-batch-draft-btn"));
		await waitFor(() =>
			expect(props.onFeedback).toHaveBeenCalledWith({ kind: "error", text: expect.stringMatching(/未确认.*未重发/) }),
		);
		expect(props.onFeedback).not.toHaveBeenCalledWith(
			expect.objectContaining({ text: expect.stringContaining("未保存") }),
		);
	});

	it.each(["immediate", "delayed"] as const)(
		"checks a lost draft response with GET only (%s receipt)",
		async (mode) => {
			const { item, props } = draftSnapshot();
			const endpoint = "/api/v1/portfolio/order-draft-batches";
			const requests: unknown[] = [];
			let saved: object | null = null;
			let visible = mode === "immediate";
			const reads: string[] = [];
			server.use(
				http.post(endpoint, async ({ request }) => {
					const input = await request.json();
					if (!input || typeof input !== "object") throw new Error("invalid draft");
					requests.push(input);
					saved = { ...input, created_at: "2026-10-15T10:00:00Z", updated_at: "2026-10-15T10:00:00Z" };
					return HttpResponse.error();
				}),
				http.get(endpoint, ({ request }) => {
					if (saved) reads.push(request.url);
					return HttpResponse.json({
						data: { batches: saved ? [visible ? saved : { ...saved, account_id: "other" }] : [] },
					});
				}),
			);
			const page = <SignalBatchSimulationPanel {...props} batchItems={[item]} />;
			const view = render(page, { wrapper: createWrapper() });
			await userEvent.click(screen.getByTestId("signals-save-batch-draft-btn"));
			await waitFor(() => expect(requests[0]).toHaveProperty("batch_id", expect.any(String)));
			await waitFor(() => expect(reads[0]).toContain("account_id=manual-a"));
			expect(reads[0]).toContain(`signal_date=${origin.signalDate}`);
			if (mode === "delayed") {
				await waitFor(() =>
					expect(props.onFeedback).toHaveBeenCalledWith({ kind: "error", text: expect.stringContaining("未确认") }),
				);
				view.rerender(<SignalBatchSimulationPanel {...props} accountId="other" batchItems={[item]} />);
				expect(screen.getByTestId("signals-save-batch-draft-btn")).toHaveTextContent("保存批量草稿");
				view.unmount();
				render(<SignalBatchSimulationPanel {...props} batchItems={[]} selectedCount={0} isHistoricalReadOnly />, {
					wrapper: createWrapper(),
				});
				visible = true;
				const check = await screen.findByRole("button", { name: "核对草稿回执" });
				expect(check).toBeEnabled();
				await userEvent.click(check);
				await waitFor(() => expect(check).toBeDisabled());
			}
			await waitFor(() =>
				expect(props.onFeedback).toHaveBeenCalledWith({ kind: "ok", text: expect.stringContaining("已保存非账本") }),
			);
			expect(await screen.findByRole("button", { name: "另存新草稿" })).toBeVisible();
			expect(requests).toHaveLength(1);
		},
	);

	it.each([
		[{ exclude_unconfirmed_remaining: true }, "排除余量"],
		[{ expected_stopped_shares: 400 }, "已停止"],
		[{ proposed_shares: 200, booked_shares: 300, confirmed_pending_shares: 0 }, "原股数"],
		[{ proposed_stop: "54.90", booked_shares: 300, confirmed_pending_shares: 0 }, "止损"],
	] as const)("rejects a lossy batch %o and saves only the restored snapshot", async (change, reason) => {
		const requests: unknown[] = [];
		server.use(captureDrafts(requests));
		const { item, props } = draftSnapshot();
		const view = render(<SignalBatchSimulationPanel {...props} batchItems={[{ ...item, ...change }]} />, {
			wrapper: createWrapper(),
		});
		const save = screen.getByTestId("signals-save-batch-draft-btn");
		expect(save).toBeDisabled();
		expect(screen.getByTestId("batch-scope").textContent).toBe("勾选范围 · 贵州茅台买入");
		expect(save).toHaveAccessibleDescription(new RegExp(reason));
		await userEvent.click(save);
		expect(requests).toHaveLength(0);
		view.rerender(<SignalBatchSimulationPanel {...props} batchItems={[item]} />);
		expect(save).toBeEnabled();
		await userEvent.click(save);
		await waitFor(() => expect(requests).toHaveLength(1));
		expect(requests[0]).toMatchObject({
			items: [{ plan_id: "p", planned_shares: 700, confirmed_pending_shares: 300, remaining_unconfirmed_shares: 400 }],
		});
		expect(requests[0]).not.toHaveProperty("items.0.expected_plan_version");
		expect(requests[0]).not.toHaveProperty("items.0.exclude_unconfirmed_remaining");
		await waitFor(() =>
			expect(props.onFeedback).toHaveBeenCalledWith({
				kind: "ok",
				text: expect.stringMatching(/已保存非账本批量待核对草稿回执.*不随计划更新.*重核/),
			}),
		);
	});

	it("retains exclusions, guards unselected-version changes and never compares a filtered subset", async () => {
		const peer = { ...EXIT_SIGNAL, strategy_id: BUY_SMIC_SIGNAL.strategy_id };
		server.use(today([peer, BUY_SMIC_SIGNAL]));
		const plan = {
			plan_id: "peer",
			signal_id: peer.signal_id,
			account_id: "manual-a",
			signal_date: peer.signal_date,
			basis_close_date: "2026-10-14",
			earliest_executable_date: peer.signal_date,
			instrument_id: peer.instrument_id,
			side: "sell" as const,
			planned_shares: 700,
			plan_price: 60,
			stop_price: 55,
			status: "pending" as const,
		};
		await upsertSignalPlan(plan);
		const receipt = { ...origin, selectedIds: [peer.signal_id], reviewKey: crypto.randomUUID() };
		const lines = [
			{
				signalId: peer.signal_id,
				instrumentId: peer.instrument_id,
				planId: plan.plan_id,
				version: 1,
				excluded: true,
				proposal: null,
			},
		];
		expect(saveBasketReview(receipt, lines, "0")).toBe(true);
		expect(readBasketReview(receipt)).toEqual({ lines, feePercent: "0" });
		expect(readBasketReview({ ...receipt, accountId: "other" })).toBeNull();
		expect(readBasketReview({ ...receipt, generation: 17 })).toBeNull();
		const first = render(<SignalsPage initialViewMode="batch" receipt={receipt} />, { wrapper: createWrapper() });
		await waitFor(() => expect(screen.getByTestId("signal-plan-execution-panel")).toBeVisible());
		expect(screen.queryByText("清除旧试算并重选")).toBeNull();
		expect(screen.getByLabelText("指令预估费率百分比")).toHaveValue(0);
		first.unmount();
		await upsertSignalPlan({ ...plan, planned_shares: 500 });
		render(<SignalsPage initialViewMode="batch" receipt={receipt} />, { wrapper: createWrapper() });
		const reset = await screen.findByRole("button", { name: "清除旧试算并重选" });
		expect(screen.getByTestId("signals-basket-copy-btn")).toBeDisabled();
		expect(screen.getByTestId("signals-save-batch-draft-btn")).toBeDisabled();
		fireEvent.click(reset);
		expect(screen.getByTestId("signal-batch-check-sig-exit-700")).not.toBeChecked();
		expect(screen.queryByText("清除旧试算并重选")).toBeNull();
	});
	it("will not restore malformed, missing or crossed local trial values", () => {
		const receipt = { ...origin, selectedIds: ["p"], reviewKey: crypto.randomUUID() };
		const line = {
			signalId: "p",
			instrumentId: 1000001,
			planId: "v",
			version: 2,
			proposal: { planId: "v", version: 2, stop: "83.14", shares: 200 },
			excluded: false,
		};
		expect(saveBasketReview(receipt, [line])).toBe(true);
		expect(readBasketReview(receipt)).toEqual({ lines: [line], feePercent: "0.03" });
		for (const edited of [
			{ ...line, proposal: { ...line.proposal, version: 1 } },
			{ ...line, proposal: { ...line.proposal, stop: "NaN" } },
			{ ...line, signalId: "z" },
			{ ...line, proposal: { ...line.proposal, shares: 0 } },
		]) {
			saveBasketReview(receipt, [edited]);
			expect(readBasketReview(receipt)).toBeNull();
		}
		saveBasketReview(receipt, [line, line]);
		expect(readBasketReview(receipt)).toBeNull();
	});
	it("shows a changed preview with the same count, keeps the original target and restores the batch", async () => {
		server.use(today([EXIT_SIGNAL, BUY_SMIC_SIGNAL]));
		render(
			<SignalsPage
				initialViewMode="batch"
				receipt={{
					...origin,
					queueCount: 2,
					queuePreview: ["earlier", BUY_SMIC_SIGNAL.signal_id],
					selectedIds: [BUY_SMIC_SIGNAL.signal_id],
				}}
			/>,
			{ wrapper: createWrapper() },
		);
		expect(await screen.findByText(/待办已有变化/)).toHaveTextContent("2 笔");
		expect(await screen.findByTestId("signal-plan-execution-panel")).toHaveTextContent("688981");
		expect(screen.getByTestId("signal-batch-check-sig-buy-smic")).toBeChecked();
		expect(screen.getByTestId("signal-batch-check-sig-exit-700")).not.toBeChecked();
		await userEvent.click(screen.getByRole("button", { name: "查看当日全部信号" }));
		expect(screen.queryByText(/待办已有变化/)).toBeNull();
	});

	it("keeps a removed target unselected until the investor selects a remaining row", async () => {
		server.use(today([EXIT_SIGNAL]));
		const { container } = render(<SignalsPage receipt={{ ...origin, queueCount: 2 }} />, { wrapper: createWrapper() });
		expect(await screen.findByTestId("signal-receipt-changed")).toHaveTextContent("过期");
		expect(screen.queryByTestId("signal-plan-execution-panel")).toBeNull();
		expect(screen.getByTestId("signal-fill-btn-sig-exit-700")).toBeDisabled();
		await userEvent.click(screen.getByRole("button", { name: "重读原笔" }));
		await screen.findByTestId("signal-receipt-changed");
		const row = container.querySelector('[data-row-key="sig-exit-700"]');
		if (!row) throw new Error("missing remaining signal");
		expect(row).not.toHaveFocus();
		await userEvent.click(row);
		expect(await screen.findByTestId("signal-plan-execution-panel")).toHaveTextContent("600519");
		expect(screen.queryByTestId("signal-receipt-changed")).toBeNull();
	});

	it("requires the original phase on a historical receipt until explicitly released", async () => {
		server.use(today([EXIT_SIGNAL, BUY_SMIC_SIGNAL]));
		render(
			<SignalsPage
				receipt={{ ...origin, phase: "PRE_OPEN", date: origin.signalDate, historical: true, generation: 18 }}
			/>,
			{ wrapper: createWrapper() },
		);
		expect(await screen.findByText(/回执只读/)).toHaveTextContent("盘前");
		expect(await screen.findByTestId("signal-fill-btn-sig-buy-smic")).toBeDisabled();
		await userEvent.click(screen.getByRole("button", { name: "回到当前业务钟" }));
		await waitFor(() => expect(screen.getByTestId("signal-fill-btn-sig-buy-smic")).toBeEnabled());
		expect(screen.queryByText(/回执只读/)).toBeNull();
	});
});

// The shared plan fixture writes legs, but its default ledger only contains opening cash.
// Reflect the expected postings independently on the account read, with the actual attempt keys.
function serveFillLedger(
	planId: string,
	signal: typeof EXIT_SIGNAL,
	fills: readonly { shares: number; time: string }[],
	valuationComplete = true,
	cashAfter = "80885.00",
) {
	const events: Record<string, unknown>[] = [];
	let index = 0;
	const entry = (seq: number) => `manual-evt-${planId}-${seq}`;
	server.use(
		http.post(`/api/v1/portfolio/signal-plans/${planId}/:action`, ({ request, params }) => {
			const base = {
				account_id: "manual-a",
				account_kind: "manual",
				trade_date: signal.signal_date,
				idempotency_key: request.headers.get("Idempotency-Key"),
			};
			if (params["action"] === "book") {
				const fill = fills[index++];
				if (!fill) throw new Error("Unexpected booking");
				events.push({
					...base,
					event_type: "sell",
					currency: "CNY",
					settlement_date: signal.signal_date,
					fees: "0.00",
					tax: "0.00",
					gross_amount: (signal.reference_price * fill.shares).toFixed(2),
					net_cash: (signal.reference_price * fill.shares).toFixed(2),
					event_id: entry(index),
					signal_id: signal.signal_id,
					instrument_id: signal.instrument_id,
					price: String(signal.reference_price),
					quantity: String(fill.shares),
					executed_at: fill.time,
				});
			} else if (params["action"] === "undo-last-leg") {
				events.push({
					...base,
					event_type: "reversal",
					event_id: `rev-${entry(index)}`,
					reverses_event_id: entry(index),
				});
			}
		}),
		http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
			HttpResponse.json({
				data: {
					snapshot: {
						account_id: "manual-a",
						account_kind: "manual",
						as_of: signal.signal_date,
						currency: "CNY",
						valuation_complete: valuationComplete,
						total_value: "100000.00",
						ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
						cash: { available: events.length ? cashAfter : "80885.00" },
						positions: [],
					},
					events,
				},
			}),
		),
	);
}

describe("SignalsPage Stage N3A Multi-Fill, Batch What-If, 4dp 1R, Veto Preview & 3 Presets", () => {
	it("keeps invalid fill quantities editable without calculating or confirming them and rechecks the booked remainder", async () => {
		const user = userEvent.setup();
		const signal = { ...EXIT_SIGNAL, signal_id: "sell-quantity", instrument_id: 771008, reference_price: 106.9 };
		useQueryClockStore.getState().setLiveBoundary(signal.signal_date, "POST_CLOSE");
		serveFillLedger("p-quantity", signal, [{ shares: 300, time: "10:13:38" }], false, "112955.99");
		await upsertSignalPlan({
			plan_id: "p-quantity",
			account_id: "manual-a",
			signal_id: signal.signal_id,
			signal_date: signal.signal_date,
			basis_close_date: "2026-10-14",
			earliest_executable_date: signal.signal_date,
			instrument_id: signal.instrument_id,
			side: "sell",
			planned_shares: 700,
			plan_price: 106.9,
			stop_price: 96.9,
		});
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: { signals: [signal], signal_date: signal.signal_date, active_strategy_count: 1, veto_count: 0 },
				}),
			),
		);
		render(<SignalsPage />, { wrapper: createWrapper() });
		const panel = await screen.findByTestId("signal-plan-execution-panel");
		const input = within(panel).getByLabelText("本笔成交股数");
		const confirm = within(panel).getByTestId("plan-confirm-checkbox");
		const edit = (value: string) => fireEvent.change(input, { target: { value } });
		const assertInvalid = (value: string, max: number) => {
			edit(value);
			expect(input).toHaveDisplayValue(value);
			expect(input).toHaveAttribute("aria-invalid", "true");
			expect(input).toHaveAccessibleDescription(new RegExp(`1.*${max} 股`));
			expect(confirm).toHaveAttribute("aria-disabled", "true");
			expect(within(panel).queryByRole("link", { name: /风险/ })).toBeNull();
			expect(panel).not.toHaveTextContent("若登记");
			expect(within(panel).getByTestId("plan-1r-ratio-4dp")).not.toHaveTextContent("%");
			expect(within(panel).queryByRole("table")).toBeNull();
		};
		for (const value of ["", "0", "701", "300700", "0.5"]) assertInvalid(value, 700);
		edit("300");
		expect(input).not.toHaveAttribute("aria-invalid", "true");
		expect(panel).toHaveTextContent("若登记本笔草稿后余 400 股");
		expect(within(panel).getByRole("table")).toHaveTextContent("¥32,070");
		expect(within(panel).getByRole("link", { name: /风险/ }).getAttribute("href")).toContain("shares=300");
		const time = within(panel).getByLabelText("分笔成交时刻");
		fireEvent.change(time, { target: { value: "10:13:38" } });
		await user.click(confirm);
		await waitFor(() => expect(screen.getByTestId("plan-book-leg-btn")).toBeEnabled());
		const action = within(panel).getByTestId("plan-book-leg-btn");
		expect(action).toHaveAccessibleDescription(
			/我的实盘记录.*600519.SH.*2026-10-15.*v1 .*账本可用 ¥80,885.00.*本笔净额 \+¥32,070.00.*若登记后 ¥112,955.00/,
		);
		const fees = within(panel).getByLabelText("本笔费用（元）");
		const tax = within(panel).getByLabelText("本笔税额（元）");
		fireEvent.change(fees, { target: { value: "" } });
		expect(action).not.toHaveAccessibleDescription(/若登记后/);
		fireEvent.change(fees, { target: { value: "5.00" } });
		fireEvent.change(tax, { target: { value: "16.04" } });
		expect(action).toHaveAccessibleDescription(/本笔净额 \+¥32,048.96.*若登记后 ¥112,933.96/);
		fireEvent.change(fees, { target: { value: "0" } });
		fireEvent.change(tax, { target: { value: "0" } });
		server.use(
			http.get(
				"/api/v1/portfolio/accounts/manual-a/ledger",
				() => HttpResponse.json({ detail: "ledger unavailable" }, { status: 503 }),
				{ once: true },
			),
		);
		await user.click(screen.getByTestId("plan-book-leg-btn"));
		const retry = await screen.findByRole("button", { name: "重新读取账户与计划" });
		expect(screen.getByTestId("signals-feedback")).toHaveTextContent(/登记回执.*待核/);
		expect(screen.getByTestId("signals-feedback")).not.toHaveTextContent("已同步");
		expect(panel).not.toBeVisible();
		await user.click(retry);
		await waitFor(() => expect(panel).toHaveTextContent("当前剩余 400 股未确认，已登记 300 股"));
		await waitFor(() => expect(screen.getByTestId("signals-feedback")).toHaveTextContent("已核对登记回执"));
		const receipt = within(panel).getByRole("group", { name: "上一笔登记回执" });
		expect(receipt).toHaveTextContent(/已登记 300 股.*2026-10-15 10:13:38.*净额 ¥32,070.00/);
		// The re-read includes a separate 99-cent adjustment. Never display the projection as cash.
		expect(receipt).toHaveTextContent(/我的实盘记录.*v2.*账本可用 ¥112,955.99/);
		expect(panel).not.toHaveTextContent("若登记后");
		expect(input).toHaveValue(400);
		expect(input).toHaveAccessibleDescription(/下一笔草稿 · 未确认/);
		expect(time).toHaveValue("10:15:00");
		expect(time).toHaveAccessibleDescription("下一笔草稿 · 未确认");
		expect(within(panel).getByTestId("plan-book-leg-btn")).toBeDisabled();
		assertInvalid("401", 400);
		expect(receipt).toHaveTextContent("已登记 300 股");
		edit("400");
		expect(panel).toHaveTextContent("若登记本笔草稿后余 0 股");
		expect(within(panel).getByRole("table")).toHaveTextContent("¥42,760");
	});

	it("executes 700-share multi-fill conservation, hides veto/resize on confirm, preserves Tab muscle memory, distinguishes withdraw vs immutable reversal undo", async () => {
		const user = userEvent.setup();
		serveFillLedger("plan-exit-700", EXIT_SIGNAL, [
			{ shares: 400, time: "10:15:00" },
			{ shares: 200, time: "10:40:00" },
			{ shares: 200, time: "10:40:00" },
		]);
		await upsertSignalPlan({
			plan_id: "plan-exit-700",
			account_id: "manual-a",
			signal_date: "2026-10-15",
			basis_close_date: "2026-10-14",
			earliest_executable_date: "2026-10-15",
			instrument_id: 1000001,
			side: "sell",
			planned_shares: 700,
			plan_price: 60.0,
			stop_price: 55.0,
			target_price: 70.0,
			risk_1r: 3500,
		});

		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [EXIT_SIGNAL, BUY_SMIC_SIGNAL],
					},
				}),
			),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		const execPanel = await screen.findByTestId("signal-plan-execution-panel");
		expect(execPanel).toHaveTextContent("当前剩余 700 股");

		// Draft 400 shares first -> helper text says "若登记本笔草稿后余 300 股"
		const sharesInput = within(execPanel).getByLabelText("本笔成交股数");
		fireEvent.change(sharesInput, { target: { value: "400" } });
		expect(execPanel).toHaveTextContent("若登记本笔草稿后余 300 股");

		// Whole-plan veto & 1R resize are visible BEFORE confirming
		expect(within(execPanel).getByTestId("plan-whole-veto-btn")).toBeInTheDocument();
		expect(within(execPanel).getByTestId("plan-1r-resize-btn")).toBeInTheDocument();

		const resize = within(execPanel).getByTestId("plan-1r-resize-btn");
		expect(screen.getByLabelText("总资金")).not.toBeVisible();
		await user.click(resize);
		expect(screen.getByLabelText("总资金")).toBeVisible();
		expect(screen.getByText("展开 1R 头寸试算器")).toHaveFocus();
		await user.tab();
		expect(screen.getByLabelText("总资金")).toHaveFocus();

		// Set executed_at and check "已成交" -> confirms pending leg, hides veto & 1R resize
		const timeInput = within(execPanel).getByTestId("plan-executed-at-input");
		fireEvent.change(timeInput, { target: { value: "10:15:00" } });
		const confirmCheckbox = within(execPanel).getByTestId("plan-confirm-checkbox");
		await user.click(confirmCheckbox);

		await waitFor(() => {
			expect(within(execPanel).queryByTestId("plan-whole-veto-btn")).not.toBeInTheDocument();
			expect(within(execPanel).queryByTestId("plan-1r-resize-btn")).not.toBeInTheDocument();
		});
		expect(within(execPanel).getByTestId("plan-withdraw-confirm-btn")).toHaveTextContent("撤回本笔确认");

		expect(within(execPanel).getByRole("heading", { name: /贵州茅台.*卖出.*已成交 400 股，待登记/ })).toBeVisible();
		expect(execPanel).toHaveTextContent("仍可安排 300 股");
		expect(execPanel).toHaveTextContent("不改账本");
		// Keyboard muscle memory: confirmed checkbox -> 1x Tab executed_at -> 1x Tab primary "登记本笔卖出 400 股"
		confirmCheckbox.focus();
		expect(document.activeElement).toBe(confirmCheckbox);
		await user.tab();
		expect(document.activeElement).toBe(within(execPanel).getByTestId("plan-executed-at-input"));
		await user.tab();
		const bookBtn = within(execPanel).getByTestId("plan-book-leg-btn");
		expect(document.activeElement).toBe(bookBtn);
		expect(bookBtn).toHaveTextContent("登记贵州卖出 400 股");

		for (const value of ["10:1", "24:00:00", "10:60:00", ""]) {
			fireEvent.change(timeInput, { target: { value } });
			await user.click(bookBtn);
			expect(timeInput).toHaveFocus();
			expect(timeInput).toHaveAttribute("aria-invalid", "true");
			await user.keyboard("{Enter}");
			expect(timeInput).toHaveFocus();
			expect(bookBtn).toHaveTextContent("400 股");
		}
		fireEvent.change(timeInput, { target: { value: "10:15:00" } });
		// Test "撤回本笔确认" (draft-only, zero ledger writes)
		await user.click(within(execPanel).getByTestId("plan-withdraw-confirm-btn"));
		await waitFor(() => expect(within(execPanel).getByTestId("plan-whole-veto-btn")).toBeInTheDocument());

		await user.click(screen.getByRole("button", { name: "批量" }));
		expect(screen.getByLabelText("总资金")).not.toBeVisible();
		await user.click(screen.getByTestId("plan-1r-resize-btn"));
		expect(screen.getByLabelText("总资金")).toBeVisible();
		await user.click(screen.getByRole("button", { name: "核对" }));
		expect(within(execPanel).getByLabelText("本笔成交股数")).toHaveDisplayValue("400");

		// Re-confirm 400 @ 10:15:00 and BOOK leg #1
		await user.click(within(execPanel).getByTestId("plan-confirm-checkbox"));
		await waitFor(() => expect(within(execPanel).getByTestId("plan-book-leg-btn")).not.toBeDisabled());
		await user.click(within(execPanel).getByTestId("plan-book-leg-btn"));

		// After booking 400 of 700 -> title shows "当前剩余 300 股", progress synced
		await waitFor(() => expect(execPanel).toHaveTextContent("当前剩余 300 股"));
		expect(execPanel).toHaveTextContent("已登记 400 / 700 股 · 余 300 股");
		expect(execPanel).toHaveTextContent("10:15:00");

		// Draft leg #2 of 200 -> helper text shows "若登记本笔草稿后余 100 股"
		fireEvent.change(within(execPanel).getByLabelText("本笔成交股数"), { target: { value: "200" } });
		expect(execPanel).toHaveTextContent("若登记本笔草稿后余 100 股");
		fireEvent.change(within(execPanel).getByTestId("plan-executed-at-input"), { target: { value: "10:40:00" } });
		await user.click(within(execPanel).getByTestId("plan-confirm-checkbox"));

		// While leg #2 is confirmed_pending, "撤销第 1 笔登记" MUST be locked/disabled
		await waitFor(() => expect(within(execPanel).getByTestId("plan-undo-last-leg-btn")).toBeDisabled());
		expect(execPanel).not.toHaveTextContent("下一笔草稿");

		// Book leg #2 -> 600 booked, 100 remaining
		await user.click(within(execPanel).getByTestId("plan-book-leg-btn"));
		await waitFor(() => expect(execPanel).toHaveTextContent("当前剩余 100 股"));
		const lastReceipt = () => within(execPanel).getByRole("group", { name: "上一笔登记回执" });
		expect(lastReceipt()).toHaveTextContent(/已登记 200 股.*10:40:00.*净额 ¥12,000.00/);

		// Undo leg #2 -> immutable reversal returns restored draft (200 shares @ 10:40:00), back to 400 booked & preserves leg #1 10:15:00
		const undoBtn = within(execPanel).getByTestId("plan-undo-last-leg-btn");
		expect(undoBtn).toHaveTextContent("撤销第 2 笔登记");
		expect(undoBtn).not.toBeDisabled();
		await user.click(undoBtn);

		await waitFor(() => expect(execPanel).toHaveTextContent("当前剩余 300 股"));
		expect(within(execPanel).getByLabelText("本笔成交股数")).toHaveValue(200);
		expect(lastReceipt()).toHaveTextContent(/已登记 400 股.*10:15:00.*净额 ¥24,000.00/);
		expect(within(execPanel).getByLabelText("分笔成交时刻")).toHaveValue("10:40:00");
		expect(execPanel).toHaveTextContent("10:15:00");
		const trail = within(execPanel).getByText(/分笔流水/);
		expect(trail).toHaveTextContent("已冲正 1 笔");
		const reversed = within(execPanel).getByText(/已冲正 \(rev-/);
		expect(reversed).not.toBeVisible();
		await user.click(trail);
		expect(reversed).toBeVisible();
		await user.click(trail);
		expect(reversed).not.toBeVisible();
		await user.click(within(execPanel).getByTestId("plan-confirm-checkbox"));
		await waitFor(() => expect(within(execPanel).getByTestId("plan-book-leg-btn")).toBeEnabled());
		await user.click(within(execPanel).getByTestId("plan-book-leg-btn"));
		await waitFor(() =>
			expect(within(execPanel).getByTestId("plan-undo-last-leg-btn")).toHaveTextContent("撤销第 3 笔登记"),
		);
	});

	it("runs batch what-if with fixed confirmed + remaining-only leave-one-out on SharedZeroCashAxis, 3-mode veto preview + undo restore, 4dp 1R & 3 layout presets", async () => {
		const user = userEvent.setup();
		await upsertSignalPlan({
			plan_id: "plan-exit-700",
			account_id: "manual-a",
			signal_date: "2026-10-15",
			basis_close_date: "2026-10-14",
			earliest_executable_date: "2026-10-15",
			instrument_id: 1000001,
			side: "sell",
			planned_shares: 700,
			plan_price: 60.0,
			stop_price: 55.0,
			target_price: 70.0,
			risk_1r: 3500,
		});
		await upsertSignalPlan({
			plan_id: "plan-buy-smic",
			account_id: "manual-a",
			signal_date: "2026-10-15",
			basis_close_date: "2026-10-14",
			earliest_executable_date: "2026-10-15",
			instrument_id: 1000002,
			side: "buy",
			planned_shares: 200,
			plan_price: 95.64,
			stop_price: 83.125,
			target_price: 115.0,
			risk_1r: 2503,
		});

		// Confirm 300 of 700 shares on EXIT_SIGNAL so batch leave-one-out tests fixed confirmed (300) + remaining-only (400)
		await confirmSignalPlanLeg("plan-exit-700", {
			shares: 300,
			price: 60.0,
			executed_at: "10:10:00",
		});

		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [EXIT_SIGNAL, BUY_SMIC_SIGNAL],
					},
				}),
			),
			http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ params }) =>
				HttpResponse.json({
					data: {
						snapshot: {
							account_id: String(params["accountId"]),
							account_type: "manual",
							as_of_date: "2026-10-15",
							valuation_complete: true,
							total_value: "250000.00",
							cash: {
								available: "120000.00",
								frozen: "0.00",
								settled: "120000.00",
								unsettled: "0.00",
							},
							positions: [],
						},
						events: [],
					},
				}),
			),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		expect(await screen.findByTestId("signal-plan-execution-panel")).toBeInTheDocument();

		// V15 3-Mode SegmentedControl (`浏览 | 核对 | 批量`, replacing opaque 62/38 48/52 59/41 ratios)
		const layoutRoot = screen.getByTestId("signals-layout-split");
		expect(layoutRoot).toHaveAttribute("data-signals-layout", "verify");
		await user.click(screen.getByTestId("signals-mode-browse"));
		expect(layoutRoot).toHaveAttribute("data-signals-layout", "browse");
		await user.click(screen.getByTestId("signals-mode-batch"));
		expect(layoutRoot).toHaveAttribute("data-signals-layout", "batch");
		await user.click(screen.getByTestId("signals-mode-verify"));
		expect(layoutRoot).toHaveAttribute("data-signals-layout", "verify");

		// Select ONLY EXIT_SIGNAL in batch (leaving BUY_SMIC_SIGNAL outside batch)
		const exitBatchCb = screen.getByTestId("signal-batch-check-sig-exit-700");
		await user.click(exitBatchCb);

		// Run batch simulate & open "逐笔比较" -> fixed confirmed 300 shares + leave-one-out removes ONLY remaining 400 shares
		await user.click(screen.getByRole("button", { name: "批量" }));
		await user.click(screen.getByTestId("signals-batch-compare-btn"));
		const axis = await screen.findByTestId("shared-zero-cash-axis");
		expect(axis).toBeInTheDocument();
		expect(screen.getByTestId("signals-batch-panel")).toHaveTextContent("勾选范围 · 贵州茅台卖出");
		expect(axis).toHaveTextContent("全选执行后");
		expect(axis).toHaveTextContent("仅计待登记");
		expect(screen.getByTestId("batch-single-fill-strip")).toBeInTheDocument();
		expect(screen.getByTestId("batch-single-focus-leg")).toHaveTextContent(/贵州茅台.*卖出.*300 股/);
		expect(screen.getByTestId("batch-single-focus-whole")).toHaveTextContent(/贵州茅台.*700 股/);
		expect(screen.getByTestId("signals-batch-panel")).toHaveTextContent("预览暂不计入余 400 股");
		expect(screen.getByTestId("signals-batch-panel")).toHaveTextContent(/当前范围 ¥122,885.*−¥24,000\.00/);
		expect(screen.getByRole("heading", { name: "当前范围 ¥122,885.00" })).toBeVisible();
		expect(screen.getByTestId("signals-batch-panel")).toHaveTextContent("未重算");
		expect(screen.getByTestId("signals-batch-panel")).toHaveTextContent(/固定已确认|已确认 300 股/);
		expect(screen.getByTestId("signals-batch-panel")).toHaveTextContent(/400 股/);

		screen.getByRole("button", { name: /暂不执行余量 · 贵州茅台/ }).focus();
		await user.keyboard("{Enter}");
		const restore = await screen.findByRole("button", { name: /恢复贵州茅台未确认余量/ });
		expect(restore).toHaveTextContent("已暂不计入 400 股");
		expect(screen.getByTestId("signals-save-batch-draft-btn")).toBeDisabled();
		expect(await screen.findByTestId("batch-headline")).toHaveTextContent("当前范围 · 试算");
		expect(restore).toHaveFocus();
		expect(await screen.findByTestId("shared-zero-cash-axis")).toHaveTextContent("按当前范围执行后");
		await user.keyboard("{Enter}");
		expect(await screen.findByTestId("shared-zero-cash-axis")).toHaveTextContent("全选执行后");
		expect(screen.getByRole("button", { name: /暂不执行余量 · 贵州茅台/ })).toHaveFocus();

		// A checked row can still exclude its unconfirmed shares. Keep the distinction on return.
		const execution = screen.getByTestId("signal-plan-execution-panel");
		expect(execution).toHaveTextContent("本批计入 700 股");
		expect(within(execution).getByTestId("plan-batch-scope")).toHaveTextContent("待登记 300 股 + 试算 400 股");
		await user.keyboard("{Enter}");
		await user.click(screen.getByRole("button", { name: "核对" }));
		expect(exitBatchCb).toBeChecked();
		expect(execution).toHaveTextContent(/本批计入 300 股.*暂不计入 400 股/);
		expect(within(execution).getByTestId("plan-batch-scope")).toHaveTextContent("只影响本批试算");
		expect(screen.getByTestId("signal-row-progress-1000001")).toHaveTextContent("本批暂不计入 400 股");
		expect(execution).toHaveTextContent("本笔确认 300 股 · 尚未入账");
		await user.click(within(execution).getByRole("button", { name: "查看批量范围" }));
		expect(screen.getByTestId("batch-scope")).toHaveFocus();
		await user.click(await screen.findByRole("button", { name: /恢复贵州茅台未确认余量/ }));
		expect(execution).toHaveTextContent("本批计入 700 股");
		expect(screen.getByTestId("signal-row-progress-1000001")).not.toHaveTextContent("本批暂不计入");

		// Open Veto Preview on BUY_SMIC_SIGNAL (NOT in batch -> mode="not_in_batch", batch cash delta = ¥0.00)
		await user.click(screen.getByTestId("signal-veto-btn-sig-buy-smic"));
		const vetoPreview = await screen.findByTestId("signal-veto-preview-box");
		expect(vetoPreview).toHaveAttribute("data-veto-mode", "not_in_batch");
		expect(vetoPreview).toHaveTextContent("批量现金变化 ¥0.00");

		// EXIT_SIGNAL has confirmed_pending -> whole-plan veto is hidden until withdrawn
		expect(screen.queryByTestId("signal-veto-btn-sig-exit-700")).not.toBeInTheDocument();
		fireEvent.click(screen.getAllByTestId("ditto-table-row")[0]!);
		await user.click(await screen.findByTestId("plan-withdraw-confirm-btn"));
		const exitVetoBtn = await screen.findByTestId("signal-veto-btn-sig-exit-700");
		await waitFor(() => expect(screen.getByTestId("signals-batch-panel")).toHaveTextContent("700 股"));
		expect(screen.getByTestId("signals-batch-panel")).not.toHaveTextContent("固定已确认 300 股");

		// Now switch veto preview to EXIT_SIGNAL (IN batch -> mode="in_batch")
		await user.click(exitVetoBtn);
		await waitFor(() =>
			expect(screen.getByTestId("signal-veto-preview-box")).toHaveAttribute("data-veto-mode", "in_batch"),
		);

		// Confirm veto on EXIT_SIGNAL -> removes from batch; clicking "撤销否决" restores original batch checkbox!
		async function decide(button: string, path: string) {
			let sent = 0;
			server.use(
				http.post(`/api/v1/portfolio/signal-plans/plan-exit-700/${path}`, () => {
					sent++;
				}),
			);
			const online = onlineManager.isOnline();
			try {
				onlineManager.setOnline(false);
				await user.click(screen.getByTestId(button));
				await waitFor(() => expect(sent).toBe(1));
			} finally {
				onlineManager.setOnline(online);
			}
		}
		await decide("signal-veto-submit", "veto");
		await waitFor(() => expect(screen.getByTestId("signal-unveto-btn-sig-exit-700")).toBeInTheDocument());
		expect(screen.getByTestId("signal-batch-check-sig-exit-700")).not.toBeChecked();

		await decide("signal-unveto-btn-sig-exit-700", "unveto");
		await waitFor(() => expect(screen.getByTestId("signal-batch-check-sig-exit-700")).toBeChecked());

		// 4dp 1R precision: 200 shares * (95.64 - 83.125) / 250000 = 1.0012% (> 1.00%)
		fireEvent.click(screen.getAllByTestId("ditto-table-row")[1]!);
		const riskReadout = await screen.findByTestId("plan-1r-ratio-4dp");
		await waitFor(() => expect(riskReadout).toHaveTextContent("1.0012%"));
		expect(riskReadout).toHaveTextContent("超预算");
		expect(screen.getByTestId("signal-plan-execution-panel")).toHaveTextContent("理论止损 ¥83.125");
		expect(screen.getByTestId("plan-shrink-1r-btn")).toBeDisabled();
		expect(screen.getByTestId("plan-shrink-limit")).toHaveTextContent("199.76");
		expect(screen.getByTestId("plan-shrink-limit")).toHaveTextContent("可新报 0 股");

		const stop = screen.getByLabelText("替代止损申报价");
		const apply = screen.getByRole("button", { name: "按替代止损复算" });
		fireEvent.change(stop, { target: { value: "83.125" } });
		expect(apply).toBeDisabled();
		fireEvent.change(stop, { target: { value: "83.13" } });
		await user.click(apply);
		expect(riskReadout).toHaveTextContent("1.0008%");
		expect(screen.getByTestId("signal-plan-execution-panel")).toHaveTextContent("理论止损 ¥83.125");
		fireEvent.change(stop, { target: { value: "83.14" } });
		await user.click(apply);
		expect(riskReadout).toHaveTextContent("1.0000%");
		expect(screen.queryByTestId("plan-shrink-1r-btn")).toBeNull();
		await user.click(screen.getByRole("button", { name: "恢复原计划试算" }));
		expect(riskReadout).toHaveTextContent("1.0012%");
		// Crossing 1.00% line downward (95.64 -> 95.60 => 0.9980%) MUST NOT insert/remove any element before price input (0px jump)
		const priceInput = screen.getByTestId("plan-draft-price-input");
		const panelBefore = screen.getByTestId("signal-plan-execution-panel");
		const nodesBeforePrice = Array.from(panelBefore.querySelectorAll("*")).indexOf(priceInput);
		fireEvent.change(priceInput, { target: { value: "95.60" } });
		expect(riskReadout).toHaveTextContent("0.9980%");
		fireEvent.change(priceInput, { target: { value: "95.13" } });
		expect(riskReadout).toHaveTextContent("39.1% / 30%");
		expect(riskReadout).toHaveTextContent("9.1 pp");
		fireEvent.change(priceInput, { target: { value: "95.60" } });
		expect(riskReadout).not.toHaveTextContent("超预算");
		expect(Array.from(panelBefore.querySelectorAll("*")).indexOf(priceInput)).toBe(nodesBeforePrice);
	});

	it("stops remaining unconfirmed shares on a partially booked plan and excludes stopped rows from export", async () => {
		const user = userEvent.setup();
		await upsertSignalPlan({
			plan_id: "plan-stop-700",
			account_id: "manual-a",
			signal_id: "sig-exit-700",
			strategy_id: "strat-v3-1",
			signal_date: "2026-10-15",
			basis_close_date: "2026-10-14",
			earliest_executable_date: "2026-10-15",
			instrument_id: 1000001,
			side: "sell",
			planned_shares: 700,
			plan_price: 60.0,
			stop_price: 55.0,
			target_price: 70.0,
		});
		await confirmSignalPlanLeg("plan-stop-700", {
			shares: 400,
			price: 60.0,
			executed_at: "10:15:00",
		});
		await bookSignalPlanLeg("plan-stop-700", {
			actor: "trader",
			trade_date: "2026-10-15",
			settlement_date: "2026-10-15",
		});

		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [EXIT_SIGNAL],
					},
				}),
			),
			http.post("/api/v1/portfolio/signal-plans/:planId/stop-remaining", ({ params }) =>
				HttpResponse.json({
					data: {
						plan_id: String(params["planId"]),
						account_id: "manual-a",
						signal_id: "sig-exit-700",
						strategy_id: "strat-v3-1",
						signal_date: "2026-10-15",
						basis_close_date: "2026-10-14",
						earliest_executable_date: "2026-10-15",
						instrument_id: 1000001,
						side: "sell",
						planned_shares: 700,
						plan_price: "60.00",
						stop_price: "55.00",
						target_price: "70.00",
						risk_1r: "3500.00",
						plan_version: 4,
						status: "partially_booked",
						confirmed_pending: null,
						legs: [],
						stopped_remaining_shares: 300,
						stopped_remaining_reason: "用户主动停止执行剩余未确认数量",
						progress: {
							planned_shares: 700,
							booked_shares: 400,
							confirmed_pending_shares: 0,
							remaining_shares: 300,
							stopped_remaining_shares: 300,
							actionable_remaining_shares: 0,
							active_leg_count: 1,
							total_leg_count: 1,
							progress_label: "已登记 400 / 700 股 · 余 300 股已停止",
							status: "partially_booked",
						},
						created_at: "2026-10-15T01:00:00Z",
						updated_at: "2026-10-15T02:00:00Z",
					},
				}),
			),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });
		const stopBtn = await screen.findByTestId("plan-stop-remaining-btn");
		expect(screen.queryByTestId("plan-whole-veto-btn")).toBeNull();
		expect(screen.queryByTestId("signal-veto-btn-sig-exit-700")).toBeNull();
		await user.click(stopBtn);
		expect(await screen.findByTestId("signals-feedback")).toHaveTextContent("已停止执行余量 300 股");
	});

	it("excludes stopped-remaining and toggleExcludeRemaining rows from offline basket export", () => {
		const stoppedPlan = {
			plan_id: "p-stopped",
			account_id: "manual-a",
			signal_date: "2026-10-15",
			basis_close_date: "2026-10-14",
			earliest_executable_date: "2026-10-15",
			instrument_id: 603501,
			side: "sell" as const,
			planned_shares: 700,
			plan_price: "60.00",
			stop_price: "55.00",
			target_price: "70.00",
			risk_1r: "3500.00",
			plan_version: 2,
			status: "partially_booked" as const,
			confirmed_pending: null,
			legs: [],
			stopped_remaining_shares: 300,
			progress: {
				planned_shares: 700,
				booked_shares: 400,
				confirmed_pending_shares: 0,
				remaining_shares: 300,
				stopped_remaining_shares: 300,
				actionable_remaining_shares: 0,
				active_leg_count: 1,
				total_leg_count: 1,
				progress_label: "已停止",
				status: "partially_booked" as const,
			},
			created_at: "2026-10-15T01:00:00Z",
			updated_at: "2026-10-15T02:00:00Z",
		};
		let currentPlan = stoppedPlan;
		const { result, rerender } = renderHook(
			() =>
				useSignalsBatchBasket({
					hasPendingReceipt: () => false,
					ledgerHash: "ledger-1",
					generation: 0,
					factsPending: false,
					factsFailed: false,
					retryFacts: () => undefined,
					signalDate: "2026-10-15",
					effectiveManualId: "manual-a",
					effectiveStartingCash: 250_000,
					effectiveCapitalNum: 250_000,
					riskPctStr: "1",
					signals: [EXIT_SIGNAL as never, { ...EXIT_SIGNAL, strategy_id: "peer", signal_id: "peer-row" } as never],
					selectedSignal: EXIT_SIGNAL as never,
					selectedPlan: currentPlan,
					getPlanForSignal: () => currentPlan,
					getPlanForRow: () => ({ entry: "60", stop: "55", target: "70" }),
					onFeedback: () => undefined,
				}),
			{ wrapper: createWrapper() },
		);
		expect(result.current.exportableBasketRows).toHaveLength(0);
		expect(result.current.excludedBasketRows[0]?.reason).toContain("无可继续操作余量");
		act(() => result.current.toggleExcludeRemaining(EXIT_SIGNAL.signal_id));
		expect(result.current.excludedBasketRows[0]?.reason).toContain("暂不执行");
		expect(result.current.excludedBasketRows[1]?.reason).toContain("无可继续操作余量");
		act(() => {
			result.current.toggleBatchSelection("peer-row");
			result.current.toggleBatchSelection(EXIT_SIGNAL.signal_id);
		});
		expect(result.current.selectedBatchItems.map((row) => row.exclude_unconfirmed_remaining)).toEqual([false, true]);
		expect(result.current.batchLines.map((line) => line.signalId)).toEqual(["peer-row", EXIT_SIGNAL.signal_id]);
		act(() => result.current.setFeePercent("1e21"));
		expect(result.current.exportableBasketRows).toHaveLength(0);

		act(() => result.current.toggleExcludeRemaining(EXIT_SIGNAL.signal_id));
		expect(result.current.excludeRemainingSignalIds).toEqual([]);
		expect(result.current.selectedBatchItems.map((row) => row.exclude_unconfirmed_remaining)).toEqual([false, false]);
		currentPlan = {
			...stoppedPlan,
			plan_id: "p1",
			plan_version: 1,
			stopped_remaining_shares: 0,
			progress: {
				...stoppedPlan.progress,
				booked_shares: 0,
				remaining_shares: 700,
				stopped_remaining_shares: 0,
				actionable_remaining_shares: 700,
			},
		};
		rerender();
		act(() => result.current.toggleExcludeRemaining(EXIT_SIGNAL.signal_id));
		expect(result.current.batchLines[1]).toMatchObject({ excluded: true, availableShares: 700 });
		currentPlan = { ...currentPlan, plan_id: "p2" };
		rerender();
		expect(result.current.batchLines[1]).toMatchObject({ excluded: false, availableShares: 700 });
		expect(result.current.reviewError).toContain("重新核对");
		act(() => result.current.resetReview());
		act(() => result.current.toggleBatchSelection(EXIT_SIGNAL.signal_id));
		act(() => result.current.toggleExcludeRemaining(EXIT_SIGNAL.signal_id));
		currentPlan = {
			...currentPlan,
			plan_version: 2,
			progress: {
				...currentPlan.progress,
				confirmed_pending_shares: 300,
				remaining_shares: 400,
				actionable_remaining_shares: 400,
			},
		};
		rerender();
		expect(result.current.batchLines[0]).toMatchObject({ excluded: false, availableShares: 400 });
		expect(result.current.selectedBatchItems[0]).toMatchObject({ confirmed_pending_shares: 300 });
		expect(result.current.reviewError).toContain("重新核对");

		act(() => result.current.resetReview());
		act(() => result.current.toggleBatchSelection(EXIT_SIGNAL.signal_id));
		act(() => result.current.changeProposal({ planId: "p2", version: 2, shares: 200, stop: null }));
		expect(result.current.reviewError).toBeNull();
		currentPlan = { ...currentPlan, plan_version: 3 };
		rerender();
		expect(result.current.reviewError).toContain("重新核对");
	});

	it("sends the active QueryClock (as_of_date, phase) instead of hardcoded signal_date on batch-simulate and veto/preview", async () => {
		const user = userEvent.setup();
		const draftRequests: unknown[] = [];
		const capturedSimRequests: Array<{ as_of_date?: string; phase?: string }> = [];
		const capturedVetoRequests: Array<{ as_of_date?: string; phase?: string }> = [];
		const nextDaySignal = {
			...EXIT_SIGNAL,
			signal_id: "sig-e1-next",
			signal_date: "2026-12-14",
			intended_trade_date: "2026-12-15",
		};
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-12-14",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [nextDaySignal],
					},
				}),
			),
			http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ params, request }) => {
				const url = new URL(request.url);
				return HttpResponse.json({
					data: {
						snapshot: {
							account_id: String(params["accountId"]),
							account_type: "manual",
							as_of_date: url.searchParams.get("as_of_date") ?? "2026-12-15",
							valuation_complete: true,
							total_value: "250000.00",
							cash: { available: "208000.00", frozen: "0.00", settled: "208000.00", unsettled: "0.00" },
							positions: [],
						},
						events: [],
					},
				});
			}),
			captureDrafts(draftRequests),
			http.post("/api/v1/portfolio/signals/batch-simulate", async ({ request }) => {
				const input = await request.json();
				if (
					!input ||
					typeof input !== "object" ||
					!("as_of_date" in input) ||
					typeof input["as_of_date"] !== "string" ||
					!("phase" in input) ||
					typeof input["phase"] !== "string" ||
					!("account_id" in input) ||
					!("expected_ledger_hash" in input)
				)
					throw new Error("invalid batch request");
				capturedSimRequests.push({ as_of_date: input["as_of_date"], phase: input["phase"] });
				return HttpResponse.json({
					data: {
						as_of_date: input["as_of_date"],
						phase: input["phase"],
						account_id: input["account_id"],
						lake_generation_id: "lake_generation_id" in input ? (input["lake_generation_id"] ?? 10) : 10,
						ledger_hash: input["expected_ledger_hash"],
						starting_cash: 208000,
						cash_basis: "pre_booking",
						baseline_confirmed_cash: 208000,
						full_batch_cash: 250000,
						full_batch_is_shortfall: false,
						full_batch_shortfall_amount: 0,
						buys_first_cash: 208000,
						leave_one_out_cash_options: [
							{
								instrument_id: nextDaySignal.instrument_id,
								side: nextDaySignal.direction,
								name: nextDaySignal.name,
								ticker: nextDaySignal.ticker,
								fixed_cash_delta: 0,
								fixed_confirmed_shares: 0,
								cash_after_removing: 208000,
								removable_shares: 700,
								can_remove: true,
							},
						],
						single_position_risks: [],
						industry_exposures: [],
						is_valuation_complete: false,
						conflict_count: 1,
						same_origin_comparison: null,
						var_status: "uncomputed",
						stress_status: "uncomputed",
						var_value: null,
						stress_value: null,
					},
				});
			}),
			http.post("/api/v1/portfolio/signals/veto/preview", async ({ request }) => {
				capturedVetoRequests.push((await request.json()) as { as_of_date?: string; phase?: string });
				return HttpResponse.json({
					data: {
						mode: "single_view",
						plan_id: null,
						instrument_id: 1000001,
						can_veto: true,
						block_reason: null,
						batch_cash_before: null,
						batch_cash_after: null,
						batch_cash_delta: 0,
						standalone_cash_before: 208000,
						standalone_cash_after: 250000,
						standalone_cash_delta: 42000,
						industry: "食品饮料",
						industry_weight_before: null,
						industry_weight_after: null,
						industry_weight_delta: null,
						standalone_industry_weight_delta: null,
						conflict_count_before: null,
						conflict_count_after: null,
						conflict_count_delta: null,
						var_status: "uncomputed",
						stress_status: "uncomputed",
					},
				});
			}),
		);

		useQueryClockStore.getState().setLiveBoundary("2026-12-15", "PRE_OPEN");
		const { unmount } = render(<SignalsPage />, { wrapper: createWrapper() });
		fireEvent.change(await screen.findByLabelText("信号日期"), { target: { value: "2026-12-14" } });
		await screen.findByTestId("signal-plan-execution-panel");
		await user.click(screen.getByTestId("signal-batch-check-sig-e1-next"));
		await user.click(screen.getByRole("button", { name: "批量" }));
		await user.click(screen.getByTestId("signals-batch-compare-btn"));
		await waitFor(() =>
			expect(capturedSimRequests.at(-1)).toMatchObject({ as_of_date: "2026-12-15", phase: "PRE_OPEN" }),
		);
		await screen.findByText(/持仓估值不全，行业与风险比例待核/);
		await user.click(screen.getByTestId("signals-save-batch-draft-btn"));
		await waitFor(() => expect(draftRequests[0]).toMatchObject({ cash_summary: { full_batch_cash: 250000 } }));
		expect(draftRequests[0]).not.toHaveProperty("cash_summary.conflict_count");
		await user.click(screen.getByTestId("signal-veto-btn-sig-e1-next"));
		const preview = await screen.findByTestId("signal-veto-preview-box");
		expect(preview).toHaveTextContent("持仓估值不全，行业与冲突变化待核");
		expect(preview).toHaveTextContent("42,000.00");
		expect(preview).not.toHaveTextContent("0.0%");
		await waitFor(() =>
			expect(capturedVetoRequests.at(-1)).toMatchObject({ as_of_date: "2026-12-15", phase: "PRE_OPEN" }),
		);
		unmount();

		// Live POST_CLOSE(2026-12-15)
		act(() => {
			useQueryClockStore.getState().setLiveBoundary("2026-12-15", "POST_CLOSE");
		});
		const livePost = render(<SignalsPage />, { wrapper: createWrapper() });
		fireEvent.change(await screen.findByLabelText("信号日期"), { target: { value: "2026-12-14" } });
		await screen.findByTestId("signal-plan-execution-panel");
		await user.click(screen.getByTestId("signal-batch-check-sig-e1-next"));
		await user.click(screen.getByRole("button", { name: "批量" }));
		await user.click(screen.getByTestId("signals-batch-compare-btn"));
		await waitFor(() =>
			expect(capturedSimRequests.at(-1)).toMatchObject({ as_of_date: "2026-12-15", phase: "POST_CLOSE" }),
		);
		livePost.unmount();

		// Live PRE_OPEN(2026-12-15) with a same-day non-trade deposit MUST stay PRE_OPEN
		act(() => {
			useQueryClockStore.getState().setLiveBoundary("2026-12-15", "PRE_OPEN");
		});
		server.use(
			http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ params, request }) => {
				const url = new URL(request.url);
				return HttpResponse.json({
					data: {
						snapshot: {
							account_id: String(params["accountId"]),
							account_type: "manual",
							as_of_date: url.searchParams.get("as_of_date") ?? "2026-12-15",
							valuation_complete: true,
							total_value: "260000.00",
							cash: { available: "218000.00", frozen: "0.00", settled: "218000.00", unsettled: "0.00" },
							positions: [],
						},
						events: [{ event_id: "evt-dep", event_type: "deposit", trade_date: "2026-12-15" }],
					},
				});
			}),
		);
		const liveDep = render(<SignalsPage />, { wrapper: createWrapper() });
		fireEvent.change(await screen.findByLabelText("信号日期"), { target: { value: "2026-12-14" } });
		await screen.findByTestId("signal-plan-execution-panel");
		await user.click(screen.getByTestId("signal-batch-check-sig-e1-next"));
		await user.click(screen.getByRole("button", { name: "批量" }));
		await user.click(screen.getByTestId("signals-batch-compare-btn"));
		await waitFor(() =>
			expect(capturedSimRequests.at(-1)).toMatchObject({ as_of_date: "2026-12-15", phase: "PRE_OPEN" }),
		);
		liveDep.unmount();

		// Live PRE_OPEN(2026-12-15) with a same-day sell fill MUST promote to POST_CLOSE
		server.use(
			http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ params, request }) => {
				const url = new URL(request.url);
				const historical = url.searchParams.get("ledger_view") === "historical";
				return HttpResponse.json({
					data: {
						snapshot: {
							account_id: String(params["accountId"]),
							account_kind: "manual",
							ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
							as_of: url.searchParams.get("as_of_date") ?? "2026-12-15",
							valuation_complete: true,
							total_value: "250000.00",
							cash: {
								available: historical ? "208000.00" : "238000.00",
								frozen: "0.00",
								settled: "238000.00",
								unsettled: "0.00",
							},
							positions: [],
						},
						events: historical ? [] : [{ event_id: "evt-sell", event_type: "sell", trade_date: "2026-12-15" }],
					},
				});
			}),
		);
		const liveSell = render(<SignalsPage />, { wrapper: createWrapper() });
		fireEvent.change(await screen.findByLabelText("信号日期"), { target: { value: "2026-12-14" } });
		await screen.findByTestId("signal-plan-execution-panel");
		await user.click(screen.getByTestId("signal-batch-check-sig-e1-next"));
		await user.click(screen.getByRole("button", { name: "批量" }));
		await user.click(screen.getByTestId("signals-batch-compare-btn"));
		await waitFor(() =>
			expect(capturedSimRequests.at(-1)).toMatchObject({ as_of_date: "2026-12-15", phase: "POST_CLOSE" }),
		);
		liveSell.unmount();

		// Historical POST_CLOSE(2026-12-14)
		act(() => {
			useQueryClockStore.getState().enterHistorical("2026-12-14", "POST_CLOSE");
		});
		render(<SignalsPage />, { wrapper: createWrapper() });
		await screen.findByTestId("signal-plan-execution-panel");
		await user.click(screen.getByTestId("signal-batch-check-sig-e1-next"));
		await user.click(screen.getByRole("button", { name: "批量" }));
		await user.click(screen.getByTestId("signals-batch-compare-btn"));
		await waitFor(() =>
			expect(capturedSimRequests.at(-1)).toMatchObject({ as_of_date: "2026-12-14", phase: "POST_CLOSE" }),
		);
	});
});

it("keeps an unknown plan read out of the new-plan path and retries the same account", async () => {
	const user = userEvent.setup();
	let failed = true;
	server.use(
		http.get("/api/v1/portfolio/signals/today", () =>
			HttpResponse.json({
				data: {
					signals: [EXIT_SIGNAL, BUY_SMIC_SIGNAL],
					signal_date: EXIT_SIGNAL.signal_date,
					active_strategy_count: 1,
					veto_count: 0,
				},
			}),
		),
		http.get("/api/v1/portfolio/signal-plans", () =>
			failed
				? HttpResponse.json({ detail: "temporarily unavailable" }, { status: 503 })
				: HttpResponse.json({ data: { plans: [], ledger_hash: "account-ledger:sha256:189c7d3e5f284f55" } }),
		),
	);
	render(
		<SignalsPage
			receipt={{ signalDate: BUY_SMIC_SIGNAL.signal_date, signalId: BUY_SMIC_SIGNAL.signal_id, accountId: "manual-a" }}
		/>,
		{ wrapper: createWrapper() },
	);
	const retry = await screen.findByRole("button", { name: "重新读取账户与计划" });
	expect(screen.queryByRole("checkbox", { name: /已成交/ })).toBeNull();
	failed = false;
	await user.click(retry);
	await waitFor(() => expect(screen.getByTestId("plan-confirm-checkbox")).toBeEnabled());
	expect(screen.getByTestId("signal-plan-execution-panel")).toHaveTextContent("中芯国际");
});

it.each([
	["book", "other request"],
	["book", "wrong signal"],
	["book", "wrong settlement"],
	["book", "wrong price"],
	["book", "wrong net cash"],
	["book", "leg price precision"],
	["book", "leg price syntax"],
	["book", "missing fee"],
	["book", "charges swapped"],
	["book", "wrong account"],
	["book", "earlier fill"],
	["book", "last 300"],
	["book", "last 300 after 503"],
	["book", "last 300 with response"],
	["undo-last-leg", "other request"],
	["undo-last-leg", "wrong original entry"],
] as const)(
	"keeps a lost %s locked on %s until the original key and plan agree, without a second POST",
	async (operation, mismatch) => {
		const reversing = operation === "undo-last-leg";
		const queued = mismatch.startsWith("last 300");
		const charged = mismatch === "charges swapped";
		const received = mismatch === "last 300 with response";
		let interrupted = mismatch === "last 300 after 503";
		const user = userEvent.setup();
		const account = "manual-a";
		const signal = { ...EXIT_SIGNAL, instrument_id: 771010, signal_id: "lost-receipt" };
		const plan = await upsertSignalPlan({
			plan_id: "lost-book",
			signal_id: signal.signal_id,
			account_id: account,
			signal_date: signal.signal_date,
			basis_close_date: "2026-10-14",
			earliest_executable_date: signal.signal_date,
			instrument_id: signal.instrument_id,
			side: "sell",
			planned_shares: 700,
			plan_price: 60,
		});
		await confirmSignalPlanLeg(plan.plan_id, { shares: 400, price: 60, executed_at: "10:15:00" });
		const first = await bookSignalPlanLeg(plan.plan_id);
		const confirmed = await confirmSignalPlanLeg(plan.plan_id, {
			shares: queued ? 300 : 200,
			price: 60,
			executed_at: "10:40:00",
		});
		const booked = await bookSignalPlanLeg(plan.plan_id);
		const undo = await undoLastSignalPlanLeg(plan.plan_id);
		const before = reversing
			? booked.plan
			: charged && confirmed.confirmed_pending
				? { ...confirmed, confirmed_pending: { ...confirmed.confirmed_pending, executed_at: "10:20:00" } }
				: confirmed;
		const updated = { ...(reversing ? undo.plan : booked.plan), plan_version: before.plan_version + 1 };
		const event = {
			event_id: reversing ? undo.restored_draft.reversal_entry_id : booked.booked_leg.manual_entry_id,
			event_type: reversing ? "reversal" : "sell",
			account_id: account,
			account_kind: "manual",
			signal_id: reversing ? null : signal.signal_id,
			instrument_id: reversing ? null : signal.instrument_id,
			quantity: reversing ? "0" : queued ? "300" : "2E+2",
			price: reversing ? "0.0000" : "60.0000",
			currency: "CNY",
			settlement_date: signal.signal_date,
			gross_amount: reversing ? "0.00" : queued ? "18000.00" : "12000.00",
			fees: charged ? "5.00" : "0.00",
			tax: charged ? "6.01" : "0.00",
			net_cash: reversing ? "0.00" : queued ? "18000.00" : charged ? "11988.99" : "12000.00",
			trade_date: signal.signal_date,
			executed_at: reversing ? null : "10:40:00",
			reverses_event_id: reversing ? booked.booked_leg.manual_entry_id : null,
		};
		let key: string | null = null;
		let verified = false;
		let writes = 0;
		const hash = () => (key ? "account-ledger:sha256:189c7d3e5f284f56" : "account-ledger:sha256:189c7d3e5f284f55");
		server.use(
			http.get("/api/v1/portfolio/signals/today", () => {
				if (key && interrupted) return HttpResponse.json({ detail: "unavailable" }, { status: 503 });
				return HttpResponse.json({
					data: {
						signals: [signal],
						signal_date: signal.signal_date,
						active_strategy_count: 1,
						veto_count: 0,
						has_package: true,
					},
				});
			}),
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
				HttpResponse.json({
					data: {
						snapshot: {
							account_id: account,
							account_kind: "manual",
							as_of: signal.signal_date,
							valuation_complete: true,
							total_value: "100000.00",
							ledger_hash: hash(),
							cash: { available: !!key !== reversing ? (queued ? "52000" : "46000") : "34000" },
							positions: [],
						},
						events: key
							? [
									{
										...event,
										idempotency_key: !verified && (queued || mismatch === "other request") ? "other-request" : key,
										...(!verified && mismatch === "wrong signal" ? { signal_id: "different" } : {}),
										...(!verified && mismatch === "wrong settlement" ? { settlement_date: "2026-10-16" } : {}),
										...(!verified && mismatch === "wrong price" ? { price: "60.0100" } : {}),
										...(!verified && mismatch === "wrong net cash" ? { net_cash: "11999.99" } : {}),
										...(!verified && mismatch === "missing fee" ? { fees: null } : {}),
										...(!verified && charged ? { fees: "6.01", tax: "5.00" } : {}),
										...(!verified && mismatch === "wrong account" ? { account_id: "manual-b" } : {}),
										...(!verified && mismatch === "earlier fill"
											? {
													event_id: first.booked_leg.manual_entry_id,
													quantity: "400",
													executed_at: "10:15:00",
												}
											: {}),
										...(!verified && mismatch === "wrong original entry" ? { reverses_event_id: "earlier" } : {}),
									},
								]
							: [],
					},
				}),
			),
			http.get("/api/v1/portfolio/signal-plans", () => {
				const badPrice =
					mismatch === "leg price precision" ? "60.000000000000001" : mismatch === "leg price syntax" ? "0x3c" : null;
				const reread =
					!verified && badPrice
						? {
								...updated,
								legs: updated.legs.map((leg) =>
									leg.leg_id === booked.booked_leg.leg_id ? { ...leg, price: badPrice } : leg,
								),
							}
						: updated;
				return HttpResponse.json({ data: { plans: [key ? reread : before], ledger_hash: hash() } });
			}),
			http.post(`/api/v1/portfolio/signal-plans/lost-book/${operation}`, async ({ request }) => {
				writes++;
				if (charged) posted = await request.json();
				key = request.headers.get("Idempotency-Key");
				if (received) return HttpResponse.json({ data: { ...booked, plan: updated } });
				return HttpResponse.error();
			}),
		);
		const receipt = queued
			? {
					accountId: account,
					signalId: signal.signal_id,
					signalDate: signal.signal_date,
					planId: plan.plan_id,
					version: before.plan_version,
					queueCount: 1,
				}
			: undefined;
		let posted: unknown;
		let view = render(<SignalsPage receipt={receipt} />, { wrapper: createWrapper() });
		let action = await screen.findByTestId(reversing ? "plan-undo-last-leg-btn" : "plan-book-leg-btn");
		await waitFor(() => expect(action).toBeEnabled());
		if (charged) {
			const fees = screen.getByLabelText("本笔费用（元）");
			for (const value of ["", "-1", "0.001", "1e3"]) {
				fireEvent.change(fees, { target: { value } });
				expect(action).toBeDisabled();
				fireEvent.keyDown(screen.getByLabelText("分笔成交时刻"), { key: "Enter" });
			}
			expect(writes).toBe(0);
			fireEvent.change(screen.getByLabelText("分笔成交时刻"), { target: { value: "10:40:00" } });
			fireEvent.change(fees, { target: { value: "5.00" } });
			fireEvent.change(screen.getByLabelText("本笔税额（元）"), { target: { value: "6.01" } });
			view.unmount();
			view = render(<SignalsPage receipt={receipt} />, { wrapper: createWrapper() });
			expect(await screen.findByLabelText("本笔费用（元）")).toHaveValue("5.00");
			expect(screen.getByLabelText("本笔税额（元）")).toHaveValue("6.01");
			expect(screen.getByLabelText("分笔成交时刻")).toHaveValue("10:40:00");
			action = screen.getByTestId("plan-book-leg-btn");
			await waitFor(() => expect(action).toBeEnabled());
			const time = screen.getByLabelText("分笔成交时刻");
			for (const key of [
				{ keyCode: 229 },
				{ isComposing: true },
				{ repeat: true },
				{ ctrlKey: true },
				{ altKey: true },
				{ shiftKey: true },
				{ metaKey: true },
			]) {
				expect(fireEvent.keyDown(time, { key: "Enter", ...key })).toBe(true);
			}
			expect(writes).toBe(0);
			fireEvent.keyDown(time, { key: "Enter" });
		} else await user.click(action);
		await waitFor(() =>
			expect(screen.getByTestId("signals-feedback")).toHaveTextContent(received ? "待核" : "结果未知"),
		);
		if (interrupted) {
			const retry = await screen.findByRole("button", { name: "重试读取信号" });
			interrupted = false;
			await user.click(retry);
		}
		if (queued) await screen.findByText(/当前 0 笔待核对/);
		await screen.findByRole("button", { name: "核对回执" });
		if (charged) expect(posted).toMatchObject({ fees: "5.00", tax: "6.01", executed_at: "10:40:00" });
		view.unmount();
		view = render(<SignalsPage receipt={receipt} />, { wrapper: createWrapper() });
		await waitFor(() => expect(screen.getByTestId("signal-plan-execution-panel")).toBeVisible());
		expect(screen.getByTestId("signal-plan-execution-panel")).toHaveTextContent("原回执尚未核实");
		expect(screen.queryByRole("group", { name: "上一笔登记回执" })).toBeNull();
		expect(screen.queryByText("下一笔草稿 · 未确认")).toBeNull();
		const verify = await screen.findByRole("button", { name: "核对回执" });
		expect(screen.getByTestId("plan-undo-last-leg-btn")).toBeDisabled();
		expect(screen.getByTestId("plan-confirm-checkbox")).toHaveAttribute("aria-disabled", "true");
		verified = true;
		await user.click(verify);
		await waitFor(() =>
			expect(screen.getByTestId("signals-feedback")).toHaveTextContent(
				`已核对${reversing ? "冲正" : "登记"}回执 ${event.event_id}`,
			),
		);
		if (charged) {
			expect(screen.getByTestId("signals-feedback")).toHaveTextContent("费用 ¥5.00 · 税额 ¥6.01 · 净额 ¥11988.99");
			expect(screen.getByRole("group", { name: "上一笔登记回执" })).toHaveTextContent("净额 ¥11,988.99");
		}
		if (!queued) expect(screen.getByTestId("plan-undo-last-leg-btn")).toBeEnabled();
		expect(screen.queryByRole("button", { name: "核对回执" })).toBeNull();
		if (!queued) expect(screen.getByTestId("plan-book-leg-btn")).toBeDisabled();
		if (mismatch === "wrong settlement" || mismatch === "wrong account" || mismatch === "wrong net cash") {
			view.unmount();
			verified = false;
			render(<SignalsPage />, { wrapper: createWrapper() });
			const receipt = await screen.findByRole("group", { name: "上一笔登记回执" });
			expect(receipt).toHaveTextContent("账本净额待核");
			expect(receipt).not.toHaveTextContent("¥");
		}
		if (reversing) {
			expect(screen.getByTestId("plan-undo-last-leg-btn")).toHaveTextContent("撤销第 1 笔");
			expect(screen.getByTestId("plan-draft-shares-input")).toHaveValue(200);
			view.unmount();
			render(<SignalsPage />, { wrapper: createWrapper() });
			await waitFor(() => {
				expect(screen.getByTestId("plan-draft-shares-input")).toHaveValue(200);
				expect(screen.getByTestId("plan-executed-at-input")).toHaveValue("10:40:00");
			});
		}
		expect(writes).toBe(1);
	},
);

it.each(["create", "confirm", "rejected confirmation"] as const)(
	"does not recreate a plan after an interrupted %s",
	async (lost) => {
		const user = userEvent.setup();
		const signal = {
			...BUY_SMIC_SIGNAL,
			signal_id: "new-uncertain",
			instrument_id: 771023,
			basis_close_date: "2026-10-14",
		};
		const account = "manual-a";
		const base = await upsertSignalPlan({
			plan_id: "sample",
			account_id: account,
			signal_id: signal.signal_id,
			strategy_id: signal.strategy_id,
			signal_date: signal.signal_date,
			basis_close_date: signal.basis_close_date,
			earliest_executable_date: signal.signal_date,
			instrument_id: signal.instrument_id,
			side: "buy",
			planned_shares: 300,
			plan_price: 95.64,
		});
		const confirmed = await confirmSignalPlanLeg(base.plan_id, { shares: 100, price: 95.64, executed_at: "10:21:00" });
		let planId = "";
		let creates = 0;
		let confirms = 0;
		let reads = 0;
		let exact = false;
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: { signals: [signal], signal_date: signal.signal_date, active_strategy_count: 1, veto_count: 0 },
				}),
			),
			http.get("/api/v1/portfolio/signal-plans", ({ request }) => {
				if (new URL(request.url).searchParams.get("account_id") !== account) return HttpResponse.error();
				if (creates) reads++;
				const result =
					lost === "confirm" || confirms > (lost === "rejected confirmation" ? 1 : 0)
						? { ...confirmed, plan_id: planId, plan_version: 2 }
						: { ...base, plan_id: planId };
				const mismatch =
					lost === "confirm"
						? { ...result, confirmed_pending: { ...result.confirmed_pending, executed_at: "10:29:00" } }
						: { ...result, plan_id: "someone-else" };
				const plans = !creates || reads === 1 ? [] : [exact ? result : mismatch];
				return HttpResponse.json({ data: { plans, ledger_hash: "account-ledger:sha256:189c7d3e5f284f55" } });
			}),
			http.post("/api/v1/portfolio/signal-plans", async ({ request }) => {
				creates++;
				const payload: unknown = await request.json();
				if (payload && typeof payload === "object" && "plan_id" in payload && typeof payload.plan_id === "string")
					planId = payload.plan_id;
				return lost === "create"
					? HttpResponse.error()
					: HttpResponse.json({ data: { ...base, plan_id: planId || "server-id" } });
			}),
			http.post("/api/v1/portfolio/signal-plans/:planId/confirm", ({ params }) => {
				confirms++;
				if (lost === "rejected confirmation" && confirms === 1)
					return HttpResponse.json({ detail: "invalid price" }, { status: 422 });
				if (lost === "confirm" || params["planId"] !== planId) return HttpResponse.error();
				return HttpResponse.json({ data: { ...confirmed, plan_id: planId, plan_version: 2 } });
			}),
		);
		render(
			<SignalsPage receipt={{ accountId: account, signalId: signal.signal_id, signalDate: signal.signal_date }} />,
			{
				wrapper: createWrapper(),
			},
		);
		await waitFor(() => expect(screen.getByTestId("plan-draft-shares-input")).toBeEnabled());
		fireEvent.change(screen.getByTestId("plan-draft-shares-input"), { target: { value: "100" } });
		fireEvent.change(screen.getByTestId("plan-executed-at-input"), { target: { value: "10:21:00" } });
		await user.click(screen.getByTestId("plan-confirm-checkbox"));
		await waitFor(() =>
			expect(screen.getByTestId("signals-feedback")).toHaveTextContent(
				lost === "rejected confirmation" ? "确认本笔成交失败" : "结果未知",
			),
		);
		expect(planId).not.toBe("");
		await waitFor(() => expect(reads).toBeGreaterThan(0));
		expect(screen.getByTestId("plan-confirm-checkbox")).toHaveAttribute("aria-disabled", "true");
		await user.click(screen.getByTestId("plan-confirm-checkbox"));
		await user.click(await screen.findByRole("button", { name: "核对回执" }));
		await waitFor(() => expect(reads).toBeGreaterThan(1));
		const retry = await screen.findByRole("button", { name: "核对回执" });
		expect(screen.getByTestId("plan-book-leg-btn")).toBeDisabled();
		expect(screen.getByTestId("plan-confirm-checkbox")).toHaveAttribute("aria-disabled", "true");
		await user.click(screen.getByRole("button", { name: "浏览" }));
		expect(screen.queryByTestId("signal-plan-execution-panel")).toBeNull();
		expect(screen.getByTestId(`signal-fill-btn-${signal.signal_id}`)).toBeDisabled();
		await user.click(screen.getByRole("button", { name: "核对" }));
		expect(screen.getByTestId("plan-confirm-checkbox")).toHaveAttribute("aria-disabled", "true");
		exact = true;
		expect(retry).not.toBeInTheDocument();
		await user.click(await screen.findByRole("button", { name: "核对回执" }));
		await waitFor(() => expect(screen.queryByText(/原回执尚未核实/)).toBeNull());
		expect(confirms).toBe(lost === "create" ? 0 : 1);
		if (lost !== "confirm") {
			await waitFor(() =>
				expect(screen.getByTestId("plan-confirm-checkbox")).not.toHaveAttribute("aria-disabled", "true"),
			);
			expect(screen.getByTestId("plan-draft-shares-input")).toHaveValue(100);
			expect(screen.getByTestId("plan-executed-at-input")).toHaveValue("10:21:00");
			await user.click(screen.getByTestId("plan-confirm-checkbox"));
		}
		await waitFor(() => expect(screen.getByTestId("plan-book-leg-btn")).toBeEnabled());
		expect(screen.getByTestId("plan-book-leg-btn")).toHaveTextContent("100 股");
		expect(confirms).toBe(lost === "rejected confirmation" ? 2 : 1);
		expect(creates).toBe(1);
	},
);

it("does not apply a delayed confirmation to another selected signal or its draft", async () => {
	const user = userEvent.setup();
	let resolve = () => {};
	const promise = new Promise<void>((resume) => {
		resolve = resume;
	});
	const signal = { ...EXIT_SIGNAL, instrument_id: 771011, signal_id: "delayed" };
	await upsertSignalPlan({
		plan_id: "delayed",
		account_id: "manual-a",
		signal_id: signal.signal_id,
		signal_date: signal.signal_date,
		basis_close_date: "2026-10-14",
		earliest_executable_date: signal.signal_date,
		instrument_id: signal.instrument_id,
		side: "sell",
		planned_shares: 700,
		plan_price: 60,
	});
	let reads = 0;
	let writes = 0;
	server.use(
		http.get("/api/v1/portfolio/signals/today", () =>
			HttpResponse.json({
				data: {
					signals: [signal, BUY_SMIC_SIGNAL],
					signal_date: signal.signal_date,
					active_strategy_count: 1,
					veto_count: 0,
				},
			}),
		),
		http.get("/api/v1/portfolio/signal-plans", () => {
			reads++;
		}),
		http.post("/api/v1/portfolio/signal-plans/delayed/confirm", async () => {
			writes++;
			await promise;
		}),
	);
	render(<SignalsPage />, { wrapper: createWrapper() });
	await waitFor(() => expect(screen.getByTestId("plan-draft-shares-input")).toHaveValue(700));
	const wasOnline = onlineManager.isOnline();
	try {
		onlineManager.setOnline(false);
		await user.click(screen.getByTestId("plan-confirm-checkbox"));
		await waitFor(() => expect(writes).toBe(1));
	} finally {
		onlineManager.setOnline(wasOnline);
	}
	await user.click(screen.getByText("中芯国际"));
	await waitFor(() => expect(screen.getByTestId("signal-plan-execution-panel")).toHaveTextContent("中芯国际"));
	fireEvent.change(screen.getByTestId("plan-draft-shares-input"), { target: { value: "113" } });
	const previous = reads;
	resolve();
	await waitFor(() => expect(reads).toBeGreaterThan(previous));
	await waitFor(() => expect(screen.getByTestId("signal-plan-execution-panel")).toBeVisible());
	expect(screen.getByTestId("plan-draft-shares-input")).toHaveValue(113);
	expect(screen.getByTestId("plan-book-leg-btn")).toBeDisabled();
	expect(screen.queryByText(/已确认本笔成交待登记/)).toBeNull();
});

it("keeps the old clock input on a stale withdrawal and only adopts the replacement after explicit reread", async () => {
	const user = userEvent.setup();
	const signal = { ...EXIT_SIGNAL, instrument_id: 771001, signal_id: "stale-tab-sell" };
	const account = "manual-a";
	const initial = await upsertSignalPlan({
		plan_id: "stale-tab-plan",
		signal_id: signal.signal_id,
		account_id: account,
		signal_date: signal.signal_date,
		basis_close_date: "2026-10-14",
		earliest_executable_date: signal.intended_trade_date,
		instrument_id: signal.instrument_id,
		side: "sell",
		planned_shares: 700,
		plan_price: 60,
	});
	const confirmed = await confirmSignalPlanLeg(initial.plan_id, { shares: 300, price: 60, executed_at: "10:10:00" });
	server.use(
		http.get("/api/v1/portfolio/signals/today", () =>
			HttpResponse.json({
				data: {
					signal_date: signal.signal_date,
					active_strategy_count: 1,
					veto_count: 0,
					signals: [signal],
				},
			}),
		),
	);
	render(<SignalsPage receipt={{ signalId: signal.signal_id, signalDate: signal.signal_date, accountId: account }} />, {
		wrapper: createWrapper(),
	});
	const withdraw = await screen.findByTestId("plan-withdraw-confirm-btn");
	const time = screen.getByTestId("plan-executed-at-input");
	fireEvent.change(time, { target: { value: "10:11:00" } });
	fireEvent.change(screen.getByLabelText("本笔费用（元）"), { target: { value: "5.00" } });
	expect(screen.getByTestId("plan-book-leg-btn")).toHaveTextContent("300 股");
	await withdrawSignalPlanConfirm(initial.plan_id, {
		account_id: account,
		expected_plan_version: confirmed.plan_version,
	});
	await confirmSignalPlanLeg(initial.plan_id, { shares: 200, price: 59, executed_at: "10:20:00" });
	await user.click(withdraw);
	const retry = await screen.findByRole("button", { name: "重新核对计划" });
	expect(screen.getByTestId("signal-plan-execution-panel")).toHaveTextContent(/账本或计划已冲突.*未写入动作.*10:11:00/);
	expect(withdraw).toBeDisabled();
	expect(screen.getByTestId("signal-quantity-headline")).toHaveTextContent("旧版计划");
	expect(screen.getByTestId("plan-book-leg-btn")).toBeDisabled();
	await user.click(retry);
	await waitFor(() => expect(screen.getByTestId("plan-book-leg-btn")).toHaveTextContent("200 股"));
	expect(screen.getByTestId("plan-executed-at-input")).toHaveValue("10:20:00");
	expect(screen.getByLabelText("本笔费用（元）")).toHaveValue("");
	expect(screen.getByTestId("plan-book-leg-btn")).toBeDisabled();
	expect(screen.getByText(/计划版本或业务时点已变/)).toBeVisible();
	expect(screen.queryByRole("button", { name: "重新核对计划" })).toBeNull();
});

it.each(["current", "stale"] as const)(
	"creates a first same-day plan, cancels deletion and checks a %s version on explicit deletion",
	async (version) => {
		const user = userEvent.setup();
		const deletions: URL[] = [];
		let deleted = false;
		const signal = {
			...BUY_SMIC_SIGNAL,
			signal_id: "brand-new-smic",
			instrument_id: 771002,
			basis_close_date: "2026-10-14",
		};
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: signal.signal_date,
						active_strategy_count: 1,
						veto_count: 0,
						signals: [signal],
					},
				}),
			),
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
				HttpResponse.json({
					data: {
						snapshot: {
							account_id: "manual-a",
							account_kind: "manual",
							as_of: signal.signal_date,
							valuation_complete: true,
							total_value: "250000.00",
							ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
							cash: { available: "0.00", frozen: "0.00", settled: "0.00", unsettled: "0.00" },
							positions: [],
						},
						events: [],
					},
				}),
			),
			http.get("/api/v1/portfolio/signal-plans", () => {
				if (deleted)
					return HttpResponse.json({ data: { plans: [], ledger_hash: "account-ledger:sha256:189c7d3e5f284f55" } });
			}),
			http.delete("/api/v1/portfolio/signal-plans/:planId", ({ request, params }) => {
				const url = new URL(request.url);
				deletions.push(url);
				const guard = url.searchParams;
				if (guard.get("account_id") !== "manual-a" || !guard.has("expected_plan_version"))
					return HttpResponse.json({ detail: "missing guard" }, { status: 422 });
				// In the stale case a second tab advanced this fixture's version after withdrawal.
				if (guard.get("expected_plan_version") !== (version === "stale" ? "3" : "2"))
					return HttpResponse.json({ detail: "conflict" }, { status: 409 });
				deleted = true;
				return HttpResponse.json({ data: { deleted: true, deleted_id: params["planId"] } });
			}),
		);
		render(
			<SignalsPage receipt={{ signalId: signal.signal_id, signalDate: signal.signal_date, accountId: "manual-a" }} />,
			{ wrapper: createWrapper() },
		);
		const confirm = await screen.findByTestId("plan-confirm-checkbox");
		await waitFor(() => expect(screen.getByTestId("plan-draft-shares-input")).toHaveValue(0));
		expect(confirm).toHaveAttribute("aria-disabled", "true");
		fireEvent.change(screen.getByTestId("plan-draft-shares-input"), { target: { value: "100" } });
		fireEvent.change(screen.getByTestId("plan-executed-at-input"), { target: { value: "10:21:00" } });
		await user.click(confirm);
		const withdraw = await screen.findByTestId("plan-withdraw-confirm-btn");
		expect(screen.getByTestId("plan-draft-shares-input")).toHaveValue(100);
		expect(screen.getByTestId("signal-plan-execution-panel")).toHaveTextContent("依据 2026-10-14");
		expect(screen.queryByTestId("plan-delete-pending-btn")).toBeNull();
		await user.click(withdraw);
		const remove = await screen.findByTestId("plan-delete-pending-btn");
		await user.click(remove);
		expect(deletions).toHaveLength(0);
		const prompt = await screen.findByRole("alertdialog");
		expect(prompt).toHaveTextContent(/manual-a.*中芯国际.*100 股/);
		await user.click(within(prompt).getByRole("button", { name: "取消" }));
		expect(screen.queryByRole("alertdialog")).toBeNull();
		expect(deletions).toHaveLength(0);
		await user.click(remove);
		await user.click(screen.getByRole("button", { name: "确认删除" }));
		if (version === "stale") {
			await screen.findByRole("button", { name: "重新核对计划" });
			expect(remove).toBeDisabled();
		} else {
			await waitFor(() => expect(screen.queryByTestId("plan-delete-pending-btn")).toBeNull());
			expect(screen.getByTestId("signals-feedback")).toHaveTextContent("已删除未入账执行计划");
		}
		expect(deletions).toHaveLength(1);
		expect(deletions[0]?.searchParams.get("account_id")).toBe("manual-a");
		expect(deletions[0]?.searchParams.get("expected_plan_version")).toBe("2");
		expect(screen.getByTestId("signal-plan-execution-panel")).toHaveTextContent("中芯国际");
	},
);

it.each([
	["688981.SH", 99500, 45, 0],
	["688981.SH", 100000, 45, 200],
	["688981.SH", 100500, 45, 201],
	["688981.SH", 100000, 47.14, 349],
	["688981.SH", 100000, 44, 0],
	["920001.BJ", 50500, 45, 101],
	["600519.SH", 100500, 45, 200],
	["510300.SH", 100500, 45, 200],
] as const)(
	"limits fresh buys for %s, equity %d, stop %d to %d",
	(instrumentCode, totalEquity, stopPrice, expected) => {
		const result = buildPlanComparisonMatrix({
			instrumentCode,
			side: "buy",
			totalEquity,
			stopPrice,
			planPrice: 50,
			draftPrice: 50,
			plannedShares: 500,
			draftShares: 500,
		});
		expect(result.shrink?.shares ?? null).toBe(expected);
	},
);

it.each([
	[1012.03, true],
	[1012.04, true],
	[1012.03, false],
] as const)(
	"shows the 7.04 ETF fee and guards both exports with exactly %s available, valuation complete %s",
	async (cash, complete) => {
		const user = userEvent.setup();
		const row = {
			...BUY_SMIC_SIGNAL,
			signal_id: "fee-etf",
			instrument_id: 510300,
			ticker: "510300.SH",
			name: "沪深300ETF",
			asset_class: "etf",
			price_increment: 0.001,
			reference_price: 10.05,
		};
		await upsertSignalPlan({
			plan_id: "fee",
			account_id: "manual-a",
			signal_id: row.signal_id,
			signal_date: row.signal_date,
			basis_close_date: "2026-10-14",
			earliest_executable_date: row.signal_date,
			instrument_id: row.instrument_id,
			side: "buy",
			planned_shares: 100,
			plan_price: 10.05,
			stop_price: 10,
		});
		const short = cash === 1012.03;
		const hash = "account-ledger:sha256:189c7d3e5f284f55";
		const order = {
			instrument_id: 510300,
			plan_id: "fee",
			ticker: row.ticker,
			name: row.name,
			side: "buy",
			quantity: 100,
			price: "10.05",
			price_increment: "0.001",
			estimated_fee: "7.04",
		};
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signals: [row],
						signal_date: row.signal_date,
						active_strategy_count: 1,
						veto_count: 0,
						lake_generation_id: 18,
					},
				}),
			),
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
				HttpResponse.json({
					data: {
						snapshot: {
							account_id: "manual-a",
							account_kind: "manual",
							as_of: row.signal_date,
							valuation_complete: complete,
							total_value: "100000.00",
							ledger_hash: hash,
							cash: { available: String(cash) },
							positions: [],
						},
						events: [],
					},
				}),
			),
			http.post<Record<string, string>, { phase: string; as_of_date: string }>(
				"/api/v1/portfolio/signals/batch-simulate",
				async ({ request }) => {
					const { phase, as_of_date } = await request.json();
					return HttpResponse.json({
						data: {
							phase,
							as_of_date,
							account_id: "manual-a",
							lake_generation_id: 18,
							ledger_hash: hash,
							starting_cash: cash,
							baseline_confirmed_cash: cash,
							full_batch_cash: cash - 1005,
							buys_first_cash: cash - 1005,
							leave_one_out_cash_options: [
								{ ...order, fixed_cash_delta: 0, cash_after_removing: cash, removable_shares: 100 },
							],
							order_check: {
								signal_date: row.signal_date,
								fee_rate: "0.007",
								required_cash: "1012.04",
								pending_buy_reserve: "0",
								shortfall: short ? "0.01" : "0",
								reasons: [
									...(complete ? [] : ["第 1 行 510300.SH 账户估值不完整。无法核算风险预算和行业上限"]),
									...(short ? ["可用现金缺 0.01 元。未登记卖款不计入"] : []),
								],
								rows: [order],
							},
						},
					});
				},
			),
		);
		render(
			<SignalsPage
				initialViewMode="batch"
				receipt={{ accountId: "manual-a", signalId: row.signal_id, signalDate: row.signal_date }}
			/>,
			{ wrapper: createWrapper() },
		);
		const select = await screen.findByTestId("signal-batch-check-fee-etf");
		fireEvent.change(screen.getByLabelText("指令预估费率百分比"), { target: { value: "0.70" } });
		await user.click(select);
		const summary = screen.getByTestId("signals-order-check");
		await waitFor(() => expect(summary).toHaveTextContent(short ? "可用现金缺 0.01 元" : "100 × 10.050"));
		for (const id of ["signals-basket-copy-btn", "signals-basket-export-csv-btn"]) {
			if (short) expect(screen.getByTestId(id)).toBeDisabled();
			else expect(screen.getByTestId(id)).toBeEnabled();
		}
		expect(summary).toHaveTextContent("含费共需 ¥1012.04");
		if (!short) expect(summary).toHaveTextContent("预估费用 ¥7.04");
		if (!complete) {
			const limits = within(summary).getByText(/查看 2 项限制/);
			expect(limits).toBeVisible();
			await user.click(limits);
			expect(within(summary).getByRole("list")).toHaveTextContent("第 1 行 510300.SH 账户估值不完整");
		}
	},
);

const basketSignal = { ...BUY_SMIC_SIGNAL, signal_id: "waiting", instrument_id: 688981, reference_price: 50 };

function createBasketPlan(accountId: string, plannedShares: number) {
	const row = basketSignal;
	return upsertSignalPlan({
		plan_id: `waiting-${accountId}`,
		account_id: accountId,
		signal_id: row.signal_id,
		strategy_id: row.strategy_id,
		signal_date: row.signal_date,
		basis_close_date: "2026-10-14",
		earliest_executable_date: row.signal_date,
		instrument_id: row.instrument_id,
		side: "buy",
		planned_shares: plannedShares,
		plan_price: 50,
		stop_price: 48,
	});
}

function observeOrderDownloads() {
	const files: Blob[] = [];
	onTestFinished(() => {
		vi.restoreAllMocks();
	});
	vi.spyOn(URL, "createObjectURL").mockImplementation((value) => {
		if (value instanceof Blob) files.push(value);
		return "blob:order";
	});
	vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
	vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
	return files;
}

it("blocks both exports of a selected 700-share plan until the missing 300-share confirmation is verified", async () => {
	const user = userEvent.setup();
	const row = basketSignal;
	const original = await createBasketPlan("manual-a", 700);
	const confirmed = await confirmSignalPlanLeg(original.plan_id, { shares: 300, price: 50, executed_at: "10:15:00" });
	let latest = false;
	let writes = 0;
	const checks: unknown[] = [];
	const files = observeOrderDownloads();
	server.use(
		http.get("/api/v1/portfolio/signals/today", () =>
			HttpResponse.json({
				data: {
					signals: [row, EXIT_SIGNAL],
					signal_date: row.signal_date,
					active_strategy_count: 1,
					veto_count: 0,
					lake_generation_id: 0,
				},
			}),
		),
		http.get("/api/v1/portfolio/signal-plans", () =>
			HttpResponse.json({
				data: {
					plans: [latest ? { ...confirmed, plan_version: 2 } : original],
					ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
				},
			}),
		),
		http.post("/api/v1/portfolio/signal-plans/waiting-manual-a/confirm", () => {
			writes++;
			return HttpResponse.error();
		}),
		http.post("/api/v1/portfolio/signals/batch-simulate", async ({ request }) => {
			checks.push(await request.clone().json());
		}),
	);
	render(
		<SignalsPage
			initialViewMode="batch"
			receipt={{ accountId: "manual-a", signalId: row.signal_id, signalDate: row.signal_date }}
		/>,
		{ wrapper: createWrapper() },
	);
	const select = await screen.findByTestId("signal-batch-check-waiting");
	await user.click(select);
	const summary = screen.getByTestId("signals-order-check");
	await waitFor(() => expect(summary).toHaveTextContent("700 × 50.00"));
	const before = checks.length;
	fireEvent.change(screen.getByTestId("plan-draft-shares-input"), { target: { value: "300" } });
	await user.click(screen.getByTestId("plan-confirm-checkbox"));
	await screen.findByRole("button", { name: "核对回执" });
	await user.click(screen.getByRole("button", { name: "浏览" }));
	expect(select).toBeChecked();
	for (const id of ["signals-basket-copy-btn", "signals-basket-export-csv-btn"]) {
		const button = screen.getByTestId(id);
		await user.click(button);
		expect(button).toBeDisabled();
	}
	const peer = screen.getByTestId("signal-batch-check-sig-exit-700");
	await user.click(peer);
	expect(peer).toBeChecked();
	expect(summary).toHaveTextContent(/688981\.SH.*回执尚未核实/);
	expect(screen.getByTestId("signals-basket-copy-btn")).toBeDisabled();
	await user.click(peer);
	expect(select).toBeChecked();
	expect(checks).toHaveLength(before);
	expect(files).toHaveLength(0);
	expect(await navigator.clipboard.readText()).not.toContain(",700,");
	await user.click(screen.getByRole("button", { name: "批量" }));
	expect(screen.getByTestId("signals-save-batch-draft-btn")).toBeDisabled();
	expect(screen.getByTestId("signals-batch-compare-btn")).toBeDisabled();
	latest = true;
	await user.click(await screen.findByRole("button", { name: "核对回执" }));
	await waitFor(() => expect(summary).toHaveTextContent("400 × 50.00"));
	await user.click(screen.getByTestId("signals-basket-copy-btn"));
	await waitFor(async () => expect(await navigator.clipboard.readText()).toContain("688981.SH,买入,400,50.00"));
	await user.click(screen.getByTestId("signals-basket-export-csv-btn"));
	await waitFor(() => expect(files).toHaveLength(1));
	expect(await files[0]?.text()).toContain("688981.SH,买入,400,50.00");
	expect(checks.slice(-2)).toEqual(
		Array(2).fill(
			expect.objectContaining({
				items: [
					expect.objectContaining({
						expected_plan_version: 2,
						remaining_unconfirmed_shares: 400,
						confirmed_pending_shares: 300,
					}),
				],
			}),
		),
	);
	expect(writes).toBe(1);
});

it("blocks new basket selection while confirmation is in flight only for the originating account", async () => {
	const user = userEvent.setup();
	const row = basketSignal;
	const accountIds = ["manual-a", "manual-b"];
	await createBasketPlan("manual-a", 700);
	await createBasketPlan("manual-b", 500);
	let finish = () => {};
	const pending = new Promise<void>((resolve) => {
		finish = resolve;
	});
	onTestFinished(() => finish());
	let writes = 0;
	server.use(
		http.get("/api/v1/portfolio/accounts", () =>
			HttpResponse.json({
				data: {
					accounts: accountIds.map((id) => ({
						account_id: id,
						account_name: id,
						kind: "manual",
						currency: "CNY",
						event_count: 1,
					})),
				},
			}),
		),
		http.get("/api/v1/portfolio/accounts/manual-b/ledger", () =>
			HttpResponse.json({
				data: {
					snapshot: {
						account_id: "manual-b",
						account_kind: "manual",
						as_of: row.signal_date,
						valuation_complete: true,
						total_value: "100000.00",
						ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
						cash: { available: "80000" },
						positions: [],
					},
					events: [],
				},
			}),
		),
		http.get("/api/v1/portfolio/signals/today", () =>
			HttpResponse.json({
				data: {
					signals: [row],
					signal_date: row.signal_date,
					active_strategy_count: 1,
					veto_count: 0,
					lake_generation_id: 0,
				},
			}),
		),
		http.post("/api/v1/portfolio/signal-plans/waiting-manual-a/confirm", async () => {
			writes++;
			await pending;
			return HttpResponse.error();
		}),
	);
	render(<SignalsPage receipt={{ accountId: "manual-a", signalId: row.signal_id, signalDate: row.signal_date }} />, {
		wrapper: createWrapper(),
	});
	await waitFor(() => expect(screen.getByTestId("plan-draft-shares-input")).toHaveValue(700));
	fireEvent.change(screen.getByTestId("plan-draft-shares-input"), { target: { value: "300" } });
	await user.click(screen.getByTestId("plan-confirm-checkbox"));
	await waitFor(() => expect(writes).toBe(1));
	await user.click(screen.getByRole("button", { name: "浏览" }));
	const select = () => screen.getByTestId("signal-batch-check-waiting");
	await user.click(select());
	expect(select()).not.toBeChecked();
	expect(select()).toHaveAttribute("aria-disabled", "true");
	const account = screen.getByLabelText("对照 Manual 账户");
	await user.selectOptions(account, "manual-b");
	await waitFor(() => expect(select()).not.toHaveAttribute("aria-disabled", "true"));
	await user.click(select());
	await waitFor(() => expect(screen.getByTestId("signals-order-check")).toHaveTextContent("500 × 50.00"));
	expect(screen.getByTestId("signals-basket-export-csv-btn")).toBeEnabled();
	await user.selectOptions(account, "manual-a");
	await waitFor(() => expect(select()).toHaveAttribute("aria-disabled", "true"));
	expect(select()).not.toBeChecked();
	finish();
	await user.click(screen.getByRole("button", { name: "核对" }));
	await screen.findByRole("button", { name: "核对回执" });
	expect(select()).toHaveAttribute("aria-disabled", "true");
	expect(writes).toBe(1);
});

it.each(["copy", "download"] as const)(
	"invalidates a %s recheck and its old handler when the selected receipt becomes pending",
	async (action) => {
		userEvent.setup();
		const files = observeOrderDownloads();
		await navigator.clipboard.writeText("unchanged");
		const row = basketSignal;
		const plan = await createBasketPlan("manual-a", 700);
		const { result, rerender } = renderHook(
			({ pending }: { pending: boolean }) =>
				useSignalsBatchBasket({
					ledgerHash: "ledger-1",
					generation: 0,
					factsPending: false,
					factsFailed: false,
					retryFacts: () => undefined,
					signalDate: row.signal_date,
					effectiveManualId: "manual-a",
					effectiveStartingCash: 80_885,
					effectiveCapitalNum: 100_000,
					riskPctStr: "1",
					signals: [row],
					selectedSignal: row,
					selectedPlan: plan,
					initialSelection: [row.signal_id],
					hasPendingReceipt: (id) => pending && id === row.signal_id,
					getPlanForSignal: () => plan,
					getPlanForRow: () => ({ entry: "50", stop: "48", target: "55" }),
					onFeedback: () => undefined,
				}),
			{ wrapper: createWrapper(), initialProps: { pending: false } },
		);
		await waitFor(() => expect(result.current.exportableBasketRows[0]?.quantity).toBe(700));
		let finish = () => {};
		const hold = new Promise<void>((resolve) => {
			finish = resolve;
		});
		onTestFinished(() => finish());
		let rechecks = 0;
		server.use(
			http.post("/api/v1/portfolio/signals/batch-simulate", async () => {
				rechecks++;
				await hold;
			}),
		);
		const issue = action === "copy" ? result.current.handleCopyBasketClipboard : result.current.handleDownloadBasketCsv;
		let running: Promise<void> | undefined;
		await act(async () => {
			running = issue();
			await waitFor(() => expect(rechecks).toBe(1));
		});
		rerender({ pending: true });
		expect(result.current.exportableBasketRows).toHaveLength(0);
		await act(async () => {
			finish();
			await running;
		});
		expect(await navigator.clipboard.readText()).toBe("unchanged");
		expect(files).toHaveLength(0);
		await act(async () => {
			await issue();
		});
		expect(rechecks).toBe(1);
		expect(await navigator.clipboard.readText()).toBe("unchanged");
		expect(files).toHaveLength(0);
		// The investor can remove the unverified row, but no operation may silently restore it.
		act(() => result.current.toggleBatchSelection(row.signal_id));
		expect(result.current.batchSelectedIds).toEqual([]);
		act(() => result.current.toggleBatchSelection(row.signal_id));
		act(() => result.current.restoreToBatch(row.signal_id));
		expect(result.current.batchSelectedIds).toEqual([]);
		rerender({ pending: false });
		act(() => result.current.toggleBatchSelection(row.signal_id));
		await waitFor(() => expect(result.current.exportableBasketRows[0]?.quantity).toBe(700));
		const restored = rechecks;
		await act(async () => {
			await issue();
		});
		expect(rechecks).toBe(restored);
	},
);

it("adopts 349 shares from a 500-share plan and rechecks that exact quantity for copy", async () => {
	const user = userEvent.setup();
	const row = {
		...BUY_SMIC_SIGNAL,
		signal_id: "reduce",
		instrument_id: 688981,
		reference_price: 50,
		manual_industry_weight: 0,
	};
	await upsertSignalPlan({
		plan_id: "p-reduce",
		account_id: "manual-a",
		signal_date: row.signal_date,
		signal_id: row.signal_id,
		strategy_id: row.strategy_id,
		basis_close_date: "2026-10-14",
		earliest_executable_date: row.signal_date,
		instrument_id: 688981,
		side: "buy",
		planned_shares: 500,
		plan_price: 50,
		stop_price: 47.14,
	});
	server.use(
		http.get("/api/v1/portfolio/signals/today", () =>
			HttpResponse.json({
				data: {
					signals: [row],
					signal_date: row.signal_date,
					active_strategy_count: 1,
					veto_count: 0,
					lake_generation_id: 0,
				},
			}),
		),
	);
	render(<SignalsPage receipt={{ accountId: "manual-a", signalId: "reduce", signalDate: row.signal_date }} />, {
		wrapper: createWrapper(),
	});
	const shrink = await screen.findByTestId("plan-shrink-1r-btn");
	await waitFor(() => expect(shrink).toBeEnabled());
	const quantity = screen.getByTestId("plan-draft-shares-input");
	fireEvent.change(screen.getByLabelText("替代止损申报价"), { target: { value: "47.15" } });
	fireEvent.change(quantity, { target: { value: "199" } });
	expect(quantity).not.toHaveAttribute("aria-invalid", "true");
	expect(screen.getByTestId("plan-confirm-checkbox")).not.toHaveAttribute("aria-disabled", "true");
	const substitute = screen.getByRole("button", { name: "按替代止损复算" });
	expect(substitute).toBeDisabled();
	expect(screen.getByTestId("signal-plan-execution-panel")).toHaveTextContent("新买入须从 200 股起");
	fireEvent.change(quantity, { target: { value: "200" } });
	expect(substitute).toBeEnabled();
	fireEvent.change(quantity, { target: { value: "500" } });
	await user.click(screen.getByTestId("plan-shrink-1r-btn"));
	expect(screen.getByTestId("plan-draft-shares-input")).toHaveValue(349);
	expect(
		screen.getByTestId("signal-plan-execution-panel").querySelector('a[href*="portfolio/risk"]')?.getAttribute("href"),
	).toContain("shares=349");
	await user.click(screen.getByRole("button", { name: "批量" }));
	await user.click(screen.getByTestId("signal-batch-check-reduce"));
	await waitFor(() => expect(screen.getByTestId("signals-order-check")).toHaveTextContent("349 × 50.00"));
	expect(screen.getByTestId("signals-save-batch-draft-btn")).toBeDisabled();
	await user.clear(screen.getByLabelText("指令预估费率百分比"));
	await user.type(screen.getByLabelText("指令预估费率百分比"), "0.70");
	await waitFor(() => expect(screen.getByTestId("signals-order-check")).toHaveTextContent("17572.15"));
	const copy = screen.getByTestId("signals-basket-copy-btn");
	await waitFor(() => expect(copy).toBeEnabled());
	await user.click(copy);
	await waitFor(async () => expect(await navigator.clipboard.readText()).toContain("349"));
	expect(await navigator.clipboard.readText()).not.toContain(",500,");
	await user.click(screen.getByTestId("signals-batch-compare-btn"));
	await user.click(await screen.findByRole("button", { name: /暂不执行余量/ }));
	const restore = await screen.findByRole("button", { name: /恢复.*未确认余量/ });
	expect(restore).toHaveTextContent("已暂不计入 349 股");
	await user.click(restore);
	await waitFor(() => expect(screen.getByTestId("signals-order-check")).toHaveTextContent("17572.15"));
	await user.clear(screen.getByLabelText("指令预估费率百分比"));
	await user.type(screen.getByLabelText("指令预估费率百分比"), "0.00001");
	expect(copy).toBeDisabled();
	expect(screen.getByTestId("signals-order-check")).toHaveTextContent("最多 4 位小数");
});

it("keeps the original stop when an alternative removes three yuan of risk", () => {
	const result = buildPlanComparisonMatrix({
		instrumentCode: "688981.SH",
		side: "buy",
		totalEquity: 250000,
		planPrice: 95.64,
		draftPrice: 95.64,
		plannedShares: 200,
		draftShares: 200,
		stopPrice: 83.14,
		originalStop: 83.125,
	});
	expect(result.rows[2]).toMatchObject({
		vsOriginal: "−¥3",
		original: "¥2,503 (1.0012%)",
		currentTrial: "¥2,500 (1.0000%)",
	});
});
