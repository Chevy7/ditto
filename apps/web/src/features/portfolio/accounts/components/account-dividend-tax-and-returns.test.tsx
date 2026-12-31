import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import type { PendingCorporateActionViewModel } from "@/entities/account";
import { server } from "@/test/setup-msw";
import { fetchAccountPerformanceSummary, fetchPendingCorporateActions } from "../../api/account-trust";
import { ReviewHeader } from "../../reviews/components/review-header";
import {
	mapAccountPerformanceDtoToViewModel,
	mapPendingCorporateActionListDtoToViewModels,
} from "../model/account-trust-view-model";
import { AccountPerformanceStrip } from "./account-performance-strip";
import { PendingCorporateActionsCard } from "./pending-corporate-actions-card";

vi.mock("@tanstack/react-router", () => ({
	Link: ({ children, to, ...rest }: { children?: ReactNode; to?: string } & Record<string, unknown>) => (
		<a href={typeof to === "string" ? to : "#"} {...rest}>
			{children}
		</a>
	),
}));

function createTestClient() {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return {
		qc,
		wrapper: ({ children }: { children: ReactNode }) => (
			<QueryClientProvider client={qc}>{children}</QueryClientProvider>
		),
	};
}

describe("Account dividend tax, TWR/XIRR, and 7-term conservation UI", () => {
	it("fetches raw DTOs with phase parameter and maps to camelCase ViewModels cleanly", async () => {
		const seenPhases: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-1/performance-summary", ({ request }) => {
				const url = new URL(request.url);
				seenPhases.push(url.searchParams.get("phase") ?? "");
				return HttpResponse.json({
					data: {
						account_id: "manual-1",
						account_kind: "manual",
						start_date: "2026-05-01",
						end_date: "2026-05-14",
						ending_ledger_hash: "visible",
						ending_valuations: [],
						valuation_end_date: "2026-05-14",
						twr_rate: 0.0842,
						mwr_xirr_rate: 0.1925,
						conservation: {
							opening_as_of: "2026-04-30",
							ending_as_of: "2026-05-14",
							opening_equity: "100000.00",
							net_external_inflow: "0.00",
							realized_price_pnl: "4200.00",
							unrealized_pnl_delta: "3620.00",
							pretax_cash_dividends: "1000.00",
							dividend_and_withholding_taxes: "200.00",
							trading_fees_and_charges: "200.00",
							ending_equity: "108420.00",
							expected_ending_equity: "108420.00",
							residual: "0.00",
							is_reconciled: true,
						},
					},
				});
			}),
			http.get("/api/v1/portfolio/accounts/manual-1/pending-corporate-actions", () =>
				HttpResponse.json({
					data: {
						as_of_date: "2026-05-15",
						items: [
							{
								action_id: "manual-ca:divtax:manual-1:101:2026-05-15:ev-1",
								account_id: "manual-1",
								account_name: "主实盘账本",
								action_kind: "dividend_tax_withholding",
								instrument_id: 101,
								ticker: "600519.SH",
								instrument_name: "贵州茅台",
								asset_class: "stock",
								event_date: "2026-05-15",
								suggested_event_type: "tax",
								suggested_quantity: "0",
								suggested_gross_amount: "200.00",
								tax_rate: "0.20",
								holding_period_bucket: "le_1m",
								taxable_base_cny: "1000.00",
								idempotency_key: "manual-ca:divtax:manual-1:101:2026-05-15:ev-1",
								explanation: "卖出触发财税〔2015〕101号 20% 红利税补扣",
							},
						],
					},
				}),
			),
		);

		const perfDto = await fetchAccountPerformanceSummary({
			accountId: "manual-1",
			startDate: "2026-05-01",
			endDate: "2026-05-15",
			phase: "PRE_OPEN",
		});
		expect(seenPhases).toEqual(["PRE_OPEN"]);
		const perf = mapAccountPerformanceDtoToViewModel(perfDto);
		expect(perf.twrRate).toBeCloseTo(0.0842);
		expect(perf.mwrXirrRate).toBeCloseTo(0.1925);
		expect(perf.conservation?.isReconciled).toBe(true);
		expect(perf.conservation?.residual).toBe(0);

		for (const invalid of ["", " ", "NaN", "0x10", "0.001", "100000000000000.01"]) {
			const incomplete = mapAccountPerformanceDtoToViewModel({
				...perfDto,
				conservation: { ...perfDto.conservation, net_external_inflow: invalid },
			});
			expect(incomplete.conservation).toBeNull();
		}
		const inflated = mapAccountPerformanceDtoToViewModel({
			...perfDto,
			conservation: {
				...perfDto.conservation,
				opening_equity: "100000000000000.09",
				expected_ending_equity: "100000000008420.09",
				ending_equity: "100000000008420.09",
			},
		});
		expect(inflated.conservation).toBeNull();
		const contradictory = mapAccountPerformanceDtoToViewModel({
			...perfDto,
			conservation: { ...perfDto.conservation, residual: "-0.01" },
		});
		render(<AccountPerformanceStrip summary={contradictory} />);
		expect(screen.getByText("7 项数据异常，无法核账")).toBeVisible();
		expect(screen.queryByTestId("account-perf-conservation-badge")).toBeNull();

		const pendingDto = await fetchPendingCorporateActions({
			accountId: "manual-1",
			asOfDate: "2026-05-15",
		});
		const pending = mapPendingCorporateActionListDtoToViewModels(pendingDto);
		expect(pending).toHaveLength(1);
		expect(pending[0]?.taxRate).toBeCloseTo(0.2);
		expect(pending[0]?.holdingPeriodBucket).toBe("le_1m");
	});

	it("renders dual TWR/XIRR readouts and expands 7-term Decimal conservation breakdown", () => {
		render(
			<AccountPerformanceStrip
				summary={{
					accountId: "manual-1",
					accountKind: "manual",
					startDate: "2026-05-01",
					endDate: "2026-05-15",
					valuationEndDate: "2026-05-14",
					endingLedgerHash: "visible",
					endingValuations: [],
					dataGeneration: 2,
					ledgerHash: "rev",
					twrRate: -0.025,
					mwrXirrRate: 0.0,
					cashReconciled: true,
					openingValuationComplete: true,
					endingValuationComplete: true,
					missingQuoteInstruments: [],
					conservation: {
						openingAsOf: "2026-04-30",
						endingAsOf: "2026-05-15",
						openingEquity: 100000,
						netExternalInflow: 10000,
						realizedPricePnl: -2000,
						unrealizedPnlDelta: -1000,
						pretaxCashDividends: 1000,
						dividendAndWithholdingTaxes: 200,
						tradingFeesAndCharges: 300,
						endingEquity: 107500,
						expectedEndingEquity: 107500,
						residual: 0,
						isReconciled: true,
						cashReconciled: true,
						openingValuationComplete: true,
						endingValuationComplete: true,
						discrepancySources: [],
					},
				}}
			/>,
		);

		expect(screen.getByTestId("account-performance-strip")).toHaveTextContent(
			/账本 2026-05-01 ~ 2026-05-15.*行情查询上界 2026-05-14.*代际 2/,
		);
		expect(screen.getByTestId("account-perf-twr")).toHaveTextContent("−2.50%");
		expect(screen.getByTestId("account-perf-xirr")).toHaveTextContent("0.00%");
		expect(screen.getByTestId("account-perf-conservation-badge")).toHaveTextContent("7 项净值守恒 · 残差 0.00");

		fireEvent.click(screen.getByTestId("account-perf-conservation-toggle"));
		expect(screen.getByTestId("account-performance-strip")).toHaveTextContent(
			"持仓按查询范围内最近可得收盘价估值。查询上界不代表实际取价日。",
		);
		const detail = screen.getByTestId("account-perf-conservation-detail");
		expect(detail).toHaveTextContent("税前分红 ¥1,000.00");
		expect(detail).toHaveTextContent("红利税 ¥200.00");
		expect(detail).toHaveTextContent("期末 ¥107,500.00");
	});

	it("books pending corporate actions idempotently, invalidates Today + ALL_MANUAL caches, and surfaces errors", async () => {
		const postedHeaders: string[] = [];
		let failNext = false;
		let account = { account_id: "manual-1", kind: "manual", currency: "CNY" };
		server.use(
			http.post("/api/v1/portfolio/accounts/:accountId/events", async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				postedHeaders.push(request.headers.get("Idempotency-Key") ?? "");
				if (failNext) {
					return HttpResponse.json({ detail: "insufficient cash" }, { status: 422 });
				}
				return HttpResponse.json(
					{
						data: {
							account,
							event: {
								currency: "CNY",
								source: "manual_entry",
								corrects_event_id: null,
								reverses_event_id: null,
								replacement_event_type: null,
								external_reference: null,
								account_kind: "manual",
								...body,
								event_id: "ev-ca-1",
								event_type: "dividend",
								account_id: "manual-1",
								event_hash: `account-event:sha256:${"a".repeat(64)}`,
								idempotency_key: request.headers.get("Idempotency-Key"),
								net_cash: "1000.00",
								quantity: "0",
							},
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		const { qc, wrapper } = createTestClient();
		const invalidateSpy = vi.spyOn(qc, "invalidateQueries");
		const onBooked = vi.fn();
		const items: readonly PendingCorporateActionViewModel[] = [
			{
				actionId: "act-div",
				accountId: "manual-1",
				accountName: "主实盘账本",
				actionKind: "cash_dividend",
				instrumentId: 101,
				ticker: "600519.SH",
				instrumentName: "贵州茅台",
				assetClass: "stock",
				eventDate: "2026-05-08",
				suggestedEventType: "dividend",
				suggestedQuantity: "0",
				suggestedGrossAmount: "1000.00",
				taxRate: null,
				holdingPeriodBucket: null,
				taxableBaseCny: "1000.00",
				ledgerHash: "revision-1",
				idempotencyKey: "manual-ca:div:manual-1:101:2026-05-08",
				explanation: "除权日 100% 税前派息",
			},
			{
				actionId: "act-split",
				accountId: "manual-1",
				accountName: "主实盘账本",
				actionKind: "stock_distribution",
				instrumentId: 101,
				ticker: "600519.SH",
				instrumentName: "贵州茅台",
				assetClass: "stock",
				eventDate: "2026-05-08",
				suggestedEventType: "split",
				suggestedQuantity: "500",
				suggestedGrossAmount: "0.00",
				taxRate: null,
				holdingPeriodBucket: null,
				taxableBaseCny: "500.00",
				ledgerHash: "revision-1",
				idempotencyKey: "manual-ca:split:manual-1:101:2026-05-08",
				explanation: "除权日送转 500 股",
			},
		];

		const { rerender } = render(
			<PendingCorporateActionsCard items={items} asOfDate="2026-05-15" onBooked={onBooked} />,
			{
				wrapper,
			},
		);

		const details = screen.getByTestId("pending-corporate-actions-card");
		expect(details).not.toHaveAttribute("open");
		const summary = details.querySelector("summary");
		expect(summary).toHaveTextContent("贵州茅台");
		expect(summary).toHaveTextContent("¥1,000.00");
		if (summary) fireEvent.click(summary);
		expect(screen.getByTestId("pending-ca-row-cash_dividend")).toHaveTextContent("¥1,000.00");
		expect(screen.getByTestId("pending-ca-row-stock_distribution")).toHaveTextContent("+500 股");

		const expectedAccount = account;
		for (const invalid of [
			{ ...expectedAccount, kind: "paper" },
			{ ...expectedAccount, currency: "USD" },
		]) {
			account = invalid;
			fireEvent.click(screen.getByTestId("pending-ca-book-act-div"));
			await waitFor(() => expect(screen.getByTestId("pending-ca-error")).toHaveTextContent(/回执待核对/));
			expect(onBooked).not.toHaveBeenCalled();
			expect(screen.queryByTestId("pending-ca-receipt")).not.toBeInTheDocument();
		}
		account = expectedAccount;
		fireEvent.click(screen.getByTestId("pending-ca-book-act-div"));
		await waitFor(() => expect(onBooked).toHaveBeenCalledTimes(1));
		expect(postedHeaders).toEqual(Array(3).fill("manual-ca:div:manual-1:101:2026-05-08"));
		expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ["today", "summary"] });
		expect(invalidateSpy).toHaveBeenCalledWith({
			queryKey: ["trading", "manual-account", "ALL_MANUAL"],
		});

		rerender(<PendingCorporateActionsCard items={[]} asOfDate="2026-05-15" onBooked={onBooked} />);
		const confirmation = await screen.findByTestId("pending-ca-receipt");
		expect(confirmation).toHaveTextContent("已入账");
		expect(confirmation).toHaveTextContent("主实盘账本");
		expect(confirmation).toHaveTextContent("贵州茅台");
		expect(confirmation).toHaveTextContent("净现金 ¥1,000.00");
		expect(confirmation.querySelector("details")).not.toHaveAttribute("open");
		expect(confirmation.querySelector("details")).toHaveTextContent("ev-ca-1");
		rerender(<PendingCorporateActionsCard items={items} asOfDate="2026-05-15" onBooked={onBooked} />);
		failNext = true;
		fireEvent.click(screen.getByTestId("pending-ca-book-act-split"));
		expect(await screen.findByTestId("pending-ca-error")).toBeInTheDocument();
	});

	it("renders dividend_tax_manual_verify with inline actual tax input and 0-CNY closeout", async () => {
		const postedBodies: Array<{ idempotencyKey: string; gross_amount: string }> = [];
		server.use(
			http.post("/api/v1/portfolio/accounts/:accountId/events", async ({ request }) => {
				const body = (await request.json()) as { gross_amount: string };
				postedBodies.push({
					idempotencyKey: request.headers.get("Idempotency-Key") ?? "",
					gross_amount: String(body.gross_amount),
				});
				return HttpResponse.json(
					{
						data: {
							account: { account_id: "manual-1", kind: "manual", currency: "CNY" },
							event: {
								currency: "CNY",
								source: "manual_entry",
								corrects_event_id: null,
								reverses_event_id: null,
								replacement_event_type: null,
								external_reference: null,
								account_kind: "manual",
								...body,
								net_cash: String(-Number(body.gross_amount)),
								event_id: "ev-mv-1",
								event_type: "tax",
								account_id: "manual-1",
								event_hash: `account-event:sha256:${"a".repeat(64)}`,
								idempotency_key: request.headers.get("Idempotency-Key"),
							},
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);
		const { wrapper } = createTestClient();
		const onBooked = vi.fn();
		const item: PendingCorporateActionViewModel = {
			actionId: "manual-ca:divtax:manual-1:101:2026-12-10:sell-1",
			accountId: "manual-1",
			accountName: "主实盘账本",
			actionKind: "dividend_tax_manual_verify",
			instrumentId: 101,
			ticker: "600519.SH",
			instrumentName: "贵州茅台",
			assetClass: "stock",
			eventDate: "2026-12-10",
			suggestedEventType: "tax",
			suggestedQuantity: "0",
			suggestedGrossAmount: "0.00",
			taxRate: null,
			holdingPeriodBucket: "le_1m",
			taxableBaseCny: null,
			ledgerHash: "revision-1",
			idempotencyKey: "manual-ca:divtax:manual-1:101:2026-12-10:sell-1",
			explanation: "红利税基未核实 · 请按券商交割单实际代扣税额人工核对登记（系统不自动猜算 0 元）",
		};
		render(<PendingCorporateActionsCard items={[item]} asOfDate="2026-12-10" onBooked={onBooked} />, { wrapper });
		const details = screen.getByTestId("pending-corporate-actions-card");
		const summary = details.querySelector("summary");
		if (summary) fireEvent.click(summary);
		expect(screen.getByTestId("pending-ca-row-dividend_tax_manual_verify")).toHaveTextContent("红利税基待人工核实");
		const bookBtn = screen.getByTestId(`pending-ca-book-${item.actionId}`);
		expect(bookBtn).toBeDisabled();
		// Sub-cent input must NOT enable positive booking (would silently round to "0.00")
		fireEvent.change(screen.getByTestId(`pending-ca-manual-tax-input-${item.actionId}`), {
			target: { value: "0.001" },
		});
		expect(bookBtn).toBeDisabled();
		fireEvent.change(screen.getByTestId(`pending-ca-manual-tax-input-${item.actionId}`), {
			target: { value: "40" },
		});
		expect(bookBtn).toBeEnabled();
		fireEvent.click(bookBtn);
		await waitFor(() => expect(onBooked).toHaveBeenCalledTimes(1));
		expect(postedBodies[0]).toEqual({
			idempotencyKey: item.idempotencyKey,
			gross_amount: "40.00",
		});

		fireEvent.click(screen.getByTestId(`pending-ca-zero-close-${item.actionId}`));
		await waitFor(() => expect(onBooked).toHaveBeenCalledTimes(2));
		expect(postedBodies[1]).toEqual({
			idempotencyKey: item.idempotencyKey,
			gross_amount: "0.00",
		});
	});

	it("opens the seven terms for the review period in place and returns focus on Escape", async () => {
		const user = userEvent.setup();
		const header = (residual: string, fee = "200.00") => (
			<ReviewHeader
				cockpit={
					{
						account_id: "manual-1",
						account_kind: "manual",
						start_date: "2026-05-01",
						end_date: "2026-05-15",
						twr_rate: 0.0842,
						mwr_xirr_rate: 0.215,
						equity_conservation: {
							opening_as_of: "2026-04-30",
							ending_as_of: "2026-05-15",
							opening_equity: "100000.00",
							net_external_inflow: "0.00",
							realized_price_pnl: "4200.00",
							unrealized_pnl_delta: "3620.00",
							pretax_cash_dividends: "1000.00",
							dividend_and_withholding_taxes: "200.00",
							trading_fees_and_charges: fee,
							ending_equity: residual === "0.00" ? "108420.00" : "108419.99",
							expected_ending_equity: "108420.00",
							residual,
							is_reconciled: residual === "0.00",
						},
						cash_identity: {
							opening_equity: 100000,
							net_external_inflow: 0,
							net_pnl_after_fees: 8420,
							ending_equity: 108420,
							total_change: 8420,
							discrepancy: 0,
							reconciles: true,
							is_zero_change: false,
						},
						comparability: {
							is_comparable: true,
							missing_comparators: [],
							model_basis: "strategy",
							veto_counterfactual_rule: "next_close",
							veto_total_count: 0,
							veto_evaluated_count: 0,
							veto_coverage_ratio: null,
						},
						alpha_waterfall: null,
						brinson: {
							benchmark_name: "沪深300",
							portfolio_return: 0.0842,
							benchmark_return: 0.02,
							excess_return: 0.0642,
							allocation_effect: 0.01,
							selection_effect: 0.05,
							interaction_effect: 0.0042,
							buckets: [],
						},
						top_contributors: [],
						segment_returns: [],
						plan_deviations: [],
						trade_count: 2,
						r_sample_count: 2,
						style_attribution: null,
					} as never
				}
				activeAccountKind="manual"
				effectiveAccountId="manual-1"
				allAccountOptions={[{ accountId: "manual-1", accountName: "主实盘账本", kind: "manual" }]}
				onAccountChange={vi.fn()}
				paperAccountOptions={[]}
				comparePaperAccountId=""
				onComparePaperChange={vi.fn()}
				selectableStrategyOptions={[]}
				compareStrategyId=""
				onCompareStrategyChange={vi.fn()}
				benchmarkIndexCode=""
				onBenchmarkChange={vi.fn()}
				periodPreset="month"
				onApplyPreset={vi.fn()}
				startDate="2026-05-01"
				endDate="2026-05-15"
				onStartDateChange={vi.fn()}
				onEndDateChange={vi.fn()}
				isHistoricalReadOnly={false}
				clockAsOfDate={null}
				activeTab="attribution"
				onTabChange={vi.fn()}
				selectedLegId={null}
				expandedPlanId={null}
				allTrades={[]}
				tagRows={[]}
				onOpenMarkdownModal={vi.fn()}
				onOpenBlindReplay={vi.fn()}
			/>
		);
		const { rerender } = render(header("0.00"));

		expect(screen.getByTestId("review-twr-rate")).toHaveTextContent("+8.42%");
		expect(screen.getByTestId("review-xirr-rate")).toHaveTextContent("+21.50%");
		const trigger = screen.getByRole("button", { name: /7项守恒 0.00.*明细/ });
		trigger.focus();
		await user.keyboard("{Enter}");
		const detail = await screen.findByRole("dialog", { name: "七项净值核账" });
		for (const value of [
			"2026-04-30",
			"2026-05-15",
			"期初 ¥100,000.00",
			"净入金 ¥0.00",
			"已实现价差 ¥4,200.00",
			"浮盈变化 ¥3,620.00",
			"税前分红 ¥1,000.00",
			"− 红利税 ¥200.00",
			"− 佣金规费 ¥200.00",
			"期末 ¥108,420.00",
		])
			expect(detail).toHaveTextContent(value);
		await user.keyboard("{Escape}");
		await waitFor(() => expect(trigger).toHaveFocus());
		rerender(header("-0.01"));
		await user.click(screen.getByRole("button", { name: /7项残差 -0.01/ }));
		expect(await screen.findByRole("alert")).toHaveTextContent("预期期末 ¥108,420.00 · 实得 ¥108,419.99 · 残差 -0.01");
		rerender(header("0.00", "200.01"));
		expect(screen.getByText("7 项数据异常，无法核账")).toBeVisible();
		rerender(header("0.01"));
		expect(screen.getByText("7 项数据异常，无法核账")).toBeVisible();
		rerender(header("0.00", ""));
		expect(screen.getByText("7 项数据异常，无法核账")).toBeVisible();
		expect(screen.queryByRole("dialog")).toBeNull();
	});
});
