// ─────────────────────────────────────────────
// Tests for types.ts
// Token layer derivation and selector classification.
// ─────────────────────────────────────────────

import { describe, expect, it } from "vitest";
import { layerFromFilename, TOKEN_LAYERS, themeContextFromSelector } from "./types";

describe("types", () => {
	// ── TOKEN_LAYERS ───────────────────────────

	describe("TOKEN_LAYERS", () => {
		it("contains exactly 8 layers", () => {
			expect(TOKEN_LAYERS).toHaveLength(8);
		});

		it("contains all expected layers in order", () => {
			const expected = ["base", "semantic", "shell", "data-viz", "component", "interaction", "domain", "density"];
			expect(TOKEN_LAYERS).toEqual(expected);
		});
	});

	// ── layerFromFilename ──────────────────────

	describe("layerFromFilename", () => {
		it("derives base from tokens-base.css", () => {
			expect(layerFromFilename("tokens-base.css")).toBe("base");
		});

		it("derives semantic from tokens-semantic.css", () => {
			expect(layerFromFilename("tokens-semantic.css")).toBe("semantic");
		});

		it("derives shell from tokens-shell.css", () => {
			expect(layerFromFilename("tokens-shell.css")).toBe("shell");
		});

		it("derives data-viz from tokens-data-viz.css", () => {
			expect(layerFromFilename("tokens-data-viz.css")).toBe("data-viz");
		});

		it("derives component from tokens-component.css", () => {
			expect(layerFromFilename("tokens-component.css")).toBe("component");
		});

		it("derives interaction from tokens-interaction.css", () => {
			expect(layerFromFilename("tokens-interaction.css")).toBe("interaction");
		});

		it("derives domain from tokens-domain.css", () => {
			expect(layerFromFilename("tokens-domain.css")).toBe("domain");
		});

		it("derives density from tokens-density.css", () => {
			expect(layerFromFilename("tokens-density.css")).toBe("density");
		});

		it("throws for filename not matching tokens-{layer}.css", () => {
			expect(() => layerFromFilename("style.css")).toThrow("Cannot derive layer from filename");
		});

		it("throws for unknown layer name", () => {
			expect(() => layerFromFilename("tokens-unknown.css")).toThrow("Unknown token layer");
		});

		it("throws for filename without .css extension", () => {
			expect(() => layerFromFilename("tokens-base")).toThrow("Cannot derive layer from filename");
		});

		it("throws for empty string", () => {
			expect(() => layerFromFilename("")).toThrow("Cannot derive layer from filename");
		});
	});

	// ── themeContextFromSelector ───────────────

	describe("themeContextFromSelector", () => {
		it("classifies :root as default", () => {
			expect(themeContextFromSelector(":root")).toBe("default");
		});

		it('classifies [data-theme="carbon"] as carbon', () => {
			expect(themeContextFromSelector('[data-theme="carbon"]')).toBe("carbon");
		});

		it('classifies [data-density="compact"] as density', () => {
			expect(themeContextFromSelector('[data-density="compact"]')).toBe("density");
		});

		it('classifies [data-density="relaxed"] as density', () => {
			expect(themeContextFromSelector('[data-density="relaxed"]')).toBe("density");
		});

		it('classifies [data-market-region="intl"] as intl', () => {
			expect(themeContextFromSelector('[data-market-region="intl"]')).toBe("intl");
		});

		it('classifies [data-theme="carbon"][data-market-region="intl"] as carbonIntl', () => {
			expect(themeContextFromSelector('[data-theme="carbon"][data-market-region="intl"]')).toBe("carbonIntl");
		});

		it("classifies compound carbon+intl with reversed order as carbonIntl", () => {
			expect(themeContextFromSelector('[data-market-region="intl"][data-theme="carbon"]')).toBe("carbonIntl");
		});

		it("classifies market-intl selector as intl", () => {
			expect(themeContextFromSelector('[data-market-intl="true"]')).toBe("intl");
		});

		it("classifies unknown selector as default", () => {
			expect(themeContextFromSelector('[data-unknown="value"]')).toBe("default");
		});

		it("classifies empty string as default", () => {
			expect(themeContextFromSelector("")).toBe("default");
		});
	});
});
