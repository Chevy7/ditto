import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/mocks/server";
import { fetchInstrumentCatalogSummary } from "./instrument-catalog";
import { fetchInstrumentBars } from "./instrument-workspace";

describe("instrument catalog summary & QueryClock bars API", () => {
	it("fetches server-side exchange counts with optional filters and fallback empty map", async () => {
		const full = await fetchInstrumentCatalogSummary();
		expect(full.total).toBe(5);
		expect(full.exchangeCounts).toEqual({ SSE: 3, SZSE: 2 });

		const filtered = await fetchInstrumentCatalogSummary({
			assetClass: "stock",
			exchange: "SSE",
			isActive: true,
			search: "茅台",
		});
		expect(filtered.total).toBe(1);
		expect(filtered.exchangeCounts).toEqual({ SSE: 1 });

		server.use(http.get("/api/v1/metadata/instruments/summary", () => HttpResponse.json({ data: { total: 0 } })));
		const empty = await fetchInstrumentCatalogSummary();
		expect(empty).toEqual({ total: 0, exchangeCounts: {} });
	});

	it("passes paired QueryClock as_of_date + phase to /api/v1/market/chart and rejects unpaired params", async () => {
		await expect(
			fetchInstrumentBars("1000001", {
				startDate: "2026-03-01",
				endDate: "2026-03-10",
				adjustment: "none",
				allowExperimental: false,
				period: "daily",
				asOfDate: "2026-03-09",
			}),
		).rejects.toThrow("成对提供");

		const chart = await fetchInstrumentBars("1000001", {
			startDate: "2026-03-01",
			endDate: "2026-03-10",
			adjustment: "none",
			allowExperimental: false,
			period: "daily",
			asOfDate: "2026-03-09",
			phase: "POST_CLOSE",
		});
		expect(chart.bars).toHaveLength(1);
		expect(chart.bars[0]?.trade_date).toBe("2026-03-09");
	});
});
