import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { afterEach, expect, it, vi } from "vitest";
import { upsertSignalPlan } from "@/entities/account";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import {
	type PreOpenCheckRequest,
	type PreOpenCheckResponse,
	runSignalsPreOpenCheck,
	type TodaySignalRowResponse,
} from "../../api/signals";
import { SignalsPage } from "./signals-page";

const day = "2026-10-15";
const instrument = 1000001;
const precheck = "/api/v1/portfolio/signals/pre-open-check";
const depth = "/api/v1/markets/live/microstructure";

afterEach(() => {
	cleanup();
	vi.restoreAllMocks();
	server.resetHandlers();
	useQueryClockStore.getState().reset();
});

function gate() {
	let release!: () => void;
	const wait = new Promise<void>((resolve) => {
		release = resolve;
	});
	return { wait, release };
}

type Side = "buy" | "sell";

async function orders(
	secondSide: Side,
	{ live = false, firstSide = "buy" }: { live?: boolean; firstSide?: Side } = {},
) {
	vi.spyOn(Date, "now").mockReturnValue(Date.parse(live ? "2026-10-15T09:21:00+08:00" : "2026-10-15T16:00:00+08:00"));
	useQueryClockStore.getState().setLiveBoundary(day, "POST_CLOSE");
	const signals: TodaySignalRowResponse[] = [];
	for (const [id, side, shares] of [
		["small", firstSide, 100],
		["large", secondSide, 700],
	] as const) {
		const signal = {
			signal_id: id,
			strategy_id: `strategy-${id}`,
			strategy_name: id,
			signal_date: day,
			intended_trade_date: day,
			instrument_id: instrument,
			ticker: "600519.SH",
			name: "贵州茅台",
			industry: "食品饮料",
			direction: side,
			rank: 1,
			score: 0.95,
			target_weight: side === "buy" ? 0.2 : 0,
			paper_current_weight: 0,
			manual_current_weight: 0.1,
			weight_delta_vs_manual: side === "buy" ? 0.1 : -0.1,
			reference_price: 106.9,
			is_suspended: false,
			is_one_word_limit: false,
			has_recent_unlock_30d: false,
			is_vetoed: false,
			veto_reason_code: null,
		};
		signals.push(signal);
		await upsertSignalPlan({
			account_id: "manual-a",
			signal_id: id,
			signal_date: day,
			basis_close_date: "2026-10-14",
			earliest_executable_date: day,
			instrument_id: instrument,
			side,
			planned_shares: shares,
			plan_price: 106.9,
		});
	}
	server.use(
		http.get("/api/v1/portfolio/signals/today", () =>
			HttpResponse.json({
				data: { signal_date: day, lake_generation_id: 18, active_strategy_count: 2, veto_count: 0, signals },
			}),
		),
	);
}

function showPage() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(
		<QueryClientProvider client={client}>
			<SignalsPage />
		</QueryClientProvider>,
	);
}

function row(id: string) {
	const element = screen.getByTestId(`signal-fill-btn-${id}`).closest<HTMLElement>("[data-row-key]");
	if (!element) throw new Error(`找不到原信号行 ${id}`);
	return within(element);
}

async function ready() {
	await waitFor(() => expect(screen.getByTestId("signal-fill-btn-large")).toBeEnabled());
	const button = screen.getByTestId("signals-pre-open-check-btn");
	await waitFor(() => expect(button).toBeEnabled());
	return button;
}

it.each(["buy", "sell"] as const)("keeps the large %s warning off a smaller buy in the same security", async (side) => {
	await orders(side);
	const posted: unknown[] = [];
	server.use(
		http.post(precheck, async ({ request }) => {
			posted.push(await request.clone().json());
		}),
	);
	showPage();
	fireEvent.click(await ready());
	await screen.findByTestId("signals-wave4-ready-badge");
	expect(posted).toEqual([
		expect.objectContaining({
			items: [
				{ instrument_id: instrument, side: "buy", planned_order_cny: 10_690 },
				{ instrument_id: instrument, side, planned_order_cny: 74_830 },
			],
		}),
	]);
	// The default MSW check returns an executable first item and warns on the second.
	expect(row("small").getByTestId("auction-precheck-badge")).toHaveTextContent("可执行");
	expect(row("large").getByTestId("auction-precheck-badge")).toHaveTextContent("追高警示");
	const filter = screen.getByTestId("signals-auction-anomaly-filter");
	expect(filter).toHaveTextContent("竞价异动 (1)");
	fireEvent.click(filter);
	expect(screen.queryByTestId("signal-fill-btn-small")).toBeNull();
	expect(row("large").getByTestId("auction-precheck-badge")).toHaveTextContent("追高警示");
});

