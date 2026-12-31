import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import type { AccountPerformanceSummaryDto } from "../../api/account-trust";
import { CONSOLIDATED_MANUAL_ACCOUNT_ID, fetchManualAccountLedger } from "../../api/manual-accounts";
import { ReviewCockpitPage } from "../../reviews/components/review-cockpit-page";
import { RiskPage } from "../../risk/components/risk-page";
import { SignalsPage } from "../../signals/components/signals-page";
import { manualAccountChoice } from "../hooks/use-manual-account-choice";
import { manualEndingBalance, mapAccountPerformanceDtoToViewModel } from "../model/account-trust-view-model";
import { UnifiedAccountsPage } from "./unified-accounts-page";

vi.mock("@tanstack/react-router", async (importOriginal) => ({
	...(await importOriginal<typeof import("@tanstack/react-router")>()),
	Link: ({ to, children }: { to: string; children: ReactNode }) => <a href={to}>{children}</a>,
}));

afterEach(() => manualAccountChoice.setState(undefined));

function portfolio(ids: readonly string[]) {
	server.use(
		http.get("/api/v1/portfolio/accounts", () =>
			HttpResponse.json({
				data: {
					accounts: ids.map((account_id) => ({
						account_id,
						account_name: account_id === "manual-a" ? "乙" : "丁",
						account_kind: "manual",
						currency: "CNY",
						opened_at: "2026-04-16",
						event_count: 3,
					})),
				},
			}),
		),
	);
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(<UnifiedAccountsPage activeTab="manual" />, {
		wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
	});
}

it("opens risk, signals and review twice from the manual ledger without switching to the first account", async () => {
	const page = portfolio(["manual-b", "manual-a"]);
	fireEvent.click(await screen.findByRole("button", { name: "打开 乙" }));
	for (let round = 0; round < 2; round++) {
		page.rerender(<RiskPage />);
		await waitFor(() => expect(screen.getByLabelText("评估账户")).toHaveValue("manual-a"));
		page.rerender(<SignalsPage />);
		await waitFor(() => expect(screen.getByLabelText("对照 Manual 账户")).toHaveValue("manual-a"));
		page.rerender(<ReviewCockpitPage />);
		expect(screen.getByLabelText("复盘账户")).toHaveValue("manual-a");
		await screen.findByTestId("review-cash-identity");
	}
});

it("reviews an explicit account without retargeting the working ledger", async () => {
	const page = portfolio(["manual-b", "manual-a"]);
	fireEvent.click(await screen.findByRole("button", { name: "打开 丁" }));
	page.rerender(<ReviewCockpitPage initialAccountId="manual-a" initialAccountKind="manual" />);
	expect(screen.getByLabelText("复盘账户")).toHaveValue("manual-a");
	await screen.findByTestId("review-cash-identity");
	page.rerender(<SignalsPage />);
	expect(screen.getByLabelText("对照 Manual 账户")).toHaveValue("manual-b");
});

it("pins the original account but never substitutes a surviving manual account after removal", async () => {
	const ids = ["manual-b", "manual-a"];
	const page = portfolio(ids);
	page.rerender(<RiskPage initialAccountId="manual-a" />);
	await waitFor(() => expect(screen.getByLabelText("评估账户")).toHaveValue("manual-a"));
	ids.pop();
	page.rerender(<SignalsPage />);
	expect(await screen.findByText(/原实盘账户已不可用/)).toBeVisible();
	expect(screen.getByLabelText("对照 Manual 账户")).toHaveValue("");
	page.rerender(<ReviewCockpitPage />);
	expect(await screen.findByText(/原复盘账户已不可用/)).toBeVisible();
	expect(screen.getByLabelText("复盘账户")).toHaveValue("");
	expect(screen.queryByTestId("review-cash-identity")).toBeNull();
	expect(screen.getByTestId("review-open-blind-replay")).toBeDisabled();
	page.rerender(<RiskPage />);
	expect(await screen.findByText(/原实盘账户已不可用/)).toBeVisible();
	expect(screen.getByLabelText("评估账户")).toHaveValue("");
	expect(screen.queryByTestId("risk-account-state-banner")).toBeNull();
	fireEvent.change(screen.getByLabelText("评估账户"), { target: { value: "manual-b" } });
	expect(screen.queryByText(/原实盘账户已不可用/)).toBeNull();
});

