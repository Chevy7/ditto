const SIDE: Record<string, { readonly label: string; readonly variant: "trade" | "risk" }> = {
	buy: { label: "买入", variant: "trade" },
	long: { label: "做多", variant: "trade" },
	sell: { label: "卖出", variant: "risk" },
	short: { label: "做空", variant: "risk" },
};

export function sideOf(direction: string): { readonly label: string; readonly variant: "trade" | "risk" | "default" } {
	const key = direction.toLowerCase();
	return (Object.hasOwn(SIDE, key) ? SIDE[key] : undefined) ?? { label: direction, variant: "default" };
}
