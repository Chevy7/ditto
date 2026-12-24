import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { fetchCurrentMarketContext } from "./use-current-market-context";

describe("useCurrentMarketContext", () => {
	it("propagates PIT cutoffs and lets the server resolve the observed snapshot set", async () => {
		let requestedUrl = "";
		server.use(
			http.get("/api/v1/markets/context", ({ request }) => {
				requestedUrl = request.url;
				return HttpResponse.json({ data: { status: "ready" } });
			}),
		);

		await fetchCurrentMarketContext("2026-08-31T09:00:00Z");

		const query = new URL(requestedUrl).searchParams;
		expect(query.getAll("source_snapshot_id")).toEqual([]);
		expect(query.get("as_of_date")).toBe("2026-08-31");
		expect(query.get("phase")).toBe("POST_CLOSE");
	});
});
