import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import { ManualAccountWorkspace } from "./manual-account-workspace";

function createWrapper() {
	const queryClient = new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false }, mutations: { retry: false } },
	});
	return ({ children }: { readonly children: ReactNode }) => (
		<QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	server.resetHandlers();
	vi.restoreAllMocks();
});

describe("ManualAccountWorkspace Stage N4 — ALL_MANUAL Consolidated Read-Only View", () => {
	it("shows '全部实盘合并 (ALL_MANUAL)' option in Manual account selector and invokes onAccountSelected('ALL_MANUAL')", async () => {
		const onAccountSelected = vi.fn();
		server.use(
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "manual-a",
								account_name: "主实盘账户",
								account_kind: "manual",
								currency: "CNY",
								opened_at: "2026-08-01T00:00:00+08:00",
							},
							{
								account_id: "manual-b",
								account_name: "副实盘账户",
								account_kind: "manual",
								currency: "CNY",
								opened_at: "2026-08-15T00:00:00+08:00",
							},
						],
					},
				}),
			),
		);

		render(<ManualAccountWorkspace asOf="2026-10-15" onAccountSelected={onAccountSelected} />, {
			wrapper: createWrapper(),
		});

		const consolidatedBtn = await screen.findByTestId("open-all-manual-consolidated");
		expect(consolidatedBtn).toBeInTheDocument();
		expect(screen.getByText(/全部实盘合并 \(ALL_MANUAL\)/)).toBeInTheDocument();
		expect(screen.getByText(/2 个实盘账户/)).toBeInTheDocument();

		fireEvent.click(consolidatedBtn);
		expect(onAccountSelected).toHaveBeenCalledWith("ALL_MANUAL");
	});

	it("renders consolidated equity, cash & cash ratio, merged positions, SW L1 industry concentration, and strictly hides ALL write controls in ALL_MANUAL mode", async () => {
		const seenLedgerUrls: string[] = [];
		const seenRiskUrls: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ request }) => {
				seenLedgerUrls.push(request.url);
				return HttpResponse.json({
					data: {
						account: {
							account_id: "ALL_MANUAL",
							currency: "CNY",
							kind: "manual",
							name: "全部实盘合并 (ALL_MANUAL)",
							opened_at: "2026-08-01T00:00:00+08:00",
						},
						cash_flow: {
							opening_cash: "280000.00",
							external_inflows: "20000.00",
							external_outflows: "0.00",
							fees: "0.00",
							taxes: "0.00",
							interest: "0.00",
							dividends: "0.00",
							trade_net_cash: "-128960.00",
							security_transfer_count: 0,
							corporate_action_count: 0,
							derived_cash_total: "171040.00",
							snapshot_cash_total: "171040.00",
							reconciles: true,
						},
						events: [
							{
								account_id: "manual-a",
								account_kind: "manual",
								actor: "local-user",
								attachment_refs: [],
								corrects_event_id: null,
								currency: "CNY",
								event_hash: "account-event:sha256:evt-a",
								event_id: "evt-a-1",
								event_type: "buy",
								external_reference: null,
								fees: "5.00",
								flow_position: null,
								gross_amount: "50000.00",
								idempotency_key: "k1",
								instrument_id: 42,
								net_cash: "-50005.00",
								note: "账户A买入",
								price: "200.00",
								quantity: "250",
								recorded_at: "2026-08-02T09:35:00+08:00",
								replacement_event_type: null,
								reverses_event_id: null,
								settlement_date: "2026-08-02",
								source: "manual_entry",
								tax: "0.00",
								trade_date: "2026-08-02",
							},
						],
						ledger_revision: { event_count: 1, ledger_hash: "account-ledger:sha256:allmanual-1" },
						snapshot: {
							account_id: "ALL_MANUAL",
							account_kind: "manual",
							as_of: "2026-10-15",
							cash: { available: "151400.00", frozen: "0.00", settled: "151400.00", total: "151400.00" },
							currency: "CNY",
							event_count: 1,
							ledger_hash: "account-ledger:sha256:allmanual-1",
							positions: [
								{
									available_quantity: "250",
									average_cost: "194.20",
									instrument_id: 42,
									last_price: "201.60",
									market_value: "50400.00",
									quantity: "250",
									realized_pnl: "1200.00",
									total_fees: "15.00",
									unrealized_pnl: "1850.00",
								},
								{
									available_quantity: "1200",
									average_cost: "80.00",
									instrument_id: 1000002,
									last_price: "84.17",
									market_value: "101000.00",
									quantity: "1200",
									realized_pnl: "0.00",
									total_fees: "24.00",
									unrealized_pnl: "5000.00",
								},
							],
							realized_pnl: "1200.00",
							total_fees: "39.00",
							total_value: "302800.00",
							unrealized_pnl: "6850.00",
							valuation_complete: true,
						},
					},
				});
			}),
			http.get("/api/v1/portfolio/risk/overview", ({ request }) => {
				seenRiskUrls.push(request.url);
				return HttpResponse.json({
					data: {
						as_of_date: new URL(request.url).searchParams.get("as_of_date"),
						phase: new URL(request.url).searchParams.get("phase") ?? "POST_CLOSE",
						lake_generation_id: 10,
						account_id: "ALL_MANUAL",
						account_state: "ready",
						total_equity: 302_800,
						cash_weight: 0.5,
						position_count: 2,
						top1_weight: 0.334,
						top3_weight: 0.5,
						top5_weight: 0.5,
						hhi: 0.14,
						var_95_daily_rate: 0.015,
						annualized_volatility_rate: 0.148,
						max_drawdown_rate: -0.049,
						realized_account_max_drawdown_rate: -0.031,
						realized_account_observation_days: 45,
						current_holdings_simulated_120d_risk: {
							label: "120d_current_holdings_simulation",
							window_days: 120,
							sample_days: 120,
							max_drawdown_rate: -0.049,
							annualized_volatility_rate: 0.148,
							var_95_daily_rate: 0.015,
						},
						industry_exposures: [
							{ label: "食品饮料", market_value: 50_400, weight: 0.166, position_count: 1 },
							{ label: "电子", market_value: 101_000, weight: 0.334, position_count: 1 },
						],
						market_cap_exposures: [],
						factor_health: [],
						scenario_var_status: "uncomputed",
					},
				});
			}),
		);

		render(<ManualAccountWorkspace accountId="ALL_MANUAL" asOf="2026-10-15" onSwitchAccount={vi.fn()} />, {
			wrapper: createWrapper(),
		});

		// Consolidated read-only banner visible
		const banner = await screen.findByTestId("manual-consolidated-readonly-banner");
		expect(banner).toHaveTextContent("全部实盘合并 (ALL_MANUAL)");
		expect(banner).toHaveTextContent("只读");

		// Consolidated total equity, total cash & cash ratio (151,400 / 302,800 = 50.0%)
		const summary = screen.getByTestId("manual-consolidated-summary");
		expect(summary).toHaveTextContent("302,800.00");
		expect(summary).toHaveTextContent("151,400.00");
		expect(summary).toHaveTextContent("50.0%");

		// Merged positions
		const holdings = screen.getByRole("table", { name: "手工账户持仓" });
		expect(await within(holdings).findByText("待解析 #42")).toBeInTheDocument();
		expect(await within(holdings).findByText("宁德时代 300750")).toBeInTheDocument();

		// Merged Shenwan L1 industry concentration
		const industryCard = await screen.findByTestId("manual-consolidated-industry-exposure");
		expect(industryCard).toHaveTextContent("食品饮料");
		expect(industryCard).toHaveTextContent("电子");
		expect(industryCard).toHaveTextContent("33.4%");

		// Ledger request used consolidated_manual=true
		expect(seenLedgerUrls[0]).toContain("/api/v1/portfolio/accounts/ALL_MANUAL/ledger");
		expect(seenLedgerUrls[0]).toContain("consolidated_manual=true");
		expect(seenRiskUrls[0]).toContain("consolidated_manual=true");

		// STRICT WRITE-CONTROL HIDING GUARD: ZERO trade entry, cash flow, reversal, correction, or statement import controls!
		expect(screen.queryByRole("button", { name: "记入不可变流水" })).toBeNull();
		expect(screen.queryByLabelText("事件类型")).toBeNull();
		expect(screen.queryByRole("region", { name: "对账单流水导入" })).toBeNull();
		expect(screen.queryByRole("button", { name: /^更正/ })).toBeNull();
		expect(screen.queryByRole("button", { name: /^冲正/ })).toBeNull();
		expect(screen.queryByLabelText("冲正原因")).toBeNull();

		// Verify Ledger events are still auditable in read-only mode
		expect(screen.getByText("账户A买入")).toBeInTheDocument();
		const ledgerSection = screen.getByText("流水与数据完整性").closest("section")!;
		expect(within(ledgerSection).queryByRole("button")).toBeNull();
	});
});