it("requires a choice with two accounts, including after Paper, and honors a linked plan owner", async () => {
	const page = portfolio(["manual-a", "manual-b"]);
	page.rerender(<ReviewCockpitPage />);
	await screen.findByRole("option", { name: /Manual · 乙/ });
	expect(screen.getByLabelText("复盘账户")).toHaveValue("");
	expect(screen.getByText(/请选择复盘账户/)).toBeVisible();
	page.rerender(<SignalsPage />);
	await screen.findByRole("option", { name: /Manual · 乙/ });
	expect(screen.getByLabelText("对照 Manual 账户")).toHaveValue("");
	fireEvent.change(screen.getByLabelText("对照 Manual 账户"), { target: { value: "manual-b" } });
	page.rerender(<RiskPage initialPlanId="prior" initialAccountId="manual-a" />);
	expect(screen.getByLabelText("评估账户")).toHaveValue("manual-a");
	page.rerender(<UnifiedAccountsPage activeTab="paper" initialAccountId="paper-1" />);
	page.rerender(<RiskPage />);
	expect(screen.getByLabelText("评估账户")).toHaveValue("");
	expect(await screen.findByText(/请先选择实盘账户/)).toBeVisible();
});

async function unpricedExample(
	overrides: Partial<AccountPerformanceSummaryDto> = {},
	endingAsOf = "2026-08-31",
	priceOverride: Partial<AccountPerformanceSummaryDto["ending_valuations"][number]> = {},
) {
	const ledger = await fetchManualAccountLedger("manual-a", "2026-08-31");
	const cash = "285108.00";
	const date = "2026-08-31";
	const summary = {
		account_id: "manual-a",
		account_kind: "manual",
		ledger_hash: ledger.ledger_revision.ledger_hash,
		ending_ledger_hash: ledger.snapshot.ledger_hash,
		start_date: "2026-05-29",
		end_date: date,
		valuation_end_date: date,
		ending_valuations: ledger.snapshot.positions.map((position) => ({
			instrument_id: position.instrument_id,
			close_date: "2026-08-28",
			close_price: "38.0000",
			market_value: "15200.00",
			valuation_status: "valued",
			...priceOverride,
		})),
		data_generation: 18,
		conservation: {
			opening_as_of: "2026-05-28",
			ending_as_of: endingAsOf,
			opening_equity: "0.00",
			net_external_inflow: "327868.00",
			realized_price_pnl: "0.00",
			unrealized_pnl_delta: "-27560.00",
			pretax_cash_dividends: "0.00",
			dividend_and_withholding_taxes: "0.00",
			trading_fees_and_charges: "0.00",
			ending_equity: "300308.00",
			expected_ending_equity: "300308.00",
			residual: "0.00",
			is_reconciled: true,
			cash_reconciled: true,
			opening_valuation_complete: true,
			ending_valuation_complete: true,
			discrepancy_sources: [],
		},
		cash_reconciled: true,
		daily_valuation_complete: true,
		opening_valuation_complete: true,
		ending_valuation_complete: true,
		missing_opening_instruments: [],
		missing_ending_instruments: [],
		valuation_status: "complete",
		...overrides,
	} satisfies AccountPerformanceSummaryDto;
	return { ledger, cash, summary };
}
it("allows per-account half-cent rounding, but rejects an inconsistent consolidated quote", async () => {
	const { ledger, cash, summary } = await unpricedExample({ account_id: CONSOLIDATED_MANUAL_ACCOUNT_ID });
	function price(quantity: string, close_price: string) {
		const snapshot = {
			...ledger.snapshot,
			account_id: CONSOLIDATED_MANUAL_ACCOUNT_ID,
			cash: { ...ledger.snapshot.cash, available: cash },
			positions: ledger.snapshot.positions.map((p) => ({ ...p, quantity })),
		};
		const view = mapAccountPerformanceDtoToViewModel({
			...summary,
			ending_valuations: summary.ending_valuations.map((p) => ({ ...p, close_price })),
		});
		return manualEndingBalance(snapshot, view, 2)?.pricing;
	}
	// Two accounts holding 50 shares each round 7,599.995 up to 7,600.
	expect(price("100", "151.9999")?.basis).toContain("08-28");
	expect(price("100", "152.0001")).toBeNull();
	expect(price("400", "37.0000")).toBeNull();
});

