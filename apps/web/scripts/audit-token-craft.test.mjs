import { describe, expect, it } from "vitest";
import { auditTokenCraftValues, runTokenCraftAudit } from "./audit-token-craft.mjs";

describe("audit-token-craft", () => {
	it("passes on live Ditto V15 production tokens and feature sources", () => {
		expect(runTokenCraftAudit()).toEqual([]);
	});

	it("catches collapsed surface elevations, non-monotonic statistical ramp, and Manual/Warn hue collision", () => {
		const brokenMist = {
			"surface-canvas": "oklch(0.99 0.001 286)",
			"surface-app": "oklch(0.99 0.001 286)",
			"surface-panel-base": "oklch(0.99 0.001 286)",
			"surface-panel-elevated": "oklch(0.99 0.001 286)",
			"surface-overlay": "oklch(0.99 0.001 286)",
			"st-n4": "oklch(0.50 0.07 247)",
			"st-n3": "oklch(0.45 0.07 247)", // inverted!
			"st-n2": "oklch(0.75 0.05 245)",
			"st-n1": "oklch(0.90 0.02 245)",
			"st-0": "oklch(0.96 0.004 258)",
			"st-p1": "oklch(0.92 0.03 82)",
			"st-p2": "oklch(0.80 0.07 78)",
			"st-p3": "oklch(0.55 0.10 70)",
			"st-p4": "oklch(0.44 0.09 67)",
			"status-warn-fg": "oklch(0.52 0.11 66)",
			"account-manual-fg": "oklch(0.52 0.11 68)", // collides with warn (< 15 deg)!
			"chart-combo-manual": "oklch(0.52 0.11 66)",
		};
		const errors = auditTokenCraftValues({ mist: brokenMist, carbon: brokenMist });
		expect(errors.some((e) => e.includes("4 distinct surface elevation"))).toBe(true);
		expect(errors.some((e) => e.includes("Statistical lightness non-monotonic"))).toBe(true);
		expect(errors.some((e) => e.includes("Hue collision"))).toBe(true);
	});
});
