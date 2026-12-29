import "@/test/setup-msw";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import {
	batchSimulateSignals,
	bookSignalPlanLeg,
	confirmSignalPlanLeg,
	deleteSignalPlan,
	formatPlanProgressShort,
	listOrderDraftBatches,
	listSignalPlans,
	previewSignalVeto,
	resolveSizingCapitalBasis,
	saveOrderDraftBatch,
	signalPlanKeys,
	stopSignalPlanRemaining,
	undoLastSignalPlanLeg,
	unvetoSignalPlan,
	upsertSignalPlan,
	vetoSignalPlan,
	withdrawSignalPlanConfirm,
} from "./signal-plans";

describe("signal-plans API adapter", () => {
	it("账本未变时也拒绝盘前截止后一微秒的确认，盘后与实时工作台仍可读取", async () => {
		const valuation = { asOfDate: "2026-12-15", phase: "PRE_OPEN", historical: true, ledgerHash: "same" } as const;
		const plan = {
			account_id: "manual-1",
			plan_id: "will",
			created_at: "2026-12-14T09:00:00Z",
			updated_at: "2026-12-15T01:00:00.000001Z",
			progress: { confirmed_pending_shares: 300 },
		};
		server.use(
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({ data: { plans: [plan], ledger_hash: "same" } }),
			),
		);
		const params = { accountId: plan.account_id, valuation };
		await expect(listSignalPlans(params)).rejects.toThrow(/历史计划/);
		await expect(listSignalPlans({ ...params, valuation: { ...valuation, phase: "POST_CLOSE" } })).resolves.toEqual([
			plan,
		]);
		await expect(listSignalPlans({ ...params, valuation: { ...valuation, historical: false } })).resolves.toEqual([
			plan,
		]);
	});

	it.each([
		["PRE_OPEN", "2026-12-15T09:00:00+08:00", "2026-12-15T01:00:00Z"],
		["POST_CLOSE", "2026-12-15T12:30:00.000000Z", "2026-12-15T20:30:00+08:00"],
	] as const)("%s 允许截止瞬间新建的计划，跨时区比较同一时点", async (phase, created_at, updated_at) => {
		const plan = { account_id: "manual-1", created_at, updated_at };
		server.use(
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({ data: { plans: [plan], ledger_hash: "same" } }),
			),
		);
		const valuation = { asOfDate: "2026-12-15", phase, historical: true, ledgerHash: "same" };
		await expect(listSignalPlans({ accountId: plan.account_id, valuation })).resolves.toEqual([plan]);
	});

	it.each([
		["盘后迟建", "2026-12-15T12:30:00.000001Z", "2026-12-15T12:30:00.000001Z"],
		["缺失", undefined, "2026-12-15T12:00:00Z"],
		["无时区", "2026-12-14T12:00:00Z", "2026-12-15T10:00:00"],
		["无效日期", "2026-02-30T12:00:00Z", "2026-12-15T12:00:00Z"],
		["时序倒置", "2026-12-15T12:00:00.000002Z", "2026-12-15T12:00:00.000001Z"],
	])("拒绝把时间戳%s的历史计划当作空列表或部分可信结果", async (_, created_at, updated_at) => {
		const plan = { account_id: "manual-1", created_at: "2026-12-14T09:00:00Z", updated_at: "2026-12-15T01:00:00Z" };
		server.use(
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({ data: { plans: [plan, { ...plan, created_at, updated_at }], ledger_hash: "same" } }),
			),
		);
		const valuation = { asOfDate: "2026-12-15", phase: "POST_CLOSE", historical: true, ledgerHash: "same" } as const;
		await expect(listSignalPlans({ accountId: plan.account_id, valuation })).rejects.toThrow(/历史计划/);
	});

	it("缺少有效时点时不能把空响应解释为无历史计划", async () => {
		server.use(
			http.get("/api/v1/portfolio/signal-plans", () => HttpResponse.json({ data: { plans: [], ledger_hash: "same" } })),
		);
		const valuation = { asOfDate: "2026-02-30", phase: "PRE_OPEN", historical: true, ledgerHash: "same" } as const;
		await expect(listSignalPlans({ accountId: "manual-1", valuation })).rejects.toThrow(/历史计划/);
		await expect(
			listSignalPlans({ accountId: "manual-1", valuation: { ...valuation, asOfDate: "2026-02-28" } }),
		).resolves.toEqual([]);
	});

	it("builds stable query keys", () => {
		expect(signalPlanKeys.list()).toEqual(["signal-plans", "list", {}]);
		expect(signalPlanKeys.list({ accountId: "manual-a", signalDate: "2026-10-15" })).toEqual([
			"signal-plans",
			"list",
			{ accountId: "manual-a", signalDate: "2026-10-15" },
		]);
		expect(signalPlanKeys.batches({ accountId: "manual-a" })).toEqual([
			"signal-plans",
			"batches",
			{ accountId: "manual-a" },
		]);
	});

	it("formats canonical short progress labels prioritizing pending confirmation over booked/remaining", () => {
		expect(
			formatPlanProgressShort({
				planned_shares: 700,
				booked_shares: 400,
				confirmed_pending_shares: 200,
				remaining_shares: 100,
				progress_label: "待登记 200 股",
				status: "partially_booked",
			}),
		).toBe("待登记 200 股 · 已登记 400 / 700 股");

		expect(
			formatPlanProgressShort({
				planned_shares: 700,
				booked_shares: 0,
				confirmed_pending_shares: 300,
				remaining_shares: 400,
				progress_label: "待登记 300 股",
				status: "pending",
			}),
		).toBe("待登记 300 股");

		expect(
			formatPlanProgressShort({
				planned_shares: 700,
				booked_shares: 400,
				confirmed_pending_shares: 0,
				remaining_shares: 300,
				progress_label: "已登记 400 / 700 股 · 余 300 股",
				status: "partially_booked",
			}),
		).toBe("已登记 400 / 700 股 · 余 300 股");

		expect(
			formatPlanProgressShort({
				planned_shares: 700,
				booked_shares: 700,
				confirmed_pending_shares: 0,
				remaining_shares: 0,
				progress_label: "已全额登记 700 / 700 股",
				status: "fully_booked",
			}),
		).toBe("已全额登记 700 / 700 股");

		expect(
			formatPlanProgressShort({
				planned_shares: 700,
				booked_shares: 0,
				confirmed_pending_shares: 0,
				remaining_shares: 700,
				progress_label: "",
				status: "vetoed",
			}),
		).toBe("已否决");

		expect(
			formatPlanProgressShort({
				planned_shares: 700,
				booked_shares: 0,
				confirmed_pending_shares: 0,
				remaining_shares: 700,
				progress_label: "",
				status: "pending",
			}),
		).toBe("计划 700 股");
	});

	it("executes full multi-fill plan lifecycle against typed contract endpoints", async () => {
		const initial = await listSignalPlans();
		expect(Array.isArray(initial)).toBe(true);

		const created = await upsertSignalPlan({
			plan_id: "plan-exit-700",
			account_id: "manual-a",
			signal_date: "2026-10-15",
			basis_close_date: "2026-10-14",
			earliest_executable_date: "2026-10-15",
			instrument_id: 1000001,
			side: "sell",
			planned_shares: 700,
			plan_price: 60,
			stop_price: 55,
			target_price: 70,
			risk_1r: 3500,
		});
		expect(created.plan_id).toBe("plan-exit-700");
		expect(created.progress.remaining_shares).toBe(700);

		const filtered = await listSignalPlans({
			accountId: "manual-a",
			signalDate: "2026-10-15",
			instrumentId: 1000001,
			status: "pending",
		});
		expect(filtered.some((p) => p.plan_id === "plan-exit-700")).toBe(true);

		const confirmed = await confirmSignalPlanLeg("plan-exit-700", {
			shares: 300,
			price: 60.5,
			executed_at: "10:15:00",
		});
		expect(confirmed.confirmed_pending?.shares).toBe(300);
		expect(confirmed.progress.remaining_shares).toBe(400);

		const withdrawn = await withdrawSignalPlanConfirm("plan-exit-700", {
			account_id: confirmed.account_id,
			expected_plan_version: confirmed.plan_version,
		});
		expect(withdrawn.cleared_shares).toBe(300);
		expect(withdrawn.plan.confirmed_pending).toBeNull();

		await confirmSignalPlanLeg("plan-exit-700", {
			shares: 400,
			price: 60.2,
			executed_at: "10:15:00",
		});
		const booked = await bookSignalPlanLeg("plan-exit-700", {
			actor: "trader",
			fees: "10",
			tax: "12",
			note: "first leg",
			idempotency_key: "idem-book-1",
		});
		expect(booked.plan.progress.booked_shares).toBe(400);
		expect(booked.plan.progress.remaining_shares).toBe(300);

		// Book without explicit body tests optional body branch
		await confirmSignalPlanLeg("plan-exit-700", {
			shares: 200,
			price: 61.0,
			executed_at: "10:40:00",
		});
		const booked2 = await bookSignalPlanLeg("plan-exit-700");
		expect(booked2.plan.progress.booked_shares).toBe(600);

		const undone = await undoLastSignalPlanLeg("plan-exit-700", {
			note: "rollback leg 2",
			idempotency_key: "idem-undo-1",
		});
		expect(undone.restored_draft.shares).toBe(200);
		expect(undone.plan.progress.booked_shares).toBe(400);

		// Undo without body tests optional body branch
		const undone1 = await undoLastSignalPlanLeg("plan-exit-700");
		expect(undone1.plan.progress.booked_shares).toBe(0);

		const vetoed = await vetoSignalPlan("plan-exit-700");
		expect(vetoed.status).toBe("vetoed");

		const unvetoed = await unvetoSignalPlan("plan-exit-700");
		expect(unvetoed.status).toBe("pending");
	});

	it("executes batch-simulate, veto-preview, and order-draft-batches endpoints", async () => {
		const sim = await batchSimulateSignals({
			account_id: "manual-a",
			starting_cash: 100_000,
			total_equity: 250_000,
			items: [
				{
					plan_id: "plan-1",
					instrument_id: 1000001,
					ticker: "600519.SH",
					name: "贵州茅台",
					side: "sell",
					planned_shares: 700,
					booked_shares: 0,
					confirmed_pending_shares: 300,
					confirmed_pending_price: 60,
					remaining_unconfirmed_shares: 400,
					plan_price: 60,
					industry: "食品饮料",
				},
			],
		});
		expect(sim.var_status).toBe("uncomputed");
		expect(sim.stress_status).toBe("uncomputed");
		expect(sim.leave_one_out_cash_options.length).toBeGreaterThanOrEqual(1);

		const preview = await previewSignalVeto({
			mode: "not_in_batch",
			account_id: "manual-a",
			starting_cash: 100_000,
			total_equity: 250_000,
			target: {
				instrument_id: 1000002,
				ticker: "300750.SZ",
				name: "宁德时代",
				side: "buy",
				planned_shares: 200,
				plan_price: 100,
			},
			batch_items: [
				{
					instrument_id: 1000001,
					ticker: "600519.SH",
					name: "贵州茅台",
					side: "sell",
					planned_shares: 700,
					plan_price: 60,
				},
			],
		});
		expect(preview.mode).toBe("not_in_batch");
		expect(preview.batch_cash_delta).toBe(0);

		const savedBatch = await saveOrderDraftBatch({
			account_id: "manual-a",
			signal_date: "2026-10-15",
			items: [{ instrument_id: 1000001, shares: 300 }],
			cash_summary: { full_batch_cash: 118000 },
		});
		expect(savedBatch.account_id).toBe("manual-a");

		const batches = await listOrderDraftBatches({ accountId: "manual-a", signalDate: "2026-10-15", limit: 10 });
		expect(batches.some((b) => b.batch_id === savedBatch.batch_id)).toBe(true);

		const allBatches = await listOrderDraftBatches();
		expect(Array.isArray(allBatches)).toBe(true);
	});

	it("resolves sizing capital basis strictly (Manual -> Paper -> hypothetical, stale never switches)", async () => {
		const hyp = await resolveSizingCapitalBasis({ selectedMode: "hypothetical" });
		expect(hyp.status).toBe("hypothetical");
		expect(hyp.equityCny).toBeNull();

		server.use(
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [{ account_id: "manual-live", account_name: "实盘主账户" }],
					},
				}),
			),
			http.get("/api/v1/portfolio/accounts/manual-live/ledger", () =>
				HttpResponse.json({
					data: {
						snapshot: {
							account_id: "manual-live",
							account_kind: "manual",
							as_of: "2026-10-15",
							valuation_complete: true,
							total_value: "250000.00",
						},
					},
				}),
			),
			http.get("/api/v1/portfolio/paper/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [{ account_id: "paper-1", account_name: "Paper 模拟" }],
					},
				}),
			),
			http.get("/api/v1/portfolio/paper/accounts/paper-1/ledger", () =>
				HttpResponse.json({
					data: {
						snapshot: {
							account_id: "paper-1",
							account_kind: "paper",
							as_of: "2026-10-15",
							valuation_complete: true,
							total_value: "500000.00",
						},
					},
				}),
			),
		);

		const manualAuto = await resolveSizingCapitalBasis({ asOfDate: "2026-10-15" });
		expect(manualAuto.status).toBe("manual");
		expect(manualAuto.equityCny).toBe(250_000);

		for (const mismatch of [
			{ account_id: "manual-other" },
			{ account_kind: "paper" },
			{ as_of: "2026-10-14" },
			{ valuation_complete: false },
		]) {
			server.use(
				http.get("/api/v1/portfolio/accounts/manual-live/ledger", () =>
					HttpResponse.json({
						data: {
							snapshot: {
								account_id: "manual-live",
								account_kind: "manual",
								as_of: "2026-10-15",
								valuation_complete: true,
								total_value: "250000.00",
								...mismatch,
							},
						},
					}),
				),
			);
			await expect(resolveSizingCapitalBasis({ asOfDate: "2026-10-15" })).rejects.toThrow(
				"账户、估值日或完整权益无法核对",
			);
		}
		const phases: string[] = [];
		const marked: (string | null)[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-live/ledger", ({ request }) => {
				phases.push(new URL(request.url).searchParams.get("phase") ?? "");
				marked.push(new URL(request.url).searchParams.get("mark_to_market"));
				return HttpResponse.json({
					data: {
						snapshot: {
							account_id: "manual-live",
							account_kind: "manual",
							as_of: "2026-10-14",
							valuation_complete: true,
							total_value: "250000",
						},
					},
				});
			}),
			http.get("/api/v1/portfolio/paper/accounts/paper-1/ledger", ({ request }) => {
				phases.push(new URL(request.url).searchParams.get("phase") ?? "");
				marked.push(new URL(request.url).searchParams.get("mark_to_market"));
				return HttpResponse.json({
					data: {
						snapshot: {
							account_id: "paper-1",
							account_kind: "paper",
							as_of: "2026-10-14",
							valuation_complete: true,
							total_value: "500000",
						},
					},
				});
			}),
		);
		const manualPref = await resolveSizingCapitalBasis({
			phase: "PRE_OPEN",
			preferredAccountId: "manual-live",
			asOfDate: "2026-10-15",
		});
		expect(manualPref.status).toBe("manual");
		expect(manualPref.accountId).toBe("manual-live");

		const staleManual = await resolveSizingCapitalBasis({
			preferredAccountId: "deleted-acct",
			asOfDate: "2026-10-15",
		});
		expect(staleManual.status).toBe("stale_account");
		expect(staleManual.equityCny).toBeNull();

		const paperPick = await resolveSizingCapitalBasis({
			selectedMode: "paper",
			selectedPaperAccountId: "paper-1",
			phase: "PRE_OPEN",
			asOfDate: "2026-10-15",
		});
		expect(paperPick.status).toBe("paper");
		expect(paperPick.equityCny).toBe(500_000);
		expect(phases).toEqual(["PRE_OPEN", "PRE_OPEN"]);
		expect(marked).toEqual(["true", "true"]);

		const stalePaper = await resolveSizingCapitalBasis({
			selectedMode: "paper",
			selectedPaperAccountId: "paper-gone",
			asOfDate: "2026-10-15",
		});
		expect(stalePaper.status).toBe("stale_account");

		const paperNone = await resolveSizingCapitalBasis({ selectedMode: "paper", asOfDate: "2026-10-15" });
		expect(paperNone.status).toBe("choose_paper");
		expect(paperNone.paperOptions).toHaveLength(1);

		// Verify stop-remaining & atomic veto/unveto payload paths
		let stopBody: unknown = null;
		let vetoBody: unknown = null;
		let unvetoBody: unknown = null;
		server.use(
			http.post("/api/v1/portfolio/signal-plans/plan-1/stop-remaining", async ({ request }) => {
				stopBody = await request.json();
				return HttpResponse.json({
					data: { plan_id: "plan-1", stopped_remaining_shares: 300 },
				});
			}),
			http.post("/api/v1/portfolio/signal-plans/plan-1/veto", async ({ request }) => {
				vetoBody = await request.json();
				return HttpResponse.json({
					data: { plan_id: "plan-1", status: "vetoed" },
				});
			}),
			http.post("/api/v1/portfolio/signal-plans/plan-1/unveto", async ({ request }) => {
				unvetoBody = await request.json();
				return HttpResponse.json({
					data: { plan_id: "plan-1", status: "pending" },
				});
			}),
		);
		await stopSignalPlanRemaining("plan-1", {
			reason: "stopped",
			account_id: "manual-live",
			expected_plan_version: 2,
		});
		expect(stopBody).toEqual({
			reason: "stopped",
			account_id: "manual-live",
			expected_plan_version: 2,
		});

		await vetoSignalPlan("plan-1", {
			account_id: "manual-live",
			expected_plan_version: 2,
			signal_id: "sig-1",
			strategy_id: "strat-1",
			signal_weight: 0.1,
			veto_reason_code: "ICT_LiquiditySweep",
			veto_tags: ["ICT_FVG"],
			note: "skip",
			ticker: "600519.SH",
		});
		expect(vetoBody).toMatchObject({
			account_id: "manual-live",
			expected_plan_version: 2,
			signal_id: "sig-1",
			strategy_id: "strat-1",
			veto_reason_code: "ICT_LiquiditySweep",
			veto_tags: ["ICT_FVG"],
			note: "skip",
			ticker: "600519.SH",
		});
		await vetoSignalPlan("plan-1", {});
		await unvetoSignalPlan("plan-1", { account_id: "manual-live", expected_plan_version: 3 });
		expect(unvetoBody).toEqual({ account_id: "manual-live", expected_plan_version: 3 });

		let deleteQuery: Record<string, string> = {};
		server.use(
			http.delete("/api/v1/portfolio/signal-plans/plan-1", ({ request }) => {
				deleteQuery = Object.fromEntries(new URL(request.url).searchParams);
				return HttpResponse.json({
					data: { deleted: true, deleted_id: "plan-1" },
				});
			}),
		);
		const del = await deleteSignalPlan("plan-1", { account_id: "manual-live", expected_plan_version: 4 });
		expect(deleteQuery).toEqual({ account_id: "manual-live", expected_plan_version: "4" });
		expect(del.deleted).toBe(true);

		// Empty manual accounts falls through to paper options -> hypothetical (also tests omitted asOfDate)
		server.use(http.get("/api/v1/portfolio/accounts", () => HttpResponse.json({ data: { accounts: [] } })));
		await expect(resolveSizingCapitalBasis({})).rejects.toThrow("估值日");
		const noManual = await resolveSizingCapitalBasis({ asOfDate: "2026-10-15" });
		expect(noManual.status).toBe("hypothetical");
		expect(noManual.paperOptions).toHaveLength(1);
		server.resetHandlers();
	});
});

