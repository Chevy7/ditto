import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as instruments from "@/entities/instrument";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { manualAccountChoice } from "../../accounts/hooks/use-manual-account-choice";
import { SignalsPage } from "./signals-page";

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

const SAMPLE_SIGNAL = {
	signal_id: "sig-12",
	strategy_id: "strat-v3-1",
	strategy_name: "动量轮动 v3",
	signal_date: "2026-10-15",
	intended_trade_date: "2026-10-16",
	instrument_id: 1000012,
	ticker: "600036.SH",
	name: "招商银行",
	industry: "银行",
	direction: "buy" as const,
	rank: 1,
	score: 0.91,
	target_weight: 0.2,
	paper_current_weight: 0.0,
	manual_current_weight: 0.0,
	weight_delta_vs_manual: 0.2,
	reference_price: 12.0,
	is_suspended: false,
	is_one_word_limit: false,
	has_recent_unlock_30d: false,
	is_vetoed: false,
	veto_reason_code: null,
};

afterEach(() => {
	manualAccountChoice.setState(undefined);
	server.resetHandlers();
	useQueryClockStore.getState().reset();
	vi.restoreAllMocks();
});

async function selectMainAccount() {
	await screen.findByRole("option", { name: /Manual · (manual-a|主实盘账本)/ });
	fireEvent.change(screen.getByLabelText("对照 Manual 账户"), { target: { value: "manual-a" } });
	await waitFor(() => expect(screen.getByTestId("signal-fill-btn-sig-12")).toBeEnabled());
}

