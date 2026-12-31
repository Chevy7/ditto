import { HttpResponse, http, type RequestHandler } from "msw";
import type { components } from "@/api/generated/schema";
import { QuantDecimal, resolveBoardLotRules } from "@/lib/quant-decimal";

type SignalPlanDetailResponse = components["schemas"]["SignalPlanDetailResponse"];
type SignalPlanFillLegResponse = components["schemas"]["SignalPlanFillLegResponse"];
type UpsertSignalPlanRequest = components["schemas"]["UpsertSignalPlanRequest"];
type ConfirmSignalPlanLegRequest = components["schemas"]["ConfirmSignalPlanLegRequest"];
type BatchSimulateRequest = components["schemas"]["BatchSimulateRequest"];
type BatchSimulateResponse = components["schemas"]["BatchSimulateResponse"];
type VetoPreviewRequest = components["schemas"]["VetoPreviewRequest"];
type VetoPreviewResponse = components["schemas"]["VetoPreviewResponse"];
type OrderDraftBatchResponse = components["schemas"]["OrderDraftBatchResponse"];
type SaveOrderDraftBatchRequest = components["schemas"]["SaveOrderDraftBatchRequest"];
type CalendarCustomEventResponse = components["schemas"]["CalendarCustomEventResponse"];
type CreateCalendarCustomEventRequest = components["schemas"]["CreateCalendarCustomEventRequest"];
type UpdateCalendarCustomEventRequest = components["schemas"]["UpdateCalendarCustomEventRequest"];
type CalendarEventItemResponse = components["schemas"]["CalendarEventItemResponse"];
type MarketsCalendarResponse = components["schemas"]["MarketsCalendarResponse"];
type WatchlistItemResponse = components["schemas"]["WatchlistItemResponse"];
type UpsertWatchlistItemRequest = components["schemas"]["UpsertWatchlistItemRequest"];
type BatchUpsertWatchlistRequest = components["schemas"]["BatchUpsertWatchlistRequest"];
type InstrumentDualContextResponse = components["schemas"]["InstrumentDualContextResponse"];
type InstrumentObservationResponse = components["schemas"]["InstrumentObservationResponse"];
type CreateObservationRequest = components["schemas"]["CreateObservationRequest"];

const MOCK_INSTRUMENT_META: Readonly<
	Record<number, { readonly ticker: string; readonly name: string; readonly asset_class: string }>
> = {
	1000001: { ticker: "600519.SH", name: "贵州茅台", asset_class: "stock" },
	1000002: { ticker: "300750.SZ", name: "宁德时代", asset_class: "stock" },
	1000003: { ticker: "002594.SZ", name: "比亚迪", asset_class: "stock" },
	1000004: { ticker: "510300.SH", name: "沪深300ETF", asset_class: "etf" },
	1000005: { ticker: "600006.SH", name: "退市示例", asset_class: "stock" },
	1000040: { ticker: "513100.SH", name: "纳指ETF", asset_class: "etf" },
};

const planStore = new Map<string, SignalPlanDetailResponse>();
const draftBatchStore = new Map<string, OrderDraftBatchResponse>();
const customCalendarStore = new Map<string, CalendarCustomEventResponse>();
const watchlistStore = new Map<number, WatchlistItemResponse>();
const observationStore = new Map<string, InstrumentObservationResponse>();

let seqCounter = 1;

export function resetN3abMockState(): void {
	planStore.clear();
	draftBatchStore.clear();
	customCalendarStore.clear();
	watchlistStore.clear();
	observationStore.clear();
	seqCounter = 1;
}

function recomputePlan(plan: SignalPlanDetailResponse): SignalPlanDetailResponse {
	const activeLegs = plan.legs.filter((leg) => leg.status === "active");
	const booked = activeLegs.reduce((sum, leg) => sum + leg.shares, 0);
	const confirmed = plan.confirmed_pending?.shares ?? 0;
	const remaining = Math.max(0, plan.planned_shares - booked - confirmed);
	let status = plan.status;
	if (status !== "vetoed" && status !== "blocked") {
		if (booked >= plan.planned_shares && plan.planned_shares > 0) {
			status = "fully_booked";
		} else if (booked > 0) {
			status = "partially_booked";
		} else {
			status = "pending";
		}
	}
	const progressLabel =
		status === "vetoed"
			? "已否决"
			: confirmed > 0
				? booked > 0
					? `待登记 ${confirmed} 股 · 已登记 ${booked} / ${plan.planned_shares} 股`
					: `待登记 ${confirmed} 股`
				: booked > 0 && remaining > 0
					? `已登记 ${booked} / ${plan.planned_shares} 股 · 余 ${remaining} 股`
					: booked >= plan.planned_shares && plan.planned_shares > 0
						? `已全额登记 ${booked} / ${plan.planned_shares} 股`
						: `计划 ${plan.planned_shares} 股`;

	return {
		...plan,
		status,
		progress: {
			planned_shares: plan.planned_shares,
			booked_shares: booked,
			confirmed_pending_shares: confirmed,
			remaining_shares: remaining,
			stopped_remaining_shares: plan.stopped_remaining_shares ?? 0,
			actionable_remaining_shares: Math.max(0, remaining - (plan.stopped_remaining_shares ?? 0)),
			active_leg_count: activeLegs.length,
			total_leg_count: plan.legs.length,
			progress_label: progressLabel,
			status,
		},
		updated_at: "2026-10-15T10:30:00Z",
	};
}