it("does not assign a lone same-side result to a missing smaller order", async () => {
	await orders("buy");
	const partial = await runSignalsPreOpenCheck({
		account_id: "manual-a",
		as_of_date: day,
		clock_mode: "live",
		items: [{ instrument_id: instrument, side: "buy", planned_order_cny: 74_830 }],
	});
	const check = vi.fn();
	server.use(
		http.post<never, PreOpenCheckRequest>(precheck, async ({ request }) => {
			const sent = await request.json();
			check();
			return HttpResponse.json({ data: { ...partial, as_of_date: sent.as_of_date } });
		}),
	);
	showPage();
	const button = await ready();
	fireEvent.click(button);
	await waitFor(() => expect(check).toHaveBeenCalledOnce());
	await waitFor(() => expect(button).toBeEnabled());
	expect(row("small").queryByTestId("auction-precheck-badge")).toBeNull();
});

it.each(["before", "after"] as const)("discards the small buy depth received %s selecting a sell", async (timing) => {
	await orders("sell");
	const pending = gate();
	const requests: unknown[] = [];
	server.use(
		http.post(depth, async ({ request }) => {
			requests.push(await request.clone().json());
			if (requests.length === 1 && timing === "after") await pending.wait;
		}),
	);
	showPage();
	const button = await ready();
	fireEvent.click(button);
	try {
		await waitFor(() => expect(requests).toHaveLength(1));
		expect(requests[0]).toMatchObject({
			side_by_id: { [instrument]: "buy" },
			planned_order_cny_by_id: { [instrument]: 10_690 },
		});
		if (timing === "before") {
			fireEvent.click(await screen.findByRole("button", { name: /竞价与盘口五档/ }));
			expect(await screen.findByTestId("order-book-depth-ladder")).toHaveTextContent("卖5深度");
		}
		fireEvent.click(screen.getByTestId("signal-fill-btn-large"));
		expect(screen.getByLabelText("本笔成交股数")).toHaveValue(700);
	} finally {
		pending.release();
	}
	await waitFor(() => expect(button).toBeEnabled());
	if (timing === "after") fireEvent.click(screen.getByRole("button", { name: /竞价与盘口/ }));
	expect(screen.queryByTestId("order-book-depth-ladder")).toBeNull();
	fireEvent.click(button);
	const sell = await screen.findByTestId("order-book-depth-ladder");
	expect(sell).toHaveTextContent("买5深度");
	expect(sell).toHaveTextContent("订单占比 3.1%");
	expect(requests.at(-1)).toMatchObject({
		side_by_id: { [instrument]: "sell" },
		planned_order_cny_by_id: { [instrument]: 74_830 },
	});
});

it("waits for the saved plans before sending any provisional 1R size to live depth or precheck", async () => {
	await orders("sell", { live: true });
	const pending = gate();
	const plans = vi.fn();
	const checks = vi.fn();
	const book: unknown[] = [];
	server.use(
		http.get("/api/v1/portfolio/signal-plans", async () => {
			plans();
			await pending.wait;
		}),
		http.post(precheck, () => {
			checks();
		}),
		http.post(depth, async ({ request }) => {
			book.push(await request.clone().json());
		}),
	);
	showPage();
	try {
		await screen.findByTestId("signal-fill-btn-small");
		await waitFor(() => expect(plans).toHaveBeenCalled());
		const button = screen.getByTestId("signals-pre-open-check-btn");
		expect(button).toBeDisabled();
		fireEvent.click(button);
		expect(checks).not.toHaveBeenCalled();
		expect(book).toHaveLength(0);
	} finally {
		pending.release();
	}
	const button = await ready();
	await waitFor(() => expect(book.length).toBeGreaterThan(0));
	for (const body of book) {
		expect(body).toMatchObject({
			side_by_id: { [instrument]: "buy" },
			planned_order_cny_by_id: { [instrument]: 10_690 },
		});
	}
	fireEvent.click(button);
	await screen.findByTestId("signals-wave4-ready-badge");
	expect(checks).toHaveBeenCalledOnce();
});

