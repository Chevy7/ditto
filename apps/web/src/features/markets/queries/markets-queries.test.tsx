import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { expect, it } from "vitest";
import { QueryProvider } from "@/providers/query-provider";
import { server } from "@/test/setup-msw";
import { marketsQueries } from "./markets-queries";

const clock = { mode: "live", asOfDate: "2026-12-25", phase: "POST_CLOSE" } as const;
const endpoints = ["macro-quadrants", "industry-heatmap", "etf-rotation", "context"];
function Reader({ lookback = 10 }: { lookback?: number }) {
	const macro = useQuery(marketsQueries.macro(lookback, clock));
	const industry = useQuery(marketsQueries.industry(clock));
	const etf = useQuery(marketsQueries.etf(clock));
	const env = useQuery(marketsQueries.currentContext(undefined, clock));
	const queries = [macro, industry, etf, env];
	return (
		<output data-errors={queries.filter((q) => q.isError).length}>{queries.filter((q) => q.isSuccess).length}</output>
	);
}
it.each([true, false])("shares each market read until its last observer leaves (finish %s)", async (finish) => {
	const hits: string[] = [];
	const aborted: string[] = [];
	let release = () => {};
	const hold = new Promise<void>((r) => {
		release = r;
	});
	server.use(
		...endpoints.map((name) =>
			http.get(`/api/v1/markets/${name}`, async ({ request }) => {
				const url = new URL(request.url);
				hits.push(`${name}/${url.searchParams.get("as_of_date")}/${url.searchParams.get("phase")}`);
				request.signal.addEventListener("abort", () => aborted.push(name), { once: true });
				await hold;
				return HttpResponse.json({
					data: { projection: "full", status: "ready", data_available: true, q2_cn_us_spread: {} },
				});
			}),
		),
	);
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const group = (n: number) => (
		<QueryClientProvider client={client}>
			{n > 1 && <Reader key="first" />}
			{n > 0 && <Reader key="second" />}
		</QueryClientProvider>
	);
	const view = render(group(2));
	try {
		await waitFor(() => expect(hits.toSorted()).toEqual(endpoints.map((x) => `${x}/2026-12-25/POST_CLOSE`).toSorted()));
		view.rerender(group(1));
		expect(aborted).toEqual([]);
		if (finish) {
			release();
			expect(await screen.findByText("4")).toBeInTheDocument();
		} else {
			view.rerender(group(0));
			await waitFor(() => expect(aborted.toSorted()).toEqual(endpoints.toSorted()));
		}
		expect(hits).toHaveLength(4);
	} finally {
		release();
	}
});

it("rejects a response for another projection before it enters the cache", async () => {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	server.use(
		...endpoints.slice(0, 3).map((name) =>
			http.get(`/api/v1/markets/${name}`, ({ request }) => {
				const expected = new URL(request.url).searchParams.get("projection");
				const data =
					expected === "overview"
						? { projection: "full", q2_cn_us_spread: {} }
						: { projection: "overview", price_points: [] };
				return HttpResponse.json({ data });
			}),
		),
	);
	await expect(client.fetchQuery(marketsQueries.macro(10, clock))).rejects.toThrow(/视图/);
	await expect(client.fetchQuery(marketsQueries.macroOverview(10, clock))).rejects.toThrow(/视图/);
	for (const projection of ["overview", "full"] as const) {
		await expect(client.fetchQuery(marketsQueries.etf(clock, true, projection))).rejects.toThrow(/视图/);
		await expect(client.fetchQuery(marketsQueries.industry(clock, true, projection))).rejects.toThrow(/视图/);
	}
	expect(
		client
			.getQueryCache()
			.getAll()
			.filter((q) => q.state.data !== undefined),
	).toHaveLength(0);
	client.clear();
});

it("surfaces market failures once under the application retry policy", async () => {
	const hits: string[] = [];
	server.use(
		...endpoints.map((name, index) =>
			http.get(`/api/v1/markets/${name}`, () => {
				hits.push(name);
				return HttpResponse.json({ detail: "unavailable" }, { status: [403, 409, 422, 504][index] ?? 500 });
			}),
		),
	);
	render(<Reader />, { wrapper: QueryProvider });
	await waitFor(() => expect(screen.getByRole("status")).toHaveAttribute("data-errors", "4"), { timeout: 3000 });
	expect(hits.toSorted()).toEqual(endpoints.toSorted());
});
