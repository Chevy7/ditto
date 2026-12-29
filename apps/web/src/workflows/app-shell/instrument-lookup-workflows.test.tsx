import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { InstrumentAutocomplete, type InstrumentAutocompleteOption } from "@/components/data/instrument-autocomplete";
import type { WatchlistSearchFn } from "@/features/markets/components/market-view-contracts";
import { WatchlistSearchForm } from "@/features/markets/components/watchlist-search-form";
import { server } from "@/test/setup-msw";
import { WatchlistPage } from "../market-pages/market-pages";
import { PortfolioAccountsWorkflow } from "../portfolio-accounts/portfolio-accounts-workflow";
import { CommandPaletteWorkflow } from "./command-palette-workflow";

const navigate = vi.fn();
const select = vi.fn();
vi.mock("@tanstack/react-router", async (importOriginal) => ({
	...(await importOriginal<typeof import("@tanstack/react-router")>()),
	useNavigate: () => navigate,
}));
vi.mock("@/features/portfolio", () => ({
	UnifiedAccountsPage: ({
		instrumentOptions,
		isSearchingInstruments,
		onInstrumentSearchChange,
		onRetryInstrumentSearch,
	}: {
		instrumentOptions: readonly InstrumentAutocompleteOption[];
		isSearchingInstruments: boolean;
		onInstrumentSearchChange: (q: string) => void;
		onRetryInstrumentSearch?: () => void;
	}) => (
		<InstrumentAutocomplete
			options={instrumentOptions}
			value={null}
			onSelect={select}
			onQueryChange={onInstrumentSearchChange}
			isLoading={isSearchingInstruments}
			onRetry={onRetryInstrumentSearch}
		/>
	),
}));
vi.mock("@/features/markets", () => ({
	WatchlistPage: ({ searchCatalog }: { searchCatalog: WatchlistSearchFn }) => (
		<WatchlistSearchForm searchCatalog={searchCatalog} onAdd={select} savedIds={[]} />
	),
}));

