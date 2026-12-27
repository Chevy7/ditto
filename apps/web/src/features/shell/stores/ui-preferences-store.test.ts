import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { normalizeDensity, normalizeMarketRegion, normalizeTheme, useUIPreferences } from "./ui-preferences-store";

describe("useUIPreferences store (V15 v3)", () => {
	beforeEach(() => {
		window.localStorage.clear();
		useUIPreferences.setState({
			theme: "mist",
			density: "standard",
			marketRegion: "cn",
			defaultHomeAccount: "",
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
		document.documentElement.removeAttribute("data-density");
	});

	it("defaults to mist light theme, standard density (42px), and cn market region", () => {
		expect(useUIPreferences.getState().theme).toBe("mist");
		expect(useUIPreferences.getState().density).toBe("standard");
		expect(useUIPreferences.getState().marketRegion).toBe("cn");
	});

	it("normalizes V15 theme, density, and marketRegion values including legacy aliases", () => {
		expect(normalizeTheme("mist")).toBe("mist");
		expect(normalizeTheme("carbon")).toBe("carbon");
		expect(normalizeTheme("light")).toBe("mist");
		expect(normalizeTheme("dark")).toBe("carbon");
		expect(normalizeTheme("unknown")).toBe("mist");

		expect(normalizeDensity("ultra-compact")).toBe("ultra-compact");
		expect(normalizeDensity("ultra")).toBe("ultra-compact");
		expect(normalizeDensity("compact")).toBe("compact");
		expect(normalizeDensity("standard")).toBe("standard");
		expect(normalizeDensity("relaxed")).toBe("relaxed");
		expect(normalizeDensity("dense")).toBe("compact");
		expect(normalizeDensity("comfortable")).toBe("relaxed");
		expect(normalizeDensity("default")).toBe("standard");
		expect(normalizeDensity("unknown")).toBe("standard");

		expect(normalizeMarketRegion("intl")).toBe("intl");
		expect(normalizeMarketRegion("cn")).toBe("cn");
		expect(normalizeMarketRegion("other")).toBe("cn");
	});

	it("setTheme and toggleTheme update theme value and sync data-theme immediately", () => {
		useUIPreferences.getState().setTheme("carbon");
		expect(useUIPreferences.getState().theme).toBe("carbon");
		expect(document.documentElement).toHaveAttribute("data-theme", "carbon");
		expect(document.documentElement).not.toHaveAttribute("data-applying-theme");

		useUIPreferences.getState().toggleTheme();
		expect(useUIPreferences.getState().theme).toBe("mist");
		expect(document.documentElement).toHaveAttribute("data-theme", "mist");

		useUIPreferences.getState().toggleTheme();
		expect(useUIPreferences.getState().theme).toBe("carbon");
		expect(document.documentElement).toHaveAttribute("data-theme", "carbon");
	});

	it("setDensity updates density value and syncs data-density immediately", () => {
		useUIPreferences.getState().setDensity("compact");
		expect(useUIPreferences.getState().density).toBe("compact");
		expect(document.documentElement).toHaveAttribute("data-density", "compact");

		useUIPreferences.getState().setDensity("relaxed");
		expect(document.documentElement).toHaveAttribute("data-density", "relaxed");

		useUIPreferences.getState().setDensity("standard");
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
			theme: "carbon",
			density: "relaxed",
			marketRegion: "intl",
			sidebarCollapsed: true,
		});
		useUIPreferences.getState().applyThemeToDom();
		expect(document.documentElement.getAttribute("data-theme")).toBe("carbon");
		expect(document.documentElement.getAttribute("data-density")).toBe("relaxed");
		expect(document.documentElement.getAttribute("data-market-region")).toBe("intl");
		expect(document.documentElement.getAttribute("data-sidebar-collapsed")).toBe("");

		useUIPreferences.getState().toggleSidebarCollapsed();
		expect(document.documentElement.getAttribute("data-sidebar-collapsed")).toBeNull();
	});

	it("migrates v2 persisted preferences (dark/light + dense/compact/comfortable) to v3 on rehydration", async () => {
		window.localStorage.setItem(
			"ditto-ui-prefs",
			JSON.stringify({
				state: {
					theme: "dark",
					density: "dense",
					marketRegion: "intl",
					defaultHomeAccount: "manual",
					sidebarCollapsed: false,
				},
				version: 2,
			}),
		);

		await useUIPreferences.persist.rehydrate();
		expect(useUIPreferences.getState().theme).toBe("carbon");
		expect(useUIPreferences.getState().density).toBe("compact");
		expect(document.documentElement).toHaveAttribute("data-theme", "carbon");
		expect(document.documentElement).toHaveAttribute("data-density", "compact");
		expect(document.documentElement).toHaveAttribute("data-market-region", "intl");
		expect(useUIPreferences.getState().defaultHomeAccount).toBe("manual");

		// v2 default "compact" migrates to v3 "standard", "light" migrates to "mist"
		window.localStorage.setItem(
			"ditto-ui-prefs",
			JSON.stringify({
				state: {
					theme: "light",
					density: "compact",
					marketRegion: "cn",
					defaultHomeAccount: "",
					sidebarCollapsed: false,
				},
				version: 2,
			}),
		);
		await useUIPreferences.persist.rehydrate();
		expect(useUIPreferences.getState().theme).toBe("mist");
		expect(useUIPreferences.getState().density).toBe("standard");
		expect(document.documentElement).toHaveAttribute("data-theme", "mist");
		expect(document.documentElement.getAttribute("data-density")).toBeNull();
	});
});
