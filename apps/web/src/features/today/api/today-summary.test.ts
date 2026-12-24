import { describe, expect, it } from "vitest";
import { todaySummaryHandler } from "@/mocks/handlers/home";
import { server } from "@/test/setup-msw";
import {
	adaptTodayAccountPnl,
	fetchTodaySummary,
	formatSignedCny,
	parseDecimalNumber,
	resolveHomeAccountId,
	resolveHomeAccountSelection,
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
		expect(summary.account_pnl?.fees_and_taxes).toBe("-10.00");
		expect(summary.account_pnl?.equity_change).toBe("1390.00");
		expect(summary.account_pnl?.reconciles).toBe(true);
	});

	it("fails closed when only one half of QueryClock pair is supplied", async () => {
		await expect(fetchTodaySummary({ asOfDate: "2026-12-11" })).rejects.toThrow(/must be supplied together/);
		await expect(fetchTodaySummary({ phase: "PRE_OPEN" })).rejects.toThrow(/must be supplied together/);
	});

	it("resolves defaultHomeAccount without sending generic placeholder kinds or stale deleted IDs", () => {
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
		// Stale/deleted account falls back to undefined (server default) once accounts list has loaded
		expect(resolveHomeAccountId("deleted-acc-99", accounts)).toBeUndefined();
		// Before accounts list finishes loading, explicit custom account ID passes through
		expect(resolveHomeAccountId("custom-acc-99", [])).toBe("custom-acc-99");

		// Explicit fallbackReason branches for model / missing kind / stale ID
		expect(resolveHomeAccountSelection("model", accounts).fallbackReason).toContain("手工主账户");
		expect(resolveHomeAccountSelection("model", []).fallbackReason).toContain("服务端默认账户");
		expect(resolveHomeAccountSelection("paper", accounts.slice(0, 1)).fallbackReason).toContain("模拟账户");
		expect(resolveHomeAccountSelection("manual", accounts.slice(1, 2)).fallbackReason).toContain("手工账户");
		expect(resolveHomeAccountSelection("deleted-acc-99", accounts).fallbackReason).toContain("deleted-acc-99");
		expect(resolveHomeAccountSelection("manual-01", accounts).fallbackReason).toBeNull();
		expect(resolveHomeAccountSelection("", accounts).fallbackReason).toBeNull();
	});

	it("adapts TodayAccountPnl preserving signed fees_and_taxes, net_security_transfers, and valuation completeness", () => {
		expect(adaptTodayAccountPnl(null)).toBeNull();
		const vm = adaptTodayAccountPnl({
			account_id: "manual-main",
			account_name: "主手工实盘",
			account_kind: "manual",
			currency: "CNY",
			as_of: "2026-12-11",
			prev_as_of: "2026-12-10",
			prev_equity: "100000.00",
			curr_equity: "101660.00",
			equity_change: "1660.00",
			daily_holding_pnl_after_fees: "410.00",
			gross_holding_pnl: "400.00",
			fees_and_taxes: "10.00",
			net_external_flow: "1000.00",
			net_security_transfers: "250.00",
			cash_income: "0.00",
			valuation_complete: false,
			missing_price_instruments: [1000099],
			reconciles: true,
			contributions: [],
		});
		expect(vm?.feesAndTaxes).toBe(10);
		expect(vm?.netSecurityTransfers).toBe(250);
		expect(vm?.valuationComplete).toBe(false);
		expect(vm?.missingPriceInstruments).toEqual([1000099]);
	});

	it("formats signed CNY and parses decimal strings deterministically", () => {
		expect(parseDecimalNumber("390.00")).toBe(390);
		expect(parseDecimalNumber("-10.5")).toBe(-10.5);
		expect(parseDecimalNumber(null)).toBe(0);
		expect(parseDecimalNumber("not-a-number")).toBe(0);
		expect(formatSignedCny(390)).toBe("+390.00");
		expect(formatSignedCny(-10)).toBe("−10.00");
		expect(formatSignedCny(0)).toBe("0.00");
	});
});
