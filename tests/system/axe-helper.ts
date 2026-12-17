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

/**
 * Placeholder text is invisible to axe: measure it directly, in both V15 themes, against WCAG AA
 * 4.5:1 on whatever surface the field sits on. Fails naming every placeholder that falls short,
 * and when a theme does not measure the same fields as the other. Returns how many placeholders
 * were measured, so a caller can tell a pass with nothing to check from a real one.
 */
export async function expectReadablePlaceholdersBothThemes(page: Page): Promise<number> {
	const { originalTheme, originalRegion } = await page.evaluate(() => ({
		originalTheme: document.documentElement.getAttribute("data-theme"),
		originalRegion: document.documentElement.getAttribute("data-market-region"),
	}));
	const activeRegion: V15MarketRegion = originalRegion === "intl" ? "intl" : "cn";
	const scanPlaceholders = (): Promise<{ low: string[]; measured: number }> =>
		page.evaluate(() => {
			// Canvas resolves any CSS colour (oklch included) to sRGB bytes, alpha included.
			const context = document.createElement("canvas").getContext("2d");
			if (!context) throw new Error("No canvas 2D context: placeholder contrast cannot be measured");
			const rgba = (color: string): [number, number, number, number] => {
				context.clearRect(0, 0, 1, 1);
				context.fillStyle = color;
				context.fillRect(0, 0, 1, 1);
				const [r, g, b, a] = context.getImageData(0, 0, 1, 1).data;
				return [r ?? 0, g ?? 0, b ?? 0, (a ?? 255) / 255];
			};
			const luminance = (rgb: readonly [number, number, number]): number => {
				const [rs, gs, bs] = rgb.map((channel) => {
					const s = channel / 255;
					return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
				}) as [number, number, number];
				return 0.2126 * rs + 0.7152 * gs + 0.0722 * bs;
			};
			const surfaceOf = (element: Element): [number, number, number] => {
				for (let node: Element | null = element; node; node = node.parentElement) {
					const painted = rgba(getComputedStyle(node).backgroundColor);
					if (painted[3] > 0) return [painted[0], painted[1], painted[2]];
				}
				return [255, 255, 255];
			};
			const low: string[] = [];
			let measured = 0;
			for (const field of document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>(
				"input[placeholder], textarea[placeholder]",
			)) {
				const box = field.getBoundingClientRect();
				const style = getComputedStyle(field);
				if (box.width <= 1 || box.height <= 1 || style.visibility === "hidden") continue;
				measured += 1;
				const text = rgba(getComputedStyle(field, "::placeholder").color);
				const surface = surfaceOf(field);
				const blended = [0, 1, 2].map(
					(index) => (text[3] ?? 1) * (text[index] ?? 0) + (1 - (text[3] ?? 1)) * (surface[index] ?? 0),
				) as [number, number, number];
				const textLuminance = luminance(blended);
				const surfaceLuminance = luminance(surface);
				const ratio =
					(Math.max(textLuminance, surfaceLuminance) + 0.05) / (Math.min(textLuminance, surfaceLuminance) + 0.05);
				if (ratio < 4.5) low.push(`"${field.getAttribute("placeholder")}" ${ratio.toFixed(2)}:1`);
			}
			return { low, measured };
		});
	try {
		let measured: number | undefined;
		for (const theme of ["mist", "carbon"] as const) {
			await applyVariant(page, theme, activeRegion);
			const scan = await scanPlaceholders();
			expect(scan.low, `${theme} placeholder contrast`).toEqual([]);
			if (measured === undefined) measured = scan.measured;
			else expect(scan.measured, `${theme} measured the same placeholder fields as mist`).toBe(measured);
		}
		return measured ?? 0;
	} finally {
		await restoreAttributes(page, originalTheme, originalRegion);
	}
}
