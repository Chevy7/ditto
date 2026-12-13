import AxeBuilder from "@axe-core/playwright";
import { expect, type Page } from "@playwright/test";

export interface A11yViolationSummary {
	readonly theme: "dark" | "light";
	readonly id: string;
	readonly impact: string;
	readonly help: string;
	readonly nodes: readonly string[];
}

async function scanCurrentTheme(
	page: Page,
	theme: "dark" | "light",
): Promise<A11yViolationSummary[]> {
	const result = await new AxeBuilder({ page })
		.withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
		.analyze();
	return result.violations
		.filter((v) => ["critical", "serious"].includes(v.impact ?? ""))
		.map((v) => ({
			theme,
			id: v.id,
			impact: v.impact ?? "unknown",
			help: v.help,
			nodes: v.nodes.slice(0, 3).map((n) => `${n.target.join(" ")} :: ${n.failureSummary ?? ""}`),
		}));
}

async function applyTheme(page: Page, theme: "dark" | "light"): Promise<void> {
	await page.evaluate(async (nextTheme: "dark" | "light") => {
		let style = document.getElementById("__axe-settle-transitions");
		if (!style) {
			style = document.createElement("style");
			style.id = "__axe-settle-transitions";
			style.textContent = "*, *::before, *::after { transition-duration: 0s !important; }";
			document.head.appendChild(style);
		}
		if (nextTheme === "light") {
			document.documentElement.setAttribute("data-theme", "light");
		} else {
			document.documentElement.removeAttribute("data-theme");
		}
		// Force synchronous reflow so resting Dark/Light colors are committed before axe runs.
		void document.documentElement.offsetHeight;
		await new Promise<void>((resolve) => {
			requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
		});
	}, theme);
}

/**
 * Scan the active page with @axe-core/playwright in BOTH Graphite G Dark and
 * Light themes, restoring the original theme attribute afterward. Fails on any
 * WCAG 2.2 AA critical or serious violation.
 */
export async function expectNoSeriousA11yBothThemes(page: Page): Promise<void> {
	const originalTheme = await page.evaluate(
		() => document.documentElement.getAttribute("data-theme"),
	);
	try {
		await applyTheme(page, "dark");
		const darkViolations = await scanCurrentTheme(page, "dark");
		await applyTheme(page, "light");
		const lightViolations = await scanCurrentTheme(page, "light");
		expect(
			[...darkViolations, ...lightViolations],
			"WCAG 2.2 AA critical/serious violations across Dark & Light themes",
		).toEqual([]);
	} finally {
		await page.evaluate((prev: string | null) => {
			document.getElementById("__axe-settle-transitions")?.remove();
			if (prev === null) {
				document.documentElement.removeAttribute("data-theme");
			} else {
				document.documentElement.setAttribute("data-theme", prev);
			}
		}, originalTheme);
	}
}
