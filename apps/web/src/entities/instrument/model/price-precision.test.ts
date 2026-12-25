import { describe, expect, it } from "vitest";
import { formatTickPrice, resolvePricePrecision } from "./price-precision";

describe("price-precision (C4.3)", () => {
	it("uses wire price_increment for stocks (0.01) and ETFs (0.001) with derivative +1 digit", () => {
		const stock = resolvePricePrecision({ priceIncrement: "0.01", assetClass: "stock" });
		expect(stock).toEqual({ minMove: 0.01, precision: 2, derivativePrecision: 3 });
		expect(formatTickPrice(12.3456, stock)).toBe("12.35");
		expect(formatTickPrice(12.3456, stock, { derivative: true })).toBe("12.346");

		const etf = resolvePricePrecision({ priceIncrement: "0.001", assetClass: "etf" });
		expect(etf).toEqual({ minMove: 0.001, precision: 3, derivativePrecision: 4 });
		expect(formatTickPrice(4.006, etf)).toBe("4.006");
		expect(formatTickPrice(4.007, etf)).toBe("4.007");
		expect(formatTickPrice(4.0064, etf, { derivative: true })).toBe("4.0064");
	});

	it("falls back to canonical asset_class tick sizes when wire field is omitted or invalid", () => {
		expect(resolvePricePrecision({ assetClass: "etf" }).precision).toBe(3);
		expect(resolvePricePrecision({ assetClass: "cb" }).precision).toBe(3);
		expect(resolvePricePrecision({ assetClass: "repo" }).precision).toBe(3);
		expect(resolvePricePrecision({ assetClass: "stock" }).precision).toBe(2);
		expect(resolvePricePrecision({ assetClass: "futures" }).minMove).toBe(0.2);
		expect(resolvePricePrecision({ priceIncrement: 0.0001 }).precision).toBe(4);
		expect(resolvePricePrecision({ priceIncrement: "1e-3" }).precision).toBe(3);
		expect(resolvePricePrecision({ priceIncrement: "1e-4" }).precision).toBe(4);
		expect(resolvePricePrecision({ priceIncrement: "1" })).toEqual({
			minMove: 1,
			precision: 0,
			derivativePrecision: 1,
		});
		expect(resolvePricePrecision({ priceIncrement: "abc", assetClass: "etf" }).precision).toBe(3);
		expect(resolvePricePrecision({ priceIncrement: 0, assetClass: "stock" }).precision).toBe(2);
		expect(resolvePricePrecision({ priceIncrement: -0.01, assetClass: "unknown" }).precision).toBe(2);
		expect(resolvePricePrecision().precision).toBe(2);
	});

	it("returns fallback dash for missing or non-finite prices", () => {
		const etf = resolvePricePrecision({ priceIncrement: "0.001" });
		expect(formatTickPrice(null, etf)).toBe("—");
		expect(formatTickPrice(Number.NaN, etf)).toBe("—");
		expect(formatTickPrice(undefined, etf, { fallback: "待定" })).toBe("待定");
	});
});
