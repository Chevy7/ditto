import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { fetchCurrentMarketContext } from "./use-current-market-context";

describe("useCurrentMarketContext", () => {
	it.each([
		["2026-12-25T16:01:00Z", "2026-12-26", "PRE_OPEN"],
		["2026-12-25T06:59:59Z", "2026-12-25", "PRE_OPEN"],
		["2026-12-25T07:00:00Z", "2026-12-25", "POST_CLOSE"],
		["2026-12-25T23:59:59-05:00", "2026-12-26", "PRE_OPEN"],
	])("resolves Shanghai date and phase from an explicit instant %s", async (instant, day, phase) => {
		let url = "";
		server.use(
			http.get("/api/v1/markets/context", ({ request }) => {
				url = request.url;
				return HttpResponse.json({ data: { status: "ready" } });
			}),
		);
		await fetchCurrentMarketContext(instant);
		expect(new URL(url).searchParams.get("as_of_date")).toBe(day);
		expect(new URL(url).searchParams.get("phase")).toBe(phase);
	});
	it("does not guess a clock without a timezone or bound session", async () => {
		await expect(fetchCurrentMarketContext("2026-12-26T09:00:00")).rejects.toThrow(/业务钟|时区/);
		await expect(fetchCurrentMarketContext()).rejects.toThrow(/业务钟|时区/);
	});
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
