import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/mocks/server";
import { ManualSnapshotReconcilePanel } from "./manual-snapshot-reconcile-panel";
import { ManualStatementImportPanel } from "./manual-statement-import-panel";
import { SignalsPage } from "./signals-page";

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
								ts_code: "600519.SH",
								name: "贵州茅台",
								industry: "食品饮料",
								direction: "buy",
								rank: 1,
								score: 0.95,
								target_weight: 0.25,
								paper_current_weight: 0,
								manual_current_weight: 0,
								weight_delta_vs_manual: 0.25,
								reference_price: 1700.0,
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

		const bar = await screen.findByTestId("signals-order-basket-bar");
		expect(bar).toHaveTextContent("离线指令篮子导出");

		const select = screen.getByTestId("signals-basket-format-select");
		await user.selectOptions(select, "ptrade");
		await user.click(screen.getByTestId("signals-basket-copy-btn"));

		await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
		expect(String(writeText.mock.calls[0]?.[0])).toContain("代码,方向,数量,价格,策略名称");
		expect(String(writeText.mock.calls[0]?.[0])).toContain("600519.SH,1,");
		expect(screen.getByRole("status")).toHaveTextContent("已复制");

		const createObjectUrl = vi.fn(() => "blob:ditto-basket");
		const revokeObjectUrl = vi.fn();
		Object.defineProperty(URL, "createObjectURL", { configurable: true, value: createObjectUrl });
		Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: revokeObjectUrl });
		await user.click(screen.getByTestId("signals-basket-export-csv-btn"));
		expect(createObjectUrl).toHaveBeenCalledTimes(1);
		expect(screen.getByRole("status")).toHaveTextContent("已导出");
	});

	it("reconciles broker holdings/cash snapshot and commits an idempotent adjustment draft", async () => {
		const user = userEvent.setup();
		const onReconciled = vi.fn();
		const postedEvents: unknown[] = [];

		server.use(
			http.post("/api/v1/portfolio/accounts/manual-a/reconcile-snapshot", async () =>
				HttpResponse.json({
					data: {
						account_id: "manual-a",
						as_of: "2026-08-31",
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
			http.post("/api/v1/manual/accounts/manual-a/events", async ({ request }) => {
				postedEvents.push(await request.json());
				return HttpResponse.json({ data: { status: "created" } }, { status: 201 });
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

		await user.click(screen.getByTestId("reconcile-commit-draft-cash-dividend-or-interest"));
		await waitFor(() => expect(postedEvents).toHaveLength(1));
		expect(postedEvents[0]).toMatchObject({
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
});
