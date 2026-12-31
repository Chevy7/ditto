import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { afterEach, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import type { TodaySignalRowResponse } from "../../api/signals";
import { SignalsPage } from "./signals-page";

const day = "2026-10-15";
const buy: TodaySignalRowResponse = {
	signal_id: "unsaved",
	strategy_id: "momentum",
	strategy_name: "动量",
	signal_date: day,
	intended_trade_date: day,
	instrument_id: 1000001,
	ticker: "000001.SZ",
	name: "平安银行",
	industry: "银行",
	direction: "buy",
	rank: 1,
	score: 0.95,
	target_weight: 0.25,
	paper_current_weight: 0,
	manual_current_weight: 0,
	weight_delta_vs_manual: 0.25,
	reference_price: 10,
	is_suspended: false,
	is_one_word_limit: false,
	has_recent_unlock_30d: false,
	is_vetoed: false,
	veto_reason_code: null,
};

afterEach(() => {
	cleanup();
	vi.restoreAllMocks();
	server.resetHandlers();
	useQueryClockStore.getState().reset();
});

async function unsavedBuy(cash: number, holdFirstCheck?: Promise<void>) {
	// Outside polling hours every depth request comes from the manual precheck.
	vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-10-15T16:00:00+08:00"));
	useQueryClockStore.getState().setLiveBoundary(day, "POST_CLOSE");
	const checks: unknown[] = [];
	const depth: unknown[] = [];
	server.use(
		http.get("/api/v1/portfolio/signals/today", () =>
			HttpResponse.json({
				data: { signal_date: day, lake_generation_id: 18, active_strategy_count: 1, veto_count: 0, signals: [buy] },
			}),
		),
		http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ params }) =>
			HttpResponse.json({
				data: {
					account_id: params["accountId"],
					events: [],
					snapshot: {
						total_value: "100000",
						cash: { available: String(cash) },
						valuation_complete: true,
						positions: cash < 100_000 ? [{ instrument_id: 42, market_value: String(100_000 - cash) }] : [],
					},
				},
			}),
		),
		http.post("/api/v1/portfolio/signals/pre-open-check", async ({ request }) => {
			checks.push(await request.clone().json());
			if (checks.length === 1 && holdFirstCheck) await holdFirstCheck;
		}),
		http.post("/api/v1/markets/live/microstructure", async ({ request }) => {
			depth.push(await request.clone().json());
		}),
	);
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(
		<QueryClientProvider client={client}>
			<SignalsPage />
		</QueryClientProvider>,
	);
	fireEvent.click(await screen.findByText("展开 1R 头寸试算器"));
	await waitFor(() => expect(screen.getByLabelText("总资金")).toHaveValue(100_000));
	const button = screen.getByTestId("signals-pre-open-check-btn");
	await waitFor(() => expect(button).toBeEnabled());
	return { checks, depth, button };
}

it("omits the buy amount from both precheck and manual depth when all equity is invested", async () => {
	const { checks, depth, button } = await unsavedBuy(0);
	fireEvent.click(button);
	await screen.findByTestId("signals-wave4-ready-badge");
	expect(checks).toHaveLength(1);
	expect(depth).toHaveLength(1);
	expect
		.soft(checks[0])
		.toHaveProperty("items", [{ instrument_id: buy.instrument_id, side: "buy", stop_loss_price: 9.2 }]);
	expect(depth[0]).toMatchObject({ side_by_id: { [buy.instrument_id]: "buy" } });
	expect(depth[0]).not.toHaveProperty("planned_order_cny_by_id");
});

it.each([
	[12_999, 12_000],
	[100_000, 25_000],
])(
	"caps both requests at the lower of cash (%d) and a quarter of equity, rounded to lots (%d)",
	async (cash, amount) => {
		const { checks, depth, button } = await unsavedBuy(cash);
		// At ¥10 with a ¥9.90 stop, risk alone would allow ¥100,000.
		fireEvent.change(screen.getByLabelText("结构止损价"), { target: { value: "9.9" } });
		fireEvent.click(button);
		await screen.findByTestId("signals-wave4-ready-badge");
		expect
			.soft(checks[0])
			.toHaveProperty("items", [
				{ instrument_id: buy.instrument_id, side: "buy", stop_loss_price: 9.9, planned_order_cny: amount },
			]);
		expect(depth[0]).toMatchObject({
			side_by_id: { [buy.instrument_id]: "buy" },
			planned_order_cny_by_id: { [buy.instrument_id]: amount },
		});
	},
);

