import "@/test/setup-msw";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it } from "vitest";
import { bookSignalPlanLeg, confirmSignalPlanLeg, upsertSignalPlan } from "@/entities/account";
import { useManualDraftsStore } from "../stores/manual-drafts-store";
import { ManualAccountEventComposer } from "./manual-account-event-composer";
import { ManualAccountWorkspace } from "./manual-account-workspace";

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

const INSTRUMENTS = [
	{ instrumentId: 1000001, tsCode: "600519.SH", name: "贵州茅台", exchange: "SSE", assetClass: "stock" },
	{ instrumentId: 1000002, tsCode: "300750.SZ", name: "宁德时代", exchange: "SZSE", assetClass: "stock" },
] as const;

afterEach(() => {
	useManualDraftsStore.getState().resetAll();
});

describe("Accounts Stage N3A — 4 Independent Direction Drafts, Overwrite Guard & Plan Progress Sync", () => {
	it("preserves 4 independent drafts (buy, sell, deposit, withdraw) across direction switches without data loss", async () => {
		const user = userEvent.setup();
		render(
			<ManualAccountEventComposer
				accountId="manual-a"
				asOf="2026-10-15"
				busy={false}
				positions={[]}
				instrumentOptions={INSTRUMENTS}
				onSubmit={async () => "rejected"}
			/>,
		);

		// 1. Fill BUY draft
		fireEvent.change(screen.getByLabelText("数量"), { target: { value: "500" } });
		fireEvent.change(screen.getByLabelText("价格"), { target: { value: "60.50" } });
		fireEvent.change(screen.getByLabelText("备注"), { target: { value: "买单草稿-茅台" } });

		// 2. Switch to SELL tab -> starts clean, fill SELL draft
		await user.click(screen.getByTestId("manual-draft-tab-sell"));
		expect(screen.getByLabelText("数量")).toHaveValue("");
		fireEvent.change(screen.getByLabelText("数量"), { target: { value: "300" } });
		fireEvent.change(screen.getByLabelText("备注"), { target: { value: "卖单草稿-减仓" } });

		// 3. Switch to DEPOSIT tab -> fill deposit draft
		await user.click(screen.getByTestId("manual-draft-tab-deposit"));
		fireEvent.change(screen.getByLabelText("总额"), { target: { value: "50000" } });
		fireEvent.change(screen.getByLabelText("备注"), { target: { value: "银证转入草稿" } });

		// 4. Switch to WITHDRAW tab -> fill withdrawal draft
		await user.click(screen.getByTestId("manual-draft-tab-withdraw"));
		expect(screen.getByLabelText("事件类型")).toHaveValue("withdrawal");
		fireEvent.change(screen.getByLabelText("总额"), { target: { value: "12000" } });
		fireEvent.change(screen.getByLabelText("备注"), { target: { value: "银证转出草稿" } });

		// 5. Cycle back through all 4 tabs and verify EVERY field is 100% preserved
		await user.click(screen.getByTestId("manual-draft-tab-buy"));
		expect(screen.getByLabelText("数量")).toHaveValue("500");
		expect(screen.getByLabelText("价格")).toHaveValue("60.50");
		expect(screen.getByLabelText("备注")).toHaveValue("买单草稿-茅台");

		await user.click(screen.getByTestId("manual-draft-tab-sell"));
		expect(screen.getByLabelText("数量")).toHaveValue("300");
		expect(screen.getByLabelText("备注")).toHaveValue("卖单草稿-减仓");

		await user.click(screen.getByTestId("manual-draft-tab-deposit"));
		expect(screen.getByLabelText("总额")).toHaveValue("50000");
		expect(screen.getByLabelText("备注")).toHaveValue("银证转入草稿");

		await user.click(screen.getByTestId("manual-draft-tab-withdraw"));
		expect(screen.getByLabelText("总额")).toHaveValue("12000");
		expect(screen.getByLabelText("备注")).toHaveValue("银证转出草稿");
	});

	it("asks explicit '替换为新标的 / 保留原稿' confirmation when cross-page draft targets a populated draft", async () => {
		const user = userEvent.setup();
		const { rerender } = render(
			<ManualAccountEventComposer
				accountId="manual-a"
				asOf="2026-10-15"
				busy={false}
				positions={[]}
				instrumentOptions={INSTRUMENTS}
				onSubmit={async () => "rejected"}
			/>,
		);

		// Populate existing BUY draft
		fireEvent.change(screen.getByLabelText("数量"), { target: { value: "400" } });
		fireEvent.change(screen.getByLabelText("价格"), { target: { value: "180.00" } });
		fireEvent.change(screen.getByLabelText("备注"), { target: { value: "原买单未提交草稿" } });

		// Cross-page "建计划草稿" arrives targeting BUY with a new symbol (300750.SZ)
		rerender(
			<ManualAccountEventComposer
				accountId="manual-a"
				asOf="2026-10-15"
				busy={false}
				positions={[]}
				instrumentOptions={INSTRUMENTS}
				incomingPlanDraft={{
					side: "buy",
					instrumentId: 1000002,
					tsCode: "300750.SZ",
					name: "宁德时代",
					price: 215.5,
					stop: 198.0,
					target: 250.0,
					quantity: 200,
				}}
				onSubmit={async () => "rejected"}
			/>,
		);

		// Must NOT silently overwrite! Shows explicit confirmation banner
		const guard = await screen.findByTestId("manual-draft-overwrite-guard");
		expect(guard).toHaveTextContent("替换为新标的");
		expect(guard).toHaveTextContent("保留原稿");
		expect(screen.getByLabelText("数量")).toHaveValue("400");
		expect(screen.getByLabelText("备注")).toHaveValue("原买单未提交草稿");

		// Clicking "保留原稿" keeps original draft intact
		await user.click(within(guard).getByTestId("manual-draft-keep-btn"));
		expect(screen.queryByTestId("manual-draft-overwrite-guard")).not.toBeInTheDocument();
		expect(screen.getByLabelText("数量")).toHaveValue("400");
		expect(screen.getByLabelText("备注")).toHaveValue("原买单未提交草稿");

		// Re-trigger incoming cross-page draft and choose "替换为新标的"
		rerender(
			<ManualAccountEventComposer
				accountId="manual-a"
				asOf="2026-10-15"
				busy={false}
				positions={[]}
				instrumentOptions={INSTRUMENTS}
				incomingPlanDraft={{
					side: "buy",
					instrumentId: 1000002,
					tsCode: "300750.SZ",
					name: "宁德时代",
					price: 215.5,
					stop: 198.0,
					target: 250.0,
					quantity: 200,
					note: "来自K线计划草稿",
				}}
				onSubmit={async () => "rejected"}
			/>,
		);
		const guard2 = await screen.findByTestId("manual-draft-overwrite-guard");
		await user.click(within(guard2).getByTestId("manual-draft-replace-btn"));
		expect(screen.getByLabelText("数量")).toHaveValue("200");
		expect(screen.getByLabelText("价格")).toHaveValue("215.5");
		expect(screen.getByLabelText("结构止损价（1R）")).toHaveValue("198");
		expect(screen.getByLabelText("计划目标价（1R）")).toHaveValue("250");
	});

	it("surfaces synced live execution plan progress in ManualAccountWorkspace PositionsTable (View 7 of 7-view sync)", async () => {
		await upsertSignalPlan({
			plan_id: "plan-sync-acct",
			account_id: "manual-a",
			signal_date: "2026-10-15",
			basis_close_date: "2026-10-14",
			earliest_executable_date: "2026-10-15",
			instrument_id: 42,
			side: "sell",
			planned_shares: 700,
			plan_price: 60.0,
		});
		await confirmSignalPlanLeg("plan-sync-acct", { shares: 400, price: 60.0, executed_at: "10:15:00" });
		await bookSignalPlanLeg("plan-sync-acct", {
			actor: "trader",
			trade_date: "2026-10-15",
			settlement_date: "2026-10-15",
		});

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-10-15" instrumentOptions={INSTRUMENTS} />, {
			wrapper: createWrapper(),
		});

		await waitFor(() => {
			expect(screen.getByText("待解析 #42")).toBeInTheDocument();
			expect(screen.getByTestId("manual-position-plan-progress-42")).toHaveTextContent(
				"已登记 400 / 700 股 · 余 300 股",
			);
		});
	});
});
