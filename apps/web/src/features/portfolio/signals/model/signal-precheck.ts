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