it.each([
	["结构止损价", "9.5", 9.5, 20_000],
	["结构止损价", "9.19", 9.19, 12_000], // The stop changes even when the lot count stays the same.
	["单笔风险比例", "0.5", 9.2, 6_000],
] as const)(
	"clears the old verdict when %s changes to %s and checks the new order",
	async (label, value, stop, amount) => {
		const { checks, depth, button } = await unsavedBuy(100_000);
		fireEvent.click(button);
		expect(await screen.findByTestId("auction-precheck-badge")).toHaveTextContent("可执行");
		expect(checks[0]).toHaveProperty("items.0.planned_order_cny", 12_000);
		fireEvent.change(screen.getByLabelText(label), { target: { value } });
		expect(screen.queryByTestId("auction-precheck-badge")).toBeNull();
		expect(screen.queryByTestId("signals-pre-open-summary")).toBeNull();
		expect(screen.queryByText(/盘前竞价与 5 档预检完成/)).toBeNull();
		fireEvent.click(button);
		await screen.findByTestId("auction-precheck-badge");
		expect(checks[1]).toHaveProperty("items", [
			{ instrument_id: buy.instrument_id, side: "buy", stop_loss_price: stop, planned_order_cny: amount },
		]);
		expect(depth[1]).toHaveProperty("planned_order_cny_by_id", { [buy.instrument_id]: amount });
	},
);

it("discards a late verdict after the risk budget changes before the first response", async () => {
	let release!: () => void;
	const pending = new Promise<void>((resolve) => {
		release = resolve;
	});
	const { checks, depth, button } = await unsavedBuy(100_000, pending);
	fireEvent.click(button);
	try {
		await waitFor(() => expect(checks).toHaveLength(1));
		expect(button).toBeDisabled();
		fireEvent.change(screen.getByLabelText("单笔风险比例"), { target: { value: "0.5" } });
	} finally {
		release();
	}
	await waitFor(() => expect(button).toBeEnabled());
	expect(screen.queryByTestId("auction-precheck-badge")).toBeNull();
	expect(screen.queryByTestId("signals-pre-open-summary")).toBeNull();
	expect(screen.queryByText(/盘前竞价与 5 档预检完成/)).toBeNull();
	expect(depth).toHaveLength(0);
	fireEvent.click(button);
	await screen.findByTestId("auction-precheck-badge");
	expect(checks[1]).toHaveProperty("items.0.planned_order_cny", 6_000);
	expect(depth[0]).toHaveProperty("planned_order_cny_by_id", { [buy.instrument_id]: 6_000 });
});

it("removes the server sizing feedback once the risk budget changes", async () => {
	await unsavedBuy(100_000);
	fireEvent.click(screen.getByRole("button", { name: "核算行业集中度" }));
	await screen.findByText(/1R 服务端试算完成/);
	fireEvent.change(screen.getByLabelText("单笔风险比例"), { target: { value: "0.5" } });
	expect(screen.queryByText(/1R 服务端试算完成/)).toBeNull();
});

it("removes the failed server sizing notice when the inputs change", async () => {
	await unsavedBuy(100_000);
	server.use(
		http.post("/api/v1/portfolio/signals/size-1r", () =>
			HttpResponse.json({ detail: "行业数据不可用" }, { status: 503 }),
		),
	);
	fireEvent.click(screen.getByRole("button", { name: "核算行业集中度" }));
	await screen.findByText(/1R 试算失败/);
	fireEvent.change(screen.getByLabelText("单笔风险比例"), { target: { value: "0.5" } });
	expect(screen.queryByText(/1R 试算失败/)).toBeNull();
});

it("clears the sizing notice together with the server result when reselecting the active row", async () => {
	await unsavedBuy(100_000);
	fireEvent.click(screen.getByRole("button", { name: "核算行业集中度" }));
	await screen.findByText(/1R 服务端试算完成/);
	const row = screen.getByTestId("signal-fill-btn-unsaved").closest<HTMLElement>("[data-row-key]");
	if (!row) throw new Error("找不到当前信号");
	fireEvent.click(row);
	expect(screen.queryByText(/1R 服务端试算完成/)).toBeNull();
});
