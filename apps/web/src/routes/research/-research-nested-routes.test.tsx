import { createMemoryHistory, createRouter, RouterProvider } from "@tanstack/react-router";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { mockBacktestRuns } from "@/mocks/fixtures/backtest";
import { server } from "@/mocks/server";
import { QueryProvider } from "@/providers";
import { routeTree } from "@/routeTree.gen";

function renderRoute(path: string): void {
	const history = createMemoryHistory({ initialEntries: [path] });
	const router = createRouter({ routeTree, history });

	render(
		<QueryProvider>
			<RouterProvider router={router} />
		</QueryProvider>,
	);
}

describe("research nested routes", () => {
	it("redirects /research directly to Factor Lab v2 (/research/factors)", async () => {
		renderRoute("/research");

		expect(await screen.findByTestId("factor-lab-page")).toBeInTheDocument();
		expect(screen.getByRole("navigation", { name: "研究子导航" })).toBeInTheDocument();
	});

	it("renders the strategy studio instead of the strategy list", async () => {
		renderRoute("/research/strategies/seed_stock_selection_rotation/studio");

		expect(await screen.findByRole("tablist", { name: "编辑模式" })).toBeInTheDocument();
		expect(screen.queryByRole("tab", { name: "概览" })).not.toBeInTheDocument();
		expect(screen.queryByText("Strategies")).not.toBeInTheDocument();
	});

	it("renders Factor Lab v2 workspace alongside the slim 3-item research sub-nav", async () => {
		renderRoute("/research/factors");

		expect(await screen.findByTestId("factor-lab-page")).toBeInTheDocument();
		const subNav = screen.getByRole("navigation", { name: "研究子导航" });
		expect(subNav).toBeInTheDocument();
		expect(screen.getByRole("link", { name: /因子实验室/ })).toBeInTheDocument();
		expect(screen.getByRole("link", { name: /策略库/ })).toBeInTheDocument();
		expect(screen.getByRole("link", { name: /回测对比/ })).toBeInTheDocument();
		expect(screen.queryByRole("link", { name: "实验" })).not.toBeInTheDocument();
		expect(screen.queryByRole("link", { name: "评审" })).not.toBeInTheDocument();
		expect(screen.queryByRole("link", { name: "资产池" })).not.toBeInTheDocument();
	});

	it("gives the strategy catalog its governed workspace with persistent sub-nav", async () => {
		renderRoute("/research/strategies");

		expect(await screen.findByRole("table", { name: "策略目录" })).toBeInTheDocument();
		expect(screen.getByRole("navigation", { name: "研究子导航" })).toBeInTheDocument();
	});

	it("renders the backtest result instead of leaving the backtest catalog mounted", async () => {
		renderRoute("/research/backtests/bt-001");

		expect(await screen.findByTestId("backtest-detail-meta")).toBeInTheDocument();
		expect(screen.queryByRole("region", { name: "受控回测目录" })).not.toBeInTheDocument();
		expect(screen.getByRole("navigation", { name: "研究子导航" })).toBeInTheDocument();
	});

	it("opens queued and running backtests directly from the strategy detail", async () => {
		const user = userEvent.setup();
		const runs = mockBacktestRuns.flatMap((run) =>
			run.status === "running" ? [run, { ...run, run_id: "bt-queued", status: "pending" }] : [run],
		);
		server.use(http.get("/api/v1/backtests/runs", () => HttpResponse.json({ data: runs })));
		renderRoute("/research/strategies/seed_stock_selection_rotation");

		await user.click(await screen.findByRole("link", { name: "进行中的回测" }));
		expect(await screen.findByRole("button", { name: "选择回测 bt-queued" })).toBeInTheDocument();
		expect(screen.getByRole("button", { name: "选择回测 bt-002" })).toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "选择回测 bt-001" })).not.toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "选择回测 bt-003" })).not.toBeInTheDocument();

		await user.selectOptions(screen.getByRole("combobox", { name: "按状态筛选回测" }), "all");
		expect(screen.getByRole("button", { name: "选择回测 bt-001" })).toBeInTheDocument();
	});

	it("links a failed backtest directly to the in-progress list", async () => {
		renderRoute("/research/backtests/bt-003");
		expect(await screen.findByRole("link", { name: "进行中的回测" })).toHaveAttribute(
			"href",
			"/research/backtests?status=active",
		);
	});
});