const rows = [
	{
		instrument_id: 1200001,
		name: "贵州茅台",
		ticker: "600519.SH",
		exchange: "SSE",
		asset_class: "stock",
		is_active: true,
	},
	{
		instrument_id: 1200002,
		name: "平安银行",
		ticker: "000001.SZ",
		exchange: "SZSE",
		asset_class: "stock",
		is_active: true,
	},
	{
		instrument_id: 1200003,
		name: "沪深300ETF",
		ticker: "510300.SH",
		exchange: "SSE",
		asset_class: "etf",
		is_active: true,
	},
] as const;
const terms = [
	["gzmt", 0],
	["贵州茅台", 0],
	["600519", 0],
	["payh", 1],
	["平安银行", 1],
	["510300", 2],
	["深发展", 1],
] as const;
const calls: string[] = [];
const entries = [
	[
		"palette",
		<CommandPaletteWorkflow
			key="palette"
			open
			onOpenChange={vi.fn()}
			onOpenClockPopover={vi.fn()}
			onActionFeedback={vi.fn()}
		/>,
	],
	["account", <PortfolioAccountsWorkflow key="account" />],
	["watchlist", <WatchlistPage key="watchlist" />],
] as const;
beforeEach(() => {
	navigate.mockClear();
	select.mockClear();
	calls.length = 0;
	server.use(
		http.get("/api/v1/instruments", ({ request }) => {
			const params = new URL(request.url).searchParams;
			const q = params.get("search");
			if (q) calls.push(q);
			const pair = terms.find(([term]) => term === q);
			const data = pair ? [rows[pair[1]]] : [];
			return HttpResponse.json({
				data,
				pagination: { total: data.length, offset: 0, limit: Number(params.get("limit")) },
			});
		}),
	);
});
describe.each(entries)("%s instrument lookup", (mode, ui) => {
	const start = () => {
		render(
			<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
				{ui}
			</QueryClientProvider>,
		);
		return screen.findByRole(mode === "watchlist" ? "textbox" : "combobox");
	};
	const search = (field: HTMLElement, query: string) => {
		fireEvent.change(field, { target: { value: query } });
		if (mode === "watchlist") fireEvent.click(screen.getByRole("button", { name: "检索" }));
	};

	it("selects the same stable identity for aliases, codes and initials", async () => {
		const field = await start();
		for (const [query, index] of terms) {
			const item = rows[index];
			search(field, query);
			await waitFor(() => expect(calls.at(-1)).toBe(query));
			if (mode === "watchlist") {
				fireEvent.click(await screen.findByRole("button", { name: `加入自选 ${item.name}` }));
				expect(select).toHaveBeenLastCalledWith(item.instrument_id);
			} else {
				const hit =
					mode === "palette"
						? await screen.findByTestId(`command-item-instrument-${item.instrument_id}`)
						: await screen.findByRole("option", { name: new RegExp(item.name) });
				expect(hit).toHaveTextContent(item.name);
				if (mode === "account") {
					fireEvent.mouseDown(hit);
					expect(select).toHaveBeenLastCalledWith(expect.objectContaining({ instrumentId: item.instrument_id }));
				} else {
					fireEvent.click(hit);
					expect(navigate).toHaveBeenLastCalledWith(
						expect.objectContaining({ params: { id: String(item.instrument_id) } }),
					);
				}
			}
		}
		expect(calls).toEqual(terms.map(([query]) => query));
	});
	it("does not submit provisional IME text", async () => {
		const field = await start();
		fireEvent.compositionStart(field);
		search(field, "guizhou");
		fireEvent.keyDown(field, { key: "Enter", keyCode: 229, isComposing: true });
		fireEvent.change(field, { target: { value: "贵州茅台" } });
		fireEvent.compositionEnd(field, { data: "贵州茅台" });
		if (mode === "watchlist") fireEvent.click(screen.getByRole("button", { name: "检索" }));
		await screen.findByText(/贵州茅台/);
		expect(calls).toEqual(["贵州茅台"]);
		expect(select).not.toHaveBeenCalled();
	});
	it("aborts superseded requests and ignores a late candidate", async () => {
		let aborted = false;
		let release = () => {};
		const pending = new Promise<void>((resolve) => {
			release = resolve;
		});
		let started = false;
		server.use(
			http.get("/api/v1/instruments", async ({ request }) => {
				if (new URL(request.url).searchParams.get("search") !== "old") return;
				started = true;
				request.signal.addEventListener(
					"abort",
					() => {
						aborted = true;
					},
					{ once: true },
				);
				await pending;
				return HttpResponse.json({ data: [rows[1]] });
			}),
		);
		const field = await start();
		try {
			search(field, "old");
			await waitFor(() => expect(started).toBe(true));
			expect(screen.queryByText(/未匹配到|未找到匹配|没有匹配/)).toBeNull();
			search(field, "510300");
			await waitFor(() => expect(aborted).toBe(true));
		} finally {
			release();
		}
		expect(await screen.findByText(/沪深300ETF/)).toBeVisible();
		expect(screen.queryByText(/平安银行/)).toBeNull();
	});
	it("separates an unfinished page from a confirmed empty lookup", async () => {
		server.use(
			http.get("/api/v1/instruments", ({ request }) => {
				if (new URL(request.url).searchParams.get("search") === "partial")
					return HttpResponse.json({ data: [], pagination: { offset: 0, limit: 20, total: 6028 } });
			}),
		);
		const field = await start();
		search(field, "partial");
		expect(await screen.findByRole("alert")).toHaveTextContent("检索失败");
		search(field, "empty");
		expect(await screen.findByText(/未匹配到|未找到匹配|没有匹配/)).toBeVisible();
	});
	it("retains the term across a failed lookup without an empty verdict", async () => {
		let first = true;
		server.use(
			http.get("/api/v1/instruments", ({ request }) => {
				if (first && new URL(request.url).searchParams.get("search") === "payh") {
					first = false;
					return HttpResponse.error();
				}
			}),
		);
		const field = await start();
		search(field, "payh");
		expect(await screen.findByRole("alert")).toHaveTextContent(/检索失败/);
		expect(screen.queryByText(/未匹配到|未找到匹配|没有匹配/)).toBeNull();
		expect(field).toHaveValue("payh");
		fireEvent.click(screen.getByRole("button", { name: mode === "watchlist" ? "检索" : "重试检索" }));
		expect(await screen.findByText(/平安银行/)).toBeVisible();
	});
});
