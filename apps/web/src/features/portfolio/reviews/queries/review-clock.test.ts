import { QueryClient } from "@tanstack/react-query";
import { HttpResponse, http } from "msw";
import { expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { reviewsQueries } from "./reviews-queries";

it("separates a pre-open ledger cutoff from post-close on the same date", async () => {
	const client = new QueryClient();
	const seen: string[] = [];
	server.use(
		http.get("*/api/v1/portfolio/reviews/intraday-tca", ({ request }) => {
			const query = new URL(request.url).searchParams;
			seen.push([query.get("as_of_date"), query.get("phase")].join("/"));
			return HttpResponse.json({ data: { account_id: "manual-a" } });
		}),
	);
	const request = {
		accountId: "manual-a",
		startDate: "2026-10-01",
		endDate: "2026-10-16",
		clockMode: "historical",
		asOfDate: "2026-10-16",
	};
	for (const phase of ["PRE_OPEN", "POST_CLOSE"] as const) {
		await client.fetchQuery({ ...reviewsQueries.intradayTca({ ...request, phase }), staleTime: Infinity });
	}
	expect(seen).toEqual(["2026-10-16/PRE_OPEN", "2026-10-16/POST_CLOSE"]);
	client.clear();
});