it("does not relabel the last live sell-side depth as bid depth while the sell lookup is pending", async () => {
	await orders("sell", { live: true });
	const pending = gate();
	const sells = vi.fn();
	server.use(
		http.post(depth, async ({ request }) => {
			const body = await request.clone().text();
			if (body.includes('"sell"')) {
				sells();
				await pending.wait;
			}
		}),
	);
	showPage();
	await ready();
	fireEvent.click(await screen.findByRole("button", { name: /竞价与盘口五档/ }));
	expect(await screen.findByTestId("order-book-depth-ladder")).toHaveTextContent("卖5深度");
	try {
		fireEvent.click(screen.getByTestId("signal-fill-btn-large"));
		await waitFor(() => expect(sells).toHaveBeenCalled());
		expect(screen.queryByTestId("order-book-depth-ladder")).toBeNull();
	} finally {
		pending.release();
	}
	const sell = await screen.findByTestId("order-book-depth-ladder");
	expect(sell).toHaveTextContent("买5深度");
	expect(sell).toHaveTextContent("订单占比 3.1%");
});

it("keeps precheck disabled after the saved plan request fails", async () => {
	await orders("sell", { live: true });
	const planFailure = vi.fn();
	const capture = vi.fn();
	server.use(
		http.get("/api/v1/portfolio/signal-plans", () => {
			planFailure();
			return HttpResponse.json({ detail: "计划读取失败" }, { status: 503 });
		}),
		http.post(depth, () => {
			capture();
		}),
		http.post(precheck, () => {
			capture();
		}),
	);
	showPage();
	await screen.findByTestId("signal-fill-btn-small");
	await waitFor(() => expect(planFailure).toHaveBeenCalled());
	await screen.findByText(/计划读取失败/);
	const button = screen.getByTestId("signals-pre-open-check-btn");
	expect(button).toBeDisabled();
	fireEvent.click(button);
	expect(capture).not.toHaveBeenCalled();
});

async function blockFirstOrder(items: PreOpenCheckRequest["items"], reason: "suspended" | "limit-up" | "limit-down") {
	const sample = await runSignalsPreOpenCheck({ account_id: "manual-a", as_of_date: day, clock_mode: "live", items });
	const posted: PreOpenCheckRequest[] = [];
	server.use(
		http.post<never, PreOpenCheckRequest>(precheck, async ({ request }) => {
			const sent = await request.json();
			posted.push(sent);
			if (posted.length === 2) {
				const data: PreOpenCheckResponse = {
					...sample,
					as_of_date: sent.as_of_date,
					executable_count: 0,
					tight_liquidity_count: 1,
					items: (sample.items ?? []).map((item) => ({
						...item,
						last_price: null,
						open_price: null,
						verdict: "tight_liquidity",
						reasons: ["未取得实时价格"],
					})),
				};
				return HttpResponse.json({ data });
			}
			if (posted.length === 3)
				return HttpResponse.json({
					data: { ...sample, as_of_date: sent.as_of_date, degraded_reason: "suspended: unavailable" },
				});
			if (posted.length === 4)
				return HttpResponse.json({
					data: { ...sample, as_of_date: sent.as_of_date, freshness_semantics: "degraded_tencent_fallback" },
				});
			if (posted.length > 4) return HttpResponse.json({ data: { ...sample, as_of_date: sent.as_of_date } });
			const data: PreOpenCheckResponse = {
				...sample,
				as_of_date: sent.as_of_date,
				account_id: sent.account_id ?? null,
				executable_count: items.length - 1,
				blocked_count: 1,
				chase_warning_count: 0,
				items: (sample.items ?? []).map((item, index) => ({
					...item,
					is_suspended: index === 0 && reason === "suspended",
					is_limit_up_blocked: index === 0 && reason === "limit-up",
					is_limit_down_blocked: index === 0 && reason === "limit-down",
					verdict: index === 0 ? "halted_or_limit_blocked" : "executable",
					reasons: index === 0 ? [reason] : [],
				})),
			};
			return HttpResponse.json({ data });
		}),
	);
	return posted;
}

it("blocks only the buy in the basket when a same-stock sell can execute", async () => {
	await orders("sell");
	await blockFirstOrder(
		[
			{ instrument_id: instrument, side: "buy", planned_order_cny: 10_690 },
			{ instrument_id: instrument, side: "sell", planned_order_cny: 74_830 },
		],
		"limit-up",
	);
	showPage();
	fireEvent.click(await ready());
	await screen.findByTestId("signals-wave4-ready-badge");
	fireEvent.click(screen.getByRole("button", { name: "批量" }));
	const buy = screen.getByTestId("signal-batch-check-small");
	const sell = screen.getByTestId("signal-batch-check-large");
	expect(buy).not.toBeChecked();
	fireEvent.click(buy);
	expect(buy).toBeChecked();
	expect(screen.getByTestId("signals-order-check")).toHaveTextContent(/本地限制.*暂停执行/);
	fireEvent.click(buy);
	fireEvent.click(sell);
	expect(sell).toBeChecked();
	expect(screen.queryByText(/本地限制.*暂停执行/)).toBeNull();
});

