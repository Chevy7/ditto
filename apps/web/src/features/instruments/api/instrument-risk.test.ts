import { describe, expect, it } from "vitest";
import { instrumentsHandlers } from "@/mocks/handlers/instruments";
import { server } from "@/mocks/server";
import { fetchInstrumentIndicators, fetchInstrumentRiskProfile } from "./instrument-risk";

describe("instrument-risk & PIT fundamentals API adapters", () => {
	it("fetches instrument risk profile with paired QueryClock and windowDays", async () => {
		server.use(...instrumentsHandlers);
		const profile = await fetchInstrumentRiskProfile("1000001", {
			windowDays: 30,
			asOfDate: "2026-12-11",
			phase: "POST_CLOSE",
		});

		expect(profile.instrument_id).toBe(1000001);
		expect(profile.share_float_events).toHaveLength(1);
		expect(profile.holder_trade_events).toHaveLength(1);
		expect(profile.repurchase_events).toHaveLength(1);
		expect(profile.earnings_events).toHaveLength(1);
	});

	it("fails closed when QueryClock pair is incomplete or ID is invalid", async () => {
		await expect(fetchInstrumentRiskProfile("1000001", { asOfDate: "2026-12-11" })).rejects.toThrow(/成对/);
		await expect(fetchInstrumentRiskProfile("bad-id")).rejects.toThrow(/正整数/);
		await expect(
			fetchInstrumentIndicators("bad-id", { startDate: "2025-01-01", endDate: "2026-12-11" }),
		).rejects.toThrow(/正整数/);
	});

	it("fetches PIT fundamental indicators with asOfDate cutoff", async () => {
		server.use(...instrumentsHandlers);
		const result = await fetchInstrumentIndicators("1000001", {
			startDate: "2024-01-01",
			endDate: "2026-12-11",
			asOfDate: "2026-12-11",
		});
		expect(result.rows).toHaveLength(2);
	});
});
