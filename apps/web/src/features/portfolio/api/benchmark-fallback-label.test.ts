import { describe, expect, it } from "vitest";
import { benchmarkFallbackLabel } from "./benchmark-fallback-label";

describe("benchmarkFallbackLabel", () => {
	it("preserves mixed period counts and marks old observations separately", () => {
		expect(benchmarkFallbackLabel("cash_proxy_missing_prices(1/3 periods)+equal_weight_fallback(2/3 periods)")).toMatch(
			/现金代理.*1\/3.*行业等权.*2\/3/,
		);
		expect(benchmarkFallbackLabel("index_weights(2/2 periods)+previous_prices_only(1/2 periods)")).toMatch(
			/指数权重.*2\/2.*仅沿用前值.*1\/2/,
		);
	});
	it("translates the backend reason code and its period counts", () => {
		expect(benchmarkFallbackLabel("no_pit_visible_index_weights")).toBe("该时段没有当时可见的指数成分权重");
		expect(benchmarkFallbackLabel("no_active_portfolio_periods")).toBe("没有可供比较的归因时段");
		expect(benchmarkFallbackLabel("no_active_portfolio_periods(3/10 periods)")).toBe(
			"没有可供比较的归因时段（3/10 个时段）",
		);
	});

	it("names every other code the backend emits", () => {
		expect(benchmarkFallbackLabel("index_weights_missing(2/5 periods)")).toBe("指数成分权重缺失（2/5 个时段）");
		expect(benchmarkFallbackLabel("index_constituent_prices_missing")).toBe("指数成分股价格缺失");
		expect(benchmarkFallbackLabel("unavailable")).toBe("模型组合分段收益不可用");
	});

	it("shows an unknown code as is instead of hiding it", () => {
		expect(benchmarkFallbackLabel("some_new_reason(1/2 periods)")).toBe("some_new_reason（1/2 个时段）");
		expect(benchmarkFallbackLabel("free text")).toBe("free text");
	});
});
