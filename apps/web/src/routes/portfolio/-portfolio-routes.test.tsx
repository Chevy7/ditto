import "@/test/setup-msw";
import { createMemoryHistory, createRouter, RouterProvider } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { QueryProvider } from "@/providers";
import { routeTree } from "@/routeTree.gen";

vi.mock("@/components/chart", async () => {
	const actual = await vi.importActual<typeof import("@/components/chart")>("@/components/chart");
	return {
		...actual,
		ChartCockpit: ({ ariaLabel }: { readonly ariaLabel?: string }) => (
			<section data-testid="mock-chart-cockpit" aria-label={ariaLabel} />
		),
	};
});

function renderRoute(path: string) {
	const history = createMemoryHistory({ initialEntries: [path] });
	const router = createRouter({ routeTree, history });
	return render(
		<QueryProvider>
			<RouterProvider router={router} />
		</QueryProvider>,
	);
}

describe("Phase 3 portfolio & screener routes and workflows", () => {
	it("redirects /portfolio to /portfolio/accounts and switches account tabs", async () => {
		renderRoute("/portfolio");
		expect(await screen.findByTestId("unified-accounts-page")).toBeInTheDocument();
		expect(screen.getByRole("navigation", { name: "组合子导航" })).toBeInTheDocument();
		fireEvent.click(screen.getByTestId("accounts-tab-paper"));
		await waitFor(() => expect(screen.getByTestId("accounts-tab-paper")).toHaveAttribute("aria-selected", "true"));
	});

	it("renders /portfolio/signals, /portfolio/review, /portfolio/risk, and /markets/screener", async () => {
		const r1 = renderRoute("/portfolio/signals");
		expect(await screen.findByTestId("portfolio-signals-page")).toBeInTheDocument();
		r1.unmount();

		const r2 = renderRoute("/portfolio/review?account_id=manual-a&start_date=2026-10-01&end_date=2026-10-15");
		expect(await screen.findByTestId("review-cockpit-page")).toBeInTheDocument();
		expect(screen.getByText("按交易日复盘，包含事后补录与更正")).toBeInTheDocument();
		r2.unmount();

		const r3 = renderRoute("/portfolio/risk");
		expect(await screen.findByTestId("portfolio-risk-v2-page")).toBeInTheDocument();
		r3.unmount();

		const r4 = renderRoute("/markets/screener");
		expect(await screen.findByTestId("screener-v2-page")).toBeInTheDocument();
		r4.unmount();
	});

	it("syncs /portfolio/risk scenario switches to the URL and flags duplicate/invalid search params without window.location.search", async () => {
		const history = createMemoryHistory({
			initialEntries: ["/portfolio/risk?account_id=manual-1&plan_id=plan-1&scenario=single"],
		});
		const router = createRouter({ routeTree, history });
		const r = render(
			<QueryProvider>
				<RouterProvider router={router} />
			</QueryProvider>,
		);
		expect(await screen.findByTestId("portfolio-risk-v2-page")).toBeInTheDocument();
		const allPendingBtn = await screen.findByTestId("risk-scenario-all-pending");
		fireEvent.click(allPendingBtn);
		await waitFor(() => {
			expect(router.state.location.searchStr).toContain("scenario=all_pending");
			expect((router.state.location.search as { scenario?: string }).scenario).toBe("all_pending");
		});
		r.unmount();

		const badHistory = createMemoryHistory({
			initialEntries: [
				"/portfolio/risk?account_id=manual-1&account_id=manual-2&signal_date=2026-13-70&phase=POST_CLOSE",
			],
		});
		const badRouter = createRouter({ routeTree, history: badHistory });
		render(
			<QueryProvider>
				<RouterProvider router={badRouter} />
			</QueryProvider>,
		);
		const banner = await screen.findByTestId("risk-context-anomaly-banner");
		expect(banner).toHaveTextContent("account_id");
		expect(banner).toHaveTextContent("signal_date");

		// Double validateSearch must retain as_of_date != observeDate conflict & reject invalid plan_version
		const validate = (await import("./risk")).Route.options.validateSearch;
		if (typeof validate === "function") {
			const pass1 = validate({
				as_of_date: "2026-12-15",
				observeDate: "2026-12-14",
				phase: "POST_CLOSE",
				plan_version: "0",
			}) as { plan_version?: number; contextAnomalies?: readonly { kind: string; field: string }[] };
			const pass2 = validate(pass1 as Record<string, unknown>) as {
				plan_version?: number;
				contextAnomalies?: readonly { kind: string; field: string }[];
			};
			expect(pass1.plan_version).toBeUndefined();
			expect(pass2.plan_version).toBeUndefined();
			expect(
				pass2.contextAnomalies?.some((a) => a.field === "as_of_date" && a.kind === "duplicate_param_conflict"),
			).toBe(true);
		}
	});
});
