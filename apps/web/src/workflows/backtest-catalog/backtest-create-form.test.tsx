import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { BacktestCreateForm } from "./backtest-create-form";

function wrapper({ children }: { readonly children: ReactNode }) {
	return (
		<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
			{children}
		</QueryClientProvider>
	);
}

describe("single-track 5-block BacktestCreateForm", () => {
	beforeEach(() => sessionStorage.clear());

	it("blocks invalid date windows locally and submits pure 5-block QueryClock payload", async () => {
		const user = userEvent.setup();
		const submissions: unknown[] = [];
		server.use(
			http.post("/api/v1/backtests/runs", async ({ request }) => {
				submissions.push(await request.json());
				return HttpResponse.json(
					{ data: { run_id: "track2-run-1", strategy_id: "seed_stock_selection_rotation", status: "pending" } },
					{ status: 202 },
				);
			}),
		);

		render(<BacktestCreateForm strategyId="seed_stock_selection_rotation" version={1} />, { wrapper });
		const submit = screen.getByRole("button", { name: "提交回测" });
		expect(submit).toBeDisabled();

		fireEvent.change(screen.getByLabelText("开始日期"), { target: { value: "2026-11-20" } });
		fireEvent.change(screen.getByLabelText("结束日期"), { target: { value: "2026-11-15" } });
		expect(submit).toBeDisabled();

		fireEvent.change(screen.getByLabelText("结束日期"), { target: { value: "2026-11-25" } });
		fireEvent.change(screen.getByLabelText("业务截止日期（选填）"), { target: { value: "2026-11-25" } });
		await user.selectOptions(screen.getByLabelText("业务时相"), "PRE_OPEN");
		expect(submit).toBeEnabled();

		await user.click(submit);
		expect(await screen.findByRole("link", { name: "查看本次回测" })).toHaveAttribute(
			"href",
			"/research/backtests/track2-run-1",
		);
		expect(submissions).toEqual([
			{
				strategy_id: "seed_stock_selection_rotation",
				strategy_version: 1,
				start_date: "2026-11-20",
				end_date: "2026-11-25",
				as_of_date: "2026-11-25",
				phase: "PRE_OPEN",
				studio_validation: false,
				initial_cash: 1_000_000,
			},
		]);
	});

	it("keeps exact version, QueryClock, and Idempotency-Key across network failure and remount", async () => {
		const user = userEvent.setup();
		const requests: { key: string | null; body: unknown }[] = [];
		server.use(
			http.get("/api/v1/strategies", () =>
				HttpResponse.json({
					data: {
						strategies: [
							{
								strategy_id: "seed_etf_industry_rotation",
								name: "ETF 行业轮动",
								version: 3,
								state: "active",
							},
						],
						total: 1,
					},
				}),
			),
			http.post("/api/v1/backtests/runs", async ({ request }) => {
				requests.push({ key: request.headers.get("Idempotency-Key"), body: await request.json() });
				if (requests.length === 1) return HttpResponse.error();
				return HttpResponse.json(
					{ data: { run_id: "version-2-run", strategy_id: "seed_etf_industry_rotation", status: "running" } },
					{ status: 202 },
				);
			}),
		);

		const first = render(<BacktestCreateForm strategyId="seed_etf_industry_rotation" version={3} />, { wrapper });
		await screen.findByRole("option", { name: "v3 · active" });
		expect(screen.getByRole("option", { name: "v2" })).toBeInTheDocument();
		expect(screen.queryByRole("option", { name: "v2 · active" })).not.toBeInTheDocument();
		await user.selectOptions(screen.getByLabelText("策略版本"), "2");
		fireEvent.change(screen.getByLabelText("开始日期"), { target: { value: "2025-01-02" } });
		fireEvent.change(screen.getByLabelText("结束日期"), { target: { value: "2025-01-31" } });
		fireEvent.change(screen.getByLabelText("初始资金（元）"), { target: { value: "250000.50" } });
		await user.click(screen.getByRole("button", { name: "提交回测" }));
		await screen.findByRole("alert");
		first.unmount();

		const second = render(<BacktestCreateForm strategyId="seed_etf_industry_rotation" version={4} />, { wrapper });
		expect(screen.getByLabelText("策略版本")).toHaveValue("2");
		expect(screen.getByLabelText("开始日期")).toHaveValue("2025-01-02");
		await user.click(screen.getByRole("button", { name: "提交回测" }));
		await screen.findByRole("link", { name: "查看本次回测" });
		expect(requests).toHaveLength(2);
		expect(requests[0]?.key).toBeTruthy();
		expect(requests[1]).toEqual(requests[0]);
		expect(requests[0]?.body).toEqual({
			strategy_id: "seed_etf_industry_rotation",
			strategy_version: 2,
			start_date: "2025-01-02",
			end_date: "2025-01-31",
			phase: "POST_CLOSE",
			studio_validation: false,
			initial_cash: 250000.5,
		});
		second.unmount();

		render(<BacktestCreateForm strategyId="seed_etf_industry_rotation" version={4} />, { wrapper });
		expect(screen.getByRole("link", { name: "查看本次回测" })).toHaveAttribute(
			"href",
			"/research/backtests/version-2-run",
		);
		expect(screen.getByRole("button", { name: "提交回测" })).toBeDisabled();
		await user.click(screen.getByRole("button", { name: "开始另一回测" }));
		expect(screen.getByRole("button", { name: "提交回测" })).toBeEnabled();
	});
});