function buildWatchlistItem(
	instrumentId: number,
	patch: Partial<UpsertWatchlistItemRequest>,
	existing?: WatchlistItemResponse,
): WatchlistItemResponse {
	const meta = MOCK_INSTRUMENT_META[instrumentId] ?? {
		ticker: `${instrumentId}`,
		name: `标的 ${instrumentId}`,
		asset_class: "stock",
	};
	const plan = [...planStore.values()].find((p) => p.instrument_id === instrumentId);
	return {
		instrument_id: instrumentId,
		ticker: existing?.ticker ?? meta.ticker,
		name: existing?.name ?? meta.name,
		asset_class: existing?.asset_class ?? meta.asset_class,
		sort_order: patch.sort_order ?? existing?.sort_order ?? watchlistStore.size,
		planned_entry: patch.planned_entry !== undefined ? patch.planned_entry : (existing?.planned_entry ?? null),
		planned_stop: patch.planned_stop !== undefined ? patch.planned_stop : (existing?.planned_stop ?? null),
		planned_target: patch.planned_target !== undefined ? patch.planned_target : (existing?.planned_target ?? null),
		thesis: patch.thesis !== undefined ? patch.thesis : (existing?.thesis ?? ""),
		invalidation_condition:
			patch.invalidation_condition !== undefined
				? patch.invalidation_condition
				: (existing?.invalidation_condition ?? ""),
		today_plan_progress: plan
			? {
					plan_id: plan.plan_id,
					account_id: plan.account_id,
					side: plan.side,
					planned_shares: plan.progress.planned_shares,
					booked_shares: plan.progress.booked_shares,
					confirmed_pending_shares: plan.progress.confirmed_pending_shares,
					remaining_shares: plan.progress.remaining_shares,
					active_leg_count: plan.progress.active_leg_count,
					status: plan.progress.status,
					progress_label: plan.progress.progress_label,
					has_confirmed_pending: plan.confirmed_pending !== null,
				}
			: null,
		created_at: existing?.created_at ?? "2026-10-15T09:00:00Z",
		updated_at: "2026-10-15T10:30:00Z",
	};
}

