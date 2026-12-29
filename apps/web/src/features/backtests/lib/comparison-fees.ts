// 总览按分展示。逐笔明细保留到元后六位，差额由未舍入的两侧计算。
const cents = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const fee = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 6 });

export function comparisonFee(value: number, precision: "cents" | "detail" = "detail"): string {
	return (precision === "cents" ? cents : fee).format(value);
}

export function billedFeeDifference(variant: number, baseline: number): number {
	const difference = variant - baseline;
	return Math.abs(difference) <= Number.EPSILON * Math.max(Math.abs(variant), Math.abs(baseline)) ? 0 : difference;
}

export function comparisonFeeDelta(value: number, unit: "¥" | "元", precision: "cents" | "detail" = "detail"): string {
	const magnitude = Math.abs(value);
	if (magnitude > 0 && magnitude < 0.01 - Number.EPSILON) {
		return `${value > 0 ? "增加" : "减少"}不足 0.01 元`;
	}
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	const amount = comparisonFee(magnitude, precision);
	return sign + (unit === "¥" ? `¥${amount}` : `${amount} 元`);
}
