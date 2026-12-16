import { describe, expect, it } from "vitest";
import { buildTokenMap, extractBlocks, resolveAuditColor, runContrastAudit } from "./audit-wcag-contrast.mjs";

describe("4-way WCAG 2.2 AA contrast & PF-1 hue-consistency audit", () => {
	it("extractBlocks isolates single-selector intl rules from compound carbon+intl rules", () => {
		const css = `
			[data-market-region="intl"] { --hm-p2-fg: oklch(1 0 0); }
			[data-theme="carbon"][data-market-region="intl"] { --hm-p2-fg: oklch(0.96109 0.02482 174.749); }
		`;
		const intlOnly = extractBlocks(css, '[data-market-region="intl"]');
		const carbonIntlOnly = extractBlocks(css, '[data-theme="carbon"][data-market-region="intl"]');
		expect(intlOnly).toContain("oklch(1 0 0)");
		expect(intlOnly).not.toContain("174.749");
		expect(carbonIntlOnly).toContain("174.749");
	});

	it("passes all 4-way Mist/Carbon × CN/Intl contrast pairs with zero PF-1 hue violations", () => {
		const { counts, unresolved, hueViolations } = runContrastAudit();
		expect(unresolved).toEqual([]);
		expect(hueViolations).toEqual([]);
		expect(counts.fail).toBe(0);
	});

	it("flips hm-p2-fg and hm-n2-fg hue consistently in carbon+intl (PF-1 regression guard)", () => {
		const carbonCn = buildTokenMap("carbon", "cn");
		const carbonIntl = buildTokenMap("carbon", "intl");

		const cnP2Fg = resolveAuditColor(carbonCn["hm-p2-fg"], carbonCn);
		const intlP2Fg = resolveAuditColor(carbonIntl["hm-p2-fg"], carbonIntl);
		const cnN2Fg = resolveAuditColor(carbonCn["hm-n2-fg"], carbonCn);
		const intlN2Fg = resolveAuditColor(carbonIntl["hm-n2-fg"], carbonIntl);

		expect(cnP2Fg?.oklch.H).toBeGreaterThanOrEqual(0);
		expect(cnP2Fg?.oklch.H).toBeLessThanOrEqual(45);
		expect(intlP2Fg?.oklch.H).toBeGreaterThanOrEqual(145);
		expect(intlP2Fg?.oklch.H).toBeLessThanOrEqual(185);

		expect(cnN2Fg?.oklch.H).toBeGreaterThanOrEqual(145);
		expect(cnN2Fg?.oklch.H).toBeLessThanOrEqual(185);
		expect(intlN2Fg?.oklch.H).toBeGreaterThanOrEqual(0);
		expect(intlN2Fg?.oklch.H).toBeLessThanOrEqual(45);
	});
});
