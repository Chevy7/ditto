import { describe, expect, it } from "vitest";
import { instrumentsHandlers } from "@/mocks/handlers/instruments";
import { server } from "@/test/setup-msw";
import { adaptFinancialIndicators, fetchInstrumentIndicators, fetchInstrumentRiskProfile } from "./instrument-risk";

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
		await expect(fetchInstrumentRiskProfile("1000001", { asOfDate: "2026-12-11" })).rejects.toThrow(
			/must be supplied together/,
		);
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

	it("adapts financial indicators sorted descending by endDate/annDate and enforces PRE_OPEN(D) weekend visibility", () => {
		expect(adaptFinancialIndicators(undefined)).toEqual([]);
		expect(adaptFinancialIndicators([])).toEqual([]);

		const rows = [
			{
				end_date: "2025-09-30",
				f_ann_date: "2025-10-28",
				roe_ttm: 0.12,
				gross_margin: "0.41",
				revenue_yoy_q: 0.05,
				net_profit_yoy_q: 0.06,
				profit_dedt_ttm: 1e9,
				fcff_ttm: 5e8,
			},
			// Weekend filing on Sat 2026-05-30: MUST stay visible at PRE_OPEN(Mon 2026-06-01)
			{
				end_date: "2026-03-31",
				f_ann_date: "2026-05-30",
				roe_ttm: 0.148,
				gross_margin: 0.425,
				revenue_yoy_q: 0.086,
				net_profit_yoy_q: 0.112,
				profit_dedt_ttm: 2e9,
				fcff_ttm: 8e8,
			},
			// Same-day Monday filing on 2026-06-01: MUST be hidden fail-closed at PRE_OPEN(Mon 2026-06-01)
			{
				end_date: "2026-03-31",
				f_ann_date: "2026-06-01",
				roe_ttm: 0.25,
				gross_margin: 0.5,
				revenue_yoy_q: 0.2,
				net_profit_yoy_q: 0.22,
			},
			// Missing announcement date: MUST be hidden fail-closed at PRE_OPEN
			{
				end_date: "2026-06-30",
				roe_ttm: 0.99,
			},
		];

		const preOpenAdapted = adaptFinancialIndicators(rows, {
			mode: "historical",
			asOfDate: "2026-06-01",
			phase: "PRE_OPEN",
		});
		expect(preOpenAdapted).toHaveLength(2);
		expect(preOpenAdapted[0]?.endDate).toBe("2026-03-31");
		expect(preOpenAdapted[0]?.annDate).toBe("2026-05-30");
		expect(preOpenAdapted[0]?.roe).toBe(0.148);
		expect(preOpenAdapted[1]?.endDate).toBe("2025-09-30");

		// POST_CLOSE(2026-06-01) sees the Monday filing and sorts newest revision first
		const postCloseAdapted = adaptFinancialIndicators(rows, {
			mode: "historical",
			asOfDate: "2026-06-01",
			phase: "POST_CLOSE",
		});
		expect(postCloseAdapted[0]?.endDate).toBe("2026-06-30");
		expect(postCloseAdapted[1]?.annDate).toBe("2026-06-01");
		expect(postCloseAdapted[2]?.annDate).toBe("2026-05-30");
	});

	it("reads canonical period_end_date, first_ann_date, and deducted_net_profit_ttm fields", () => {
		const adapted = adaptFinancialIndicators([
			{
				period_end_date: "2026-03-31",
				first_ann_date: "2026-04-28",
				roe_ttm: 0.18,
				gross_margin: 0.45,
				revenue_yoy_q: 0.12,
				net_profit_yoy_q: 0.15,
				deducted_net_profit_ttm: 3.5e9,
				fcff_ttm: 1.2e9,
			},
		]);
		expect(adapted).toHaveLength(1);
		expect(adapted[0]?.endDate).toBe("2026-03-31");
		expect(adapted[0]?.annDate).toBe("2026-04-28");
		expect(adapted[0]?.profitDedt).toBe(3.5e9);
	});
});
