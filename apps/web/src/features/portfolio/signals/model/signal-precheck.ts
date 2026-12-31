import type { SignalQueueRow } from "@/entities/account";
import type { PreOpenCheckItemResponse, PreOpenCheckRequest, PreOpenCheckResponse } from "../../api/signals";

// The API evaluates requests in order and may omit an unknown instrument.
// Never attach a shifted or partial response to a different strategy's order.
export function matchPreOpenChecks(
	rows: readonly SignalQueueRow[],
	request: PreOpenCheckRequest,
	response: PreOpenCheckResponse,
) {
	const received = response.items ?? [];
	const matched = new Map<string, PreOpenCheckItemResponse>();
	if (request.as_of_date !== response.as_of_date || (request.account_id ?? null) !== (response.account_id ?? null))
		throw new Error("预检账户或日期不符，请重新核对。");
	if (response.short_circuited && received.length === 0) return matched;
	if (received.length !== rows.length) throw new Error("预检明细不完整，请重新核对。");
	for (const [i, row] of rows.entries()) {
		const sent = request.items[i];
		const result = received[i];
		if (
			!sent ||
			!result ||
			matched.has(row.signal_id) ||
			sent.instrument_id !== row.instrument_id ||
			result.instrument_id !== sent.instrument_id ||
			result.side !== sent.side ||
			(result.planned_order_cny ?? null) !== (sent.planned_order_cny ?? null)
		)
			throw new Error("预检明细与原信号、方向或下单金额不符，请重新核对。");
		matched.set(row.signal_id, result);
	}
	return matched;
}

// A halt covers all strategies. A price limit only blocks one side.
// Keep an observed restriction until that side is rechecked in this live session.
export type OrderRestrictions = Readonly<Record<"buy" | "sell", ReadonlySet<number>>>;

export function updateOrderRestrictions(
	previous: OrderRestrictions,
	checks: ReadonlyMap<string, PreOpenCheckItemResponse>,
	response: PreOpenCheckResponse,
): OrderRestrictions {
	const blocked = { buy: new Set(previous.buy), sell: new Set(previous.sell) };
	// The suspension list can fail even when prices are present. Apply all blocks last
	// so a conflicting row in the same response cannot override a halt.
	if (
		response.freshness_semantics === "intraday_live_ephemeral" &&
		!response.degraded_reason &&
		!response.short_circuited
	) {
		for (const item of checks.values()) {
			if ((item.last_price ?? 0) > 0 || (item.open_price ?? 0) > 0) blocked[item.side].delete(item.instrument_id);
		}
	}
	for (const item of checks.values()) {
		if (item.is_suspended || item.is_limit_up_blocked) blocked.buy.add(item.instrument_id);
		if (item.is_suspended || item.is_limit_down_blocked) blocked.sell.add(item.instrument_id);
		if (item.verdict === "halted_or_limit_blocked") blocked[item.side].add(item.instrument_id);
	}
	return blocked;
}
