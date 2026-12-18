import { describe, expect, it } from "vitest";
import { instrumentDisplayLabel, instrumentFallbackLabels } from "./instrument-label";

describe("instrumentFallbackLabels", () => {
	it("calls an instrument unregistered only when a lookup found no master row", () => {
		expect(instrumentFallbackLabels(42, null)).toEqual({ tsCode: "#42", name: "未登记标的" });
		// No code column: the caller cannot know, so the label asserts nothing.
		expect(instrumentFallbackLabels(42)).toEqual({ tsCode: "#42", name: "标的" });
	});

	it("reads as one label: the code, or the bare id", () => {
		expect(instrumentDisplayLabel(42, "600519.SH")).toBe("600519.SH");
		expect(instrumentDisplayLabel(42)).toBe("标的 #42");
		expect(instrumentDisplayLabel(42, null)).toBe("标的 #42");
		expect(instrumentDisplayLabel(42, "")).toBe("标的 #42");
	});

	it("keeps a known code and flags only the missing name", () => {
		expect(instrumentFallbackLabels(42, "600519.SH")).toEqual({ tsCode: "600519.SH", name: "名称缺失" });
	});
});
