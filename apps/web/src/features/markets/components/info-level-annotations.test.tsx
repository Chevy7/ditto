import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { ASharesPage, MarketsPage, WatchlistPage } from "@/workflows/market-pages";

function wrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

beforeEach(() => localStorage.clear());

describe("market information hierarchy", () => {
	it("annotates market coverage, directory and rows", async () => {
		render(<MarketsPage />, { wrapper: wrapper() });
		await screen.findByText("贵州茅台");
		expect(document.querySelector("[data-info-unit='market-boundary']")).toBeInTheDocument();
		expect(document.querySelector("[data-info-unit='instrument-directory']")).toBeInTheDocument();
		expect(document.querySelectorAll("[data-info-unit='instrument-row']")).toHaveLength(5);
	});

	it("annotates A-share coverage and identity rows", async () => {
		render(<ASharesPage />, { wrapper: wrapper() });
		await screen.findByText("贵州茅台");
		expect(document.querySelector("[data-info-unit='a-share-coverage']")).toBeInTheDocument();
		expect(document.querySelectorAll("[data-info-unit='a-share-row']")).toHaveLength(3);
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
