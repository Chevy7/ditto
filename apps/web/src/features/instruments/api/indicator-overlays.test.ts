import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { fetchEtfNav } from "./indicator-overlays";

describe("ETF NAV display adapter", () => {
	it.each([
		{
			points: [
				{ nav_date: "2026-09-29", nav: 4.4 },
				{ nav_date: "2026-09-30", nav: 4.5 },
			],
		},
		{ points: [] },
	])("preserves the NAV response points", async ({ points }) => {
		server.use(
			http.get("/api/v1/instruments/:id/etf-nav", ({ params, request }) => {
				const query = new URL(request.url).searchParams;
				expect(params["id"]).toBe("1");
				expect(query.get("start_date")).toBe("2026-09-29");
				expect(query.get("end_date")).toBe("2026-09-30");
				return HttpResponse.json({ data: { instrument_id: 1, points } });
			}),
		);
		expect(await fetchEtfNav("1", { startDate: "2026-09-29", endDate: "2026-09-30" })).toEqual({
			instrument_id: 1,
			points,
		});
	});

	it("sends paired QueryClock as_of_date + phase and rejects unpaired clock args fail-closed", async () => {
		await expect(
			fetchEtfNav("1", { startDate: "2026-09-29", endDate: "2026-09-30", asOfDate: "2026-09-30" }),
		).rejects.toThrow("成对提供");

		server.use(
			http.get("/api/v1/instruments/:id/etf-nav", ({ params, request }) => {
				const query = new URL(request.url).searchParams;
				expect(params["id"]).toBe("1");
				expect(query.get("start_date")).toBe("2026-09-29");
				expect(query.get("end_date")).toBe("2026-09-30");
				expect(query.get("as_of_date")).toBe("2026-09-30");
				expect(query.get("phase")).toBe("PRE_OPEN");
				return HttpResponse.json({ data: { instrument_id: 1, points: [] } });
			}),
		);
		expect(
			await fetchEtfNav("1", {
				startDate: "2026-09-29",
				endDate: "2026-09-30",
				asOfDate: "2026-09-30",
				phase: "PRE_OPEN",
			}),
		).toEqual({ instrument_id: 1, points: [] });
	});
});
