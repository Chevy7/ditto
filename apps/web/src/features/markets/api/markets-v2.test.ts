import { describe, expect, it } from "vitest";
import { marketsHandlers } from "@/mocks/handlers/markets";
import { server } from "@/mocks/server";
import {
	ETF_BUCKET_LABELS,
	fetchEtfRotation,
	fetchIndustryHeatmap,
	fetchMacroQuadrants,
	HEATMAP_STATUS_LABELS,
} from "./markets-v2";

describe("markets-v2 API adapters", () => {
	it("fetches macro quadrants, industry heatmap, and ETF rotation with paired QueryClock", async () => {
		server.use(...marketsHandlers);

		const macro = await fetchMacroQuadrants({ lookbackYears: 5, asOfDate: "2026-12-11", phase: "POST_CLOSE" });
		expect(macro.lookback_years).toBe(5);
		expect(macro.q1_erp_bands.latest_erp).toBeCloseTo(0.0618, 4);
		expect(macro.q4_futures_sentiment.alfred_vintages).toHaveLength(1);

		const heatmap = await fetchIndustryHeatmap({ asOfDate: "2026-12-11", phase: "POST_CLOSE" });
		expect(heatmap.industries).toHaveLength(3);
		expect(heatmap.industries?.[0]?.industry_name).toBe("电子");

		const etf = await fetchEtfRotation({ asOfDate: "2026-12-11", phase: "POST_CLOSE" });
		expect(etf.groups).toHaveLength(6);
		expect(ETF_BUCKET_LABELS.cross_border_qdii).toBe("跨境 QDII");
		expect(HEATMAP_STATUS_LABELS.missing_quote).toBe("缺值");
	});

	it("fails closed when QueryClock date and phase are unpaired", async () => {
		await expect(fetchMacroQuadrants({ asOfDate: "2026-12-11" })).rejects.toThrow(/must be supplied together/);
		await expect(fetchIndustryHeatmap({ phase: "PRE_OPEN" })).rejects.toThrow(/must be supplied together/);
		await expect(fetchEtfRotation({ asOfDate: "2026-12-11" })).rejects.toThrow(/must be supplied together/);
	});
});
