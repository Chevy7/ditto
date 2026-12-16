import AxeBuilder from "@axe-core/playwright";
import { expect, type Page } from "@playwright/test";

export type V15Theme = "mist" | "carbon";
export type V15MarketRegion = "cn" | "intl";

export interface A11yViolationSummary {
	readonly theme: V15Theme;
	readonly marketRegion: V15MarketRegion;
	readonly id: string;
	readonly impact: string;
	readonly help: string;
	readonly nodes: readonly string[];
}

async function scanCurrentVariant(
	page: Page,
	theme: V15Theme,
	marketRegion: V15MarketRegion,
): Promise<A11yViolationSummary[]> {
	const result = await new AxeBuilder({ page })
		.withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
		.analyze();
	return result.violations
		.filter((v) => ["critical", "serious"].includes(v.impact ?? ""))
		.map((v) => ({
			theme,
			marketRegion,
			id: v.id,
			impact: v.impact ?? "unknown",
			help: v.help,
			nodes: v.nodes.slice(0, 3).map((n) => `${n.target.join(" ")} :: ${n.failureSummary ?? ""}`),
		}));
}

async function applyVariant(page: Page, theme: V15Theme, marketRegion: V15MarketRegion): Promise<void> {
	await page.evaluate(
		async ({ nextTheme, nextRegion }: { nextTheme: V15Theme; nextRegion: V15MarketRegion }) => {
			let style = document.getElementById("__axe-settle-transitions");
			if (!style) {
				style = document.createElement("style");
				style.id = "__axe-settle-transitions";
				style.textContent = "*, *::before, *::after { transition-duration: 0s !important; }";
				document.head.appendChild(style);
			}
			document.documentElement.setAttribute("data-theme", nextTheme);
			if (nextRegion === "intl") {
				document.documentElement.setAttribute("data-market-region", "intl");
			} else {
				document.documentElement.setAttribute("data-market-region", "cn");
			}
			// Force synchronous reflow so resting Mist/Carbon & CN/Intl colors commit before axe runs.
			void document.documentElement.offsetHeight;
			await new Promise<void>((resolve) => {
				requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
			});
		},
		{ nextTheme: theme, nextRegion: marketRegion },
	);
}

async function restoreAttributes(
	page: Page,
	originalTheme: string | null,
	originalRegion: string | null,
): Promise<void> {
	await page.evaluate(
		({ prevTheme, prevRegion }: { prevTheme: string | null; prevRegion: string | null }) => {
			document.getElementById("__axe-settle-transitions")?.remove();
			if (prevTheme === null) {
				document.documentElement.removeAttribute("data-theme");
			} else {
				document.documentElement.setAttribute("data-theme", prevTheme);
			}
			if (prevRegion === null) {
				document.documentElement.removeAttribute("data-market-region");
			} else {
				document.documentElement.setAttribute("data-market-region", prevRegion);
			}
		},
		{ prevTheme: originalTheme, prevRegion: originalRegion },
	);
}

/**
 * Scan the active page with @axe-core/playwright in BOTH V15 Mist (default light) and
 * Carbon (dark) themes, restoring original DOM attributes afterward. Fails on any
 * WCAG 2.2 AA critical or serious violation.
 */
export async function expectNoSeriousA11yBothThemes(page: Page): Promise<void> {
	const { originalTheme, originalRegion } = await page.evaluate(() => ({
		originalTheme: document.documentElement.getAttribute("data-theme"),
		originalRegion: document.documentElement.getAttribute("data-market-region"),
	}));
	const activeRegion: V15MarketRegion = originalRegion === "intl" ? "intl" : "cn";
	try {
		await applyVariant(page, "mist", activeRegion);
		const mistViolations = await scanCurrentVariant(page, "mist", activeRegion);
		await applyVariant(page, "carbon", activeRegion);
		const carbonViolations = await scanCurrentVariant(page, "carbon", activeRegion);
		expect(
			[...mistViolations, ...carbonViolations],
			"WCAG 2.2 AA critical/serious violations across V15 Mist & Carbon themes",
		).toEqual([]);
	} finally {
		await restoreAttributes(page, originalTheme, originalRegion);
	}
}

/**
 * Scan the active page across all 4 V15 visual matrix cells:
 * Mist × CN, Mist × Intl, Carbon × CN, Carbon × Intl.
 */
export async function expectNoSeriousA11yFourWay(page: Page): Promise<void> {
	const { originalTheme, originalRegion } = await page.evaluate(() => ({
		originalTheme: document.documentElement.getAttribute("data-theme"),
		originalRegion: document.documentElement.getAttribute("data-market-region"),
	}));
	const variants: ReadonlyArray<readonly [V15Theme, V15MarketRegion]> = [
		["mist", "cn"],
		["mist", "intl"],
		["carbon", "cn"],
		["carbon", "intl"],
	];
	try {
		const allViolations: A11yViolationSummary[] = [];
		for (const [theme, region] of variants) {
			await applyVariant(page, theme, region);
			const violations = await scanCurrentVariant(page, theme, region);
			allViolations.push(...violations);
		}
		expect(
			allViolations,
			"WCAG 2.2 AA critical/serious violations across 4-way V15 matrix (Mist/Carbon × CN/Intl)",
		).toEqual([]);
	} finally {
		await restoreAttributes(page, originalTheme, originalRegion);
	}
}
