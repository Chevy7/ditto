import { describe, expect, it, vi } from "vitest";
import {
	assertQueryClockPair,
	formatCnyCompact,
	formatDecimalPctNumber,
	formatPct,
	formatSignedCnyFlow,
	formatSignedPct,
	pctDirectionClass,
	shanghaiTodayIso,
} from "./format-market";

describe("format-market shared helpers", () => {
	it("validates paired QueryClock parameters fail-closed", () => {
		expect(assertQueryClockPair()).toEqual({});
		expect(assertQueryClockPair({ asOfDate: null, phase: null })).toEqual({});
		expect(assertQueryClockPair({ asOfDate: "2026-06-02", phase: "POST_CLOSE" })).toEqual({
			as_of_date: "2026-06-02",
			phase: "POST_CLOSE",
		});
		expect(() => assertQueryClockPair({ asOfDate: "2026-06-02" })).toThrow(/must be supplied together/);
		expect(() => assertQueryClockPair({ phase: "PRE_OPEN" })).toThrow(/must be supplied together/);
	});

	it("computes Shanghai calendar date even after UTC midnight boundary", () => {
		const spy = vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-09-25T16:30:00Z"));
		try {
			expect(shanghaiTodayIso()).toBe("2026-09-26");
		} finally {
			spy.mockRestore();
		}
	});

	it("formats decimal percentages (unsigned, signed, and header-percentage numbers)", () => {
		expect(formatPct(0.148)).toBe("14.80%");
		expect(formatPct(0.148, 1)).toBe("14.8%");
		expect(formatPct(null)).toBe("—");
		expect(formatPct(Number.NaN)).toBe("—");

		expect(formatSignedPct(0.0541)).toBe("+5.41%");
		expect(formatSignedPct(-0.35, 1)).toBe("−35.0%");
		expect(formatSignedPct(0)).toBe("0.00%");
		expect(formatSignedPct(undefined)).toBe("—");

		expect(formatDecimalPctNumber(0.148)).toBe("14.80");
		expect(formatDecimalPctNumber(-0.086, 1)).toBe("-8.6");
		expect(formatDecimalPctNumber(null)).toBe("—");
	});

	it("formats unsigned CNY turnover vs signed CNY net flow across scales", () => {
		expect(formatCnyCompact(1_245_000_000_000)).toBe("1.25万亿");
		expect(formatCnyCompact(350_000_000)).toBe("3.50亿");
		expect(formatCnyCompact(45_000)).toBe("4.5万");
		expect(formatCnyCompact(850)).toBe("850");
		expect(formatCnyCompact(-120_000_000)).toBe("−1.20亿");
		expect(formatCnyCompact(null)).toBe("—");

		expect(formatSignedCnyFlow(1_500_000_000_000)).toBe("+1.50万亿");
		expect(formatSignedCnyFlow(250_000_000)).toBe("+2.50亿");
		expect(formatSignedCnyFlow(-45_000)).toBe("−4.5万");
		expect(formatSignedCnyFlow(0)).toBe("0");
		expect(formatSignedCnyFlow(undefined)).toBe("—");
	});

	it("maps numeric direction to semantic Market Up/Down color classes", () => {
		expect(pctDirectionClass(0.02)).toBe("text-(--color-market-up)");
		expect(pctDirectionClass(-0.01)).toBe("text-(--color-market-down)");
		expect(pctDirectionClass(0)).toBe("text-(--color-foreground-secondary)");
		expect(pctDirectionClass(null)).toBe("text-(--color-foreground-secondary)");
	});
});
