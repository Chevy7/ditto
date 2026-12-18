import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRouter, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it } from "vitest";
import { server } from "@/mocks/server";
import { routeTree } from "@/routeTree.gen";

// Charts cannot lay out in jsdom and would throw from their animation frames.
// Every method answers with another no-op, so any call chain stays harmless.
vi.mock("lightweight-charts", async (importOriginal) => {
	const standIn = (): unknown =>
		new Proxy(() => standIn(), {
			get: (_target, key) => (key === "then" ? undefined : standIn()),
			apply: () => standIn(),
		});
	return {
		...(await importOriginal<typeof import("lightweight-charts")>()),
		createChart: () => standIn(),
		createSeriesMarkers: () => standIn(),
	};
});
vi.stubGlobal("matchMedia", (query: string) => ({
	matches: false,
	media: query,
	onchange: null,
	addListener() {},
	removeListener() {},
	addEventListener() {},
	removeEventListener() {},
	dispatchEvent: () => false,
}));

let requests = 0;
server.events.on("request:start", () => {
	requests += 1;
});

// The 17 authoritative routes of scripts/audit-route-coverage.mjs, one page each.
const PAGES = [
	["/", "/"],
	["/instruments/$id", "/instruments/600519"],
	["/markets", "/markets"],
	["/markets/calendar", "/markets/calendar"],
	["/markets/screener", "/markets/screener"],
	["/markets/watchlist", "/markets/watchlist"],
	["/portfolio/accounts", "/portfolio/accounts"],
	["/portfolio/review", "/portfolio/review"],
	["/portfolio/risk", "/portfolio/risk"],
	["/portfolio/signals", "/portfolio/signals"],
	["/research/backtests", "/research/backtests"],
	["/research/backtests/$id", "/research/backtests/bt-001"],
	["/research/factors", "/research/factors"],
	["/research/strategies", "/research/strategies"],
	["/research/strategies/$id", "/research/strategies/sys-fx-etf-rotation"],
	["/system", "/system"],
	["/system/settings", "/system/settings"],
] as const;

async function renderPageHeadings(path: string) {
	const history = createMemoryHistory({ initialEntries: [path] });
	const router = createRouter({ routeTree, history });
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(
		<QueryClientProvider client={client}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);
	await screen.findAllByRole("heading");
	await waitFor(() => expect(router.state.status).toBe("idle"));
	// Pages keep requesting as their queries resolve: settled means a quiet window.
	await waitFor(
		async () => {
			const seen = requests;
			await new Promise((resolve) => setTimeout(resolve, 200));
			expect(requests).toBe(seen);
			expect(client.isFetching()).toBe(0);
		},
		{ timeout: 4000 },
	);
	return screen.getAllByRole("heading");
}

describe.each(PAGES)("%s", (route, path) => {
	it("has exactly one visible h1 and no skipped heading level", async () => {
		const headings = await renderPageHeadings(path);
		const levels = headings.map((heading) => Number(heading.tagName[1]));
		const h1s = headings.filter((heading) => heading.tagName === "H1");

		expect(h1s, `h1 count on ${route}`).toHaveLength(1);
		expect(h1s[0]?.classList.contains("sr-only")).toBe(false);
		let previous = 0;
		for (const level of levels) {
			expect(level, `heading levels on ${route}: ${levels.join(",")}`).toBeLessThanOrEqual(previous + 1);
			previous = level;
		}
	});
});

// A page whose own data fails must still say what it is: the title survives failure.
describe.each([
	["/", "/", "/api/v1/today/summary"],
	["/instruments/$id", "/instruments/600519", "/api/v1/metadata/instruments/:id"],
] as const)("%s (data failed)", (_route, path, endpoint) => {
	afterEach(() => {
		server.resetHandlers();
	});

	it("keeps exactly one visible h1", async () => {
		server.use(http.get(endpoint, () => HttpResponse.json({ message: "unavailable" }, { status: 500 })));
		const headings = await renderPageHeadings(path);
		expect(headings.filter((heading) => heading.tagName === "H1")).toHaveLength(1);
	});
});