async function openUnpricedLedger(
	overrides: Partial<AccountPerformanceSummaryDto> = {},
	endingAsOf = "2026-08-31",
	priceOverride: Partial<AccountPerformanceSummaryDto["ending_valuations"][number]> = {},
) {
	const { ledger, cash, summary } = await unpricedExample(overrides, endingAsOf, priceOverride);
	server.use(
		http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
			HttpResponse.json({
				data: {
					...ledger,
					snapshot: {
						...ledger.snapshot,
						cash: { available: cash, frozen: "0.00", settled: cash, total: cash },
						positions: ledger.snapshot.positions.map((position) => ({
							...position,
							quantity: "400",
							available_quantity: "400",
							average_cost: "106.9000",
							last_price: "106.9000",
							market_value: "42760.00",
						})),
						total_value: "327868.00",
						valuation_complete: false,
					},
				},
			}),
		),
		http.get("/api/v1/portfolio/accounts/manual-a/performance-summary", () => HttpResponse.json({ data: summary })),
	);
	useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
	useQueryClockStore.getState().enterHistorical("2026-09-01", "PRE_OPEN");
	portfolio(["manual-b", "manual-a"]);
	fireEvent.click(await screen.findByRole("button", { name: "打开 乙" }));
	await screen.findByTestId("manual-valuation-incomplete-banner");
	return screen.getByTestId("accounts-hero-equity");
}

it("leads with the reconciled seven-term balance and shows the prior close actually used", async () => {
	try {
		const hero = await openUnpricedLedger();
		await screen.findByTestId("account-perf-conservation-badge");
		expect(hero).toHaveTextContent("七项期末净值 ¥300,308.00 = 可用现金 ¥285,108.00 + 持仓估值 ¥15,200.00");
		expect(hero).toHaveTextContent("沿用 2026-08-28 收盘");
		expect(await screen.findByText("历史持仓")).toBeVisible();
		expect(screen.getByText(/交易截至 2026-08-31.*2026-09-01 盘前 已登记/)).toHaveTextContent("复盘按最新修订");
		expect(screen.getByText(/08-28 收盘 38.0000/)).toHaveTextContent("¥15,200.00");
		expect(hero).not.toHaveTextContent("327,868.00");
		expect(screen.getByTestId("manual-valuation-incomplete-banner")).toHaveTextContent(
			"可用现金 ¥285,108.00 + 持仓成本 ¥42,760.00 = 成本合计 ¥327,868.00",
		);
		expect(screen.getByRole("region", { name: "账户快照" })).toHaveTextContent("成本合计327,868.00");
	} finally {
		useQueryClockStore.getState().reset();
	}
});

it.each([
	["future date", { close_date: "2026-09-01" }],
	["unknown price with a date", { close_price: null }],
	["wrong holding", { instrument_id: 123456789 }],
	["inconsistent value", { market_value: "15199.99" }],
	["inconsistent closing quote", { close_price: "37.0000" }],
	["inconsistent cost placeholder", { close_price: null, close_date: null }],
] as const)("does not attribute a reconciled balance to a quote with %s", async (_, price) => {
	try {
		const hero = await openUnpricedLedger({}, undefined, price);
		await screen.findByTestId("account-perf-conservation-badge");
		expect(hero).toHaveTextContent("倒算差额 ¥15,200.00");
		expect(hero).toHaveTextContent("持仓取价待核");
		expect(hero).not.toHaveTextContent("沿用");
		expect(screen.queryByText(/收盘 38.0000/)).toBeNull();
	} finally {
		useQueryClockStore.getState().reset();
	}
});

