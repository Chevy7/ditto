import { create } from "zustand";
import { devtools, persist } from "zustand/middleware";

export type Theme = "dark" | "light";
export type Density = "dense" | "compact" | "comfortable";
export type MarketRegion = "cn" | "intl";

/** Normalize persisted density values, migrating legacy `"default"` → `"compact"`. */
export function normalizeDensity(raw: unknown): Density {
	if (raw === "dense" || raw === "compact" || raw === "comfortable") {
		return raw;
	}
	return "compact";
}

export function normalizeMarketRegion(raw: unknown): MarketRegion {
	return raw === "intl" ? "intl" : "cn";
}

interface UIPreferencesState {
	readonly theme: Theme;
	readonly density: Density;
	readonly marketRegion: MarketRegion;
	readonly defaultHomeAccount: string;
	readonly sidebarCollapsed: boolean;
}

interface UIPreferencesActions {
	readonly setTheme: (theme: Theme) => void;
	readonly setDensity: (density: Density) => void;
	readonly setMarketRegion: (region: MarketRegion) => void;
	readonly setDefaultHomeAccount: (accountId: string) => void;
	readonly toggleSidebarCollapsed: () => void;
	readonly applyThemeToDom: () => void;
}

export type UIPreferences = UIPreferencesState & UIPreferencesActions;

function applyAttributesToDom(
	theme: Theme,
	density: Density,
	marketRegion: MarketRegion,
	sidebarCollapsed: boolean,
): void {
	const root = document.documentElement;

	if (theme === "dark") {
		root.removeAttribute("data-theme");
	} else {
		root.setAttribute("data-theme", theme);
	}

	if (density === "compact") {
		root.removeAttribute("data-density");
	} else {
		root.setAttribute("data-density", density);
	}

	if (marketRegion === "intl") {
		root.setAttribute("data-market-region", "intl");
	} else {
		root.removeAttribute("data-market-region");
	}

	if (sidebarCollapsed) {
		root.setAttribute("data-sidebar-collapsed", "");
	} else {
		root.removeAttribute("data-sidebar-collapsed");
	}
}

export const useUIPreferences = create<UIPreferences>()(
	devtools(
		persist(
			(set, get) => ({
				theme: "dark",
				density: "compact",
				marketRegion: "cn",
				defaultHomeAccount: "model",
				sidebarCollapsed: false,

				setTheme: (theme: Theme) => {
					const { density, marketRegion, sidebarCollapsed } = get();
					set({ theme });
					applyAttributesToDom(theme, density, marketRegion, sidebarCollapsed);
				},

				setDensity: (density: Density) => {
					const normalized = normalizeDensity(density);
					const { theme, marketRegion, sidebarCollapsed } = get();
					set({ density: normalized });
					applyAttributesToDom(theme, normalized, marketRegion, sidebarCollapsed);
				},

				setMarketRegion: (marketRegion: MarketRegion) => {
					const normalized = normalizeMarketRegion(marketRegion);
					const { theme, density, sidebarCollapsed } = get();
					set({ marketRegion: normalized });
					applyAttributesToDom(theme, density, normalized, sidebarCollapsed);
				},

				setDefaultHomeAccount: (accountId: string) => {
					set({ defaultHomeAccount: accountId.trim() });
				},

				toggleSidebarCollapsed: () => {
					const { theme, density, marketRegion, sidebarCollapsed } = get();
					const nextSidebarCollapsed = !sidebarCollapsed;
					set({ sidebarCollapsed: nextSidebarCollapsed });
					applyAttributesToDom(theme, density, marketRegion, nextSidebarCollapsed);
				},

				applyThemeToDom: () => {
					const { theme, density, marketRegion, sidebarCollapsed } = get();
					applyAttributesToDom(theme, normalizeDensity(density), normalizeMarketRegion(marketRegion), sidebarCollapsed);
				},
			}),
			{
				name: "ditto-ui-prefs",
				version: 2,
				migrate: (persistedState: unknown) => {
					if (!persistedState || typeof persistedState !== "object") {
						return {
							theme: "dark" as const,
							density: "compact" as const,
							marketRegion: "cn" as const,
							defaultHomeAccount: "model",
							sidebarCollapsed: false,
						};
					}
					const raw = persistedState as Record<string, unknown>;
					const rawAccount = typeof raw["defaultHomeAccount"] === "string" ? raw["defaultHomeAccount"].trim() : "";
					return {
						theme: raw["theme"] === "light" ? ("light" as const) : ("dark" as const),
						density: normalizeDensity(raw["density"]),
						marketRegion: normalizeMarketRegion(raw["marketRegion"]),
						defaultHomeAccount: rawAccount || "model",
						sidebarCollapsed: Boolean(raw["sidebarCollapsed"]),
					};
				},
				merge: (persistedState, currentState) => {
					if (!persistedState || typeof persistedState !== "object") {
						return currentState;
					}
					const raw = persistedState as Record<string, unknown>;
					return {
						...currentState,
						theme: raw["theme"] === "light" ? "light" : raw["theme"] === "dark" ? "dark" : currentState.theme,
						density: raw["density"] !== undefined ? normalizeDensity(raw["density"]) : currentState.density,
						marketRegion:
							raw["marketRegion"] !== undefined
								? normalizeMarketRegion(raw["marketRegion"])
								: currentState.marketRegion,
						defaultHomeAccount:
							typeof raw["defaultHomeAccount"] === "string" && raw["defaultHomeAccount"].trim().length > 0
								? raw["defaultHomeAccount"].trim()
								: currentState.defaultHomeAccount,
						sidebarCollapsed:
							typeof raw["sidebarCollapsed"] === "boolean" ? raw["sidebarCollapsed"] : currentState.sidebarCollapsed,
					};
				},
				onRehydrateStorage: () => (state) => {
					state?.applyThemeToDom();
				},
			},
		),
		{ name: "ui-preferences" },
	),
);

if (typeof document !== "undefined") {
	useUIPreferences.getState().applyThemeToDom();
}
