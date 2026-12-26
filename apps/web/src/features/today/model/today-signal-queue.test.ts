import { describe, expect, it } from "vitest";
import { buildSignalQueue } from "./today-signal-queue";

const base = {
	accountId: "manual-A",
	date: "2026-12-26",
	phase: "POST_CLOSE" as const,
	historical: false,
	generation: 18,
	busy: false,
	failed: false,
	active: 1,
	packageDate: "2026-06-05",
	total: 2,
	pending: [
		{ signalId: "s-a", name: "茅台", plan: { plan_id: "p-a", plan_version: 2 } },
		{ signalId: "s-b", name: "中芯" },
	],
};
describe("Today signal navigation", () => {
	it("carries the same last visible package, account, filter and first target", () => {
		const state = buildSignalQueue(base);
		expect(state.label).toContain("06-05");
		expect(state.label).toContain("历史");
		expect(state.search).toMatchObject({
			signal_date: base.packageDate,
			account_id: base.accountId,
			signal_id: "s-a",
			mode: "verify",
			queue_count: 2,
			queue_preview: "s-a,s-b",
			as_of_date: "2026-12-26",
			phase: "POST_CLOSE",
			lake_generation_id: 18,
			plan_id: "p-a",
			plan_version: 2,
		});
		expect(state.description).toContain("茅台");
		expect(state.description).toContain("中芯");
	});
	it("keeps the source clock and does not assign a different row's plan", () => {
		const picked = buildSignalQueue({
			...base,
			phase: "PRE_OPEN",
			historical: true,
			generation: 0,
			pending: [...base.pending].reverse(),
		});
		expect(picked.search).toMatchObject({
			signal_id: "s-b",
			as_of_date: "2026-12-26",
			phase: "PRE_OPEN",
			historical: 1,
			lake_generation_id: 0,
		});
		expect(picked.search).not.toHaveProperty("plan_id");
	});
	it.each([
		[{ accountId: "" }, "建账"],
		[{ paper: true }, "模拟账户"],
		[{ busy: true }, "核对中"],
		[{ failed: true }, "读取失败"],
		[{ packageDate: null, active: 0 }, "未启用"],
		[{ packageDate: null }, "待生成"],
		[{ total: 0, pending: [], packageDate: base.date }, "0 笔"],
		[{ pending: [] }, "已处理"],
	] as const)("withholds unverifiable and empty actions for %o", (state, expected) => {
		const result = buildSignalQueue({ ...base, ...state });
		expect(result.label).toContain(expected);
		expect(result.search).toBeNull();
	});
});
