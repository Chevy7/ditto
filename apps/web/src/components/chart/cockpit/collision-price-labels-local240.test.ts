import { describe, expect, it } from "vitest";
import { mergeEqualPriceLabels, resolveCollisionPriceLabels } from "./collision-price-labels-overlay";

describe("mergeEqualPriceLabels (local-240 R03)", () => {
	it("merges duplicate same-price/rawY specs into a single combined badge with one pointer", () => {
		const merged = mergeEqualPriceLabels([
			{
				id: "plan",
				label: "计划卖出",
				price: 94.8,
				valueText: "94.80",
				color: "#2a5478",
				priority: 1,
				solid: true,
				rawY: 120.5,
			},
			{ id: "trial", label: "试算卖出", price: 94.8, valueText: "94.80", color: "#b56a00", priority: 2, rawY: 120.5 },
			{ id: "stop", label: "结构止损", price: 87.4, valueText: "87.40", color: "#b93226", priority: 0, rawY: 220.5 },
		]);
		expect(merged).toHaveLength(2);
		const combined = merged.find((item) => item.rawY === 120.5);
		expect(combined?.label).toBe("计划卖出 / 试算卖出");
		expect(combined?.solid).toBe(true);
		expect(combined?.priority).toBe(1);

		const resolved = resolveCollisionPriceLabels(
			[
				{
					id: "plan",
					label: "计划卖出",
					price: 94.8,
					valueText: "94.80",
					color: "#2a5478",
					priority: 1,
					solid: true,
					rawY: 120.5,
				},
				{ id: "trial", label: "试算卖出", price: 94.8, valueText: "94.80", color: "#b56a00", priority: 2, rawY: 120.5 },
			],
			300,
		);
		expect(resolved).toHaveLength(1);
		expect(resolved[0]?.label).toBe("计划卖出 / 试算卖出");
	});
});
