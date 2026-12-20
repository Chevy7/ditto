import { describe, expect, it } from "vitest";
import { formatHolderTradeInterval, formatHolderTradeStageLabel, holderTradeEventKey } from "./holder-trade-format";

describe("holder-trade-format", () => {
	it("formats stage labels for plan, plan_summary, and actual trades", () => {
		expect(formatHolderTradeStageLabel({ in_de: "DE", trade_stage: "plan" })).toBe("减持计划");
		expect(formatHolderTradeStageLabel({ in_de: "IN", trade_stage: "plan" })).toBe("增持计划");
		expect(formatHolderTradeStageLabel({ in_de: "DE", trade_stage: "plan_summary" })).toBe("减持汇总");
		expect(formatHolderTradeStageLabel({ in_de: "IN", trade_stage: "actual" })).toBe("实际增持");
		expect(formatHolderTradeStageLabel({ in_de: "decrease", trade_stage: "plan" })).toBe("减持计划");
		expect(formatHolderTradeStageLabel({ in_de: "increase", trade_stage: "actual" })).toBe("实际增持");
		expect(formatHolderTradeStageLabel({ in_de: "OTHER", trade_stage: null })).toBe("实际OTHER");
	});

	it("formats trade intervals for full range, close-only, and missing close_date", () => {
		expect(formatHolderTradeInterval({ begin_date: "2026-05-01", close_date: "2026-06-30" })).toBe(
			"2026-05-01~2026-06-30",
		);
		expect(formatHolderTradeInterval({ begin_date: null, close_date: "2026-06-30" })).toBe("截至 2026-06-30");
		expect(formatHolderTradeInterval({ begin_date: "2026-05-01", close_date: null })).toBeNull();
	});

	it("builds collision-free event keys with nullable begin/close/stage defaults", () => {
		expect(
			holderTradeEventKey({
				ann_date: "2026-05-10",
				holder_name: "大股东A",
				in_de: "DE",
				begin_date: "2026-05-15",
				close_date: "2026-08-15",
				trade_stage: "plan",
			}),
		).toBe("2026-05-10:大股东A:DE:2026-05-15:2026-08-15:plan");
		expect(
			holderTradeEventKey({
				ann_date: "2026-05-10",
				holder_name: "大股东A",
				in_de: "DE",
				begin_date: null,
				close_date: null,
				trade_stage: null,
			}),
		).toBe("2026-05-10:大股东A:DE:na:na:actual");
	});
});
