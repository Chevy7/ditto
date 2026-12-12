import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { server } from "@/mocks/server";
import { MarketsPage } from "@/workflows/market-pages";

function wrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

describe("MarketsPage public evidence boundary & server-side catalog summary", () => {
	it("removes fake unavailable market overview action overlays", async () => {
		render(<MarketsPage />, { wrapper: wrapper() });
		await expect(screen.findByText("市场覆盖")).resolves.toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "固定视角" })).not.toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "市场深度" })).not.toBeInTheDocument();
	});

	it("separates failed context loading from connection state and can retry", async () => {
		server.use(http.get("/api/v1/market/context", () => HttpResponse.json({ detail: "unavailable" }, { status: 422 })));
		const user = userEvent.setup();
		render(<MarketsPage />, { wrapper: wrapper() });
		await expect(screen.findByText("市场上下文加载失败")).resolves.toBeInTheDocument();
		expect(screen.queryByText("Loading")).not.toBeInTheDocument();
		server.resetHandlers();
		await user.click(screen.getByRole("button", { name: "重试市场上下文" }));
		await expect(screen.findByText("Ready")).resolves.toBeInTheDocument();
	});

	it("live 模式也使用公开合同而非 prototype-only 空态", async () => {
		vi.stubEnv("VITE_USE_MOCK", "false");
		render(<MarketsPage />, { wrapper: wrapper() });

		await expect(screen.findByText("市场覆盖")).resolves.toBeInTheDocument();
		expect(screen.queryByText("prototype only")).not.toBeInTheDocument();
	});

	it("uses server-side exchange summary counts so exchange totals match total catalog denominator", async () => {
		server.use(
			http.get("/api/v1/metadata/instruments/summary", () =>
				HttpResponse.json({
					data: {
						total: 5300,
						exchange_counts: { BSE: 300, SSE: 2300, SZSE: 2700 },
					},
				}),
			),
		);
		render(<MarketsPage />, { wrapper: wrapper() });

		await expect(screen.findByText("5300 个标的")).resolves.toBeInTheDocument();
		expect(await screen.findByText("2300")).toBeInTheDocument();
		expect(screen.getByText("2700")).toBeInTheDocument();
		expect(screen.getByText("300")).toBeInTheDocument();
		expect(screen.queryByText(/北向资金/)).not.toBeInTheDocument();
	});

	it("展示 MarketContext regime、跨市场宏观事实与影响链", async () => {
		render(<MarketsPage />, { wrapper: wrapper() });

		expect((await screen.findAllByText("Risk On")).length).toBeGreaterThan(0);
		expect(screen.getByText("Macro & Cross-Market")).toBeInTheDocument();
		expect(screen.getByText("global_return_1d")).toBeInTheDocument();
		expect(screen.getByText("cyclical")).toBeInTheDocument();
		expect(screen.getAllByText(/market-regime\.v1/).length).toBeGreaterThan(0);
	});

	it("shows independent A-share and ETF latest publishable dates when they diverge (local-129)", async () => {
		server.use(
			http.get("/api/v1/ingestion/close-readiness", () =>
				HttpResponse.json({
					data: {
						datasets: [],
						deadlines: [],
						workstation_baseline: {
							scope_through: { csi_a_share: "2026-10-14", csi_etf_broad: "2026-10-13" },
						},
					},
				}),
			),
		);
		render(<MarketsPage />, { wrapper: wrapper() });
		const item = await screen.findByText("最新行情日");
		await waitFor(() =>
			expect(item.closest('[data-info-unit="market-observation-anchor"]')).toHaveTextContent(
				"A股 2026-10-14 · ETF 2026-10-13",
			),
		);
	});

	it("收盘基线不可得时最新行情日如实显示未解析，页面其余事实不受阻断", async () => {
		server.use(
			http.get("/api/v1/ingestion/close-readiness", () => HttpResponse.json({ detail: "boom" }, { status: 500 })),
		);
		render(<MarketsPage />, { wrapper: wrapper() });
		const item = await screen.findByText("最新行情日");
		await waitFor(() =>
			expect(item.closest('[data-info-unit="market-observation-anchor"]')).toHaveTextContent("未解析"),
		);
		await expect(screen.findByText("5 个标的")).resolves.toBeInTheDocument();
	});
});
