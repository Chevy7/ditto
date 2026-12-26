import { afterEach, describe, expect, it, vi } from "vitest";
import { resolveCanvasUiColorFallback } from "@/lib/oklch";
import { resolveChartTheme } from "./chart-theme";
import { CollisionPriceLabelsOverlay } from "./collision-price-labels-overlay";

describe("chart-theme & CollisionPriceLabelsOverlay C4.3 guards", () => {
	afterEach(() => {
		document.documentElement.removeAttribute("data-theme");
	});

	it("resolves theme-aware non-var fallbacks for Mist and Carbon UI tokens", () => {
		expect(resolveCanvasUiColorFallback("var(--text-primary)", false)).not.toContain("var(");
		expect(resolveCanvasUiColorFallback("--text-primary", true)).not.toContain("var(");
		expect(resolveCanvasUiColorFallback("var(--text-primary)", false)).not.toBe(
			resolveCanvasUiColorFallback("var(--text-primary)", true),
		);
		expect(resolveCanvasUiColorFallback("var(--non-existent-token)", false)).toBeUndefined();
	});

	it("never returns an unparsed var(--text-primary) from resolveChartTheme", () => {
		document.documentElement.setAttribute("data-theme", "mist");
		const mist = resolveChartTheme();
		const mistText = mist.resolve("var(--text-primary)");
		expect(mistText).not.toContain("var(");

		document.documentElement.setAttribute("data-theme", "carbon");
		const carbon = resolveChartTheme();
		const carbonText = carbon.resolve("var(--text-primary)");
		expect(carbonText).not.toContain("var(");
		expect(carbonText).not.toBe(mistText);
		// Calling mist.resolve after switching to carbon still reads Mist's own snapshot cache
		expect(mist.resolve("var(--text-primary)")).toBe(mistText);
	});

	it("guards CollisionPriceLabelsOverlay against unparsed var() fillStyle", () => {
		const fillStyles: string[] = [];
		const ctx = {
			save: vi.fn(),
			restore: vi.fn(),
			beginPath: vi.fn(),
			moveTo: vi.fn(),
			lineTo: vi.fn(),
			stroke: vi.fn(),
			setLineDash: vi.fn(),
			fillRect: vi.fn(),
			strokeRect: vi.fn(),
			fillText: vi.fn(),
			measureText: vi.fn(() => ({ width: 64 })),
			font: "",
			textBaseline: "",
			textAlign: "",
			strokeStyle: "",
			lineWidth: 0,
			set fillStyle(v: string) {
				fillStyles.push(v);
			},
			get fillStyle() {
				return fillStyles.at(-1) ?? "";
			},
		};
		const overlay = new CollisionPriceLabelsOverlay({
			labels: [{ id: "l1", label: "止损", price: 10, valueText: "10.00", color: "#b93226", priority: 0 }],
			backgroundColor: "var(--chart-bg)",
			textColor: "var(--text-primary)",
			solidTextColor: "var(--action-primary-fg)",
		});
		overlay.attached({
			chart: {} as never,
			series: { priceToCoordinate: () => 80 } as never,
			requestUpdate: vi.fn(),
			horzScaleBehavior: {} as never,
		});
		overlay.updateAllViews();
		const renderer = overlay.paneViews()[0]?.renderer();
		renderer?.draw({
			useMediaCoordinateSpace: (fn: (scope: unknown) => void) =>
				fn({ context: ctx, mediaSize: { width: 400, height: 300 } }),
		} as never);
		expect(ctx.moveTo).toHaveBeenCalledWith(expect.any(Number), 80.5);
		expect(fillStyles.length).toBeGreaterThanOrEqual(2);
		for (const style of fillStyles) {
			expect(style).not.toContain("var(");
		}
		expect(fillStyles[0]).not.toBe(fillStyles[1]);
	});
});
