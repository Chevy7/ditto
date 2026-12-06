import { describe, expect, it } from "vitest";
import { observationAnchorLabel } from "./market-view-contracts";

describe("observationAnchorLabel", () => {
	it("显示两市场的标准收盘日", () => {
		expect(observationAnchorLabel("2026-12-04", false, false)).toBe("2026-12-04");
	});

	it("读取中/失败/缺失按真实结果降级，不伪装完整", () => {
		expect(observationAnchorLabel(undefined, false, true)).toBe("解析中");
		expect(observationAnchorLabel(undefined, true, false)).toBe("未解析");
		expect(observationAnchorLabel(null, false, false)).toBe("待核验");
	});
});