export const n3abPortfolioHandlers: RequestHandler[] = [
	http.get("/api/v1/portfolio/signal-plans", ({ request }) => {
		const url = new URL(request.url);
		const accountId = url.searchParams.get("account_id");
		const signalDate = url.searchParams.get("signal_date");
		const instrumentId = url.searchParams.get("instrument_id");
		const status = url.searchParams.get("status");
		const plans = [...planStore.values()].filter((p) => {
			if (accountId && p.account_id !== accountId) return false;
			if (signalDate && p.signal_date !== signalDate) return false;
			if (instrumentId && p.instrument_id !== Number(instrumentId)) return false;
			if (status && p.status !== status) return false;
			return true;
		});
		return HttpResponse.json({ data: { plans, ledger_hash: "account-ledger:sha256:189c7d3e5f284f55" } });
	}),

	http.post("/api/v1/portfolio/signal-plans", async ({ request }) => {
		const body = (await request.json()) as UpsertSignalPlanRequest;
		const planId = body.plan_id ?? `plan-${body.instrument_id}-${seqCounter++}`;
		const existing = planStore.get(planId);
		const raw: SignalPlanDetailResponse = {
			plan_id: planId,
			signal_id: body.signal_id ?? existing?.signal_id ?? null,
			account_id: body.account_id,
			signal_date: body.signal_date,
			basis_close_date: body.basis_close_date,
			earliest_executable_date: body.earliest_executable_date,
			instrument_id: body.instrument_id,
			side: body.side,
			planned_shares: body.planned_shares,
			plan_price: String(body.plan_price),
			stop_price: body.stop_price != null ? String(body.stop_price) : null,
			target_price: body.target_price != null ? String(body.target_price) : null,
			risk_1r: body.risk_1r != null ? String(body.risk_1r) : null,
			plan_version: existing ? existing.plan_version + 1 : 1,
			status: body.status ?? existing?.status ?? "pending",
			confirmed_pending: existing?.confirmed_pending ?? null,
			legs: existing?.legs ?? [],
			progress: existing?.progress ?? {
				planned_shares: body.planned_shares,
				booked_shares: 0,
				confirmed_pending_shares: 0,
				remaining_shares: body.planned_shares,
				stopped_remaining_shares: 0,
				actionable_remaining_shares: body.planned_shares,
				active_leg_count: 0,
				total_leg_count: 0,
				progress_label: `计划 ${body.planned_shares} 股`,
				status: "pending",
			},
			stopped_remaining_shares: existing?.stopped_remaining_shares ?? 0,
			created_at: existing?.created_at ?? "2026-10-15T09:00:00Z",
			updated_at: "2026-10-15T10:00:00Z",
		};
		const saved = recomputePlan(raw);
		planStore.set(planId, saved);
		return HttpResponse.json({ data: saved });
	}),

	http.post("/api/v1/portfolio/signal-plans/:planId/confirm", async ({ params, request }) => {
		const planId = String(params["planId"]);
		const existing = planStore.get(planId);
		if (!existing) return HttpResponse.json({ detail: "plan not found" }, { status: 404 });
		const body = (await request.json()) as ConfirmSignalPlanLegRequest;
		const updated = recomputePlan({
			...existing,
			confirmed_pending: {
				shares: body.shares,
				price: String(body.price),
				executed_at: body.executed_at,
				confirmed_at: "2026-10-15T10:15:00Z",
			},
		});
		planStore.set(planId, updated);
		return HttpResponse.json({ data: updated });
	}),

	http.post("/api/v1/portfolio/signal-plans/:planId/withdraw-confirm", async ({ params, request }) => {
		const planId = String(params["planId"]);
		const existing = planStore.get(planId);
		if (!existing?.confirmed_pending) {
			return HttpResponse.json({ detail: "no confirmed pending leg" }, { status: 409 });
		}
		const guard: unknown = await request.json();
		if (
			!guard ||
			typeof guard !== "object" ||
			!("account_id" in guard) ||
			guard.account_id !== existing.account_id ||
			!("expected_plan_version" in guard) ||
			guard.expected_plan_version !== existing.plan_version
		)
			return HttpResponse.json({ detail: "plan changed" }, { status: 409 });
		const cleared = existing.confirmed_pending;
		const updated = recomputePlan({
			...existing,
			plan_version: existing.plan_version + 1,
			confirmed_pending: null,
		});
		planStore.set(planId, updated);
		return HttpResponse.json({
			data: {
				plan: updated,
				cleared_shares: cleared.shares,
				cleared_price: cleared.price,
				cleared_executed_at: cleared.executed_at,
			},
		});
	}),

	http.post("/api/v1/portfolio/signal-plans/:planId/book", ({ params }) => {
		const planId = String(params["planId"]);
		const existing = planStore.get(planId);
		if (!existing?.confirmed_pending) {
			return HttpResponse.json({ detail: "no confirmed pending leg to book" }, { status: 409 });
		}
		const pending = existing.confirmed_pending;
		const legSeq = existing.legs.length + 1;
		const bookedLeg: SignalPlanFillLegResponse = {
			leg_id: `leg-${planId}-${legSeq}`,
			plan_id: planId,
			leg_seq: legSeq,
			manual_entry_id: `manual-evt-${planId}-${legSeq}`,
			shares: pending.shares,
			price: pending.price,
			executed_at: pending.executed_at,
			status: "active",
			reversal_entry_id: null,
			created_at: "2026-10-15T10:16:00Z",
		};
		const updated = recomputePlan({
			...existing,
			plan_version: existing.plan_version + 1,
			confirmed_pending: null,
			legs: [...existing.legs, bookedLeg],
		});
		planStore.set(planId, updated);
		return HttpResponse.json({ data: { plan: updated, booked_leg: bookedLeg } });
	}),

	http.post("/api/v1/portfolio/signal-plans/:planId/undo-last-leg", ({ params }) => {
		const planId = String(params["planId"]);
		const existing = planStore.get(planId);
		if (!existing) return HttpResponse.json({ detail: "plan not found" }, { status: 404 });
		if (existing.confirmed_pending) {
			return HttpResponse.json({ detail: "存在待登记确认腿时锁定撤销旧笔" }, { status: 409 });
		}
		const activeLegs = existing.legs.filter((leg) => leg.status === "active");
		const lastActive = activeLegs.at(-1);
		if (!lastActive) return HttpResponse.json({ detail: "no active leg to undo" }, { status: 409 });
		const reversalEntryId = `rev-${lastActive.manual_entry_id}`;
		const reversedLeg: SignalPlanFillLegResponse = {
			...lastActive,
			status: "reversed",
			reversal_entry_id: reversalEntryId,
		};
		const updated = recomputePlan({
			...existing,
			plan_version: existing.plan_version + 1,
			legs: existing.legs.map((leg) => (leg.leg_id === lastActive.leg_id ? reversedLeg : leg)),
		});
		planStore.set(planId, updated);
		return HttpResponse.json({
			data: {
				plan: updated,
				reversed_leg: reversedLeg,
				restored_draft: {
					shares: lastActive.shares,
					price: lastActive.price,
					executed_at: lastActive.executed_at,
					reversed_leg_id: lastActive.leg_id,
					reversal_entry_id: reversalEntryId,
				},
			},
		});
	}),

	http.post("/api/v1/portfolio/signal-plans/:planId/veto", ({ params }) => {
		const planId = String(params["planId"]);
		const existing = planStore.get(planId);
		if (!existing) return HttpResponse.json({ detail: "plan not found" }, { status: 404 });
		if (existing.confirmed_pending) {
			return HttpResponse.json({ detail: "已有待登记成交腿，禁止整笔否决" }, { status: 409 });
		}
		const updated = recomputePlan({ ...existing, status: "vetoed" });
		planStore.set(planId, updated);
		return HttpResponse.json({ data: updated });
	}),

	http.post("/api/v1/portfolio/signal-plans/:planId/unveto", ({ params }) => {
		const planId = String(params["planId"]);
		const existing = planStore.get(planId);
		if (!existing) return HttpResponse.json({ detail: "plan not found" }, { status: 404 });
		const updated = recomputePlan({ ...existing, status: "pending" });
		planStore.set(planId, updated);
		return HttpResponse.json({ data: updated });
	}),

	http.post("/api/v1/portfolio/signals/batch-simulate", async ({ request }) => {
		const body = (await request.json()) as BatchSimulateRequest;
		const startingCash = body.starting_cash ?? 80_885;
		const totalEquity = body.total_equity ?? 250_000;
		const maxIndustryWeight = body.max_industry_weight ?? 0.3;
		const budgetPct = body.single_risk_1r_budget_rate ?? 0.01;
		const items = body.items ?? [];

		const itemDelta = (side: "buy" | "sell", shares: number, price: number): number =>
			side === "sell" ? shares * price : -shares * price;

		let baselineConfirmedCash = startingCash;
		let fullBatchCash = startingCash;
		let buysFirst = startingCash;

		const remainingFor = (item: (typeof items)[number]) =>
			item.exclude_unconfirmed_remaining
				? 0
				: (item.proposed_shares ??
					(item.remaining_unconfirmed_shares ??
						Math.max(
							0,
							(item.planned_shares ?? 0) - (item.booked_shares ?? 0) - (item.confirmed_pending_shares ?? 0),
						)) - (item.expected_stopped_shares ?? 0));
		for (const item of items) {
			const side = item.side ?? "buy";
			const price = item.plan_price ?? 10;
			const confirmedShares = item.confirmed_pending_shares ?? 0;
			const confirmedPrice = item.confirmed_pending_price ?? price;
			const remainingShares = remainingFor(item);
			baselineConfirmedCash += itemDelta(side, confirmedShares, confirmedPrice);
			const change = itemDelta(side, confirmedShares, confirmedPrice) + itemDelta(side, remainingShares, price);
			fullBatchCash += change;
			if (side === "buy") buysFirst += change;
		}

		const leaveOneOut = items.map((item) => {
			const side = item.side ?? "buy";
			const price = item.plan_price ?? 10;
			const confirmedShares = item.confirmed_pending_shares ?? 0;
			const removableShares = remainingFor(item);
			const canRemove = removableShares > 0;
			const removedCashDelta = canRemove ? -itemDelta(side, removableShares, price) : 0;
			const cashAfter = fullBatchCash + removedCashDelta;
			return {
				plan_id: item.plan_id ?? null,
				instrument_id: item.instrument_id ?? 0,
				ticker: item.ticker ?? "",
				name: item.name ?? "",
				side,
				fixed_confirmed_shares: confirmedShares,
				fixed_cash_delta: itemDelta(side, confirmedShares, item.confirmed_pending_price ?? price),
				removable_shares: removableShares,
				can_remove: canRemove,
				cash_delta_if_removed: Number(removedCashDelta.toFixed(2)),
				cash_after_removing: Number(cashAfter.toFixed(2)),
				is_shortfall: cashAfter < 0,
				shortfall_amount: cashAfter < 0 ? Number(Math.abs(cashAfter).toFixed(2)) : 0,
			};
		});

		const singleRisks = items.map((item) => {
			const side = item.side ?? "buy";
			const shares = item.planned_shares ?? 0;
			const price = item.plan_price ?? 10;
			const stop = item.stop_price ?? null;
			const risk1rCny = stop !== null && price > stop ? shares * (price - stop) : null;
			const risk1rRate = risk1rCny !== null ? risk1rCny / totalEquity : null;
			const budgetCny = totalEquity * budgetPct;
			const excessCny = risk1rCny !== null ? Math.max(0, risk1rCny - budgetCny) : 0;
			const industry = item.industry ?? "未分类";
			const postWeight = Math.min(1, (shares * price) / totalEquity);
			return {
				plan_id: item.plan_id ?? null,
				instrument_id: item.instrument_id ?? 0,
				ticker: item.ticker ?? "",
				side,
				shares,
				price: String(price),
				stop_price: stop !== null ? String(stop) : null,
				risk_1r_cny: risk1rCny !== null ? risk1rCny.toFixed(2) : null,
				risk_1r_rate: risk1rRate !== null ? Number(risk1rRate.toFixed(6)) : null,
				risk_1r_budget_cny: budgetCny.toFixed(2),
				risk_1r_excess_cny: excessCny.toFixed(2),
				exceeds_1r_budget: risk1rCny !== null && risk1rCny > budgetCny,
				industry,
				industry_weight_after: Number(postWeight.toFixed(4)),
				industry_limit_weight: maxIndustryWeight,
				industry_excess_weight: Number(Math.max(0, postWeight - maxIndustryWeight).toFixed(4)),
				exceeds_industry_limit: postWeight > maxIndustryWeight,
			};
		});

		const focusItem = items.find((it) =>
			body.focus_plan_id ? it.plan_id === body.focus_plan_id : it.instrument_id === body.focus_instrument_id,
		);
		const hasBooked = body.starting_cash_includes_booked ?? (focusItem?.booked_shares ?? 0) > 0;
		const cashBasis: "includes_booked" | "pre_booking" = hasBooked ? "includes_booked" : "pre_booking";
		const sameOrigin = focusItem
			? (() => {
					const side = focusItem.side ?? "sell";
					const price = focusItem.confirmed_pending_price ?? focusItem.draft_leg_price ?? focusItem.plan_price ?? 60;
					const legShares =
						focusItem.confirmed_pending_shares && focusItem.confirmed_pending_shares > 0
							? focusItem.confirmed_pending_shares
							: focusItem.draft_leg_shares && focusItem.draft_leg_shares > 0
								? focusItem.draft_leg_shares
								: Math.min(300, focusItem.planned_shares ?? 300);
					const wholeShares = Math.max(
						legShares,
						(focusItem.planned_shares ?? 700) - (hasBooked ? (focusItem.booked_shares ?? 0) : 0),
					);
					const legDelta = itemDelta(side, legShares, price);
					const wholeDelta = itemDelta(side, wholeShares, price);
					return {
						plan_id: focusItem.plan_id ?? null,
						instrument_id: focusItem.instrument_id ?? 0,
						starting_cash: startingCash,
						cash_basis: cashBasis,
						mutually_exclusive: true as const,
						this_leg_scenario: {
							label: `本笔 ${legShares} 股`,
							shares: legShares,
							price,
							cash_delta: Number(legDelta.toFixed(2)),
							ending_cash: Number((startingCash + legDelta).toFixed(2)),
							industry_weight_after: 0.18,
						},
						whole_plan_scenario: {
							label: `整笔 ${wholeShares} 股（含本笔）`,
							shares: wholeShares,
							price,
							cash_delta: Number(wholeDelta.toFixed(2)),
							ending_cash: Number((startingCash + wholeDelta).toFixed(2)),
							industry_weight_after: 0.12,
						},
					};
				})()
			: null;

		const amounts = items.map((item) => {
			const gross = QuantDecimal.from(item.plan_price)
				.mul(item.proposed_shares ?? item.remaining_unconfirmed_shares ?? 0)
				.round(2);
			return { gross, fee: gross.mul(body.order_check?.fee_rate ?? 0).round(2) };
		});
		const need = items
			.reduce(
				(sum, item, i) => (item.side === "buy" ? sum.add(amounts[i]!.gross).add(amounts[i]!.fee) : sum),
				QuantDecimal.ZERO,
			)
			.toNumber();
		const response: BatchSimulateResponse = {
			order_check: body.order_check
				? {
						...body.order_check,
						fee_rate: String(body.order_check.fee_rate),
						required_cash: String(need),
						pending_buy_reserve: "0",
						shortfall: String(Math.max(0, need - startingCash)),
						reasons: need > startingCash ? ["可用现金不足"] : [],
						rows: items.map((item, index) => ({
							instrument_id: item.instrument_id ?? 0,
							plan_id: item.plan_id ?? null,
							ticker: item.ticker ?? "",
							name: item.name ?? "",
							side: item.side ?? "buy",
							quantity: item.proposed_shares ?? item.remaining_unconfirmed_shares ?? 0,
							price: String(item.plan_price ?? 0),
							price_increment: String(resolveBoardLotRules(item.ticker).priceIncrement),
							estimated_fee: amounts[index]!.fee.toFixed(2),
						})),
					}
				: null,
			account_id: body.account_id ?? null,
			ledger_hash: body.expected_ledger_hash ?? null,
			phase: body.phase,
			as_of_date: body.as_of_date ?? null,
			lake_generation_id: body.lake_generation_id ?? 10,
			starting_cash: startingCash,
			cash_basis: cashBasis,
			baseline_confirmed_cash: Number(baselineConfirmedCash.toFixed(2)),
			buys_first_cash: Number(buysFirst.toFixed(2)),
			full_batch_cash: Number(fullBatchCash.toFixed(2)),
			full_batch_is_shortfall: fullBatchCash < 0,
			full_batch_shortfall_amount: fullBatchCash < 0 ? Number(Math.abs(fullBatchCash).toFixed(2)) : 0,
			leave_one_out_cash_options: leaveOneOut,
			single_position_risks: singleRisks,
			industry_exposures: [
				{
					industry: items[0]?.industry ?? "食品饮料",
					pre_batch_value: 50_000,
					baseline_confirmed_value: 50_000,
					post_batch_value: 62_000,
					pre_batch_weight: 0.2,
					baseline_confirmed_weight: 0.2,
					post_batch_weight: 0.248,
					limit_weight: maxIndustryWeight,
					excess_weight: 0,
					exceeds_limit: false,
				},
			],
			conflict_count: singleRisks.filter((r) => r.exceeds_1r_budget || r.exceeds_industry_limit).length,
			same_origin_comparison: sameOrigin,
			is_valuation_complete: true,
			var_status: "uncomputed",
			stress_status: "uncomputed",
			var_value: null,
			stress_value: null,
		};
		return HttpResponse.json({ data: response });
	}),

	http.post("/api/v1/portfolio/signals/veto/preview", async ({ request }) => {
		const body = (await request.json()) as VetoPreviewRequest;
		const startingCash = body.starting_cash ?? 80_885;
		const target = body.target;
		const side = target.side ?? "buy";
		const price = target.plan_price ?? 100;
		const shares = target.remaining_unconfirmed_shares ?? target.planned_shares ?? 100;
		const confirmedShares = target.confirmed_pending_shares ?? 0;
		const standaloneDelta = side === "buy" ? shares * price : -shares * price;
		const canVeto = confirmedShares === 0;
		const batchCashDelta = body.mode === "in_batch" ? standaloneDelta : 0;

		const response: VetoPreviewResponse = {
			mode: body.mode,
			plan_id: target.plan_id ?? null,
			instrument_id: target.instrument_id ?? 0,
			can_veto: canVeto,
			block_reason: canVeto ? null : "已确认成交腿存在，禁止整笔否决",
			batch_cash_before: body.mode === "single_view" ? null : startingCash,
			batch_cash_after: body.mode === "single_view" ? null : Number((startingCash + batchCashDelta).toFixed(2)),
			batch_cash_delta: Number(batchCashDelta.toFixed(2)),
			standalone_cash_before: startingCash,
			standalone_cash_after: Number((startingCash + standaloneDelta).toFixed(2)),
			standalone_cash_delta: Number(standaloneDelta.toFixed(2)),
			industry: target.industry ?? "电子",
			industry_weight_before: 0.26,
			industry_weight_after: body.mode === "not_in_batch" ? 0.26 : 0.18,
			industry_weight_delta: body.mode === "not_in_batch" ? 0 : -0.08,
			standalone_industry_weight_delta: -0.08,
			conflict_count_before: 1,
			conflict_count_after: body.mode === "not_in_batch" ? 1 : 0,
			conflict_count_delta: body.mode === "not_in_batch" ? 0 : -1,
			var_status: "uncomputed",
			stress_status: "uncomputed",
		};
		return HttpResponse.json({ data: response });
	}),

	http.get("/api/v1/portfolio/order-draft-batches", () => {
		return HttpResponse.json({ data: { batches: [...draftBatchStore.values()] } });
	}),

	http.post("/api/v1/portfolio/order-draft-batches", async ({ request }) => {
		const body = (await request.json()) as SaveOrderDraftBatchRequest;
		const batchId = body.batch_id ?? `batch-${seqCounter++}`;
		const saved: OrderDraftBatchResponse = {
			batch_id: batchId,
			account_id: body.account_id,
			signal_date: body.signal_date,
			items: (body.items ?? []).map((it) => ({
				...it,
				...(it.plan_price != null ? { plan_price: String(it.plan_price) } : {}),
				...(it.stop_price != null ? { stop_price: String(it.stop_price) } : {}),
				...(it.confirmed_pending_price != null ? { confirmed_pending_price: String(it.confirmed_pending_price) } : {}),
				...(it.draft_leg_price != null ? { draft_leg_price: String(it.draft_leg_price) } : {}),
			})) as OrderDraftBatchResponse["items"],
			cash_summary: (body.cash_summary ?? {}) as OrderDraftBatchResponse["cash_summary"],
			created_at: "2026-10-15T10:20:00Z",
			updated_at: "2026-10-15T10:20:00Z",
		};
		draftBatchStore.set(batchId, saved);
		return HttpResponse.json({ data: saved }, { status: 201 });
	}),
];