describe("同一信号的否决归属", () => {
	let reads: number;
	const openVeto = async () => {
		await waitFor(() => expect(screen.getByTestId("signal-veto-btn-sig-12")).toBeEnabled());
		fireEvent.click(screen.getByTestId("signal-batch-check-sig-12"));
		fireEvent.click(screen.getByTestId("signal-veto-btn-sig-12"));
		await screen.findByTestId("signal-veto-preview-box");
	};
	beforeEach(() => {
		useQueryClockStore.getState().setLiveBoundary(SAMPLE_SIGNAL.signal_date, "POST_CLOSE");
		reads = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: ["manual-a", "manual-b"].map((id) => ({ account_id: id, account_name: id, kind: "manual" })),
					},
				}),
			),
			http.get("/api/v1/portfolio/signals/today", ({ request }) => {
				const signal_date = new URL(request.url).searchParams.get("signal_date");
				reads++;
				return HttpResponse.json({
					data: { signal_date, active_strategy_count: 1, veto_count: 0, signals: [{ ...SAMPLE_SIGNAL, signal_date }] },
				});
			}),
		);
	});

	it.each(["账户", "日期"] as const)("切换%s后，旧否决回执不清新草稿、不移除同股勾选", async (axis) => {
		let release: (() => void) | null = null;
		server.use(
			http.post("/api/v1/portfolio/signals/veto", async () => {
				await new Promise<void>((resolve) => {
					release = resolve;
				});
				return HttpResponse.json(
					{ data: { ...SAMPLE_SIGNAL, account_id: "manual-a", veto_reason_code: "ICT_LiquiditySweep" } },
					{ status: 201 },
				);
			}),
		);
		render(<SignalsPage initialViewMode="browse" />, { wrapper: createWrapper() });
		await selectMainAccount();
		await openVeto();
		fireEvent.click(screen.getByTestId("signal-veto-submit"));
		await waitFor(() => expect(release).not.toBeNull());
		if (axis === "账户") fireEvent.change(screen.getByLabelText("对照 Manual 账户"), { target: { value: "manual-b" } });
		else fireEvent.change(screen.getByLabelText("信号日期"), { target: { value: "2026-10-14" } });
		await openVeto();
		fireEvent.change(screen.getByLabelText("否决备注"), { target: { value: "保留这份新草稿" } });
		expect(screen.getByTestId("signal-veto-submit")).toBeEnabled();
		const before = reads;
		act(() => release?.());
		await waitFor(() => expect(reads).toBeGreaterThan(before));
		expect(screen.getByLabelText("否决备注")).toHaveValue("保留这份新草稿");
		expect(screen.getByTestId("signal-batch-check-sig-12")).toBeChecked();
		expect(screen.queryByTestId("signal-unveto-btn-sig-12")).toBeNull();
		expect(screen.queryByText(/已记录信号否决/)).toBeNull();
		await waitFor(() => expect(screen.getByTestId("signal-veto-submit")).toBeEnabled());
	});

	it("keeps a late manual fill failure out of the second account on the same signal", async () => {
		let release = () => {};
		const failed = new Promise<void>((resolve) => {
			release = resolve;
		});
		const writes: string[] = [];
		server.use(
			http.post("/api/v1/portfolio/accounts/:accountId/events", async ({ params }) => {
				writes.push(String(params["accountId"]));
				await failed;
				return HttpResponse.json({ detail: "late" }, { status: 503 });
			}),
		);
		render(<SignalsPage />, { wrapper: createWrapper() });
		await selectMainAccount();
		fireEvent.click(screen.getByTestId("signal-fill-btn-sig-12"));
		fireEvent.click(screen.getByTestId("signal-fill-submit"));
		await waitFor(() => expect(writes).toEqual(["manual-a"]));
		fireEvent.change(screen.getByLabelText("对照 Manual 账户"), { target: { value: "manual-b" } });
		await waitFor(() => expect(screen.getByTestId("signal-fill-btn-sig-12")).toBeEnabled());
		fireEvent.click(screen.getByTestId("signal-fill-btn-sig-12"));
		release();
		await waitFor(() => expect(screen.getByTestId("signal-fill-submit")).toBeEnabled());
		expect(screen.getByTestId("signal-fill-target-account")).toHaveTextContent("manual-b");
		expect(screen.queryByTestId("signals-feedback")).toBeNull();
		expect(writes).toEqual(["manual-a"]);
	});

	it("甲户否决后切乙户，甲户的撤销回执不在乙户恢复勾选", async () => {
		let release: (() => void) | null = null;
		let target = "";
		server.use(
			http.delete("/api/v1/portfolio/signals/veto", async ({ request }) => {
				target = new URL(request.url).searchParams.get("account_id") ?? "";
				await new Promise<void>((resolve) => {
					release = resolve;
				});
				return HttpResponse.json({ data: { deleted: true, deleted_id: "veto-20261015-1" } });
			}),
		);
		render(<SignalsPage initialViewMode="browse" />, { wrapper: createWrapper() });
		await selectMainAccount();
		await openVeto();
		fireEvent.click(screen.getByTestId("signal-veto-submit"));
		await waitFor(() => expect(screen.getByTestId("signal-unveto-btn-sig-12")).toBeEnabled());
		expect(screen.getByTestId("signal-batch-check-sig-12")).not.toBeChecked();
		fireEvent.click(screen.getByTestId("signal-unveto-btn-sig-12"));
		await waitFor(() => expect(target).toBe("manual-a"));
		fireEvent.change(screen.getByLabelText("对照 Manual 账户"), { target: { value: "manual-b" } });
		await waitFor(() => expect(screen.getByTestId("signal-veto-btn-sig-12")).toBeEnabled());
		expect(screen.queryByTestId("signals-feedback")).toBeNull();
		const before = reads;
		act(() => release?.());
		await waitFor(() => expect(reads).toBeGreaterThan(before));
		expect(screen.getByTestId("signal-batch-check-sig-12")).not.toBeChecked();
		expect(screen.queryByTestId("signals-feedback")).toBeNull();
	});
});

