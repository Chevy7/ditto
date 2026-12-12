import { describe, expect, it } from "vitest";
import { todaySummaryHandler } from "@/mocks/handlers/home";
import { server } from "@/mocks/server";
import {
	fetchTodaySummary,
	formatCnyAmount,
	formatSignedCny,
	formatSignedPct,
	parseDecimalNumber,
	resolveHomeAccountId,
} from "./today-summary";

describe("today-summary API adapter", () => {
	it("fetches Today v2 summary with paired QueryClock, account_id, and watchlist_ids", async () => {
		server.use(todaySummaryHandler);
		const summary = await fetchTodaySummary({
			accountId: "manual-main",
			watchlistIds: [1000001, 1000004],
			asOfDate: "2026-12-11",
			phase: "POST_CLOSE",
		});

		expect(summary.data_available).toBe(true);
		expect(summary.market_breadth.up_ratio).toBe(0.6);
		expect(summary.account_pnl?.daily_holding_pnl_after_fees).toBe("390.00");
		expect(summary.account_pnl?.equity_change).toBe("1390.00");
		expect(summary.account_pnl?.reconciles).toBe(true);
	});

	it("fails closed when only one half of QueryClock pair is supplied", async () => {
		await expect(fetchTodaySummary({ asOfDate: "2026-12-11" })).rejects.toThrow(/成对/);
		await expect(fetchTodaySummary({ phase: "PRE_OPEN" })).rejects.toThrow(/成对/);
	});

	it("resolves defaultHomeAccount without sending generic placeholder kinds as literal account_ids", () => {
		const accounts = [
			{ accountId: "manual-01", name: "手工主账户", kind: "manual" as const },
			{ accountId: "paper-01", name: "模拟主账户", kind: "paper" as const },
		];
		expect(resolveHomeAccountId("manual-01", accounts)).toBe("manual-01");
		expect(resolveHomeAccountId("manual", accounts)).toBe("manual-01");
		expect(resolveHomeAccountId("paper", accounts)).toBe("paper-01");
		expect(resolveHomeAccountId("model", accounts)).toBeUndefined();
		expect(resolveHomeAccountId("", accounts)).toBeUndefined();
		expect(resolveHomeAccountId("manual", [])).toBeUndefined();
		expect(resolveHomeAccountId("paper", [])).toBeUndefined();
		expect(resolveHomeAccountId("custom-acc-99", accounts)).toBe("custom-acc-99");
	});

	it("formats signed CNY, percentages, turnover, and decimals deterministically", () => {
		expect(parseDecimalNumber("390.00")).toBe(390);
		expect(parseDecimalNumber("-10.5")).toBe(-10.5);
		expect(parseDecimalNumber(null)).toBe(0);
		expect(parseDecimalNumber("not-a-number")).toBe(0);
		expect(formatSignedCny(390)).toBe("+390.00");
		expect(formatSignedCny(-10)).toBe("−10.00");
		expect(formatSignedCny(0)).toBe("0.00");
		expect(formatSignedPct(0.0541)).toBe("+5.41%");
		expect(formatSignedPct(-0.0056)).toBe("−0.56%");
		expect(formatSignedPct(0)).toBe("0.00%");
		expect(formatSignedPct(null)).toBe("—");
		expect(formatCnyAmount(1_245_000_000_000)).toBe("1.25万亿");
		expect(formatCnyAmount(350_000_000)).toBe("3.50亿");
		expect(formatCnyAmount(45_000)).toBe("4.50万");
		expect(formatCnyAmount(850)).toBe("850");
		expect(formatCnyAmount(null)).toBe("—");
	});
});
