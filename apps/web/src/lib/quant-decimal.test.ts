import { describe, expect, it } from "vitest";
import { floorSharesToLot, QuantDecimal, simulatePreTrade1R } from "./quant-decimal";

describe("QuantDecimal", () => {
	it("eliminates IEEE-754 floating-point drift on decimal additions and multiplications", () => {
		expect(QuantDecimal.from(0.1).add(0.2).toFixed(2)).toBe("0.30");
		expect(QuantDecimal.from("96.45").mul(1600).toFixed(2)).toBe("154320.00");
		expect(QuantDecimal.from("95.64").sub("87.40").mul(1600).toFixed(2)).toBe("13184.00");
	});

	it("computes V15 SMIC 1R pre-trade budget, over-budget excess, and 100-share shrink target", () => {
		// V15 reference: entry=96.45, stop=87.40, qty=1600, nav=1,316,840, maxRisk=1% (13,168.40)
		// riskPerShare = 9.05, risk = 14,480.00, excess = 1,311.60 -> shrink to 1,400 shares (risk = 12,670 <= 13,168.40)
		const sim = simulatePreTrade1R({
			entryPrice: "96.45",
			stopPrice: "87.40",
			shares: 1600,
			navCny: "1316840",
			maxRiskRatio: "0.01",
			lotSize: 100,
		});
		expect(sim.notional.toFixed(2)).toBe("154320.00");
		expect(sim.riskPerShare.toFixed(2)).toBe("9.05");
		expect(sim.stopLossRisk.toFixed(2)).toBe("14480.00");
		expect(sim.riskPct.toFixed(2)).toBe("1.10");
		expect(sim.excessRiskCny.toFixed(2)).toBe("1311.60");
		expect(sim.isOverBudget).toBe(true);
		expect(sim.maxAllowedShares).toBe(1400);
	});

	it("preserves exact critical boundary distinction (95.64 -> 1.0012% over budget, not rounded away)", () => {
		const sim = simulatePreTrade1R({
			entryPrice: "95.64",
			stopPrice: "87.40",
			shares: 1600,
			navCny: "1316840",
			maxRiskRatio: "0.01",
		});
		expect(sim.riskPct.toFixed(4)).toBe("1.0012");
		expect(sim.isOverBudget).toBe(true);
		expect(sim.excessRiskCny.toFixed(2)).toBe("15.60");
	});

	it("floors shares cleanly to A-share lots", () => {
		expect(floorSharesToLot(1455, 100)).toBe(1400);
		expect(floorSharesToLot(99, 100)).toBe(0);
		expect(floorSharesToLot(-200, 100)).toBe(0);
	});
});