describe("SignalsPage Stage N1C Trust Fixes (1R Single Source, Draft Isolation, Empty Queue, Outage)", () => {
	it("keeps missing marks out of sizing and distinguishes a missing live quote from a flat trade", async () => {
		const quote = {
			instrument_id: 1000013,
			ticker: "600001.SH",
			name: "平盘",
			change_rate: 0,
			last_price: 15,
			pre_close: 15,
			open_price: 15,
			high_price: 15,
			low_price: 15,
			inside_dish_shares: 0,
			outer_disc_shares: 0,
			amount_cny: 0,
			volume_shares: 0,
			is_limit_down: false,
			is_limit_up: false,
			fetched_at: "2026-10-15T02:00:00Z",
		};
		vi.spyOn(instruments, "useLiveQuotes").mockReturnValue({
			session: "LIVE",
			isActive: true,
			isLiveFetching: false,
			fetchedAt: quote.fetched_at,
			shortCircuited: false,
			degradedReason: null,
			quoteByInstrumentId: new Map([[quote.instrument_id, quote]]),
			items: [quote],
		});
		server.use(
			http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ params }) =>
				HttpResponse.json({
					data: {
						account_id: params["accountId"],
						account_type: "manual",
						snapshot: {
							valuation_complete: false,
							total_value: "250000",
							cash: { available: "208000" },
							positions: [],
						},
					},
				}),
			),
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [
							SAMPLE_SIGNAL,
							{
								...SAMPLE_SIGNAL,
								signal_id: "flat",
								instrument_id: quote.instrument_id,
								ticker: quote.ticker,
								name: quote.name,
							},
						],
					},
				}),
			),
		);
		render(<SignalsPage />, { wrapper: createWrapper() });
		expect(await screen.findByText(/盘中缺价.*参考 12/)).toBeInTheDocument();
		expect(screen.getByText("0.00%")).toBeInTheDocument();
		expect(await screen.findByText(/账户估值不全/)).toBeInTheDocument();
		expect(screen.getByLabelText("总资金")).toHaveValue(null);
		let sent: unknown;
		server.use(
			http.post("/api/v1/portfolio/accounts/:accountId/events", async ({ params, request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				sent = body;
				return HttpResponse.json(
					{
						data: {
							status: "created",
							account: { account_id: params["accountId"], kind: "manual", currency: "CNY" },
							event: {
								...body,
								...Object.fromEntries(
									[
										"quantity",
										"price",
										"gross_amount",
										"tax",
										"fees",
										"risk_1r",
										"planned_entry",
										"planned_stop",
										"planned_target",
									]
										.filter((field) => body[field] != null)
										.map((field) => [field, String(body[field])]),
								),
								account_id: params["accountId"],
								account_kind: "manual",
								source: "manual_entry",
								currency: "CNY",
								event_id: "evt-1",
								event_hash: `account-event:sha256:${"a".repeat(64)}`,
								net_cash: String(-Number(body["gross_amount"]) - Number(body["fees"]) - Number(body["tax"])),
								external_reference: null,
								reverses_event_id: null,
								corrects_event_id: null,
								replacement_event_type: null,
								idempotency_key: request.headers.get("Idempotency-Key"),
							},
						},
					},
					{ status: 201 },
				);
			}),
		);
		fireEvent.click(screen.getByTestId("signal-fill-btn-sig-12"));
		expect(screen.getByLabelText("初始风险 1R")).toHaveValue(null);
		expect(screen.getByTestId("signal-fill-planned-summary")).toHaveTextContent("计划 1R：—");
		fireEvent.change(screen.getByLabelText("实盘成交股数"), { target: { value: "100" } });
		fireEvent.click(screen.getByTestId("signal-fill-submit"));
		await waitFor(() => expect(sent).toMatchObject({ quantity: 100, price: 12, risk_1r: null }));
		expect(await screen.findByText(/已记入 Manual 实盘账本/)).toBeVisible();
	});
	it.each([
		["09:20", /盘中（元）/],
		["10:05", /盘中（元）/],
		["16:00", /参考价（元）/],
	] as const)("shares 1R capital/risk/target and shows the price basis at Shanghai %s", async (time, priceHeader) => {
		vi.spyOn(Date, "now").mockReturnValue(Date.parse(`2026-10-15T${time}:00+08:00`));
		server.use(
			http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ params, request }) =>
				HttpResponse.json({
					data: {
						account_id: params["accountId"],
						account_type: "manual",
						snapshot: {
							valuation_complete: true,
							total_value: new URL(request.url).searchParams.get("mark_to_market") === "true" ? "50000" : "49000",
							cash: { available: "50000" },
							positions: [],
						},
					},
				}),
			),
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [SAMPLE_SIGNAL],
					},
				}),
			),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		expect((await screen.findAllByText(/600036\.SH/)).length).toBeGreaterThanOrEqual(1);

		await waitFor(() => expect(screen.getByLabelText("总资金")).toHaveValue(50000));
		expect(screen.getByRole("columnheader", { name: priceHeader })).toHaveTextContent("元");
		expect(screen.getByRole("columnheader", { name: /较实盘/ })).toHaveTextContent("百分点");
		expect(screen.queryByText("正常可交易")).not.toBeInTheDocument();

		fireEvent.change(screen.getByLabelText("总资金"), { target: { value: "1000000" } });
		expect(screen.getByTestId("signal-fill-btn-sig-12")).toBeDisabled();
		expect(screen.getByTestId("signal-veto-btn-sig-12")).toBeDisabled();
		expect(screen.getByTestId("signals-capital-source")).toHaveTextContent("独立假设");
		fireEvent.change(screen.getByLabelText("总资金"), { target: { value: "50000" } });
		expect(screen.getByTestId("signal-fill-btn-sig-12")).toBeDisabled();
		fireEvent.click(screen.getByRole("button", { name: "恢复账户权益" }));
		expect(screen.getByTestId("signal-fill-btn-sig-12")).toBeEnabled();
		expect(screen.getByTestId("pre-trade-1r-calculator-shares")).toHaveTextContent("500 股");
		expect(screen.getByTestId("pre-trade-1r-calculator-risk1r")).toHaveTextContent("¥480.00");

		// Clicking inline "记入实盘成交" on the row MUST inherit the exact same 500 shares, ¥480.00 1R, and 1.18x target (14.16)
		fireEvent.click(screen.getByTestId("signal-fill-btn-sig-12"));
		const fillPanel = await screen.findByTestId("signal-manual-fill-panel");

		expect(within(fillPanel).getByLabelText("实盘成交股数")).toHaveValue(500);
		expect(within(fillPanel).getByLabelText("初始风险 1R")).toHaveValue(480);
		expect(within(fillPanel).getByLabelText("计划目标价")).toHaveValue(14.16);
		// Side-by-side planned vs actual comparison and editable fees & trade date
		expect(within(fillPanel).getByTestId("signal-fill-planned-summary")).toHaveTextContent("500 股");
		expect(within(fillPanel).getByLabelText("实际手续费")).toBeInTheDocument();
		expect(within(fillPanel).getByLabelText("实际成交日期")).toHaveValue("2026-10-16");

		// Editing actual qty & price surfaces explicit deviation readout
		fireEvent.change(within(fillPanel).getByLabelText("实盘成交股数"), { target: { value: "400" } });
		fireEvent.change(within(fillPanel).getByLabelText("实盘成交价"), { target: { value: "12.12" } });
		expect(within(fillPanel).getByTestId("signal-fill-deviation")).toHaveTextContent("-100 股");
	});

	it("isolates and clears fillDraft when switching target Manual account or signal date, and highlights active account name", async () => {
		const postedAccounts: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "manual-a",
								account_name: "主实盘账本",
								kind: "manual",
								currency: "CNY",
								opened_at: "2026-08-01T00:00:00Z",
								event_count: 1,
								latest_trade_date: "2026-10-15",
							},
							{
								account_id: "manual-b",
								account_name: "小盘实验账本",
								kind: "manual",
								currency: "CNY",
								opened_at: "2026-08-01T00:00:00Z",
								event_count: 0,
								latest_trade_date: null,
							},
						],
					},
				}),
			),
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [SAMPLE_SIGNAL],
					},
				}),
			),
			http.post("/api/v1/portfolio/accounts/:accountId/events", ({ params }) => {
				postedAccounts.push(String(params["accountId"]));
				return HttpResponse.json(
					{
						data: {
							account: { account_id: String(params["accountId"]), kind: "manual", currency: "CNY" },
							event: { event_id: "evt-1" },
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });
		await selectMainAccount();

		expect((await screen.findAllByText(/600036\.SH/)).length).toBeGreaterThanOrEqual(1);
		fireEvent.change(screen.getByLabelText("计划入场价"), { target: { value: "13.68" } });
		fireEvent.click(screen.getByTestId("signal-fill-btn-sig-12"));

		const fillPanel = await screen.findByTestId("signal-manual-fill-panel");
		expect(within(fillPanel).getByTestId("signal-fill-target-account")).toHaveTextContent("主实盘账本");

		// Switch Manual account while draft is open -> draft MUST immediately close/clear (zero cross-account bleed)
		fireEvent.change(screen.getByLabelText("对照 Manual 账户"), { target: { value: "manual-b" } });
		await waitFor(() => expect(screen.queryByTestId("signal-manual-fill-panel")).not.toBeInTheDocument());
		expect(postedAccounts).toHaveLength(0);

		// Re-opening fill draft now binds cleanly to manual-b and highlights "小盘实验账本"
		fireEvent.click(await screen.findByTestId("signal-fill-btn-sig-12"));
		const newPanel = await screen.findByTestId("signal-manual-fill-panel");
		expect(within(newPanel).getByLabelText("计划入场价")).toHaveValue(12);
		expect(within(newPanel).getByTestId("signal-fill-target-account")).toHaveTextContent("小盘实验账本");

		// Submit writes ONLY to manual-b
		fireEvent.click(within(newPanel).getByTestId("signal-fill-submit"));
		await waitFor(() => expect(postedAccounts).toEqual(["manual-b"]));

		// Re-open and change signal date while draft is open -> MUST clear draft
		fireEvent.click(await screen.findByTestId("signal-fill-btn-sig-12"));
		expect(await screen.findByTestId("signal-manual-fill-panel")).toBeInTheDocument();
		fireEvent.change(screen.getByLabelText("信号日期"), { target: { value: "2026-10-14" } });
		await waitFor(() => expect(screen.queryByTestId("signal-manual-fill-panel")).not.toBeInTheDocument());
	});

	it("uses dated dispatch evidence to explain a missing package without suggesting activation or running jobs", async () => {
		const date = "2026-10-15";
		useQueryClockStore.getState().setLiveBoundary(date, "POST_CLOSE");
		let writes = 0;
		server.use(
			http.get("/api/v1/portfolio/signals/today", ({ request }) =>
				HttpResponse.json({
					data: {
						signal_date: new URL(request.url).searchParams.get("signal_date"),
						has_package: false,
						active_strategy_count: 1,
						signals: [],
						veto_count: 0,
					},
				}),
			),
			http.post("/api/v1/system/actions/*", () => {
				writes++;
				return HttpResponse.error();
			}),
		);
		render(
			<SignalsPage
				signalHealth={{
					current_clock: { as_of_date: date, phase: "POST_CLOSE" },
					strategy_gate_decisions: [
						{
							strategy_id: "strat",
							strategy_name: "动量",
							asset_class: "stock",
							status: "emitted",
							dispatch: { state: "pending", scheduled_at: "2026-10-15T12:15:00Z" },
						},
					],
				}}
			/>,
			{ wrapper: createWrapper() },
		);
		await screen.findByTestId("signals-empty-1r-collapsed");
		expect(screen.queryByRole("link", { name: /激活策略/ })).toBeNull();
		expect(screen.getByText(/尚未到.*2026-10-15 20:15/)).toBeVisible();
		expect(screen.getByRole("link", { name: "核对策略" })).toHaveAttribute("href", "/research/strategies");
		expect(screen.getByRole("link", { name: /查看用途截止/ })).toHaveAttribute("href", "/system");
		fireEvent.change(screen.getByLabelText("信号日期"), { target: { value: "2026-10-14" } });
		expect(await screen.findByText(/2026-10-14.*原因待核/)).toBeVisible();
		expect(screen.queryByText(/尚未到/)).toBeNull();
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: { signal_date: "2026-10-16", has_package: false, active_strategy_count: 0, signals: [], veto_count: 0 },
				}),
			),
		);
		fireEvent.change(screen.getByLabelText("信号日期"), { target: { value: "2026-10-16" } });
		expect(await screen.findByText(/2026-10-16.*原因待核/)).toBeVisible();
		expect(screen.getByTestId("signals-kpi-active-strategies")).toHaveTextContent("—");
		expect(screen.getByTestId("signals-kpi-total")).toHaveTextContent("—");
		expect(screen.queryByRole("link", { name: /激活策略/ })).toBeNull();
		expect(writes).toBe(0);
	});

	it("collapses signal sizing when signal queue is empty and labels manual expansion as standalone calculator", async () => {
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 0,
						veto_count: 0,
						signals: [],
					},
				}),
			),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		await waitFor(() => expect(screen.getByTestId("signals-empty-1r-collapsed")).toBeInTheDocument());
		expect(screen.queryByTestId("pre-trade-1r-calculator")).not.toBeInTheDocument();

		// Expanding manually labels it explicitly as standalone and does not offer signal apply button
		fireEvent.click(screen.getByRole("button", { name: /展开独立 1R 试算/ }));
		const calc = await screen.findByTestId("pre-trade-1r-calculator");
		expect(within(calc).getByText("独立试算 · 不关联当前信号")).toBeInTheDocument();
		expect(within(calc).queryByRole("button", { name: /带入实盘录单/ })).not.toBeInTheDocument();
	});

	it("renders all 4 KPI counts as '—' (unknown) and surfaces top retry banner preserving filters on API error", async () => {
		let shouldFail = true;
		server.use(
			http.get("/api/v1/portfolio/signals/today", () => {
				if (shouldFail) {
					return HttpResponse.json({ detail: "upstream timeout" }, { status: 503 });
				}
				return HttpResponse.json({
					data: {
						signal_date: "2026-10-14",
						active_strategy_count: 2,
						veto_count: 1,
						signals: [SAMPLE_SIGNAL],
					},
				});
			}),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		expect(screen.getByTestId("signals-kpi-total")).toHaveTextContent("—");
		fireEvent.change(screen.getByLabelText("信号日期"), { target: { value: "2026-10-14" } });

		const errorBanner = await screen.findByTestId("signals-error-banner");
		expect(errorBanner).toBeInTheDocument();
		expect(within(errorBanner).getByRole("button", { name: "复制信号查询诊断" })).toBeVisible();
		// All 4 KPI cards show "—" instead of fake zeros
		expect(screen.getByTestId("signals-kpi-active-strategies")).toHaveTextContent("—");
		expect(screen.getByTestId("signals-kpi-total")).toHaveTextContent("—");
		expect(screen.getByTestId("signals-kpi-minefield")).toHaveTextContent("—");
		expect(screen.getByTestId("signals-kpi-veto")).toHaveTextContent("—");
		// Filter preserved
		expect(screen.getByLabelText("信号日期")).toHaveValue("2026-10-14");

		// Clicking retry recovers cleanly
		shouldFail = false;
		fireEvent.click(within(errorBanner).getByRole("button", { name: /重试/ }));
		await waitFor(() => expect(screen.getByTestId("signals-kpi-active-strategies")).toHaveTextContent("2"));
		expect(screen.getByTestId("signals-kpi-total")).toHaveTextContent("1");
	});

	it("scopes data lineage capsule to the filtered strategy and opens generation diff drawer", async () => {
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [SAMPLE_SIGNAL],
						data_lineage_summary: {
							aligned_business_date: "2026-10-15",
							max_lake_generation_id: 20,
							referenced_dataset_count: 3,
							authority_tiers: ["statutory_exchange"],
							emergency_provenance_datasets: [],
							emergency_provenance_sources: [],
							degraded_datasets: [],
							has_core_degradation: false,
							macro_carry_forward_days: null,
						},
						strategy_lineage_summaries: [
							{
								strategy_id: "strat-v3-1",
								strategy_name: "动量轮动 v3",
								summary: {
									aligned_business_date: "2026-10-15",
									max_lake_generation_id: 18,
									referenced_dataset_count: 2,
									authority_tiers: ["statutory_exchange"],
									emergency_provenance_datasets: [],
									emergency_provenance_sources: [],
									degraded_datasets: [],
									has_core_degradation: false,
									macro_carry_forward_days: null,
								},
							},
						],
					},
				}),
			),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		expect((await screen.findAllByText(/600036\.SH/)).length).toBeGreaterThanOrEqual(1);
		expect(screen.getByTestId("signals-data-lineage-capsule")).toHaveTextContent("法定源齐备 (3/3)");

		// Filtering to strat-v3-1 narrows the lineage capsule to that strategy's AST summary
		fireEvent.change(screen.getByTestId("signals-strategy-filter"), { target: { value: "strat-v3-1" } });
		await waitFor(() =>
			expect(screen.getByTestId("signals-data-lineage-capsule")).toHaveTextContent("法定源齐备 (2/2)"),
		);

		// Clicking "代际修正重算" opens the read-only diff drawer preselected to strat-v3-1
		fireEvent.click(screen.getByTestId("signals-generation-diff-btn"));
		expect(await screen.findByTestId("generation-diff-body")).toBeInTheDocument();
		expect(screen.getByTestId("generation-diff-strategy-select")).toHaveValue("strat-v3-1");
	});

	it("resets 1R capital override, veto draft, and batch selection declaratively when QueryClock switches historical date", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-16", "POST_CLOSE");
		server.use(
			http.get("/api/v1/portfolio/signals/today", ({ request }) => {
				const d = new URL(request.url).searchParams.get("signal_date") ?? "2026-10-16";
				return HttpResponse.json({
					data: {
						signal_date: d,
						active_strategy_count: 1,
						veto_count: 0,
						signals: [{ ...SAMPLE_SIGNAL, signal_date: d, intended_trade_date: d }],
					},
				});
			}),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });
		expect((await screen.findAllByText(/600036\.SH/)).length).toBeGreaterThanOrEqual(1);

		fireEvent.click(screen.getByTestId("signal-batch-check-sig-12"));
		fireEvent.click(screen.getByTestId("signal-veto-btn-sig-12"));
		expect(await screen.findByTestId("signal-veto-panel")).toBeInTheDocument();
		fireEvent.change(screen.getByLabelText("总资金"), { target: { value: "50000" } });
		expect(screen.getByLabelText("总资金")).toHaveValue(50000);
		expect(screen.getByTestId("signal-veto-btn-sig-12")).toBeDisabled();

		// Switching QueryClock to a historical date remounts the session cleanly via composite key
		act(() => {
			useQueryClockStore.getState().enterHistorical("2026-10-14", "POST_CLOSE");
		});

		await waitFor(() => expect(screen.queryByTestId("signal-veto-panel")).not.toBeInTheDocument());
		expect(screen.getByLabelText("信号日期")).toHaveValue("2026-10-14");
		expect(await screen.findByLabelText("总资金")).not.toHaveValue(50000);
		expect(screen.getByTestId("signal-batch-check-sig-12")).not.toBeChecked();
	});

	it("preserves user signalDate, 1R override, and open fillDraft across cold-load liveDate hydration", async () => {
		useQueryClockStore.setState({ mode: "live", asOfDate: null, phase: "POST_CLOSE", liveDate: null });
		server.use(
			http.get("/api/v1/portfolio/signals/today", ({ request }) => {
				const d = new URL(request.url).searchParams.get("signal_date") ?? "2026-10-15";
				return HttpResponse.json({
					data: {
						signal_date: d,
						active_strategy_count: 1,
						veto_count: 0,
						signals: [{ ...SAMPLE_SIGNAL, signal_date: d, intended_trade_date: d }],
					},
				});
			}),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });
		expect((await screen.findAllByText(/600036\.SH/)).length).toBeGreaterThanOrEqual(1);

		// User edits signalDate, capital, and opens fill draft before /system/data-health resolves
		fireEvent.change(screen.getByLabelText("信号日期"), { target: { value: "2026-10-15" } });
		await waitFor(() => expect(screen.getByTestId("signal-fill-btn-sig-12")).toBeEnabled());
		fireEvent.click(screen.getByTestId("signal-fill-btn-sig-12"));
		expect(await screen.findByTestId("signal-manual-fill-panel")).toBeInTheDocument();

		fireEvent.change(await screen.findByLabelText("总资金"), { target: { value: "60000" } });
		// Cold-load live boundary hydration (null -> 2026-10-16 PRE_OPEN) must NOT clobber active work
		act(() => {
			useQueryClockStore.getState().setLiveBoundary("2026-10-16", "PRE_OPEN");
		});
		expect(screen.getByLabelText("信号日期")).toHaveValue("2026-10-15");
		// Hydration changes the valuation query. Wait for those holdings before checking the same draft.
		expect(await screen.findByLabelText("总资金")).toHaveValue(60000);
		expect(await screen.findByTestId("signal-manual-fill-panel")).toBeInTheDocument();

		// Real cross-day rollover (2026-10-16 -> 2026-10-17) DOES declaratively reset stale drafts
		act(() => {
			useQueryClockStore.getState().setLiveBoundary("2026-10-17", "PRE_OPEN");
		});
		await waitFor(() => expect(screen.queryByTestId("signal-manual-fill-panel")).not.toBeInTheDocument());
		expect(screen.getByLabelText("信号日期")).toHaveValue("2026-10-17");

		// Advancing same-day live phase (PRE_OPEN -> POST_CLOSE) on the rolled-over day preserves active drafts consistently
		expect((await screen.findAllByText(/600036\.SH/)).length).toBeGreaterThanOrEqual(1);
		fireEvent.click(screen.getByTestId("signal-fill-btn-sig-12"));
		expect(await screen.findByTestId("signal-manual-fill-panel")).toBeInTheDocument();
		act(() => {
			useQueryClockStore.getState().setLiveBoundary("2026-10-17", "POST_CLOSE");
		});
		expect(await screen.findByTestId("signal-manual-fill-panel")).toBeInTheDocument();
	});

	it("ignores stale rejected veto preview so a slower Row A error cannot clear Row B's veto block", async () => {
		const rowB = {
			...SAMPLE_SIGNAL,
			signal_id: "sig-13",
			instrument_id: 1000013,
			ticker: "600519.SH",
			name: "贵州茅台",
		};
		let rejectRowA: (() => void) | null = null;
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [SAMPLE_SIGNAL, rowB],
					},
				}),
			),
			http.post("/api/v1/portfolio/signals/veto/preview", async ({ request }) => {
				const body = (await request.json()) as { target?: { instrument_id?: number } };
				if (body.target?.instrument_id === SAMPLE_SIGNAL.instrument_id) {
					await new Promise<void>((resolve) => {
						rejectRowA = resolve;
					});
					return HttpResponse.json({ detail: "upstream timeout" }, { status: 503 });
				}
				return HttpResponse.json({
					data: {
						mode: "single_view",
						can_veto: false,
						block_reason: "已有待登记成交腿，禁止整笔否决",
						released_cash: "0.00",
						remaining_batch_count: 0,
						before_cash_after: "100000.00",
						after_cash_after: "100000.00",
						before_industry_weight: 0.1,
						after_industry_weight: 0.1,
						target_industry: "食品饮料",
					},
				});
			}),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });
		expect((await screen.findAllByText(/600519\.SH/)).length).toBeGreaterThanOrEqual(1);

		// Open veto on Row A (slow failing preview), then switch to Row B (fast blocked preview)
		fireEvent.click(screen.getByTestId("signal-veto-btn-sig-12"));
		await waitFor(() => expect(rejectRowA).not.toBeNull());
		fireEvent.click(screen.getByTestId("signal-veto-btn-sig-13"));
		expect(await screen.findByText(/已有待登记成交腿，禁止整笔否决/)).toBeInTheDocument();
		expect(screen.getByTestId("signal-veto-submit")).toBeDisabled();

		// Stale Row A rejection arrives late -> Row B's block reason and disabled submit MUST stay intact
		act(() => {
			rejectRowA?.();
		});
		await waitFor(() => expect(screen.getByText(/已有待登记成交腿，禁止整笔否决/)).toBeInTheDocument());
		expect(screen.getByTestId("signal-veto-submit")).toBeDisabled();
	});

	it("discards stale in-flight 1R server sizing response after switching Manual account", async () => {
		let resolveSizing: (() => void) | null = null;
		server.use(
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "manual-a",
								account_name: "主实盘账本",
								kind: "manual",
								currency: "CNY",
								opened_at: "2026-08-01T00:00:00Z",
								event_count: 1,
								latest_trade_date: "2026-10-15",
							},
							{
								account_id: "manual-b",
								account_name: "实验账本",
								kind: "manual",
								currency: "CNY",
								opened_at: "2026-08-01T00:00:00Z",
								event_count: 0,
								latest_trade_date: null,
							},
						],
					},
				}),
			),
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [SAMPLE_SIGNAL],
					},
				}),
			),
			http.post("/api/v1/portfolio/signals/size-1r", async () => {
				await new Promise<void>((resolve) => {
					resolveSizing = resolve;
				});
				return HttpResponse.json({
					data: {
						lot_step: 100,
						is_star_board: false,
						suggested_shares: 9900,
						notional_amount: "118800.00",
						position_weight: 0.24,
						risk_1r: "9504.00",
						actual_risk_rate: 0.01,
						reward_risk_ratio: 2.25,
						instrument_industry: "银行",
						pre_buy_industry_weight: 0.1,
						post_buy_industry_weight: 0.34,
						post_buy_industry_breakdown: [{ industry: "银行", pre_buy_weight: 0.1, post_buy_weight: 0.34 }],
					},
				});
			}),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });
		await selectMainAccount();
		expect((await screen.findAllByText(/600036\.SH/)).length).toBeGreaterThanOrEqual(1);

		// Start server 1R sizing while on manual-a, then switch to manual-b before it resolves
		fireEvent.click(screen.getByRole("button", { name: "核算行业集中度" }));
		await waitFor(() => expect(resolveSizing).not.toBeNull());
		fireEvent.change(screen.getByLabelText("对照 Manual 账户"), { target: { value: "manual-b" } });

		// Resolve stale manual-a sizing response -> MUST be ignored under manual-b
		act(() => {
			resolveSizing?.();
		});
		await waitFor(() => expect(screen.queryByText(/9900 股/)).not.toBeInTheDocument());
		expect(screen.queryByTestId("signals-feedback")).not.toBeInTheDocument();
	});
});
