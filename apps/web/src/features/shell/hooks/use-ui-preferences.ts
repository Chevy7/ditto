import { create } from "zustand";
import { devtools, persist } from "zustand/middleware";

export type Theme = "mist" | "carbon";
export type Density = "ultra-compact" | "compact" | "standard" | "relaxed";
export type MarketRegion = "cn" | "intl";
export type AccountScopeMode = "all" | "model" | "paper" | "manual";

export function normalizeAccountScope(raw: unknown): AccountScopeMode {
	if (raw === "model" || raw === "paper" || raw === "manual") return raw;
	return "all";
}

/** Normalize theme values, migrating legacy Graphite G `"light"` → `"mist"` and `"dark"` → `"carbon"`. */
export function normalizeTheme(raw: unknown): Theme {
	if (raw === "carbon" || raw === "dark") return "carbon";
	return "mist";
}

/** Normalize density values, migrating legacy `"dense"` → `"compact"`, `"comfortable"` → `"relaxed"`, `"default"` → `"standard"`. */
export function normalizeDensity(raw: unknown): Density {
	if (raw === "ultra-compact" || raw === "compact" || raw === "standard" || raw === "relaxed") {
		return raw;
	}
	if (raw === "ultra" || raw === "ultra_compact") return "ultra-compact";
	if (raw === "dense") return "compact";
	if (raw === "comfortable") return "relaxed";
	return "standard";
}

function migrateDensityFromV2(raw: unknown): Density {
	if (raw === "dense") return "compact";
	if (raw === "compact") return "standard";
	if (raw === "comfortable") return "relaxed";
	return normalizeDensity(raw);
}

export function normalizeMarketRegion(raw: unknown): MarketRegion {
	return raw === "intl" ? "intl" : "cn";
}

interface UIPreferencesState {
	readonly theme: Theme;
	readonly density: Density;
	readonly marketRegion: MarketRegion;
	readonly activeAccountScope: AccountScopeMode;
	readonly defaultHomeAccount: string;
	readonly sidebarCollapsed: boolean;
}

interface UIPreferencesActions {
	readonly setTheme: (theme: Theme) => void;
	readonly toggleTheme: () => void;
	readonly setDensity: (density: Density) => void;
	readonly setMarketRegion: (region: MarketRegion) => void;
	readonly setActiveAccountScope: (scope: AccountScopeMode) => void;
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

	root.setAttribute("data-theme", theme);

	if (density === "standard") {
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
				theme: "mist",
				density: "standard",
				marketRegion: "cn",
				activeAccountScope: "all",
				defaultHomeAccount: "",
				sidebarCollapsed: false,

				setTheme: (theme: Theme) => {
					const normalized = normalizeTheme(theme);
					const { density, marketRegion, sidebarCollapsed } = get();
					set({ theme: normalized });
					applyAttributesToDom(normalized, density, marketRegion, sidebarCollapsed);
				},

				toggleTheme: () => {
					const { theme, density, marketRegion, sidebarCollapsed } = get();
					const next: Theme = theme === "mist" ? "carbon" : "mist";
					set({ theme: next });
					applyAttributesToDom(next, density, marketRegion, sidebarCollapsed);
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

				setActiveAccountScope: (scope: AccountScopeMode) => {
					set({ activeAccountScope: normalizeAccountScope(scope) });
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
					applyAttributesToDom(
						normalizeTheme(theme),
						normalizeDensity(density),
						normalizeMarketRegion(marketRegion),
						sidebarCollapsed,
					);
				},
			}),
			{
				name: "ditto-ui-prefs",
				version: 3,
				migrate: (persistedState: unknown, version: number) => {
					if (!persistedState || typeof persistedState !== "object") {
						return {
							theme: "mist" as const,
							density: "standard" as const,
							marketRegion: "cn" as const,
							activeAccountScope: "all" as const,
							defaultHomeAccount: "",
							sidebarCollapsed: false,
						};
					}
					const raw = persistedState as Record<string, unknown>;
					const rawAccount = typeof raw["defaultHomeAccount"] === "string" ? raw["defaultHomeAccount"].trim() : "";
					return {
						theme: normalizeTheme(raw["theme"]),
						density: version < 3 ? migrateDensityFromV2(raw["density"]) : normalizeDensity(raw["density"]),
						marketRegion: normalizeMarketRegion(raw["marketRegion"]),
						activeAccountScope: normalizeAccountScope(raw["activeAccountScope"]),
						defaultHomeAccount: rawAccount,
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
						theme: raw["theme"] !== undefined ? normalizeTheme(raw["theme"]) : currentState.theme,
						density: raw["density"] !== undefined ? normalizeDensity(raw["density"]) : currentState.density,
						marketRegion:
							raw["marketRegion"] !== undefined
								? normalizeMarketRegion(raw["marketRegion"])
								: currentState.marketRegion,
						activeAccountScope:
							raw["activeAccountScope"] !== undefined
								? normalizeAccountScope(raw["activeAccountScope"])
								: currentState.activeAccountScope,
						defaultHomeAccount:
							typeof raw["defaultHomeAccount"] === "string"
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