export const n3abMarketsHandlers: RequestHandler[] = [
	http.get("/api/v1/markets/calendar", ({ request }) => {
		const url = new URL(request.url);
		const startDate = url.searchParams.get("start_date") ?? "2026-10-01";
		const endDate = url.searchParams.get("end_date") ?? "2026-10-31";
		const asOfDate = url.searchParams.get("as_of_date") ?? "2026-10-15";
		const phase = url.searchParams.get("phase") === "PRE_OPEN" ? "PRE_OPEN" : "POST_CLOSE";
		const categoryFilter = url.searchParams.get("category");
		const holdingsOnly = url.searchParams.get("holdings_only") === "true";

		const plan600519 = [...planStore.values()].find((p) => p.instrument_id === 1000001);
		const is600519FullyExited = plan600519?.side === "sell" && plan600519.progress.status === "fully_booked";

		const baseEvents: CalendarEventItemResponse[] = [
			{
				event_id: "macro-fomc-2026-10-28",
				source: "macro_calendar",
				category: "fomc",
				event_date: "2026-10-28",
				days_remaining: 13,
				title: "美联储 FOMC 利率决议",
				summary: "市场预期维持利率不变，关注点阵图与缩表节奏",
				importance: "high",
				country: "US",
				has_full_summary: false,
				disclosure_status: "disclosure",
				holding_alert_active: false,
				holding_alert_status: "none",
				current_shares: 0,
				editable: false,
				notes: "",
			},
			{
				event_id: "div-1000001-2026-10-20",
				source: "lake_corporate",
				category: "dividend",
				event_date: "2026-10-20",
				days_remaining: 5,
				title: "贵州茅台 现金分红除权除息",
				summary: "每股派发现金红利 ¥23.88",
				importance: "high",
				instrument_id: 1000001,
				ticker: "600519.SH",
				instrument_name: "贵州茅台",
				cash_div_per_share: 23.88,
				current_shares: is600519FullyExited ? 0 : 700,
				estimated_dividend_payout: is600519FullyExited ? 0 : 16716,
				has_full_summary: false,
				disclosure_status: "disclosure",
				holding_alert_active: !is600519FullyExited,
				holding_alert_status: is600519FullyExited ? "exited" : plan600519 ? "exiting" : "holding",
				plan_progress: plan600519
					? {
							plan_id: plan600519.plan_id,
							side: plan600519.side,
							planned_shares: plan600519.progress.planned_shares,
							booked_shares: plan600519.progress.booked_shares,
							confirmed_pending_shares: plan600519.progress.confirmed_pending_shares,
							remaining_shares: plan600519.progress.remaining_shares,
							status: plan600519.progress.status,
							progress_label: plan600519.progress.progress_label,
						}
					: {
							plan_id: "plan-exit-default",
							side: "sell",
							planned_shares: 700,
							booked_shares: 400,
							confirmed_pending_shares: 0,
							remaining_shares: 300,
							status: "partially_booked",
							progress_label: "已登记 400 / 700 股 · 余 300 股",
						},
				editable: false,
				notes: "",
			},
			{
				event_id: "unlock-1000002-2026-10-24",
				source: "lake_corporate",
				category: "share_unlock",
				event_date: "2026-10-24",
				days_remaining: 9,
				title: "宁德时代 限售股解禁",
				summary: "首发战略配售解禁，占流通股 2.4%",
				importance: "medium",
				instrument_id: 1000002,
				ticker: "300750.SZ",
				instrument_name: "宁德时代",
				float_ratio: 0.024,
				float_share: 12_000_000,
				estimated_unlock_value_cny: 2_580_000_000,
				current_shares: 0,
				has_full_summary: false,
				disclosure_status: "disclosure",
				holding_alert_active: false,
				holding_alert_status: "exited",
				editable: false,
				notes: "",
			},
			{
				event_id: "earnings-1000003-2026-10-26",
				source: "lake_corporate",
				category: "earnings",
				event_date: "2026-10-26",
				days_remaining: 11,
				title: "比亚迪 三季报业绩预告窗",
				summary: "预计三季度归母净利润同比 +18% ~ +25%",
				importance: "medium",
				instrument_id: 1000003,
				ticker: "002594.SZ",
				instrument_name: "比亚迪",
				current_shares: 200,
				has_full_summary: false,
				disclosure_status: "disclosure",
				holding_alert_active: true,
				holding_alert_status: "holding",
				editable: false,
				notes: "",
			},
		];

		const customEvents: CalendarEventItemResponse[] = [...customCalendarStore.values()].map((ev) => ({
			event_id: ev.event_id,
			source: "custom",
			category: ev.category,
			event_date: ev.event_date,
			days_remaining: 7,
			title: ev.title,
			summary: ev.notes || "个人备忘事件",
			importance: "medium",
			instrument_id: ev.instrument_id,
			ticker: ev.instrument_id ? (MOCK_INSTRUMENT_META[ev.instrument_id]?.ticker ?? null) : null,
			instrument_name: ev.instrument_id ? (MOCK_INSTRUMENT_META[ev.instrument_id]?.name ?? null) : null,
			has_full_summary: false,
			disclosure_status: "disclosure",
			holding_alert_active: false,
			holding_alert_status: "none",
			current_shares: 0,
			editable: true,
			notes: ev.notes,
		}));

		// Same aliases as the backend: "macro" is every macro source row, "personal" every custom row.
		const matchesCategory = (ev: CalendarEventItemResponse): boolean => {
			if (!categoryFilter) return true;
			if (categoryFilter === "macro") return ev.source === "macro_calendar";
			if (categoryFilter === "personal") return ev.source === "custom";
			if (categoryFilter === "unlock") return ev.category === "share_unlock";
			return ev.category === categoryFilter;
		};
		const allEvents = [...baseEvents, ...customEvents].filter((ev) => {
			if (!matchesCategory(ev)) return false;
			if (holdingsOnly && !ev.holding_alert_active && ev.holding_alert_status !== "exited") return false;
			return true;
		});

		const response: MarketsCalendarResponse = {
			start_date: startDate,
			end_date: endDate,
			clock: { as_of_date: asOfDate, phase },
			events: allEvents,
			lake_generation_id: 10,
			unavailable_sources: [],
			active_holding_alert_count: allEvents.filter((ev) => ev.holding_alert_active).length,
			exited_holding_event_count: allEvents.filter((ev) => ev.holding_alert_status === "exited").length,
		};
		return HttpResponse.json({ data: response });
	}),

	http.post("/api/v1/markets/calendar/events", async ({ request }) => {
		const body = (await request.json()) as CreateCalendarCustomEventRequest;
		const eventId = body.event_id ?? `cal-custom-${seqCounter++}`;
		const saved: CalendarCustomEventResponse = {
			event_id: eventId,
			event_date: body.event_date,
			title: body.title,
			category: body.category ?? "personal",
			instrument_id: body.instrument_id ?? null,
			notes: body.notes ?? "",
			created_at: "2026-10-15T10:00:00Z",
			updated_at: "2026-10-15T10:00:00Z",
		};
		customCalendarStore.set(eventId, saved);
		return HttpResponse.json({ data: saved }, { status: 201 });
	}),

	http.put("/api/v1/markets/calendar/events/:eventId", async ({ params, request }) => {
		const eventId = String(params["eventId"]);
		const existing = customCalendarStore.get(eventId);
		if (!existing) return HttpResponse.json({ detail: "event not found" }, { status: 404 });
		const body = (await request.json()) as UpdateCalendarCustomEventRequest;
		const saved: CalendarCustomEventResponse = {
			...existing,
			event_date: body.event_date ?? existing.event_date,
			title: body.title ?? existing.title,
			category: body.category ?? existing.category,
			instrument_id: body.clear_instrument_id ? null : (body.instrument_id ?? existing.instrument_id),
			notes: body.notes ?? existing.notes,
			updated_at: "2026-10-15T10:05:00Z",
		};
		customCalendarStore.set(eventId, saved);
		return HttpResponse.json({ data: saved });
	}),

	http.delete("/api/v1/markets/calendar/events/:eventId", ({ params }) => {
		const eventId = String(params["eventId"]);
		customCalendarStore.delete(eventId);
		return HttpResponse.json({ data: { deleted_id: eventId, deleted: true } });
	}),

	http.get("/api/v1/markets/watchlist/items", () => {
		const items = [...watchlistStore.values()]
			.map((item) => buildWatchlistItem(item.instrument_id, {}, item))
			.sort((a, b) => a.sort_order - b.sort_order);
		return HttpResponse.json({ data: { items } });
	}),

	http.put("/api/v1/markets/watchlist/items", async ({ request }) => {
		const body = (await request.json()) as BatchUpsertWatchlistRequest;
		for (const raw of body.items ?? []) {
			const saved = buildWatchlistItem(raw.instrument_id, raw, watchlistStore.get(raw.instrument_id));
			watchlistStore.set(raw.instrument_id, saved);
		}
		const items = [...watchlistStore.values()].sort((a, b) => a.sort_order - b.sort_order);
		return HttpResponse.json({ data: { items } });
	}),

	http.put("/api/v1/markets/watchlist/items/:instrumentId", async ({ params, request }) => {
		const instrumentId = Number(params["instrumentId"]);
		const body = (await request.json()) as UpsertWatchlistItemRequest;
		const saved = buildWatchlistItem(instrumentId, body, watchlistStore.get(instrumentId));
		watchlistStore.set(instrumentId, saved);
		return HttpResponse.json({ data: saved });
	}),

	http.delete("/api/v1/markets/watchlist/items/:instrumentId", ({ params }) => {
		const instrumentId = Number(params["instrumentId"]);
		watchlistStore.delete(instrumentId);
		return HttpResponse.json({ data: { deleted_id: String(instrumentId), deleted: true } });
	}),
];

