import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { ManualSnapshotReconcilePanel } from "../../accounts/components/manual-snapshot-reconcile-panel";
import { ManualStatementImportPanel } from "../../accounts/components/manual-statement-import-panel";
import { SignalsPage } from "../../signals/components/signals-page";

function createWrapper() {
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false }, mutations: { retry: false } },
	});
	return ({ children }: { readonly children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	server.resetHandlers();
	useQueryClockStore.getState().returnToLive();
	vi.restoreAllMocks();
});

describe("Stage A3A Execution Bridge UI", () => {
	it("exports offline QMT/PTrade/THS/EastMoney order baskets from SignalsPage", async () => {
		const user = userEvent.setup();
		const writeText = vi.fn().mockResolvedValue(undefined);
		Object.defineProperty(navigator, "clipboard", {
			configurable: true,
			value: { writeText },
		});

		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						lake_generation_id: 10,
						active_strategy_count: 1,
						veto_count: 0,
						signals: [
							{
								signal_id: "sig-basket-1",
								strategy_id: "strat-1",
								strategy_name: "核心动量",
								signal_date: "2026-10-15",
								intended_trade_date: "2026-10-15",
								instrument_id: 1000001,
								ticker: "600519.SH",
								name: "贵州茅台",
								industry: "食品饮料",
								direction: "buy",
								rank: 1,
								score: 0.95,
								target_weight: 0.25,
								paper_current_weight: 0,
								manual_current_weight: 0,
								weight_delta_vs_manual: 0.25,
								reference_price: 100.0,
								is_suspended: false,
								is_one_word_limit: false,
								has_recent_unlock_30d: false,
								is_vetoed: false,
								veto_reason_code: null,
							},
						],
					},
				}),
			),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		expect(await screen.findByTestId("portfolio-signals-page")).toBeInTheDocument();
		expect(screen.queryByTestId("signals-order-basket-bar")).not.toBeInTheDocument();
		await user.click(screen.getByRole("button", { name: "批量" }));
		const bar = await screen.findByTestId("signals-order-basket-bar");
		expect(bar).toHaveTextContent("离线指令篮子导出");

		const select = screen.getByTestId("signals-basket-format-select");
		await user.selectOptions(select, "ptrade");
		expect(screen.getByTestId("signals-basket-copy-btn")).toBeDisabled();
		await user.click(screen.getByTestId("signal-batch-check-sig-basket-1"));
		await waitFor(() => expect(screen.getByTestId("signals-basket-copy-btn")).toBeEnabled());
		screen.getByTestId("signals-basket-copy-btn").focus();
		await user.keyboard("{Enter}");

		await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
		expect(String(writeText.mock.calls[0]?.[0])).toContain("代码,方向,数量,价格,策略名称");
		expect(String(writeText.mock.calls[0]?.[0])).toContain("600519.SH,1,");
		expect(screen.getByRole("status")).toHaveTextContent("已复制");

		const createObjectUrl = vi.fn(() => "blob:ditto-basket");
		const revokeObjectUrl = vi.fn();
		Object.defineProperty(URL, "createObjectURL", { configurable: true, value: createObjectUrl });
		Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: revokeObjectUrl });
		screen.getByTestId("signals-basket-export-csv-btn").focus();
		await user.keyboard(" ");
		await waitFor(() => expect(createObjectUrl).toHaveBeenCalledTimes(1));
		expect(screen.getByRole("status")).toHaveTextContent("已导出");
		Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
		await user.click(screen.getByTestId("signals-basket-copy-btn"));
		await waitFor(() => expect(screen.getByTestId("signals-feedback")).toHaveTextContent("未能输出指令"));
		expect(writeText).toHaveBeenCalledTimes(1);
		await user.clear(screen.getByLabelText("指令预估费率百分比"));
		expect(screen.getByTestId("signals-basket-export-csv-btn")).toBeDisabled();
	});

	it("reconciles broker holdings/cash snapshot and commits an idempotent adjustment draft", async () => {
		const user = userEvent.setup();
		const onReconciled = vi.fn();
		const postedEvents: unknown[] = [];

		server.use(
			http.post("/api/v1/portfolio/accounts/manual-a/snapshot-reconciliations", async () =>
				HttpResponse.json({
					data: {
						account_id: "manual-a",
						as_of: "2026-08-31",
						ledger_hash: "revision-456",
						reconciled: false,
						ditto_cash_total: "80885.00",
						broker_cash: "80950.00",
						cash_delta: "65.00",
						matched_count: 0,
						mismatch_count: 1,
						unresolved_count: 0,
						position_diffs: [
							{
								status: "qty_mismatch",
								instrument_id: 42,
								symbol: "600519.SH",
								name: "贵州茅台",
								ditto_quantity: "100",
								broker_quantity: "200",
								delta_quantity: "100",
								ditto_avg_cost: "1700.0000",
								broker_avg_cost: "1710.0000",
							},
						],
						adjustment_drafts: [
							{
								draft_id: "cash-dividend-or-interest",
								category: "cash",
								event_type: "interest",
								trade_date: "2026-08-31",
								settlement_date: "2026-08-31",
								idempotency_key: "reconcile:2026-08-31:cash-in:abc",
								instrument_id: null,
								symbol: null,
								quantity: "0",
								price: "0",
								gross_amount: "65.00",
								flow_position: null,
								note: "券商资金快照对账调增（疑似漏记利息：+65.00 CNY）",
								reason: "券商现金多出 +65.00 CNY",
							},
						],
						warnings: ["示例告警"],
					},
				}),
			),
			http.post("/api/v1/portfolio/accounts/manual-a/events", async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				postedEvents.push({ ...body, idempotency_key: request.headers.get("Idempotency-Key") });
				return HttpResponse.json(
					{
						data: {
							account: { account_id: "manual-a", kind: "manual", currency: "CNY" },
							event: {
								account_kind: "manual",
								account_id: "manual-a",
								event_hash: `account-event:sha256:${"a".repeat(64)}`,
								event_id: "posted",
								instrument_id: null,
								currency: "CNY",
								source: "manual_entry",
								corrects_event_id: null,
								reverses_event_id: null,
								replacement_event_type: null,
								external_reference: null,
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
								net_cash: String(body["gross_amount"]),
								event_type: body["event_type"],
								idempotency_key: request.headers.get("Idempotency-Key"),
							},
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(
			<ManualSnapshotReconcilePanel
				accountId="manual-a"
				asOf="2026-08-31"
				currentCash="80885.00"
				onReconciled={onReconciled}
			/>,
			{ wrapper: createWrapper() },
		);

		// Invalid negative cash validation
		const cashInput = screen.getByTestId("reconcile-broker-cash-input");
		await user.clear(cashInput);
		await user.type(cashInput, "-5");
		await user.click(screen.getByTestId("reconcile-run-btn"));
		expect(screen.getByRole("alert")).toHaveTextContent("非负数");

		// Valid reconciliation
		await user.clear(cashInput);
		await user.type(cashInput, "80950.00");
		await user.type(screen.getByTestId("reconcile-snapshot-textarea"), "600519.SH,200,1710.00");
		await user.click(screen.getByTestId("reconcile-run-btn"));

		const report = await screen.findByTestId("reconcile-report");
		expect(report).toHaveTextContent("1 只持仓差异");
		expect(report).toHaveTextContent("600519.SH");
		expect(report).toHaveTextContent("示例告警");

		await user.type(screen.getByTestId("reconcile-snapshot-textarea"), " ");
		expect(screen.queryByTestId("reconcile-commit-draft-cash-dividend-or-interest")).toBeNull();
		await user.click(screen.getByTestId("reconcile-run-btn"));
		await user.click(await screen.findByTestId("reconcile-commit-draft-cash-dividend-or-interest"));
		await waitFor(() => expect(postedEvents).toHaveLength(1));
		expect(postedEvents[0]).toMatchObject({
			expected_ledger_hash: "revision-456",
			event_type: "interest",
			gross_amount: "65.00",
			idempotency_key: "reconcile:2026-08-31:cash-in:abc",
		});
		expect(onReconciled).toHaveBeenCalledTimes(1);
		expect(screen.getByTestId("reconcile-feedback")).toHaveTextContent("已幂等入账调账事件");
	});

	it("exposes all 5 Chinese broker templates and .xlsx/.xls accept list in statement import panel", async () => {
		const user = userEvent.setup();
		render(<ManualStatementImportPanel accountId="manual-a" events={[]} onImported={vi.fn()} />, {
			wrapper: createWrapper(),
		});

		const formatSelect = screen.getByTestId("statement-parser-format") as HTMLSelectElement;
		const options = Array.from(formatSelect.options).map((o) => o.value);
		expect(options).toEqual(["auto", "tonghuashun", "eastmoney", "huatai", "citic", "cms", "ditto_csv"]);

		await user.selectOptions(formatSelect, "huatai");
		expect(formatSelect.value).toBe("huatai");

		const fileInput = screen.getByLabelText("选择对账单 CSV 文件") as HTMLInputElement;
		expect(fileInput.accept).toContain(".xlsx");
		expect(fileInput.accept).toContain(".xls");
	});

	it.each(["buy", "sell", undefined] as const)(
		"rejects a mixed selection until a valid subset is explicitly selected (plan side %s)",
		async (side) => {
			const user = userEvent.setup();
			const writeText = vi.fn().mockResolvedValue(undefined);
			Object.defineProperty(navigator, "clipboard", {
				configurable: true,
				value: { writeText },
			});

			server.use(
				http.get("/api/v1/portfolio/signals/today", () =>
					HttpResponse.json({
						data: {
							signal_date: "2026-10-15",
							lake_generation_id: 10,
							active_strategy_count: 1,
							veto_count: 1,
							signals: [
								{
									signal_id: "sig-ok-buy",
									strategy_id: "strat-1",
									strategy_name: "核心动量",
									signal_date: "2026-10-15",
									intended_trade_date: "2026-10-15",
									instrument_id: 1000001,
									ticker: "600519.SH",
									name: "贵州茅台",
									industry: "食品饮料",
									direction: "buy",
									rank: 1,
									score: 0.95,
									target_weight: 0.25,
									paper_current_weight: 0,
									manual_current_weight: 0,
									weight_delta_vs_manual: 0.25,
									reference_price: 100.0,
									is_suspended: false,
									is_one_word_limit: false,
									has_recent_unlock_30d: false,
									is_vetoed: false,
									veto_reason_code: null,
								},
								{
									signal_id: "sig-vetoed",
									strategy_id: "strat-1",
									strategy_name: "核心动量",
									signal_date: "2026-10-15",
									intended_trade_date: "2026-10-15",
									instrument_id: 1000002,
									ticker: "000001.SZ",
									name: "平安银行",
									industry: "银行",
									direction: "buy",
									rank: 2,
									score: 0.85,
									target_weight: 0.2,
									paper_current_weight: 0,
									manual_current_weight: 0,
									weight_delta_vs_manual: 0.2,
									reference_price: 12.0,
									is_suspended: false,
									is_one_word_limit: false,
									has_recent_unlock_30d: false,
									is_vetoed: true,
									veto_reason_code: "THESIS_INVALIDATED",
								},
								{
									signal_id: "sig-hold",
									strategy_id: "strat-1",
									strategy_name: "核心动量",
									signal_date: "2026-10-15",
									intended_trade_date: "2026-10-15",
									instrument_id: 1000003,
									ticker: "300750.SZ",
									name: "宁德时代",
									industry: "电力设备",
									direction: "hold",
									rank: 3,
									score: 0.75,
									target_weight: 0.2,
									paper_current_weight: 0.2,
									manual_current_weight: 0.2,
									weight_delta_vs_manual: 0.0,
									reference_price: 210.0,
									is_suspended: false,
									is_one_word_limit: false,
									has_recent_unlock_30d: false,
									is_vetoed: false,
									veto_reason_code: null,
								},
								{
									signal_id: "sig-fully-booked",
									strategy_id: "strat-1",
									strategy_name: "核心动量",
									signal_date: "2026-10-15",
									intended_trade_date: "2026-10-15",
									instrument_id: 1000004,
									ticker: "601318.SH",
									name: "中国平安",
									industry: "非银金融",
									direction: "buy",
									rank: 4,
									score: 0.7,
									target_weight: 0.15,
									paper_current_weight: 0,
									manual_current_weight: 0,
									weight_delta_vs_manual: 0.15,
									reference_price: 55.0,
									is_suspended: false,
									is_one_word_limit: false,
									has_recent_unlock_30d: false,
									is_vetoed: false,
									veto_reason_code: null,
								},
							],
						},
					}),
				),
				http.get("/api/v1/portfolio/signal-plans", () =>
					HttpResponse.json({
						data: {
							ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
							plans: [
								{
									plan_id: "plan-booked-1",
									signal_id: "sig-fully-booked",
									strategy_id: "strat-1",
									instrument_id: 1000004,
									signal_date: "2026-10-15",
									side,
									plan_version: 1,
									status: "fully_booked",
									plan_price: "55.00",
									stop_price: null,
									target_price: null,
									note: "",
									account_id: "manual-a",
									progress: {
										status: "fully_booked",
										planned_shares: 300,
										booked_shares: 300,
										confirmed_pending_shares: 0,
										remaining_shares: 0,
										fill_ratio: 1,
										progress_label: "已全额登记 300 / 300 股",
										linked_event_ids: ["ev-1"],
									},
									created_at: "2026-10-15T09:00:00Z",
									updated_at: "2026-10-15T09:30:00Z",
								},
							],
						},
					}),
				),
			);

			render(<SignalsPage />, { wrapper: createWrapper() });

			await user.click(await screen.findByRole("button", { name: "批量" }));
			await screen.findByTestId("signals-order-basket-bar");
			for (const id of ["sig-ok-buy", "sig-fully-booked"])
				await user.click(screen.getByTestId(`signal-batch-check-${id}`));
			const copy = screen.getByTestId("signals-basket-copy-btn");
			expect(copy).toBeDisabled();
			if (side !== "buy") {
				expect(screen.getByTestId("signals-order-basket-bar")).toHaveTextContent("计划归属或方向不明");
				expect(screen.getByTestId("signal-fill-btn-sig-fully-booked")).toBeDisabled();
			}
			expect(screen.getByTestId("signals-order-basket-bar")).toHaveTextContent("601318");
			await user.click(copy);
			expect(writeText).not.toHaveBeenCalled();
			await user.click(screen.getByTestId("signal-batch-check-sig-fully-booked"));
			await waitFor(() => expect(copy).toBeEnabled());
			expect(screen.getByTestId("signals-order-check")).toHaveTextContent(/已移出.*601318/);
			await user.click(copy);
			await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
			const payload = String(writeText.mock.calls[0]?.[0]);
			expect(payload).toContain("600519.SH");
			expect(payload).not.toContain("000001.SZ");
			expect(payload).not.toContain("300750.SZ");
			expect(payload).not.toContain("601318.SH");
		},
	);

	it("disables mutually exclusive sibling cash drafts after committing one cash adjustment", async () => {
		const user = userEvent.setup();
		const postedEvents: unknown[] = [];

		server.use(
			http.post("/api/v1/portfolio/accounts/manual-a/snapshot-reconciliations", async () =>
				HttpResponse.json({
					data: {
						account_id: "manual-a",
						as_of: "2026-08-31",
						ledger_hash: "revision-456",
						reconciled: false,
						ditto_cash_total: "80000.00",
						broker_cash: "80100.00",
						cash_delta: "100.00",
						matched_count: 0,
						mismatch_count: 0,
						unresolved_count: 0,
						position_diffs: [],
						adjustment_drafts: [
							{
								draft_id: "cash-interest-in",
								category: "cash",
								event_type: "interest",
								trade_date: "2026-08-31",
								settlement_date: "2026-08-31",
								idempotency_key: "reconcile:2026-08-31:cash-int:1",
								instrument_id: null,
								symbol: null,
								quantity: "0",
								price: "0",
								gross_amount: "100.00",
								flow_position: null,
								note: "漏记利息 +100.00",
								reason: "券商多出 +100.00",
							},
							{
								draft_id: "cash-deposit-alt",
								category: "cash",
								event_type: "deposit",
								trade_date: "2026-08-31",
								settlement_date: "2026-08-31",
								idempotency_key: "reconcile:2026-08-31:cash-dep:1",
								instrument_id: null,
								symbol: null,
								quantity: "0",
								price: "0",
								gross_amount: "100.00",
								flow_position: "end_of_day",
								note: "漏记转入 +100.00",
								reason: "备选分类：银证转入",
							},
						],
						warnings: [],
					},
				}),
			),
			http.post("/api/v1/portfolio/accounts/manual-a/events", async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				postedEvents.push({ ...body, idempotency_key: request.headers.get("Idempotency-Key") });
				return HttpResponse.json(
					{
						data: {
							account: { account_id: "manual-a", kind: "manual", currency: "CNY" },
							event: {
								account_kind: "manual",
								account_id: "manual-a",
								event_hash: `account-event:sha256:${"a".repeat(64)}`,
								event_id: "posted",
								instrument_id: null,
								currency: "CNY",
								source: "manual_entry",
								corrects_event_id: null,
								reverses_event_id: null,
								replacement_event_type: null,
								external_reference: null,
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
								net_cash: String(body["gross_amount"]),
								event_type: body["event_type"],
								idempotency_key: request.headers.get("Idempotency-Key"),
							},
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(
			<ManualSnapshotReconcilePanel
				accountId="manual-a"
				asOf="2026-08-31"
				currentCash="80000.00"
				onReconciled={vi.fn()}
			/>,
			{ wrapper: createWrapper() },
		);

		await user.click(screen.getByTestId("reconcile-run-btn"));
		const intBtn = await screen.findByTestId("reconcile-commit-draft-cash-interest-in");
		const depBtn = screen.getByTestId("reconcile-commit-draft-cash-deposit-alt");
		expect(depBtn).toBeEnabled();

		await user.click(intBtn);
		await waitFor(() => expect(postedEvents).toHaveLength(1));
		expect(intBtn).toBeDisabled();
		expect(depBtn).toBeDisabled();
		expect(depBtn).toHaveTextContent("已由同组现金草稿覆盖");
	});
});
