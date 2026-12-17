import { describe, expect, it } from "vitest";
import { instrumentFallbackLabels } from "./instrument-label";

describe("instrumentFallbackLabels", () => {
	it("names an instrument outside the master once, by its id", () => {
		expect(instrumentFallbackLabels(42)).toEqual({ tsCode: "#42", name: "未登记标的" });
	});

	it("keeps a known code and flags only the missing name", () => {
		expect(instrumentFallbackLabels(42, "600519.SH")).toEqual({ tsCode: "600519.SH", name: "名称缺失" });
	});
});