it.each([
	["account", { account_id: "manual-b" }],
	["kind", { account_kind: "paper" }],
	["revision", { ledger_hash: "late" }],
	["visible journal", { ending_ledger_hash: "other-visibility" }],
	["summary day", { end_date: "2026-09-01" }],
	["market cutoff", { valuation_end_date: "2026-09-01" }],
	["balance day", {}, "2026-09-01"],
] as const)("withholds the seven-term balance across a different %s", async (_, overrides, endingAsOf?: string) => {
	try {
		const hero = await openUnpricedLedger(overrides, endingAsOf);
		expect(hero).not.toHaveTextContent("300,308.00");
		expect(hero).not.toHaveTextContent("15,200.00");
		expect(hero).toHaveTextContent("可用现金 ¥285,108.00");
		expect(await screen.findByRole("button", { name: "重试业绩汇总" })).toBeEnabled();
		expect(screen.queryByTestId("account-perf-conservation-badge")).toBeNull();
	} finally {
		useQueryClockStore.getState().reset();
	}
});

it.each([false, true])(
	"distinguishes cost placeholders from a genuine zero unrealized gain (complete=%s)",
	async (complete) => {
		const ledger = await fetchManualAccountLedger("manual-a", "2026-08-31");
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", ({ request }) => {
				expect(new URL(request.url).searchParams.get("mark_to_market")).not.toBe("true");
				return HttpResponse.json({
					data: { ...ledger, snapshot: { ...ledger.snapshot, valuation_complete: complete } },
				});
			}),
		);
		portfolio(["manual-b", "manual-a"]);
		fireEvent.click(await screen.findByRole("button", { name: "打开 乙" }));
		const total = screen.getByTestId("accounts-hero-equity");
		await waitFor(() => expect(total).toHaveTextContent("账本截至 2026-08-31"));
		expect(total).not.toHaveTextContent("缺价");
		const snapshot = await screen.findByRole("region", { name: "账户快照" });
		const cashFlow = screen.getByRole("region", { name: "资金构成与来源" });
		if (complete) {
			expect(total).not.toHaveTextContent("成本占位");
			expect(screen.queryByTestId("manual-valuation-incomplete-banner")).toBeNull();
			expect(snapshot).toHaveTextContent("未实现盈亏0.00");
			expect(cashFlow).toHaveTextContent("未实现损益0.00");
			expect(screen.getByText("0.00 / 0.00")).toBeVisible();
		} else {
			expect(total).toHaveTextContent("成本占位 · 未按行情估值");
			expect(screen.getByTestId("manual-valuation-incomplete-banner")).toHaveTextContent("七项期末");
			expect(snapshot).toHaveTextContent("未实现盈亏未估值");
			expect(cashFlow).toHaveTextContent("未实现损益未估值");
			expect(screen.getByText("0.00 / 未估值")).toBeVisible();
			expect(screen.getByText("持仓成本")).toBeVisible();
		}
	},
);

it("keeps a cash-only historical ledger free of valuation warnings", async () => {
	const ledger = await fetchManualAccountLedger("manual-a", "2026-08-31");
	const cash = ledger.cash_flow.opening_cash;
	server.use(
		http.get("/api/v1/portfolio/accounts/manual-a/ledger", ({ request }) => {
			const params = new URL(request.url).searchParams;
			expect(params.get("ledger_view")).toBe("historical");
			expect(params.get("mark_to_market")).not.toBe("true");
			return HttpResponse.json({
				data: {
					...ledger,
					cash_flow: {
						...ledger.cash_flow,
						trade_net_cash: "0.00",
						derived_cash_total: cash,
						snapshot_cash_total: cash,
					},
					snapshot: {
						...ledger.snapshot,
						positions: [],
						cash: { available: cash, frozen: "0.00", settled: cash, total: cash },
						total_value: cash,
						total_fees: "0.00",
					},
				},
			});
		}),
	);
	useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
	try {
		useQueryClockStore.getState().enterHistorical("2026-08-31", "POST_CLOSE");
		portfolio(["manual-b", "manual-a"]);
		fireEvent.click(await screen.findByRole("button", { name: "打开 乙" }));
		const total = screen.getByTestId("accounts-hero-equity");
		await waitFor(() => expect(total).toHaveTextContent("账本截至 2026-08-31"));
		expect(total).toHaveTextContent("100,000.00");
		expect(total).not.toHaveTextContent("成本占位");
		expect(await screen.findByText("此时点未见持仓。")).toBeVisible();
		expect(screen.queryByText(/可在右侧登记/)).toBeNull();
		expect(screen.queryByTestId("manual-valuation-incomplete-banner")).toBeNull();
	} finally {
		useQueryClockStore.getState().reset();
	}
});
