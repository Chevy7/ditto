import "@/test/setup-msw";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/entities/query-clock/model/query-clock-store";
import { MarketsPage, WatchlistPage } from "@/workflows/market-pages";

vi.mock("@tanstack/react-router", () => ({
	useNavigate: () => vi.fn(),
	Link: ({ children, ...rest }: { children?: ReactNode; [k: string]: unknown }) => <a {...rest}>{children}</a>,
}));

function wrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

beforeEach(() => localStorage.clear());
afterEach(() => useQueryClockStore.getState().reset());

describe("market information hierarchy", () => {
	it("annotates Markets v2 macro quadrants, observation anchor, and boundary", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-23", "POST_CLOSE");
		render(<MarketsPage view="macro" />, { wrapper: wrapper() });
		await screen.findByTestId("macro-quadrant-erp");
		expect(document.querySelector("[data-info-unit='market-observation-anchor']")).toBeInTheDocument();
		expect(document.querySelector("[data-info-unit='markets-macro-quadrants']")).toBeInTheDocument();
		expect(document.querySelector("[data-info-unit='market-boundary']")).toBeInTheDocument();
	});

	it("annotates watchlist toolbar and boundary", async () => {
		render(<WatchlistPage />, { wrapper: wrapper() });
		await screen.findByText("尚未添加标的");
		expect(document.querySelector("[data-info-unit='watchlist-toolbar']")).toBeInTheDocument();
		expect(document.querySelector("[data-info-unit='watchlist-summary']")).toBeInTheDocument();
		expect(document.querySelector("[data-info-unit='watchlist-catalog']")).toBeInTheDocument();
		expect(document.querySelector("[data-info-unit='watchlist-boundary']")).toBeInTheDocument();
	});
});
