import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { server } from "@/mocks/server";
import { BacktestCreateForm } from "./backtest-create-form";

function wrapper({ children }: { readonly children: ReactNode }) {
	return (
		<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
			{children}
		</QueryClientProvider>
	);
}

describe("ordinary versioned backtest submission", () => {
	beforeEach(() => sessionStorage.clear());

	it("shows the selected publication's last date and blocks a later end date before creating a run", async () => {
		const user = userEvent.setup();
		const submissions: unknown[] = [];
		const windows: [string | null, string | null][] = [];
		const pin = "b".repeat(64);
		let currentEnd = "2026-11-19";
		let coverageOffline = false;
		server.use(
			http.get("/api/v1/backtests/historical-coverage", ({ request }) => {
				const query = new URL(request.url).searchParams;
				expect(query.get("preview")).toBe("true");
				expect(query.get("strategy_id")).toBe("seed_stock_selection_rotation");
				expect(query.get("strategy_version")).toBe("1");
				windows.push([query.get("start_date"), query.get("end_date")]);
				if (coverageOffline) return HttpResponse.error();
				return HttpResponse.json({
					data:
						query.get("data_version_id") === pin
							? { end_date: "2026-11-18", data_version_id: pin, eligible: true }
							: { end_date: currentEnd, data_version_id: "a".repeat(64), eligible: true, preview_only: true },
				});
			}),
			http.post("/api/v1/backtests/runs", async ({ request }) => {
				submissions.push(await request.json());
				return HttpResponse.json(
					{ data: { run_id: "covered-run", strategy_id: "seed_stock_selection_rotation", status: "running" } },
					{ status: 202 },
				);
			}),
		);
		render(<BacktestCreateForm strategyId="seed_stock_selection_rotation" version={1} />, { wrapper });
		await user.selectOptions(screen.getByLabelText("历史请求用途"), "reconstruction");
		fireEvent.change(screen.getByLabelText("开始日期"), { target: { value: "2026-11-15" } });
		const end = screen.getByLabelText("结束日期");
		const submit = screen.getByRole("button", { name: "提交回测" });
		expect(submit).toBeDisabled();
		fireEvent.change(end, { target: { value: "2026-11-14" } });
		expect(submit).toBeDisabled();
		fireEvent.change(end, { target: { value: "2026-11-20" } });
		await screen.findByText("当前规范数据覆盖至 2026-11-19。");
		expect(windows).toEqual([["2026-11-15", "2026-11-20"]]);
		expect(await screen.findByRole("alert")).toHaveTextContent("结束日期不能晚于 2026-11-19");
		expect(submit).toBeDisabled();
		expect(submissions).toHaveLength(0);

		const refresh = screen.getByRole("button", { name: "重新核对覆盖范围" });
		coverageOffline = true;
		await user.click(refresh);
		await screen.findByText("暂无法核对规范数据覆盖范围。");
		expect(end).not.toHaveAttribute("max");

		coverageOffline = false;
		currentEnd = "2026-11-20";
		await user.click(refresh);
		await screen.findByText("当前规范数据覆盖至 2026-11-20。");
		expect(await screen.findByText(/可提交验证。/)).toBeVisible();
		expect(submit).toBeEnabled();

		fireEvent.change(end, { target: { value: "2026-11-19" } });
		fireEvent.change(screen.getByLabelText("规范数据版本（选填）"), { target: { value: pin } });
		await screen.findByText("所选规范数据覆盖至 2026-11-18。");
		expect(submit).toBeDisabled();

		fireEvent.change(end, { target: { value: "2026-11-18" } });
		await screen.findByText("所选规范数据覆盖至 2026-11-18。");
		await user.click(submit);
		await screen.findByRole("link", { name: "查看本次回测" });
		expect(submissions).toEqual([expect.objectContaining({ end_date: "2026-11-18", data_version_id: pin })]);
	});

	it("uses the published business dates and performs a read-only complete check of the same version", async () => {
		const user = userEvent.setup();
		const pinned = "b".repeat(64);
		const submissions: unknown[] = [];
		let fullEligible = false;
		server.use(
			http.get("/api/v1/backtests/historical-coverage", ({ request }) => {
				const query = new URL(request.url).searchParams;
				const preview = query.get("preview") === "true";
				if (!preview) expect(query.get("data_version_id")).toBe(pinned);
				return HttpResponse.json({
					data: {
						end_date: "2026-12-04",
						effective_start_date: "2026-12-01",
						effective_end_date: "2026-12-04",
						data_version_id: pinned,
						eligible: preview || fullEligible,
						preview_only: preview,
						...(!preview && !fullEligible ? { reason: "2026-12-01 当日财务共同覆盖为零。" } : {}),
					},
				});
			}),
			http.post("/api/v1/backtests/runs", async ({ request }) => {
				submissions.push(await request.json());
				return HttpResponse.json(
					{ data: { run_id: "weekend-run", strategy_id: "seed_stock_selection_rotation", status: "running" } },
					{ status: 202 },
				);
			}),
		);
		render(<BacktestCreateForm strategyId="seed_stock_selection_rotation" version={1} />, { wrapper });
		fireEvent.change(screen.getByLabelText("开始日期"), { target: { value: "2026-12-01" } });
		fireEvent.change(screen.getByLabelText("结束日期"), { target: { value: "2026-12-06" } });
		await screen.findByText("开市区间 2026-12-01 至 2026-12-04。");
		const submit = screen.getByRole("button", { name: "提交回测" });
		expect(submit).toBeEnabled();
		await user.click(screen.getByRole("button", { name: "完整预检" }));
		await screen.findByText("2026-12-01 当日财务共同覆盖为零。");
		expect(submit).toBeDisabled();
		expect(submissions).toHaveLength(0);
		fullEligible = true;
		await user.click(screen.getByRole("button", { name: "完整预检" }));
		await screen.findByText("完整预检通过。");
		await user.click(submit);
		await screen.findByRole("link", { name: "查看本次回测" });
		expect(submissions).toEqual([expect.objectContaining({ end_date: "2026-12-06", data_version_id: pinned })]);
	});

	it("keeps the original request and only submits a checked shorter window after confirmation", async () => {
		const user = userEvent.setup();
		const pin = "b".repeat(64);
		const submissions: unknown[] = [];
		server.use(
			http.get("/api/v1/backtests/historical-coverage", ({ request }) => {
				const preview = new URL(request.url).searchParams.get("preview") === "true";
				return HttpResponse.json({
					data: {
						end_date: "2026-12-04",
						data_version_id: pin,
						eligible: false,
						preview_only: preview,
						reason: "首个尚未覆盖的开市日为 2026-12-07。",
						...(!preview
							? {
									suggested_window: {
										start_date: "2026-12-01",
										end_date: "2026-12-04",
										discarded_sessions: ["2026-12-07"],
									},
								}
							: {}),
					},
				});
			}),
			http.post("/api/v1/backtests/runs", async ({ request }) => {
				submissions.push(await request.json());
				return HttpResponse.json(
					{ data: { run_id: "trimmed-run", strategy_id: "seed_stock_selection_rotation", status: "running" } },
					{ status: 202 },
				);
			}),
		);
		render(<BacktestCreateForm strategyId="seed_stock_selection_rotation" version={1} />, { wrapper });
		fireEvent.change(screen.getByLabelText("开始日期"), { target: { value: "2026-12-01" } });
		fireEvent.change(screen.getByLabelText("结束日期"), { target: { value: "2026-12-07" } });
		const submit = screen.getByRole("button", { name: "提交回测" });
		await user.click(await screen.findByRole("button", { name: "完整预检" }));
		expect(submit).toBeDisabled();
		expect(submissions).toHaveLength(0);
		await user.click(await screen.findByRole("button", { name: "确认使用此区间" }));
		expect(submit).toBeEnabled();
		await user.click(screen.getByRole("button", { name: "撤销确认" }));
		expect(submit).toBeDisabled();
		await user.click(screen.getByRole("button", { name: "确认使用此区间" }));
		await user.click(submit);
		await screen.findByRole("link", { name: "查看本次回测" });
		expect(submissions).toEqual([
			expect.objectContaining({
				start_date: "2026-12-01",
				end_date: "2026-12-07",
				data_version_id: pin,
				confirmed_window: { start_date: "2026-12-01", end_date: "2026-12-04" },
			}),
		]);
	});

	it("shows missing strategy inputs and allows choosing an eligible equivalent scope", async () => {
		const user = userEvent.setup();
		const alternative = "b".repeat(64);
		server.use(
			http.get("/api/v1/backtests/historical-coverage", ({ request }) => {
				const explicit = new URL(request.url).searchParams.get("data_version_id") === alternative;
				return HttpResponse.json({
					data: {
						data_version_id: explicit ? alternative : "a".repeat(64),
						start_date: "2026-10-01",
						end_date: "2026-11-19",
						scope_key: "csi_a_share",
						eligible: explicit,
						...(explicit
							? {}
							: {
									reason: "规范数据缺少必需数据表: balance_sheet, income_statement",
									missing_datasets: ["balance_sheet", "income_statement"],
									alternatives: [{ data_version_id: alternative, start_date: "2026-10-01", end_date: "2026-11-19" }],
								}),
					},
				});
			}),
		);
		render(<BacktestCreateForm strategyId="seed_stock_selection_rotation" version={1} />, { wrapper });
		fireEvent.change(screen.getByLabelText("开始日期"), { target: { value: "2026-11-09" } });
		fireEvent.change(screen.getByLabelText("结束日期"), { target: { value: "2026-11-19" } });
		expect(await screen.findByRole("alert")).toHaveTextContent("balance_sheet, income_statement");
		expect(screen.getByRole("button", { name: "提交回测" })).toBeDisabled();
		await user.click(screen.getByRole("button", { name: /选择版本 A 股价格与执行/ }));
		await screen.findByText("所选规范数据覆盖至 2026-11-19。");
		expect(screen.getByLabelText("规范数据版本（选填）")).toHaveValue(alternative);
		expect(screen.getByRole("button", { name: "提交回测" })).toBeEnabled();
	});

	it("recovers the original submission receipt after the current coverage retreats", async () => {
		const user = userEvent.setup();
		const requests: { key: string | null; body: unknown }[] = [];
		let currentEnd = "2026-11-20";
		server.use(
			http.get("/api/v1/backtests/historical-coverage", () =>
				HttpResponse.json({ data: { end_date: currentEnd, data_version_id: "a".repeat(64), eligible: true } }),
			),
			http.post("/api/v1/backtests/runs", async ({ request }) => {
				requests.push({ key: request.headers.get("Idempotency-Key"), body: await request.json() });
				if (requests.length === 1) return HttpResponse.error();
				return HttpResponse.json(
					{ data: { run_id: "original-run", strategy_id: "seed_stock_selection_rotation", status: "running" } },
					{ status: 202 },
				);
			}),
		);
		const first = render(<BacktestCreateForm strategyId="seed_stock_selection_rotation" version={1} />, { wrapper });
		await user.selectOptions(screen.getByLabelText("历史请求用途"), "reconstruction");
		fireEvent.change(screen.getByLabelText("开始日期"), { target: { value: "2026-11-15" } });
		fireEvent.change(screen.getByLabelText("结束日期"), { target: { value: "2026-11-20" } });
		await screen.findByText("当前规范数据覆盖至 2026-11-20。");
		await user.click(screen.getByRole("button", { name: "提交回测" }));
		await screen.findByRole("alert");
		first.unmount();

		currentEnd = "2026-11-19";
		render(<BacktestCreateForm strategyId="seed_stock_selection_rotation" version={1} />, { wrapper });
		const submit = screen.getByRole("button", { name: "提交回测" });
		await user.click(submit);
		await screen.findByRole("link", { name: "查看本次回测" });
		expect(requests).toHaveLength(2);
		expect(requests[0]?.key).toBeTruthy();
		expect(requests[0]?.body).toMatchObject({ data_version_id: "a".repeat(64) });
		expect(requests[1]).toEqual(requests[0]);
	});

	it("keeps exact version and business inputs after an unknown response and remount, then restores its receipt", async () => {
		const user = userEvent.setup();
		const requests: { key: string | null; body: unknown }[] = [];
		server.use(
			http.get("/api/v1/strategies/v3/specs", () =>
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
			http.get("/api/v1/backtests/historical-coverage", () =>
				HttpResponse.json({ data: { end_date: "2025-01-31", data_version_id: "a".repeat(64), eligible: true } }),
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
		await screen.findByRole("option", { name: "v2 · active" });
		await user.selectOptions(screen.getByLabelText("策略版本"), "2");
		fireEvent.change(screen.getByLabelText("开始日期"), { target: { value: "2025-01-02" } });
		fireEvent.change(screen.getByLabelText("结束日期"), { target: { value: "2025-01-31" } });

		fireEvent.change(screen.getByLabelText("初始资金（元）"), { target: { value: "250000.50" } });
		fireEvent.change(screen.getByLabelText("规范数据版本（选填）"), { target: { value: "a".repeat(64) } });
		await user.click(screen.getByLabelText("允许实验数据"));
		await screen.findByText("所选规范数据覆盖至 2025-01-31。");
		await user.click(screen.getByRole("button", { name: "提交回测" }));
		await screen.findByRole("alert");
		expect(screen.getByLabelText("初始资金（元）")).toHaveValue(250000.5);
		first.unmount();
		const second = render(<BacktestCreateForm strategyId="seed_etf_industry_rotation" version={4} />, { wrapper });
		expect(screen.getByLabelText("策略版本")).toHaveValue("2");
		expect(screen.getByLabelText("开始日期")).toHaveValue("2025-01-02");
		expect(screen.getByLabelText("允许实验数据")).toBeChecked();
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
			initial_cash: 250000.5,
			allow_experimental_data: true,
			historical_reconstruction: false,
			data_version_id: "a".repeat(64),
		});
		second.unmount();
		render(<BacktestCreateForm strategyId="seed_etf_industry_rotation" version={4} />, { wrapper });
		expect(screen.getByRole("link", { name: "查看本次回测" })).toHaveAttribute(
			"href",
			"/research/backtests/version-2-run",
		);
		expect(screen.getByRole("button", { name: "提交回测" })).toBeDisabled();
		expect(requests).toHaveLength(2);
		await user.click(screen.getByRole("button", { name: "开始另一回测" }));
		await screen.findByText("所选规范数据覆盖至 2025-01-31。");
		expect(screen.getByRole("button", { name: "提交回测" })).toBeEnabled();
	});
});
