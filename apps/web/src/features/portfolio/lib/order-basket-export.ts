/**
 * Semi-automated order basket exporters for Chinese retail/quant execution terminals.
 * Strictly read-only file/clipboard generation (never connects to or submits broker orders).
 */

export type OrderBasketFormat = "qmt" | "ptrade" | "ths" | "eastmoney";

export interface OrderBasketRowInput {
	readonly tsCode: string;
	readonly name: string;
	readonly side: "buy" | "sell";
	readonly quantity: number;
	readonly price: number;
	readonly strategyName?: string | undefined;
}

export const ORDER_BASKET_FORMAT_OPTIONS: readonly {
	readonly id: OrderBasketFormat;
	readonly label: string;
	readonly fileSuffix: string;
}[] = [
	{ id: "qmt", label: "QMT (迅投篮子)", fileSuffix: "qmt" },
	{ id: "ptrade", label: "PTrade (恒生篮子)", fileSuffix: "ptrade" },
	{ id: "ths", label: "同花顺 (THS 篮子)", fileSuffix: "ths" },
	{ id: "eastmoney", label: "东方财富 (EastMoney)", fileSuffix: "eastmoney" },
];

function csvCell(value: string | number): string {
	const raw = String(value);
	if (raw.includes(",") || raw.includes('"') || raw.includes("\n")) {
		return `"${raw.replaceAll('"', '""')}"`;
	}
	return raw;
}

function bareCode6(tsCode: string): string {
	const head = tsCode.trim().split(".")[0] ?? tsCode.trim();
	return head.replace(/[^0-9A-Za-z]/g, "");
}

function formatPrice(price: number): string {
	return Number.isFinite(price) && price > 0 ? price.toFixed(2) : "0.00";
}

function formatQty(quantity: number): number {
	return Math.max(0, Math.round(quantity));
}

/**
 * Format actionable order rows into the exact CSV schema expected by QMT / PTrade / THS / EastMoney.
 * Prepends UTF-8 BOM (`\uFEFF`) so Windows Chinese Excel & broker terminals decode CJK cleanly.
 */
export function formatOrderBasketCsv(
	format: OrderBasketFormat,
	rows: readonly OrderBasketRowInput[],
	options?: { readonly includeBom?: boolean },
): string {
	const includeBom = options?.includeBom ?? true;
	const lines: string[] = [];

	if (format === "qmt") {
		lines.push("证券代码,买卖方向,委托数量,委托价格,价格类型,策略备注");
		for (const row of rows) {
			lines.push(
				[
					csvCell(row.tsCode.trim().toUpperCase()),
					row.side === "sell" ? "卖出" : "买入",
					formatQty(row.quantity),
					formatPrice(row.price),
					"限价",
					csvCell(row.strategyName ?? "Ditto"),
				].join(","),
			);
		}
	} else if (format === "ptrade") {
		lines.push("代码,方向,数量,价格,策略名称");
		for (const row of rows) {
			lines.push(
				[
					csvCell(row.tsCode.trim().toUpperCase()),
					row.side === "sell" ? "2" : "1",
					formatQty(row.quantity),
					formatPrice(row.price),
					csvCell(row.strategyName ?? "Ditto"),
				].join(","),
			);
		}
	} else if (format === "ths") {
		lines.push("证券代码,证券名称,方向,数量,价格");
		for (const row of rows) {
			lines.push(
				[
					csvCell(bareCode6(row.tsCode)),
					csvCell(row.name),
					row.side === "sell" ? "卖出" : "买入",
					formatQty(row.quantity),
					formatPrice(row.price),
				].join(","),
			);
		}
	} else {
		lines.push("股票代码,股票名称,买卖方向,委托数量,委托价格");
		for (const row of rows) {
			lines.push(
				[
					csvCell(bareCode6(row.tsCode)),
					csvCell(row.name),
					row.side === "sell" ? "卖出" : "买入",
					formatQty(row.quantity),
					formatPrice(row.price),
				].join(","),
			);
		}
	}

	const body = lines.join("\n");
	return includeBom ? `\uFEFF${body}` : body;
}
