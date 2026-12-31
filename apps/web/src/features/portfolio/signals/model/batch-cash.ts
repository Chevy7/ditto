import type { BatchSignalItemRequest, BatchSimulateResponse } from "@/entities/account";

export interface BatchLine {
	readonly signalId: string;
	readonly strategy: string;
	readonly availableShares: number;
}

export function batchCashView({
	accountName,
	simulation,
	batchItems,
	batchLines,
}: {
	readonly accountName: string;
	readonly simulation: BatchSimulateResponse | null;
	readonly batchItems: readonly BatchSignalItemRequest[];
	readonly batchLines: readonly BatchLine[];
}) {
	const sales = simulation?.leave_one_out_cash_options.filter((o) => o.side === "sell") ?? [];
	const main = sales.length === 1 ? sales[0] : undefined;
	const included =
		simulation?.leave_one_out_cash_options.filter((o) => o.fixed_confirmed_shares > 0 || o.removable_shares > 0) ?? [];
	const buys = included.filter((o) => o.side === "buy").length;
	const removed = batchLines.flatMap((line, i) => {
		const item = batchItems[i];
		return item?.exclude_unconfirmed_remaining ? [{ line, item }] : [];
	});
	const comparison = simulation?.same_origin_comparison;
	const options = simulation?.leave_one_out_cash_options ?? [];
	const counts = new Map<number, number>();
	for (const opt of options) counts.set(opt.instrument_id, (counts.get(opt.instrument_id) ?? 0) + 1);
	const focus = options.find((o) =>
		comparison?.plan_id ? o.plan_id === comparison.plan_id : o.instrument_id === comparison?.instrument_id,
	);
	const focusRows = () => {
		if (!comparison || !focus) return [];
		const leg = comparison.this_leg_scenario;
		const whole = comparison.whole_plan_scenario;
		const name = `${focus.name || focus.ticker}${(counts.get(focus.instrument_id) ?? 0) > 1 ? ` · ${batchLines[options.indexOf(focus)]?.strategy}` : ""} · ${focus.side === "sell" ? "卖出" : "买入"}`;
		return [
			...(leg.shares !== whole.shares
				? [{ id: "focus-leg", label: `${name} · 仅本笔 ${leg.shares} 股`, cashAfter: leg.ending_cash }]
				: []),
			{
				id: "focus-whole",
				label: `${name} · ${whole.shares > 0 ? `仅此计划 ${whole.shares} 股` : "本次不再执行 · 0 股"}`,
				cashAfter: whole.ending_cash,
			},
		];
	};
	const cashOrigin = [
		simulation?.account_id ? accountName : "假设资金",
		simulation?.as_of_date ? `${simulation.as_of_date} ${simulation.phase === "PRE_OPEN" ? "盘前" : "盘后"}` : null,
		simulation?.account_id ? "账本可用" : "试算起点",
	]
		.filter(Boolean)
		.join(" · ");
	const executionScope = removed.length ? "按当前范围执行后" : "全选执行后";
	const after = main?.can_remove ? main.cash_after_removing : simulation?.full_batch_cash;
	const scope = batchItems.map((item, index) => {
		const option = options[index];
		const line = batchLines[index];
		const name = `${item.name || item.ticker}${item.side === "sell" ? "卖出" : "买入"}`;
		// The server returns one option per request in order. Don't pair a
		// receipt with another plan's price, even for the same instrument.
		if (
			!option ||
			option.instrument_id !== item.instrument_id ||
			option.side !== item.side ||
			option.plan_id !== (item.plan_id ?? null)
		)
			return { name, legs: [] };
		const legs = [];
		if (option.fixed_confirmed_shares > 0)
			legs.push({
				label: "待登记",
				shares: option.fixed_confirmed_shares,
				price: item.confirmed_pending_price,
				amount: Math.abs(option.fixed_cash_delta),
			});
		if (option.removable_shares > 0)
			legs.push({
				label: "试算",
				shares: option.removable_shares,
				price: item.plan_price,
				amount: Math.abs(option.cash_delta_if_removed),
			});
		const repeated = (counts.get(option.instrument_id) ?? 0) > 1;
		const identity = repeated && line ? `${name} · ${line.strategy}` : name;
		return { name: legs.length ? identity : `${identity} · 不计入`, legs };
	});

	// The preview may still include a fixed, confirmed but unbooked sale.
	const proceedsLabel = (cash: number | undefined) =>
		simulation && cash != null && sales.length > 0
			? cash > simulation.buys_first_cash
				? "含假设卖款"
				: "不含假设卖款"
			: "";
	const rows = options.map((opt, index) => {
		const line = batchLines[index];
		const item = batchItems[index];
		const name = opt.name || opt.ticker || opt.instrument_id;
		const version = item?.expected_plan_version ? ` v${item.expected_plan_version}` : "";
		const strategy = (counts.get(opt.instrument_id) ?? 0) > 1 ? ` · ${line?.strategy}` : "";
		const booked = item?.booked_shares ? ` · 已登记 ${item.booked_shares} 股` : "";
		return {
			id: line?.signalId ?? String(index),
			label: `${name}${version} · ${opt.side === "sell" ? "卖出" : "买入"}${strategy}${booked}`,
			cashAfter: opt.cash_after_removing,
			canRemove: opt.can_remove,
			fixedConfirmedShares: opt.fixed_confirmed_shares,
			removableShares: opt.removable_shares,
			signalId: line?.signalId,
		};
	});
	return {
		main,
		buys,
		hasSales: sales.length > 0,
		removed,
		focusRows: focusRows(),
		cashOrigin,
		executionScope,
		includedCount: included.length,
		after,
		scope,
		rows,
		currentProceeds: proceedsLabel(simulation?.full_batch_cash),
		previewProceeds: proceedsLabel(after),
	};
}
