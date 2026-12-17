import { describe, expect, it } from "vitest";
import { benchmarkFallbackLabel } from "./brinson-attribution-chart";

describe("benchmarkFallbackLabel", () => {
	it("translates the backend reason code and its period counts", () => {
		expect(benchmarkFallbackLabel("no_pit_visible_index_weights")).toBe("该时段没有当时可见的指数成分权重");
		expect(benchmarkFallbackLabel("no_active_portfolio_periods(3/10 periods)")).toBe("这些时段没有持仓（3/10 个时段）");
	});

	it("shows an unknown code as is instead of hiding it", () => {
		expect(benchmarkFallbackLabel("some_new_reason(1/2 periods)")).toBe("some_new_reason（1/2 个时段）");
		expect(benchmarkFallbackLabel("free text")).toBe("free text");
	});
});
