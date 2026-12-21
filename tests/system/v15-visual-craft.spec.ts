import { expect, test } from "@playwright/test";
import routeManifest from "../../apps/web/src/config/route-manifest.json" with { type: "json" };
import { expectNoSeriousA11yBothThemes } from "./axe-helper";
import { captureBrowserErrors, requiredEnvironment } from "./test-helpers";

const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");
const MAOTAI_ID = 100001;

test.describe("Stage S3 V15 17-Route Visual Craft, Geometry & DOM Regression Gates", () => {
	test("All 17 authoritative routes pass 1366x768 Mist/Carbon craft, single h1, 0 horizontal overflow, 0 nested rounded cards, 0 native checkboxes/date inputs, 0 >=400 HTTP, and S3 layout invariants", async ({
		page,
	}) => {
		test.setTimeout(180_000);
		const browserErrors = captureBrowserErrors(page);
		const httpFailures: string[] = [];
		page.on("response", (response) => {
			if (response.status() >= 400) {
				httpFailures.push(`${response.status()} ${new URL(response.url()).pathname}`);
			}
		});

		await page.setViewportSize({ width: 1366, height: 768 });

		// 1. Instrument chart 1366x768 geometry: compact 2-row toolbar (<= 96px) & ChartCockpit >= 500px
		await page.goto(`${webOrigin}/instruments/${MAOTAI_ID}?tab=chart&observeDate=2026-06-05`, {
			waitUntil: "networkidle",
		});
		await expect(page.getByText("内部 ID")).toHaveCount(0);
		const toolbarBox = await page.getByTestId("instrument-chart-two-row-toolbar").boundingBox();
		expect(toolbarBox).not.toBeNull();
		expect(toolbarBox!.height, "instrument chart 2-row toolbar compact height").toBeLessThanOrEqual(96);
		const chartRegion = page
			.locator('[data-testid="chart-cockpit"], [data-chart-interaction-contract^="instrument-candles-"]')
			.first();
		await expect(chartRegion).toBeVisible();
		const chartBox = await chartRegion.boundingBox();
		expect(chartBox).not.toBeNull();
		expect(chartBox!.height).toBeGreaterThanOrEqual(500);

		// 2. Verify 4 distinct computed surface elevation tokens in both Mist and Carbon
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

		// 3. Full 17-route visual craft & DOM hygiene sweep from single-source route-manifest.json
		expect(routeManifest.productRoutes).toHaveLength(17);
		for (const route of routeManifest.productRoutes) {
			await page.goto(`${webOrigin}${route.e2ePath}`, { waitUntil: "networkidle" });
			await expect(page.locator("#root"), `route ${route.id} rendered`).not.toBeEmpty();
			await expect(page.getByText("Not Found"), `route ${route.id} not 404`).toHaveCount(0);

			const craftAudit = await page.evaluate(() => {
				const visible = (el: Element) => {
					const box = el.getBoundingClientRect();
					return box.width > 1 && box.height > 1;
				};
				const headings = [...document.querySelectorAll("h1,h2,h3,h4,h5,h6")]
					.filter(visible)
					.map((el) => Number(el.tagName[1]));
				const h1Count = headings.filter((lvl) => lvl === 1).length;
				const skippedHeading = headings.some((lvl, idx) => lvl > (headings[idx - 1] ?? 0) + 1);
				const overflowPx = document.documentElement.scrollWidth - window.innerWidth;

				const main = document.querySelector("main") ?? document.body;
				const nativeDateInputs = [...main.querySelectorAll('input[type="date"]')].filter(visible).length;
				const nativeCheckboxes = [...main.querySelectorAll('input[type="checkbox"]')].filter(visible).length;

				// Detect nested rounded cards (rounded >= 6px with visible border nested inside another rounded bordered card)
				const isRoundedCard = (el: Element) => {
					const style = window.getComputedStyle(el);
					const radius = Number.parseFloat(style.borderTopLeftRadius || "0");
					const borderW = Number.parseFloat(style.borderTopWidth || "0");
					const box = el.getBoundingClientRect();
					return radius >= 6 && borderW >= 1 && box.width >= 160 && box.height >= 80;
				};
				let nestedRoundedCards = 0;
				const candidates = [...main.querySelectorAll("section, article, div")].filter(isRoundedCard);
				for (const el of candidates) {
					let parent = el.parentElement;
					while (parent && parent !== main) {
						if (isRoundedCard(parent)) {
							nestedRoundedCards += 1;
							break;
						}
						parent = parent.parentElement;
					}
				}

				const scrollRatio = document.documentElement.scrollHeight / Math.max(window.innerHeight, 1);
				const figures = [...main.querySelectorAll(".ditto-figure")].filter(visible);
				const minFigureFontPx =
					figures.length > 0
						? Math.min(...figures.map((el) => Number.parseFloat(window.getComputedStyle(el).fontSize || "0")))
						: null;
				const bodyText = main.textContent ?? "";
				const rawEnumLeak = /\b(?:not_initialized|circuit_open|missing_expected_session)\b/.test(bodyText);

				return {
					h1Count,
					skippedHeading,
					headings,
					overflowPx,
					nativeDateInputs,
					nativeCheckboxes,
					nestedRoundedCards,
					scrollRatio,
					minFigureFontPx,
					rawEnumLeak,
				};
			});

			expect(craftAudit.h1Count, `${route.id} single visible h1`).toBe(1);
			expect(craftAudit.skippedHeading, `${route.id} heading levels ${craftAudit.headings.join(",")}`).toBe(false);
			expect(craftAudit.overflowPx, `${route.id} zero horizontal overflow`).toBeLessThanOrEqual(2);
			expect(craftAudit.nativeDateInputs, `${route.id} zero native date inputs`).toBe(0);
			expect(craftAudit.nativeCheckboxes, `${route.id} zero native checkboxes`).toBe(0);
			expect(craftAudit.nestedRoundedCards, `${route.id} zero nested rounded cards`).toBe(0);
			expect(craftAudit.rawEnumLeak, `${route.id} zero raw backend enum leak`).toBe(false);
			if (craftAudit.minFigureFontPx !== null) {
				expect(craftAudit.minFigureFontPx, `${route.id} hero .ditto-figure >= 28px`).toBeGreaterThanOrEqual(28);
			}

			if (route.id === "/system") {
				expect(craftAudit.scrollRatio, "/system default overview single-screen height ratio").toBeLessThanOrEqual(1.25);
			}
			if (route.id === "/system/settings") {
				await expect(
					page.getByTestId("settings-live-corner-preview"),
					"/system/settings right live preview immediately visible",
				).toBeVisible();
			}

			await expectNoSeriousA11yBothThemes(page);
		}

		// 4. Historical QueryClock 2px amber horizon rule visible when stepping back
		await page.goto(`${webOrigin}/`, { waitUntil: "networkidle" });
		await page.getByTestId("query-clock-pill").click();
		await page.getByTestId("query-clock-step-prev").click();
		await expect(page.getByTestId("query-clock-time-travel-banner")).toBeVisible();
		await page.keyboard.press("Escape");
		await page.getByTestId("query-clock-banner-return-live").click();

		expect(httpFailures, "0 HTTP >= 400 across all 17 routes").toEqual([]);
		expect(browserErrors.filter((line) => !line.includes("status of 422"))).toEqual([]);
	});
});