export const n3abInstrumentsHandlers: RequestHandler[] = [
	http.get("/api/v1/instruments/:instrumentId/dual-context", ({ params, request }) => {
		const instrumentId = Number(params["instrumentId"]);
		const url = new URL(request.url);
		const asOfDate = url.searchParams.get("as_of_date") ?? "2026-10-15";
		const phase = url.searchParams.get("phase") === "PRE_OPEN" ? "PRE_OPEN" : "POST_CLOSE";
		const meta = MOCK_INSTRUMENT_META[instrumentId] ?? {
			ticker: `${instrumentId}`,
			name: `标的 ${instrumentId}`,
			asset_class: "stock",
		};
		const plan = [...planStore.values()].find((p) => p.instrument_id === instrumentId);
		const hasBoth = instrumentId === 1000001 || Boolean(plan);

		const response: InstrumentDualContextResponse = {
			instrument_id: instrumentId,
			ticker: meta.ticker,
			name: meta.name,
			asset_class: meta.asset_class,
			is_suspended: false,
			clock: { as_of_date: asOfDate, phase },
			is_trading_day: true,
			next_trading_date: asOfDate === "2026-12-15" ? "2026-12-16" : null,
			has_both_objects: hasBoth,
			candidate_object: {
				screening_phase: phase,
				source: "screener",
				screener_id: "screener-momentum-clean",
				screener_name: "动量与排雷精选",
				rank: 6,
				prev_rank: 18,
				stay_days: 1,
				score: 0.91,
				entry_rank_threshold: 10,
				exit_rank_threshold: 30,
				planned_entry: 1745,
				planned_stop: 1680,
				planned_target: 1890,
				thesis: "跨入 K₁ #10 放量突破",
				invalidation_condition: "收盘跌破 1680",
				latest_observation_id: null,
				temporal_context: {
					observation_date: asOfDate,
					basis_close_date: asOfDate,
					earliest_executable_date: asOfDate === "2026-12-15" ? "2026-12-16" : "2026-10-16",
				},
			},
			today_plan_object: hasBoth
				? {
						source: plan ? "signal_execution_plan" : "eod_signal",
						plan_id: plan?.plan_id ?? `plan-today-${instrumentId}`,
						account_id: plan?.account_id ?? "manual-a",
						signal_date: plan?.signal_date ?? asOfDate,
						basis_close_date: plan?.basis_close_date ?? "2026-10-14",
						earliest_executable_date: plan?.earliest_executable_date ?? asOfDate,
						side: plan?.side ?? "sell",
						planned_shares: plan?.planned_shares ?? 700,
						plan_price: plan?.plan_price ?? "1750.00",
						stop_price: plan?.stop_price ?? "1690.00",
						target_price: plan?.target_price ?? "1860.00",
						risk_1r: plan?.risk_1r ?? "4200.00",
						status: plan?.status ?? "partially_booked",
						progress: plan
							? {
									plan_id: plan.plan_id,
									account_id: plan.account_id,
									side: plan.side,
									planned_shares: plan.progress.planned_shares,
									booked_shares: plan.progress.booked_shares,
									confirmed_pending_shares: plan.progress.confirmed_pending_shares,
									remaining_shares: plan.progress.remaining_shares,
									active_leg_count: plan.progress.active_leg_count,
									status: plan.progress.status,
									progress_label: plan.progress.progress_label,
									has_confirmed_pending: plan.confirmed_pending !== null,
								}
							: {
									plan_id: `plan-today-${instrumentId}`,
									account_id: "manual-a",
									side: "sell",
									planned_shares: 700,
									booked_shares: 400,
									confirmed_pending_shares: 0,
									remaining_shares: 300,
									active_leg_count: 1,
									status: "partially_booked",
									progress_label: "已登记 400 / 700 股 · 余 300 股",
									has_confirmed_pending: false,
								},
					}
				: null,
		};
		return HttpResponse.json({ data: response });
	}),

	http.get("/api/v1/markets/observations", ({ request }) => {
		const url = new URL(request.url);
		const instrumentId = url.searchParams.get("instrument_id");
		const observations = [...observationStore.values()].filter(
			(obs) => !instrumentId || obs.instrument_id === Number(instrumentId),
		);
		return HttpResponse.json({ data: { observations } });
	}),

	http.post("/api/v1/markets/observations", async ({ request }) => {
		const body = (await request.json()) as CreateObservationRequest;
		const observationId = body.observation_id ?? `obs-${seqCounter++}`;
		const saved: InstrumentObservationResponse = {
			observation_id: observationId,
			instrument_id: body.instrument_id,
			observation_ts: "2026-10-15T14:30:00Z",
			basis_close_date: body.basis_close_date,
			earliest_executable_date: body.earliest_executable_date,
			source_view: body.source_view ?? "chart",
			thesis: body.thesis ?? "",
			invalidation_condition: body.invalidation_condition ?? "",
		};
		observationStore.set(observationId, saved);
		return HttpResponse.json({ data: saved }, { status: 201 });
	}),

	http.delete("/api/v1/markets/observations/:observationId", ({ params }) => {
		const observationId = String(params["observationId"]);
		observationStore.delete(observationId);
		return HttpResponse.json({ data: { deleted_id: observationId, deleted: true } });
	}),
];