it("rejects successful receipts covering a different plan, clock or journal", async () => {
	server.use(
		http.post("/api/v1/portfolio/signal-plans/:planId/withdraw-confirm", () =>
			HttpResponse.json({
				data: { plan: { plan_id: "other", account_id: "manual-a", plan_version: 3, confirmed_pending: null } },
			}),
		),
		http.post("/api/v1/portfolio/signals/batch-simulate", () =>
			HttpResponse.json({
				data: {
					account_id: "manual-a",
					as_of_date: "2026-06-05",
					phase: "POST_CLOSE",
					lake_generation_id: 3,
					ledger_hash: "other",
				},
			}),
		),
	);
	await expect(withdrawSignalPlanConfirm("mine", { account_id: "manual-a", expected_plan_version: 2 })).rejects.toThrow(
		/撤回回执/,
	);
	for (const phase of ["PRE_OPEN", "POST_CLOSE"] as const)
		await expect(
			batchSimulateSignals({
				account_id: "manual-a",
				phase,
				as_of_date: "2026-06-05",
				expected_ledger_hash: "origin",
				lake_generation_id: 3,
				items: [],
			}),
		).rejects.toThrow(/试算回执/);
});

it("rejects stale context, changed rows, incomplete checks and missing cash before issuing an order", async () => {
	const identity = {
		account_id: "manual-a",
		as_of_date: "2026-06-05",
		phase: "POST_CLOSE" as const,
		lake_generation_id: 3,
	};
	const item = {
		name: "ETF",
		instrument_id: 510300,
		ticker: "510300.SH",
		side: "buy" as const,
		planned_shares: 9000,
		remaining_unconfirmed_shares: 9000,
		plan_price: 6.212,
	};
	const ask = { signal_date: identity.as_of_date, fee_rate: "0" };
	const row = {
		...item,
		price: String(item.plan_price),
		plan_id: null,
		price_increment: "0.001",
		quantity: 9000,
		name: "ETF",
		estimated_fee: "0",
	};
	const check = { ...ask, reasons: [], rows: [row], required_cash: "55908", pending_buy_reserve: "0", shortfall: "0" };
	const send = () => batchSimulateSignals({ ...identity, items: [item], expected_ledger_hash: "L", order_check: ask });
	const option = { ...row, removable_shares: 9000, cash_after_removing: 55908, fixed_cash_delta: 0 };
	const valid = {
		...identity,
		ledger_hash: "L",
		starting_cash: 55908,
		baseline_confirmed_cash: 55908,
		full_batch_cash: 0,
		buys_first_cash: 0,
		leave_one_out_cash_options: [option],
		order_check: check,
	};
	function respond(data: unknown) {
		server.use(http.post("/api/v1/portfolio/signals/batch-simulate", () => HttpResponse.json({ data })));
	}
	respond(valid);
	await expect(send()).resolves.toMatchObject({ full_batch_cash: 0 });
	for (const changed of [
		{ buys_first_cash: null },
		{ leave_one_out_cash_options: [] },
		{ leave_one_out_cash_options: [{ ...option, instrument_id: 99 }] },
		{ leave_one_out_cash_options: [{ ...option, fixed_cash_delta: null }] },
	]) {
		respond({ ...valid, ...changed });
		await expect(send()).rejects.toThrow();
	}
	const partial = {
		...item,
		side: "sell" as const,
		plan_id: "p",
		remaining_unconfirmed_shares: 700,
		planned_shares: 700,
		expected_stopped_shares: 400,
	};
	const sell = () =>
		batchSimulateSignals({ ...identity, items: [partial], expected_ledger_hash: "L", order_check: ask });
	for (const quantity of [300, 700]) {
		const sale = { ...row, ...partial, quantity };
		respond({
			...valid,
			full_batch_cash: 55908 + quantity * 6.212,
			buys_first_cash: 55908,
			leave_one_out_cash_options: [{ ...option, ...sale, removable_shares: quantity }],
			order_check: { ...check, rows: [sale], required_cash: "0" },
		});
		if (quantity === 300) await expect(sell()).resolves.toMatchObject({ order_check: { rows: [{ quantity: 300 }] } });
		else await expect(sell()).rejects.toThrow();
	}
	for (const changed of [
		null,
		{ ...check, fee_rate: 0.01 },
		{ ...check, rows: [] },
		{ ...check, rows: [{ ...row, quantity: 8900 }] },
		{ ...check, rows: [{ ...row, price_increment: 0.01 }] },
		{ ...check, rows: [{ ...row, estimated_fee: -1 }] },
		{ ...check, required_cash: 55890 },
		{ ...check, shortfall: 0.01 },
	]) {
		server.use(
			http.post("/api/v1/portfolio/signals/batch-simulate", () =>
				HttpResponse.json({
					data: { ...valid, order_check: changed },
				}),
			),
		);
		await expect(send()).rejects.toThrow();
	}
});
