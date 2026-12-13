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
		r2.unmount();

		const r3 = renderRoute("/portfolio/risk");
		expect(await screen.findByTestId("portfolio-risk-v2-page")).toBeInTheDocument();
		r3.unmount();

		const r4 = renderRoute("/markets/screener");
		expect(await screen.findByTestId("screener-v2-page")).toBeInTheDocument();
		r4.unmount();
	});
});
