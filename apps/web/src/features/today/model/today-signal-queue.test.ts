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
	health: { current_clock: { as_of_date: "2026-12-26", phase: "POST_CLOSE" as const } },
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
	it("puts the first verification and its restriction next to the action without promising a fill", () => {
		const pending = [
			{
				signalId: "first",
				name: "茅台",
				plan: { plan_id: "p-a", plan_version: 2, earliest_executable_date: "2026-12-28" },
			},
		];
		expect(buildSignalQueue({ ...base, pending }).description).toMatch(/先核对茅台.*最早 2026-12-28/);
		expect(buildSignalQueue({ ...base, pending, historical: true }).description).toContain("历史只读");
		expect(
			buildSignalQueue({
				...base,
				pending: [{ ...pending[0], signalId: "first", name: "茅台", confirmedPending: 300 }],
			}).description,
		).toContain("300 股待登记");
		expect(buildSignalQueue(base).description).toContain("执行日待核");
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
	it("distinguishes today’s missing dependency and scheduler state from a prior day’s dispatch", () => {
		const gate = {
			strategy_id: "A",
			strategy_name: "动量",
			asset_class: "stock",
			status: "held_pending_recovery" as const,
			blocked_by_datasets: ["stock_daily"],
			dispatch: { state: "missing" as const, scheduled_at: "2026-12-26T12:15:00Z" },
		};
		const health = {
			...base.health,
			strategy_gate_decisions: [gate],
			scheduler: { running: false, alive: false, timezone: "Asia/Shanghai", heartbeat_at: "2026-12-26T12:10:00Z" },
		};
		const input = { ...base, packageDate: null, pending: [], total: 0 };
		const blocked = buildSignalQueue({ ...input, health });
		expect(blocked.label).toContain("缺 stock_daily");
		expect(blocked.label).toContain("调度已停止");
		expect(blocked.label).toContain("20:10");
		expect(blocked.search).toBeNull();
		expect(blocked.strategyAction).toBe("核对策略");
		const old = buildSignalQueue({
			...input,
			health: {
				...base.health,
				strategy_gate_decisions: [{ ...gate, dispatch: { ...gate.dispatch, scheduled_at: "2026-12-25T12:15:00Z" } }],
			},
		});
		expect(old.label).toContain("原因待核");
		expect(old.label).not.toContain("缺 stock_daily");
		for (const [state, label] of [
			["recovered_not_sent", "依赖已补齐，仍未发包"],
			["missing", "未见发包回执"],
			["sent", "原因待核"],
		] as const) {
			const decision = { ...gate, blocked_by_datasets: [], dispatch: { ...gate.dispatch, state } };
			const result = buildSignalQueue({ ...input, health: { ...base.health, strategy_gate_decisions: [decision] } });
			expect(result.label).toContain(label);
			expect(result.strategyAction).toBe("核对策略");
		}
		const empty = buildSignalQueue({ ...input, packageDate: base.date, health });
		expect(empty.label).toContain("0 笔");
		expect(empty.strategyAction).toBeNull();
	});
	it.each([
		[{ accountId: "" }, "建账"],
		[{ paper: true }, "模拟账户"],
		[{ busy: true }, "核对中"],
		[{ failed: true }, "读取失败"],
		[{ packageDate: null, active: 0 }, "未启用"],
		[{ packageDate: null }, "原因待核"],
		[{ packageDate: null, active: 0, historical: true }, "原因待核"],
		[{ packageDate: null, active: 0, health: undefined }, "原因待核"],
		[{ total: 0, pending: [], packageDate: base.date }, "0 笔"],
		[{ pending: [] }, "已处理"],
	] as const)("withholds unverifiable and empty actions for %o", (state, expected) => {
		const result = buildSignalQueue({ ...base, ...state });
		expect(result.label).toContain(expected);
		expect(result.search).toBeNull();
	});
});
