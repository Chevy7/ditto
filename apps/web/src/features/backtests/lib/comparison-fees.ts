// 总览按分展示。逐笔明细保留到元后六位，差额由未舍入的两侧计算。
const cents = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const fee = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 6 });

export function comparisonFee(value: number, precision: "cents" | "detail" = "detail"): string {
	return (precision === "cents" ? cents : fee).format(value);
}

export function billedFeeDifference(variant: number, baseline: number): number {
	const difference = variant - baseline;
	// 相减误差取决于两侧金额。只校正零和一分边界，不先把真实的分内差额舍入到分。
	// 两侧分别累计逐笔、逐股，再相减。覆盖各阶段的浮点误差，上限为最小明细单位的一半。
	const tolerance = Math.min(0.0000005, 4 * Number.EPSILON * Math.max(Math.abs(variant), Math.abs(baseline)));
	if (Math.abs(difference) <= tolerance) return 0;
	if (Math.abs(Math.abs(difference) - 0.01) <= tolerance) return Math.sign(difference) * 0.01;
	return difference;
}

export function comparisonFeeDelta(value: number, unit: "¥" | "元", precision: "cents" | "detail" = "detail"): string {
	const magnitude = Math.abs(value);
	if (magnitude > 0 && magnitude < 0.01) {
		return `${value > 0 ? "增加" : "减少"}不足 0.01 元`;
	}
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	const amount = comparisonFee(magnitude, precision);
	return sign + (unit === "¥" ? `¥${amount}` : `${amount} 元`);
}
