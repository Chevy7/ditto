import { describe, expect, it } from "vitest";
import { instrumentDisplayLabel, instrumentFallbackLabels } from "./instrument-label";

describe("instrumentFallbackLabels", () => {
	it("names an instrument outside the master once, by its id", () => {
		expect(instrumentFallbackLabels(42)).toEqual({ tsCode: "#42", name: "未登记标的" });
	});

	it("reads as one label: the code, or the unmapped name beside its id", () => {
		expect(instrumentDisplayLabel(42, "600519.SH")).toBe("600519.SH");
		expect(instrumentDisplayLabel(42)).toBe("未登记标的 #42");
	});

	it("keeps a known code and flags only the missing name", () => {
		expect(instrumentFallbackLabels(42, "600519.SH")).toEqual({ tsCode: "600519.SH", name: "名称缺失" });
	});
});
