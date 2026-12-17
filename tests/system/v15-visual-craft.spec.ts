import { expect, test } from "@playwright/test";
import { expectNoSeriousA11yBothThemes } from "./axe-helper";
import { captureBrowserErrors, requiredEnvironment } from "./test-helpers";

const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");
const MAOTAI_ID = 100001;

test.describe("Stage A2C V15 Visual Craft, Geometry & Token Runtime Gates", () => {
	test("1366x768 & 1536x920 geometry: ChartCockpit >=520px on /instruments/$id, zero horizontal overflow, 4 distinct surface colors, 0 Axe violations across Mist & Carbon", async ({
		page,
	}) => {
		test.setTimeout(90_000);
		const browserErrors = captureBrowserErrors(page);

		// Verify 1366x768 viewport on /instruments/$id lifts ChartCockpit >=520px with no raw internal ID
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/instruments/${MAOTAI_ID}?tab=chart&observeDate=2026-06-05`, {
			waitUntil: "networkidle",
		});

		await expect(page.getByText("内部 ID")).toHaveCount(0);
		const chartRegion = page
			.locator('[data-testid="chart-cockpit"], [data-chart-interaction-contract^="instrument-candles-"]')
			.first();
		await expect(chartRegion).toBeVisible();
		const chartBox = await chartRegion.boundingBox();
		expect(chartBox).not.toBeNull();
		expect(chartBox!.height).toBeGreaterThanOrEqual(520);

		// Verify 4 distinct computed surface elevation tokens in both Mist and Carbon
		for (const theme of ["mist", "carbon"] as const) {
			await page.evaluate((nextTheme) => {
				document.documentElement.setAttribute("data-theme", nextTheme);
			}, theme);
			const surfaceValues = await page.evaluate(() => {
				const styles = window.getComputedStyle(document.documentElement);
				const probe = (varName: string) => {
					const el = document.createElement("div");
					el.style.backgroundColor = `var(${varName})`;
					document.body.appendChild(el);
					const resolved = window.getComputedStyle(el).backgroundColor;
					el.remove();
					return resolved;
				};
				const names =
					document.documentElement.getAttribute("data-theme") === "carbon"
						? ["--surface-app", "--surface-panel-base", "--surface-panel-elevated", "--surface-overlay"]
						: ["--surface-canvas", "--surface-app", "--surface-panel-base", "--surface-panel-elevated"];
				return names.map((name) => ({ name, raw: styles.getPropertyValue(name).trim(), rgb: probe(name) }));
			});
			const distinctRgb = new Set(surfaceValues.map((s) => s.rgb));
			expect(distinctRgb.size, `theme=${theme} computed distinct surfaces`).toBe(4);
		}
		await page.evaluate(() => {
			document.documentElement.setAttribute("data-theme", "mist");
		});

		// Verify 1536x920 zero horizontal overflow + Mist/Carbon Axe on core redesigned routes
		await page.setViewportSize({ width: 1536, height: 920 });
		for (const path of [
			"/",
			`/instruments/${MAOTAI_ID}?tab=chart&observeDate=2026-06-05`,
			"/portfolio/signals",
			"/portfolio/review?account_id=manual-n3-primary&account_kind=manual&start_date=2026-06-01&end_date=2026-06-05",
			"/portfolio/accounts?tab=manual&account_id=manual-n3-primary",
			"/system",
			"/system/settings",
		]) {
			await page.goto(`${webOrigin}${path}`, { waitUntil: "networkidle" });
			const overflowPx = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
			expect(overflowPx, `zero horizontal overflow on ${path}`).toBeLessThanOrEqual(2);
			await expectNoSeriousA11yBothThemes(page);
		}

		expect(browserErrors.filter((line) => !line.includes("status of 422"))).toEqual([]);
	});
});
