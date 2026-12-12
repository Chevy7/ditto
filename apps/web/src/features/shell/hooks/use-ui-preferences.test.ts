import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { normalizeDensity, normalizeMarketRegion, useUIPreferences } from "./use-ui-preferences";

describe("useUIPreferences store", () => {
	beforeEach(() => {
		useUIPreferences.setState({
			theme: "dark",
			density: "compact",
			marketRegion: "cn",
			defaultHomeAccount: "model",
			sidebarCollapsed: false,
		});
		document.documentElement.removeAttribute("data-theme");
		document.documentElement.removeAttribute("data-density");
		document.documentElement.removeAttribute("data-market-region");
		document.documentElement.removeAttribute("data-sidebar-collapsed");
	});

	afterEach(() => {
		document.documentElement.removeAttribute("data-sidebar-collapsed");
		document.documentElement.removeAttribute("data-market-region");
	});

	it("defaults to dark theme, compact density, and cn market region", () => {
		expect(useUIPreferences.getState().theme).toBe("dark");
		expect(useUIPreferences.getState().density).toBe("compact");
		expect(useUIPreferences.getState().marketRegion).toBe("cn");
	});

	it("migrates legacy 'default' density to 'compact'", () => {
		expect(normalizeDensity("default")).toBe("compact");
		expect(normalizeDensity("dense")).toBe("dense");
		expect(normalizeDensity("comfortable")).toBe("comfortable");
		expect(normalizeDensity("unknown")).toBe("compact");
		expect(normalizeMarketRegion("intl")).toBe("intl");
		expect(normalizeMarketRegion("cn")).toBe("cn");
		expect(normalizeMarketRegion("other")).toBe("cn");
	});

	it("setTheme updates theme value and syncs DOM immediately", () => {
		useUIPreferences.getState().setTheme("light");
		expect(useUIPreferences.getState().theme).toBe("light");
		expect(document.documentElement).toHaveAttribute("data-theme", "light");
	});

	it("setDensity updates density value and syncs DOM immediately", () => {
		useUIPreferences.getState().setDensity("dense");
		expect(useUIPreferences.getState().density).toBe("dense");
		expect(document.documentElement).toHaveAttribute("data-density", "dense");

		useUIPreferences.getState().setDensity("comfortable");
		expect(document.documentElement).toHaveAttribute("data-density", "comfortable");

		useUIPreferences.getState().setDensity("compact");
		expect(document.documentElement.getAttribute("data-density")).toBeNull();
	});

	it("setMarketRegion toggles data-market-region attribute", () => {
		useUIPreferences.getState().setMarketRegion("intl");
		expect(useUIPreferences.getState().marketRegion).toBe("intl");
		expect(document.documentElement).toHaveAttribute("data-market-region", "intl");

		useUIPreferences.getState().setMarketRegion("cn");
		expect(document.documentElement.getAttribute("data-market-region")).toBeNull();
	});

	it("setDefaultHomeAccount trims and stores home account id", () => {
		useUIPreferences.getState().setDefaultHomeAccount("  manual-main  ");
		expect(useUIPreferences.getState().defaultHomeAccount).toBe("manual-main");
	});

	it("applyThemeToDom syncs all attributes together", () => {
		useUIPreferences.setState({
			theme: "light",
			density: "comfortable",
			marketRegion: "intl",
			sidebarCollapsed: true,
		});
		useUIPreferences.getState().applyThemeToDom();
		expect(document.documentElement.getAttribute("data-theme")).toBe("light");
		expect(document.documentElement.getAttribute("data-density")).toBe("comfortable");
		expect(document.documentElement.getAttribute("data-market-region")).toBe("intl");
		expect(document.documentElement.getAttribute("data-sidebar-collapsed")).toBe("");

		useUIPreferences.getState().toggleSidebarCollapsed();
		expect(document.documentElement.getAttribute("data-sidebar-collapsed")).toBeNull();
	});

	it("syncs persisted theme, density, and marketRegion to documentElement upon rehydration", async () => {
		window.localStorage.setItem(
			"ditto-ui-prefs",
			JSON.stringify({
				state: {
					theme: "light",
					density: "dense",
					marketRegion: "intl",
					defaultHomeAccount: "manual",
					sidebarCollapsed: false,
				},
				version: 2,
			}),
		);

		await useUIPreferences.persist.rehydrate();
		expect(document.documentElement).toHaveAttribute("data-theme", "light");
		expect(document.documentElement).toHaveAttribute("data-density", "dense");
		expect(document.documentElement).toHaveAttribute("data-market-region", "intl");
		expect(useUIPreferences.getState().defaultHomeAccount).toBe("manual");
	});
});