it.each([
	["suspended", "buy", "buy", true],
	["suspended", "buy", "sell", true],
	["suspended", "sell", "buy", true],
	["suspended", "sell", "sell", true],
	["limit-up", "buy", "buy", true],
	["limit-up", "buy", "sell", false],
	["limit-down", "sell", "sell", true],
	["limit-down", "sell", "buy", false],
] as const)(
	"after checking only a %s %s, the other strategy's %s has blocked status %s",
	async (reason, first, second, blocked) => {
		await orders(second, { firstSide: first });
		const items = [{ instrument_id: instrument, side: first, planned_order_cny: 10_690 }];
		const posted = await blockFirstOrder(items, reason);
		showPage();
		const button = await ready();
		const filter = screen.getByTestId("signals-strategy-filter");
		fireEvent.change(filter, { target: { value: "strategy-small" } });
		fireEvent.click(button);
		await screen.findByTestId("signals-wave4-ready-badge");
		expect(posted).toEqual([expect.objectContaining({ strategy_id: "strategy-small", items })]);
		fireEvent.change(filter, { target: { value: "strategy-large" } });
		expect(row("large").queryByTestId("auction-precheck-badge")).toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "批量" }));
		const other = screen.getByTestId("signal-batch-check-large");
		fireEvent.click(other);
		expect(other).toBeChecked();
		const summary = screen.getByTestId("signals-order-check");
		if (blocked) expect(summary).toHaveTextContent(/本地限制.*暂停执行/);
		else
			await waitFor(() => expect(summary).toHaveTextContent(second === "buy" ? "买 700 × 106.90" : "卖 700 × 106.90"));
	},
);

it("does not fetch live depth after the precheck reports a closed session", async () => {
	await orders("sell");
	const sample = await runSignalsPreOpenCheck({
		account_id: "manual-a",
		as_of_date: day,
		clock_mode: "live",
		items: [{ instrument_id: instrument, side: "buy", planned_order_cny: 10_690 }],
	});
	const query = vi.fn();
	server.use(
		http.post<never, PreOpenCheckRequest>(precheck, async ({ request }) => {
			const sent = await request.json();
			return HttpResponse.json({
				data: {
					...sample,
					as_of_date: sent.as_of_date,
					items: [],
					short_circuited: true,
					short_circuit_reason: "休市",
				},
			});
		}),
		http.post(depth, () => {
			query();
		}),
	);
	showPage();
	fireEvent.click(await ready());
	await screen.findByText(/盘前预检已短路/);
	expect(screen.getByTestId("signals-pre-open-summary")).toHaveTextContent("未取实时行情");
	expect(query).not.toHaveBeenCalled();
});

it.each(["suspended", "limit-up"] as const)(
	"keeps %s across an independent sizing edit until the order is checked again",
	async (reason) => {
		await orders("sell");
		const posted = await blockFirstOrder(
			[{ instrument_id: instrument, side: "buy", planned_order_cny: 10_690 }],
			reason,
		);
		showPage();
		const button = await ready();
		fireEvent.change(screen.getByTestId("signals-strategy-filter"), { target: { value: "strategy-small" } });
		fireEvent.click(button);
		await screen.findByTestId("signals-wave4-ready-badge");
		fireEvent.click(screen.getByRole("button", { name: "1R 试算" }));
		fireEvent.change(screen.getByLabelText("计划目标价"), { target: { value: "145" } });
		fireEvent.click(screen.getByRole("button", { name: "批量" }));
		fireEvent.click(screen.getByTestId("signal-batch-check-small"));
		const summary = screen.getByTestId("signals-order-check");
		expect(summary).toHaveTextContent(/本地限制.*暂停执行/);
		expect(posted).toHaveLength(1);
		for (const count of [2, 3, 4]) {
			fireEvent.click(button);
			await waitFor(() => expect(posted).toHaveLength(count));
			await waitFor(() => expect(button).toBeEnabled());
			expect(summary).toHaveTextContent(/暂停执行/);
			expect(screen.queryByText(/可执行 1/)).toBeNull();
		}
		fireEvent.click(button);
		await waitFor(() => expect(posted).toHaveLength(5));
		await waitFor(() => expect(summary).not.toHaveTextContent(/暂停执行/));
	},
);
