import { expect, type Page, test } from "@playwright/test";
import routeManifest from "../../apps/web/src/config/route-manifest.json" with { type: "json" };
import { expectNoSeriousA11yBothThemes } from "./axe-helper";
import { captureBrowserErrors, requiredEnvironment } from "./test-helpers";
import {
	analyzePriceTagImageContrast,
	auditPriceTagStripPills,
	evaluateClipChain,
	runDomVisualCraftAudit,
	runSvgTextFontSizeAudit,
	validateEtfTopNRankingPurity,
	validateExplicitPlanIdentity,
	validateHistogramTailBinFocus,
	validateReplayHighlightSync,
	validateStartingCashHonesty,
	validateStudyScopeHonesty,
	validateValuationHonesty,
} from "./visual-craft-audit";

const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");
const apiOrigin = requiredEnvironment("DITTO_SYSTEM_API_ORIGIN");
const API_HEADERS = { "X-Ditto-API-Contract-Version": "v1" } as const;

const MAOTAI_ID = 100001;
const QDII_ETF_ID = 200001;

const VIEWPORTS = [
	{ width: 1366, height: 768, label: "1366x768" },
	{ width: 1536, height: 920, label: "1536x920" },
] as const;

const THEMES = ["mist", "carbon"] as const;

async function applyThemeAndSettle(page: Page, theme: "mist" | "carbon"): Promise<void> {
	await page.evaluate(async (nextTheme) => {
		document.documentElement.setAttribute("data-theme", nextTheme);
		void document.documentElement.offsetHeight;
		await document.fonts?.ready;
		await new Promise<void>((resolve) => {
			requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
		});
	}, theme);
}

function isRecord(value: unknown): value is Record<string, unknown> {
	return typeof value === "object" && value !== null && !Array.isArray(value);
}

function readRecord(obj: Record<string, unknown>, key: string): Record<string, unknown> {
	const value = obj[key];
	if (!isRecord(value)) {
		throw new Error(`Expected object field '${key}'`);
	}
	return value;
}

function readFiniteNumber(obj: Record<string, unknown>, key: string): number {
	const value = obj[key];
	if (typeof value !== "number" || !Number.isFinite(value)) {
		throw new Error(`Expected finite numeric field '${key}', got ${String(value)}`);
	}
	return value;
}

function readFiniteDecimal(obj: Record<string, unknown>, key: string): number {
	const value = obj[key];
	const parsed = typeof value === "number" ? value : typeof value === "string" && value.trim() !== "" ? Number(value) : Number.NaN;
	if (!Number.isFinite(parsed)) {
		throw new Error(`Expected finite decimal field '${key}', got ${String(value)}`);
	}
	return parsed;
}

function parseCurrencyFromText(text: string): number {
	const match = /¥\s*([−-]?[\d,]+(?:\.\d+)?)/.exec(text);
	if (!match?.[1]) {
		throw new Error(`Expected currency figure (¥...) in text: ${text}`);
	}
	const normalized = match[1].replaceAll(",", "").replace("−", "-");
	const parsed = Number(normalized);
	if (!Number.isFinite(parsed)) {
		throw new Error(`Parsed non-finite currency figure from: ${text}`);
	}
	return parsed;
}

async function collectClipState(page: Page, selector: string, viewportHeight: number) {
	return page.evaluate(
		({ sel, vpH }) => {
			const el = document.querySelector(sel);
			if (!el) return null;
			const rect = el.getBoundingClientRect();
			const toRect = (r: DOMRect) => ({
				top: r.top,
				left: r.left,
				right: r.right,
				bottom: r.bottom,
				width: r.width,
				height: r.height,
			});

			const elPos = window.getComputedStyle(el).position;
			const ancestors: Array<{
				label: string;
				rect: { top: number; left: number; right: number; bottom: number; width: number; height: number };
				overflowY: string;
				overflowX: string;
			}> = [];
			let cur = el.parentElement;
			let escapedToViewport = elPos === "fixed";
			while (cur && cur !== document.body && !escapedToViewport) {
				const st = window.getComputedStyle(cur);
				ancestors.push({
					label: `${cur.tagName.toLowerCase()}[data-slot="${cur.getAttribute("data-slot") ?? ""}"][data-testid="${cur.getAttribute("data-testid") ?? ""}"]`,
					rect: toRect(cur.getBoundingClientRect()),
					overflowY: st.overflowY,
					overflowX: st.overflowX,
				});
				if (st.position === "fixed") {
					escapedToViewport = true;
				}
				cur = cur.parentElement;
			}

			const fixedOccluders: Array<{
				label: string;
				rect: { top: number; left: number; right: number; bottom: number; width: number; height: number };
			}> = [];
			for (const node of document.querySelectorAll("footer, [role='status'], [data-testid='status-bar'], header")) {
				if (node.contains(el) || el.contains(node)) continue;
				const st = window.getComputedStyle(node);
				if (st.position !== "fixed" && st.position !== "sticky") continue;
				const r = node.getBoundingClientRect();
				if (r.width <= 0 || r.height <= 0) continue;
				// Only bottom-docked bars act as bottom occluders
				if (r.top >= vpH * 0.65) {
					fixedOccluders.push({
						label: `${node.tagName.toLowerCase()}[data-testid="${node.getAttribute("data-testid") ?? ""}"]`,
						rect: toRect(r),
					});
				}
			}

			return {
				elementRect: toRect(rect),
				ancestors,
				fixedOccluders,
			};
		},
		{ sel: selector, vpH: viewportHeight },
	);
}

// Synthetic lake price scale triggers the offline L1 intraday TCA calibration guard (422)
// documented in tests/system/fixtures/n3_v15_workbench_app.py:1291.
function isExpectedOfflineTca422(line: string): boolean {
	return line.includes("status of 422");
}

test("switching palettes never interpolates calendar text against a new background", async ({ page }) => {
	await page.goto(`${webOrigin}/markets/calendar`, { waitUntil: "networkidle" });
	await expect(page.locator("main")).toBeVisible();
	for (const theme of ["carbon", "mist"]) {
		const colors = await page.getByTestId(`theme-pair-${theme}`).evaluate((button) => {
			if (!(button instanceof HTMLButtonElement)) throw new Error("Expected a theme switch button");
			button.click();
			return document.getAnimations().filter((a) =>
				a instanceof CSSTransition && a.transitionProperty.includes("color") &&
				a.effect instanceof KeyframeEffect && a.effect.target?.closest("main")
			).length;
		});
		await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
		expect(colors).toBe(0);
	}
});

test("count only exposed text, including the visible portion beside a fixed overlay", async ({ page }) => {
	await page.setContent(`<style>body{margin:0}main{margin-top:100px;font:14px/22px sans-serif}span{font-size:12px}</style>
<main>
<div>完整<span style="opacity:0">透明</span></div>
<div style="height:22px;overflow:hidden"><div>第一行</div><span>裁剪</span></div>
<span style="position:absolute;top:180px;left:20px">浮层遮住</span>
<span style="position:absolute;top:220px;left:0">保留左侧可见读数</span>
</main>
<div style="position:fixed;top:180px;left:20px;width:240px;height:64px;background:black"></div>`);
	const { typography } = await page.evaluate(runDomVisualCraftAudit, 736);
	expect(typography.totalCount).toBe(3);
	expect(typography.smallCount).toBe(1);
	expect(typography.sampleSmall[0]).toContain("保留左侧");
});

test.describe("Batch C5 V15 68-Screen Visual Craft, Clip-Chain, Typography, Contrast & Self-Test Gates", () => {
	test("1. C5.1 & C5.2: 68 base screens (17 routes x Mist/Carbon x 1366x768 & 1536x920) pass hygiene, jargon/UTC purge, scroll ratios, clip bounds, Axe AA, and <=45% <=12px typography", async ({
		page,
	}) => {
		test.setTimeout(300_000);
		const browserErrors = captureBrowserErrors(page);
		const httpFailures: string[] = [];
		page.on("response", (response) => {
			if (response.status() >= 400) {
				httpFailures.push(`${response.status()} ${new URL(response.url()).pathname}`);
			}
		});

		expect(routeManifest.productRoutes).toHaveLength(17);

		// Verify 4 distinct computed surface elevation tokens in both Mist and Carbon
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/instruments/${MAOTAI_ID}?tab=chart&observeDate=2026-06-05`, {
			waitUntil: "networkidle",
		});
		for (const theme of THEMES) {
			await applyThemeAndSettle(page, theme);
			const distinctCount = await page.evaluate(() => {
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
				return new Set(names.map(probe)).size;
			});
			expect(distinctCount, `theme=${theme} distinct surface elevations`).toBe(4);
		}
		await applyThemeAndSettle(page, "mist");

		const typoTotals = new Map<
			string,
			{ small: number; total: number; perRoute: Array<{ route: string; small: number; total: number; ratio: number }> }
		>();
		for (const vp of VIEWPORTS) {
			for (const theme of THEMES) {
				typoTotals.set(`${theme}@${vp.label}`, { small: 0, total: 0, perRoute: [] });
			}
		}

		let measuredScreens = 0;

		for (const vp of VIEWPORTS) {
			await page.setViewportSize({ width: vp.width, height: vp.height });
			const viewportMaxBottom = vp.height - 28 - 4; // 736 @ 768h, 888 @ 920h

			for (const route of routeManifest.productRoutes) {
				await page.goto(`${webOrigin}${route.e2ePath}`, { waitUntil: "networkidle" });
				// Fix the business sample before either width is captured. The saved observation otherwise leaks into the second width.
				if (route.id === "/markets/screener") {
					await page.getByLabel("选股观察日").fill("2026-06-05");
					await page.getByLabel("选股观察日").blur();
					await expect(page.getByTestId("ditto-table-row").first()).toBeVisible();
				}
				await expect(page.locator("#root"), `route ${route.id} @ ${vp.label} rendered`).not.toBeEmpty();
				await expect(page.getByText("Not Found"), `route ${route.id} @ ${vp.label} not 404`).toHaveCount(0);

				for (const theme of THEMES) {
					const key = `base-${route.id.replace(/[^a-z0-9-]+/gi, "_")}-${vp.label}-${theme}`;
					await page.getByTestId(`theme-pair-${theme}`).click();
					await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
					await test.info().attach(`arrival-${key}`, { body: await page.screenshot(), contentType: "image/png" });
					await applyThemeAndSettle(page, theme);
					const audit = await page.evaluate(runDomVisualCraftAudit, viewportMaxBottom);
					await test
						.info()
						.attach(key, { body: await page.screenshot({ animations: "disabled" }), contentType: "image/png" });
					await test.info().attach(`${key}-audit`, {
						body: JSON.stringify({ route: route.id, path: route.e2ePath, theme, viewport: vp, ...audit }),
						contentType: "application/json",
					});
					measuredScreens += 1;

					const tag = `${route.id} [${theme} ${vp.label}]`;
					expect(audit.h1Count, `${tag} single visible h1`).toBe(1);
					expect(audit.titlePx, tag).toBeGreaterThanOrEqual(20);
					expect(audit.titlePx, tag).toBeLessThanOrEqual(24);
					expect(audit.skippedHeading, `${tag} heading levels ${audit.headings.join(",")}`).toBe(false);
					expect(audit.overflowPx, `${tag} zero horizontal overflow`).toBeLessThanOrEqual(2);
					expect(audit.nativeDateInputs, `${tag} zero native date inputs`).toBe(0);
					expect(audit.nativeCheckboxes, `${tag} zero native checkboxes`).toBe(0);
					expect(audit.nestedRoundedCards, `${tag} zero nested rounded cards`).toBe(0);
					expect(audit.jargonHits, `${tag} zero banned engineering jargon`).toEqual([]);
					expect(audit.rawEnumHits, `${tag} zero raw backend enum leaks`).toEqual([]);
					expect(audit.rawUtcHits, `${tag} zero raw UTC timestamps`).toEqual([]);
					expect(audit.svgTextFont.passed, `${tag} SVG CTM text font-size >= 11.95px: ${audit.svgTextFont.reason}`).toBe(
						true,
					);
					if (audit.minFigureFontPx !== null) {
						expect(audit.minFigureFontPx, `${tag} hero .ditto-figure >= 28px`).toBeGreaterThanOrEqual(28);
					}

					if (route.id === "/system") {
						expect(
							audit.maxPrimaryPanelRatio,
							`${tag} /system inner scroll ratio (${JSON.stringify(audit.scrollPanels)})`,
						).toBeLessThanOrEqual(1.25);
					}
					if (route.id === "/system/settings") {
						await expect(
							page.getByTestId("settings-live-corner-preview"),
							`${tag} right preview visible`,
						).toBeVisible();
					}

					const bucket = typoTotals.get(`${theme}@${vp.label}`);
					if (!bucket) throw new Error(`Missing typography bucket for ${theme}@${vp.label}`);
					bucket.small += audit.typography.smallCount;
					bucket.total += audit.typography.totalCount;
					bucket.perRoute.push({
						route: route.id,
						small: audit.typography.smallCount,
						total: audit.typography.totalCount,
						ratio: audit.typography.ratio,
					});
				}

				// Run Axe WCAG 2.2 AA on both themes at BOTH 1366x768 and 1536x920 (all 68 base screens)
				await expectNoSeriousA11yBothThemes(page);

				// Measure populated rows separately from the unmodified 68 entry screens.
				if (route.id === "/markets/screener" || route.id === "/portfolio/accounts") {
					const screener = route.id === "/markets/screener";
					if (!screener) {
						await page.goto(`${webOrigin}/portfolio/accounts?tab=manual&account_id=manual-n3-primary`, {
							waitUntil: "networkidle",
						});
					}
					const firstRow = page.getByTestId("ditto-table-row").first();
					await expect(firstRow).toBeVisible();
					const maxY = screener ? 145 : 380;
					for (const theme of THEMES) {
						await applyThemeAndSettle(page, theme);
						const key = `${screener ? "rank" : "positions"}-${vp.label}-${theme}`;
						const rect = await firstRow.boundingBox();
						await test
							.info()
							.attach(key, { body: await page.screenshot({ animations: "disabled" }), contentType: "image/png" });
						await test.info().attach(`${key}-geometry`, {
							body: JSON.stringify({ rect, maxY, text: await firstRow.innerText() }),
							contentType: "application/json",
						});
						expect(rect, key).not.toBeNull();
						expect(rect?.y, key).toBeLessThanOrEqual(maxY);
					}
				}
			}
		}

		expect(measuredScreens, "68 base screens measured").toBe(68);

		// Report ALL 17 per-route deduplicated <= 12px typography counts per (theme, viewport) group
		for (const [key, bucket] of typoTotals.entries()) {
			const groupRatio = bucket.total > 0 ? bucket.small / bucket.total : 0;
			const allRoutesSummary = [...bucket.perRoute]
				.sort((a, b) => b.small - a.small)
				.map((r) => `${r.route}:${r.small}/${r.total}`)
				.join(", ");
			console.info(
				`[C5-typo] ${key}: ${bucket.small}/${bucket.total} = ${(groupRatio * 100).toFixed(1)}% (${allRoutesSummary})`,
			);
			expect(
				groupRatio,
				`C5.2 <=12px ratio for ${key}: ${bucket.small}/${bucket.total} = ${(groupRatio * 100).toFixed(1)}% (${allRoutesSummary})`,
			).toBeLessThanOrEqual(0.45);
		}

		expect(httpFailures, "0 HTTP >= 400 across all 68 base screens").toEqual([]);
		expect(browserErrors.filter((line) => !isExpectedOfflineTca422(line))).toEqual([]);
	});

	test("2. C5.1, C5.2 & C5.4: stateful core frames, real clip-chain bounds, inner scroll ratios, Canvas price-tag pill contrast >=4.5:1, and real DOM/API domain honesty", async ({
		page,
	}) => {
		test.setTimeout(180_000);
		const browserErrors = captureBrowserErrors(page);
		const httpFailures: string[] = [];
		page.on("response", (response) => {
			if (response.status() >= 400) {
				const path = new URL(response.url()).pathname;
				if (response.status() === 422 && path.includes("intraday-tca")) return;
				httpFailures.push(`${response.status()} ${path}`);
			}
		});

		// A. /instruments/100001 chart geometry + 4-edge/occluder clip chain at both viewports + real pill interior contrast
		const planChart=`${webOrigin}/instruments/${MAOTAI_ID}?tab=chart&source=signals&observeDate=2026-06-05&account_id=manual-n3-primary&plan_id=plan-n3-exit-700&plan_version=1`;
        const chartSelector = `[data-chart-interaction-contract="instrument-candles-${MAOTAI_ID}"]`;
        for (const vp of VIEWPORTS) {
			await page.setViewportSize({ width: vp.width, height: vp.height });
			await page.goto(planChart, {
				waitUntil: "networkidle",
			});
			const maxBottom = vp.height - 28 - 4;
			const clipReport = await collectClipState(page, chartSelector, vp.height);
			expect(clipReport, `chart clipReport @ ${vp.label}`).not.toBeNull();
			const chartClip = evaluateClipChain({
				elementRect: clipReport!.elementRect,
				clipAncestors: clipReport!.ancestors,
				viewportMaxBottom: maxBottom,
				viewportBounds: { minTop: 44, minLeft: 0, maxRight: vp.width, maxBottom },
				fixedOccluders: clipReport!.fixedOccluders,
			});
			expect(chartClip.ok, `chart clip-chain @ ${vp.label}: ${chartClip.reason}`).toBe(true);
		}

		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(planChart, {
			waitUntil: "networkidle",
		});
		await expect(page.getByTestId("instrument-meta-plan-progress")).toContainText("700 股");
        await expect(page.getByTestId("chart-decision-rail")).toHaveAttribute("data-object-mode","today_plan");
        await expect(page.getByText("内部 ID")).toHaveCount(0);
		const toolbarBox = await page.getByTestId("instrument-chart-two-row-toolbar").boundingBox();
		expect(toolbarBox).not.toBeNull();
		expect(toolbarBox!.height, "chart 2-row toolbar height <= 96px").toBeLessThanOrEqual(96);

		const chartHost = page.locator(chartSelector);
		await expect(chartHost).toBeVisible();
		const hostBox = await chartHost.boundingBox();
		expect(hostBox).not.toBeNull();
		expect(hostBox!.y, "chart host starts at y <= 175px at 1366x768").toBeLessThanOrEqual(175);
		expect(hostBox!.height, "chart host height >= 500px").toBeGreaterThanOrEqual(500);

		// Sample native-resolution Canvas right price-scale & top overlay pill strips (zero width>120 drop, zero stretching)
		for (const theme of THEMES) {
			await applyThemeAndSettle(page, theme);
			const stripSamples = await page.evaluate((sel) => {
				const host = document.querySelector(sel);
				if (!host) return null;
				const hostRect = host.getBoundingClientRect();
				const dpr = window.devicePixelRatio || 1;
				const probe = document.createElement("div");
				const rawBg = window.getComputedStyle(document.documentElement).getPropertyValue("--chart-bg").trim();
				probe.style.backgroundColor = rawBg || "rgb(255,255,255)";
				document.body.appendChild(probe);
				const resolvedBg = window.getComputedStyle(probe).backgroundColor;
				probe.remove();
				const rgbMatch = /rgba?\((\d+),\s*(\d+),\s*(\d+)/.exec(resolvedBg);
				const bgTuple: [number, number, number] = rgbMatch
					? [Number(rgbMatch[1]), Number(rgbMatch[2]), Number(rgbMatch[3])]
					: [255, 255, 255];

				// Group canvases by exact matching CSS rect (so layered overlays stay 1:1 native resolution)
				const groups: Array<{ rect: DOMRect; canvases: HTMLCanvasElement[] }> = [];
				for (const c of host.querySelectorAll("canvas")) {
					if (c.width < 16 || c.height < 16) continue;
					const r = c.getBoundingClientRect();
					if (r.width < 20 || r.height < 100) continue;
					const existing = groups.find(
						(g) =>
							Math.abs(g.rect.left - r.left) < 2 &&
							Math.abs(g.rect.top - r.top) < 2 &&
							Math.abs(g.rect.width - r.width) < 2 &&
							Math.abs(g.rect.height - r.height) < 2,
					);
					if (existing) existing.canvases.push(c);
					else groups.push({ rect: r, canvases: [c] });
				}

				const samples: Array<{
					label: string;
					width: number;
					height: number;
					dpr: number;
					bg: [number, number, number];
					data: number[];
				}> = [];

				for (const group of groups) {
					const isRightPriceScale =
						group.rect.left >= hostRect.left + hostRect.width * 0.65 &&
						group.rect.width >= 35 &&
						group.rect.width <= 140 &&
						group.rect.height >= 120;
					const isMainPane = group.rect.width >= hostRect.width * 0.5 && group.rect.height >= 150;
					if (!isRightPriceScale && !isMainPane) continue;

					// Sort canvases cleanly at their native pixel size; take highest-z overlay alone for main pane
					// so candles/gridlines don't pollute pill segmentation, and composite all layers for price scale.
					const targetCanvas = group.canvases[group.canvases.length - 1];
					if (!targetCanvas) continue;
					const off = document.createElement("canvas");
					off.width = targetCanvas.width;
					off.height = targetCanvas.height;
					const ctx = off.getContext("2d");
					if (!ctx) continue;
					ctx.fillStyle = resolvedBg;
					ctx.fillRect(0, 0, off.width, off.height);
					if (isRightPriceScale) {
						for (const c of group.canvases) {
							ctx.drawImage(c, 0, 0);
						}
						const img = ctx.getImageData(0, 0, off.width, off.height);
						samples.push({
							label: "right-price-scale",
							width: off.width,
							height: off.height,
							dpr,
							bg: bgTuple,
							data: Array.from(img.data),
						});
					} else {
						// Main-pane top overlay layer holds CollisionPriceLabelsOverlay pills on right margin
						ctx.drawImage(targetCanvas, 0, 0);
						const stripW = Math.min(off.width, Math.round(180 * dpr));
						const stripX = Math.max(0, off.width - stripW);
						const img = ctx.getImageData(stripX, 0, stripW, off.height);
						samples.push({
							label: "main-pane-overlay-right",
							width: stripW,
							height: off.height,
							dpr,
							bg: bgTuple,
							data: Array.from(img.data),
						});
					}
				}
				return samples;
			}, chartSelector);

			expect(stripSamples, `${theme} chart canvas strips extracted`).not.toBeNull();
			expect(stripSamples!.length, `${theme} at least one price-tag strip`).toBeGreaterThanOrEqual(1);

			let totalPillsChecked = 0;
			const pillFailures: string[] = [];
			for (const sample of stripSamples!) {
				const report = auditPriceTagStripPills(sample.data, sample.width, sample.height, {
					dpr: sample.dpr,
					compositedOverBg: sample.bg,
					threshold: 4.5,
					minContrastPixels: 8,
				});
				console.info(
					`[C5-canvas] ${theme}/${sample.label}: ${report.reason} (detected=${report.pillsDetected}, checked=${report.pillsChecked})`,
				);
				if (report.pillsChecked > 0) {
					totalPillsChecked += report.pillsChecked;
					if (!report.passed) {
						pillFailures.push(`${sample.label}: ${report.reason}`);
					}
				}
			}
			expect(totalPillsChecked, `${theme} at least one real price-tag pill verified`).toBeGreaterThanOrEqual(1);
			expect(pillFailures, `${theme} every detected price-tag pill passes >=4.5:1`).toEqual([]);
		}
		await applyThemeAndSettle(page, "mist");

		// ETF precision check (3 decimals for 0.001 tick)
		await page.goto(`${webOrigin}/instruments/${QDII_ETF_ID}?tab=chart`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("instrument-meta-price")).toContainText(/\.\d{3}/);

		// B. /portfolio/signals verify mode inner-panel scroll ratio <= 1.20
		await page.goto(`${webOrigin}/portfolio/signals`, { waitUntil: "networkidle" });
		const signalsAudit = await page.evaluate(runDomVisualCraftAudit, 736);
		expect(
			signalsAudit.maxPrimaryPanelRatio,
			`/portfolio/signals verify inner scroll ratio (${JSON.stringify(signalsAudit.scrollPanels)})`,
		).toBeLessThanOrEqual(1.2);

		// C. /portfolio/accounts manual positions first row y <= 380px (no silent skip)
		await page.goto(`${webOrigin}/portfolio/accounts?tab=manual&account_id=manual-n3-primary`, {
			waitUntil: "networkidle",
		});
		const acctRow = page.getByTestId("ditto-table-row").first();
		await expect(acctRow, "/portfolio/accounts first holding row MUST be visible").toBeVisible();
		const acctRowBox = await acctRow.boundingBox();
		expect(acctRowBox, "/portfolio/accounts first holding row bounding box").not.toBeNull();
		expect(acctRowBox!.y, "/portfolio/accounts first holding row y <= 380px").toBeLessThanOrEqual(380);

		// D. /portfolio/risk valid plan starting-cash honesty (real API + real rendered DOM!) + missing plan_id fail-closed
		const riskRes = await page.request.get(
			`${apiOrigin}/api/v1/portfolio/risk/overview?account_id=manual-n3-primary&as_of_date=2026-06-05&phase=POST_CLOSE`,
			{ headers: API_HEADERS },
		);
		expect(riskRes.ok(), "risk overview API returns 2xx").toBe(true);
		const riskEnvelope: unknown = await riskRes.json();
		if (!isRecord(riskEnvelope)) throw new Error("Expected risk overview JSON object");
		const riskData = readRecord(riskEnvelope, "data");
		const availableCash = readFiniteNumber(riskData, "available_cash_cny");
		const totalEquity = readFiniteNumber(riskData, "total_equity");

		// Cross-check positionMarketValue independently from the Manual ledger snapshot endpoint
		const ledgerRes = await page.request.get(
			`${apiOrigin}/api/v1/portfolio/accounts/manual-n3-primary/ledger?as_of_date=2026-06-05`,
			{ headers: API_HEADERS },
		);
		expect(ledgerRes.ok(), "ledger snapshot API returns 2xx").toBe(true);
		const ledgerEnvelope: unknown = await ledgerRes.json();
		if (!isRecord(ledgerEnvelope)) throw new Error("Expected ledger JSON object");
		const ledgerData = readRecord(ledgerEnvelope, "data");
		const ledgerSnap = readRecord(ledgerData, "snapshot");
		const ledgerPositions = ledgerSnap["positions"];
		if (!Array.isArray(ledgerPositions)) throw new Error("Expected snapshot.positions array");
		const independentPosValue = ledgerPositions.reduce<number>((sum, pos) => {
			if (!isRecord(pos)) throw new Error("Invalid ledger position row");
			return sum + readFiniteDecimal(pos, "market_value");
		}, 0);

		await page.goto(
			`${webOrigin}/portfolio/risk?account_id=manual-n3-primary&plan_id=plan-n3-exit-700&as_of_date=2026-06-05`,
			{ waitUntil: "networkidle" },
		);
		await expect(page.getByTestId("risk-context-anomaly-banner")).toContainText("缺少时相");
		await expect(page.getByTestId("risk-starting-cash-basis")).toHaveCount(0);
		const focusedRequest = page.waitForRequest(
			(r) => r.method() === "POST" && r.url().endsWith("/portfolio/signals/batch-simulate"),
		);
		await page.goto(
			`${webOrigin}/portfolio/risk?account_id=manual-n3-primary&plan_id=plan-n3-exit-700&as_of_date=2026-06-05&phase=POST_CLOSE`,
			{ waitUntil: "networkidle" },
		);
		const startingCashNode = page.getByTestId("risk-starting-cash-basis");
		await expect(startingCashNode, "valid plan starting cash basis rendered").toBeVisible();
		const displayedStartingCash = parseCurrencyFromText(await startingCashNode.innerText());
		const cashCheck = validateStartingCashHonesty({
			availableCash,
			positionMarketValue: independentPosValue,
			totalEquity,
			displayedStartingCash,
			tolerance: 1,
		});
		expect(cashCheck.passed, cashCheck.reason).toBe(true);

		const validPlanMissingAlert = await page.getByTestId("risk-missing-explicit-plan").isVisible();
		const pressed = page.locator('[data-testid="risk-same-origin-section"] button[aria-pressed="true"]');
		await expect(pressed).toHaveCount(1);
		await expect(pressed).toHaveText(/贵州茅台.*卖出 700 股/);
		await expect(page.getByTestId("risk-focus")).toHaveText(/贵州茅台 600519.*卖出 700 股/);
		const focus = (await focusedRequest).postDataJSON();
		expect(focus).toMatchObject({
			focus_instrument_id: MAOTAI_ID,
			items: [{ plan_id: "plan-n3-exit-700", expected_plan_version: 1 }],
		});
		const validPlanFocused = focus.focus_plan_id;
		const validIdentityCheck = validateExplicitPlanIdentity({
			requestedPlanId: "plan-n3-exit-700",
			activePlanIds: ["plan-n3-exit-700", "plan-n3-buy-smic"],
			focusedPlanId: validPlanFocused,
			missingPlanAlertVisible: validPlanMissingAlert,
		});
		expect(validIdentityCheck.passed, validIdentityCheck.reason).toBe(true);

		// Stale/missing plan_id: inspect real DOM to ensure same-origin plan section did NOT fall back
		await page.goto(
			`${webOrigin}/portfolio/risk?account_id=manual-n3-primary&plan_id=plan-missing-c5&as_of_date=2026-06-05&phase=POST_CLOSE`,
			{ waitUntil: "networkidle" },
		);
		const missingAlertVisible = await page.getByTestId("risk-missing-explicit-plan").isVisible();
		const fallbackSectionCount = await page.getByTestId("risk-same-origin-section").count();
		const identityCheck = validateExplicitPlanIdentity({
			requestedPlanId: "plan-missing-c5",
			activePlanIds: ["plan-n3-exit-700", "plan-n3-buy-smic"],
			focusedPlanId: fallbackSectionCount > 0 ? "dom-fallback-rendered" : null,
			missingPlanAlertVisible: missingAlertVisible,
		});
		expect(identityCheck.passed, identityCheck.reason).toBe(true);
		await expect(page.getByTestId("risk-liquidity-holdings")).toBeVisible();
		await expect(page.getByTestId("fat-tail-histogram")).toBeVisible();
		await page.evaluate(() => document.fonts.ready);
		const riskAudit = await page.evaluate(runDomVisualCraftAudit, 736);
		console.log("[C5-risk-missing]", JSON.stringify(riskAudit.scrollPanels));
		await test.info().attach("risk-missing-plan", {
			body: await page.screenshot({ animations: "disabled" }),
			contentType: "image/png",
		});
		expect(
			riskAudit.maxPrimaryPanelRatio,
			`/portfolio/risk inner scroll ratio (${JSON.stringify(riskAudit.scrollPanels)})`,
		).toBeLessThanOrEqual(1.25);

		// E. /research/factors post-eval collapsed 56px summary bar + primary scroll ratio <= 1.25 + bottom chart <= 736px + DOM/API study scope honesty
		const normalizeRegime = (raw: unknown): string => {
			if (typeof raw !== "string") return "undetermined";
			const k = raw.trim().toLowerCase();
			if (k === "crash" || k === "急跌") return "crash";
			if (k === "recovery" || k === "修复") return "recovery";
			if (k === "uptrend" || k === "上行") return "uptrend";
			if (k === "oscillation" || k === "震荡") return "oscillation";
			return "undetermined";
		};
		const parseRatioSuffix = (text: string, eligible: number): [number, number] => {
			if (eligible === 0) {
				expect(text).toMatch(/ —$/);
				expect(text).not.toMatch(/\d+\s*\/\s*\d+/);
				// Only the independent audit uses the two counts. No undefined ratio in the UI.
				return [0, 0];
			}
			const m = /\((\d+)\s*\/\s*(\d+)\)/.exec(text);
			if (!m?.[1] || !m?.[2]) {
				throw new Error(`Expected (K/E) ratio suffix in button text: ${text}`);
			}
			return [Number(m[1]), Number(m[2])];
		};

		await page.goto(`${webOrigin}/research/factors`, { waitUntil: "networkidle" });
		await page.getByLabel("评估起始日").fill("2025-11-03");
		await page.getByLabel("评估截止日").fill("2026-06-05");
		const [evalRes] = await Promise.all([
			page.waitForResponse(
				(res) => res.url().includes("/api/v1/research/factors/evaluate") && res.request().method() === "POST",
			),
			page.getByTestId("factor-eval-run").click(),
		]);
		expect(evalRes.ok(), "factor evaluate API returns 2xx").toBe(true);
		const evalEnv: unknown = await evalRes.json();
		if (!isRecord(evalEnv)) throw new Error("Expected factor evaluate JSON object");
		const evalData = readRecord(evalEnv, "data");
		const evalMonthly = evalData["monthly_ic"];
		if (!Array.isArray(evalMonthly)) throw new Error("Expected monthly_ic array from /factors/evaluate");
		const factorTargetIcs: Array<number | null> = [];
		let factorUndetermined = 0;
		for (const row of evalMonthly) {
			if (!isRecord(row)) throw new Error("Invalid monthly_ic entry");
			const reg = normalizeRegime(row["regime"]);
			if (reg === "undetermined") factorUndetermined += 1;
			if (reg === "crash") {
				const ic = row["mean_ic"];
				if (ic === null) {
					factorTargetIcs.push(null);
				} else if (typeof ic === "number") {
					factorTargetIcs.push(ic);
				} else {
					throw new Error(`Expected numeric or null mean_ic, got ${String(ic)}`);
				}
			}
		}

		const summaryBar = page.getByTestId("factor-collapsed-summary-bar");
		await expect(summaryBar).toBeVisible({ timeout: 25_000 });
		const summaryBox = await summaryBar.boundingBox();
		expect(summaryBox!.height, "factor collapsed summary bar <= 60px").toBeLessThanOrEqual(60);

		// Verify canonical 4-state regime_rule_v1 buttons, undetermined badge, and DOM/API scope honesty on /research/factors
		for (const label of ["急跌", "修复", "上行", "震荡"]) {
			await expect(page.getByTestId(`factor-axis-regime-${label}`)).toBeVisible();
		}
		if (factorUndetermined > 0) {
			await expect(page.getByTestId("factor-undetermined-months-badge")).toHaveText(
				`待判 ${factorUndetermined} 月`,
			);
		} else {
			await expect(page.getByTestId("factor-undetermined-months-badge")).toHaveCount(0);
		}
		const allTargetBtn = page.getByTestId("factor-axis-scope-all_target_regime");
		const [allNum, allDen] = parseRatioSuffix((await allTargetBtn.innerText()).trim(), factorTargetIcs.length);
		const factorAllHonesty = validateStudyScopeHonesty({
			totalMonths: evalMonthly.length,
			eligibleMonths: factorTargetIcs.length,
			monthlyCalibratedIcs: factorTargetIcs,
			scope: "all_target_regime",
			displayedNumerator: allNum,
			displayedDenominator: allDen,
		});
		expect(factorAllHonesty.passed, `/research/factors all_target_regime: ${factorAllHonesty.reason}`).toBe(true);

		const failedBtn = page.getByTestId("factor-axis-scope-failed_only");
		await failedBtn.click();
		const [failNum, failDen] = parseRatioSuffix((await failedBtn.innerText()).trim(), factorTargetIcs.length);
		const factorFailHonesty = validateStudyScopeHonesty({
			totalMonths: evalMonthly.length,
			eligibleMonths: factorTargetIcs.length,
			monthlyCalibratedIcs: factorTargetIcs,
			scope: "failed_only",
			displayedNumerator: failNum,
			displayedDenominator: failDen,
		});
		expect(factorFailHonesty.passed, `/research/factors failed_only: ${factorFailHonesty.reason}`).toBe(true);

		const factorAudit = await page.evaluate(runDomVisualCraftAudit, 736);
		expect(
			factorAudit.maxPrimaryPanelRatio,
			`/research/factors post-eval primary scroll ratio (${JSON.stringify(factorAudit.scrollPanels)})`,
		).toBeLessThanOrEqual(1.25);
		const decayClip = await collectClipState(page, '[data-testid="factor-horizon-decay-zero-bars"]', 768);
		expect(decayClip, "factor decay bars present").not.toBeNull();
		const decayClipRes = evaluateClipChain({
			elementRect: decayClip!.elementRect,
			clipAncestors: decayClip!.ancestors,
			viewportMaxBottom: 736,
			viewportBounds: { minTop: 44, minLeft: 0, maxRight: 1366, maxBottom: 736 },
			fixedOccluders: decayClip!.fixedOccluders,
		});
		expect(decayClipRes.ok, `factor decay chart clip-chain: ${decayClipRes.reason}`).toBe(true);

		// Strategy study scope 3/3 -> 2/3 honesty check using real API data + real DOM badge text (filtering to target_regime)
		const verifyStudyDraftHonesty = async (studyId: string) => {
			const studyRes = await page.request.get(`${apiOrigin}/api/v1/research/study-drafts/${studyId}`, {
				headers: API_HEADERS,
			});
			expect(studyRes.ok(), `study draft ${studyId} API returns 2xx`).toBe(true);
			const studyEnv: unknown = await studyRes.json();
			if (!isRecord(studyEnv)) throw new Error("Expected study draft JSON object");
			const studyData = readRecord(studyEnv, "data");
			const scopeEval = readRecord(studyData, "scope_evaluation");
			const snapshot = readRecord(studyData, "origin_snapshot");
			const totalMonths = readFiniteNumber(scopeEval, "total_month_count");
			const eligibleMonths = readFiniteNumber(scopeEval, "eligible_regime_month_count");
			const targetRegime = normalizeRegime(scopeEval["target_regime"]);
			const rawObs = snapshot["monthly_observations"];
			if (!Array.isArray(rawObs)) throw new Error("Expected monthly_observations array");
			const calibratedIcs: Array<number | null> = [];
			for (const row of rawObs) {
				if (!isRecord(row)) throw new Error("Invalid monthly observation row");
				if (normalizeRegime(row["regime"]) !== targetRegime) continue;
				const ic = row["raw_ic"];
				if (ic === null) {
					calibratedIcs.push(null);
				} else if (typeof ic === "number") {
					calibratedIcs.push(ic);
				} else {
					throw new Error(`Expected numeric or null raw_ic, got ${String(ic)}`);
				}
			}

			await page.goto(`${webOrigin}/research/strategies/strat-n3-alpha?studyId=${studyId}`, {
				waitUntil: "networkidle",
			});
			await page.getByTestId("study-scope-toggle-all_target_regime").click();
			const badgeNode = page.getByTestId("study-scope-ratio-badge");
			await expect(badgeNode).toHaveText(new RegExp(`^\\s*${eligibleMonths}\\s*/\\s*${eligibleMonths}\\s*$`));
			const allMatch = /^(\d+)\s*\/\s*(\d+)$/.exec((await badgeNode.innerText()).trim());
			expect(allMatch, "anchored N / M badge format").not.toBeNull();
			const allHonesty = validateStudyScopeHonesty({
				totalMonths,
				eligibleMonths,
				monthlyCalibratedIcs: calibratedIcs,
				scope: "all_target_regime",
				displayedNumerator: Number(allMatch![1]),
				displayedDenominator: Number(allMatch![2]),
			});
			expect(allHonesty.passed, allHonesty.reason).toBe(true);

			await page.getByTestId("study-scope-toggle-failed_only").click();
			const expectedFailedCount = calibratedIcs.filter((ic) => ic !== null && ic < 0).length;
			await expect(badgeNode).toHaveText(new RegExp(`^\\s*${expectedFailedCount}\\s*/\\s*${eligibleMonths}\\s*$`));
			const badgeMatch = /^(\d+)\s*\/\s*(\d+)$/.exec((await badgeNode.innerText()).trim());
			expect(badgeMatch, "anchored N / M badge format").not.toBeNull();
			const studyHonesty = validateStudyScopeHonesty({
				totalMonths,
				eligibleMonths,
				monthlyCalibratedIcs: calibratedIcs,
				scope: "failed_only",
				displayedNumerator: Number(badgeMatch![1]),
				displayedDenominator: Number(badgeMatch![2]),
			});
			expect(studyHonesty.passed, studyHonesty.reason).toBe(true);
		};

		await verifyStudyDraftHonesty("study-n3-crash-3of3");

		// Mixed-regime study draft (N=5 > E=3: 3 crash, 1 uptrend, 1 undetermined)
		const mixedCreateRes = await page.request.post(`${apiOrigin}/api/v1/research/study-drafts`, {
			headers: API_HEADERS,
			data: {
				preset_key: "mixed-regime-e4",
				formula: "ts_pct_change(eq.close, 5)",
				universe_scope: "csi800",
				start_date: "2025-11-03",
				end_date: "2026-06-05",
				cost_bps: 15,
				question_type: "crash_breadth",
				regime_highlight: "上行",
				validation_scope: "all_target_regime",
				ablated_months: [],
				observation_months: ["2026-03", "2026-05", "2026-06"],
				active_month: "2026-06",
				origin_snapshot: {
					rule_version: "regime_rule_v1",
					target_regime: "crash",
					monthly_observations: [
						{ month: "2026-02", raw_ic: 0.075, post_filter_ic: null, regime: "上行" },
						{ month: "2026-03", raw_ic: -0.062, post_filter_ic: 0.018, regime: "急跌" },
						{ month: "2026-04", raw_ic: 0.02, post_filter_ic: null, regime: "环境未判定" },
						{ month: "2026-05", raw_ic: -0.048, post_filter_ic: null, regime: "急跌" },
						{ month: "2026-06", raw_ic: 0.1, post_filter_ic: null, regime: "急跌" },
					],
				},
			},
		});
		expect(mixedCreateRes.ok(), "mixed study draft created").toBe(true);
		const mixedEnv: unknown = await mixedCreateRes.json();
		if (!isRecord(mixedEnv)) throw new Error("Expected mixed study draft JSON object");
		const created = readRecord(mixedEnv, "data");
		expect(created["regime_highlight"]).toBe("上行");
		const mixedScope = readRecord(created, "scope_evaluation");
		expect(mixedScope["target_regime"]).toBe("crash");
		expect(mixedScope["coverage_ratio_label"]).toBe("3 / 5");
		const mixedId = String(created["study_id"]);
		await verifyStudyDraftHonesty(mixedId);

		// F. /portfolio/review (!isComparable shows Brinson directly AND inner scroll ratio <= 1.30)
		await page.goto(
			`${webOrigin}/portfolio/review?account_id=manual-n3-primary&account_kind=manual&start_date=2026-06-01&end_date=2026-06-05`,
			{ waitUntil: "networkidle" },
		);
		await expect(page.getByTestId("brinson-attribution-chart")).toBeVisible();
		const reviewAudit = await page.evaluate(runDomVisualCraftAudit, 736);
		expect(
			reviewAudit.maxPrimaryPanelRatio,
			`/portfolio/review inner scroll ratio (${JSON.stringify(reviewAudit.scrollPanels)})`,
		).toBeLessThanOrEqual(1.3);

		expect(httpFailures, "0 unexpected HTTP >= 400 in Test 2").toEqual([]);
		expect(browserErrors.filter((line) => !isExpectedOfflineTca422(line))).toEqual([]);
	});

	test("3. C5.3: 5 single-fault gate self-tests catch each injected defect and pass positive controls", async ({
		page,
	}) => {
		const fillRect = (
			buf: Uint8ClampedArray,
			w: number,
			x0: number,
			y0: number,
			rw: number,
			rh: number,
			color: [number, number, number],
		) => {
			for (let y = y0; y < y0 + rh; y += 1) {
				for (let x = x0; x < x0 + rw; x += 1) {
					const idx = (y * w + x) * 4;
					buf[idx] = color[0];
					buf[idx + 1] = color[1];
					buf[idx + 2] = color[2];
					buf[idx + 3] = 255;
				}
			}
		};
		const strokeRect = (
			buf: Uint8ClampedArray,
			w: number,
			x0: number,
			y0: number,
			rw: number,
			rh: number,
			color: [number, number, number],
		) => {
			fillRect(buf, w, x0, y0, rw, 1, color);
			fillRect(buf, w, x0, y0 + rh - 1, rw, 1, color);
			fillRect(buf, w, x0, y0, 1, rh, color);
			fillRect(buf, w, x0 + rw - 1, y0, 1, rh, color);
		};

		// Fault 1a/1b: Direct single-pill same-color check (Carbon & Mist) vs high-contrast control
		const makeSolidBitmap = (w: number, h: number, bg: [number, number, number], glyph?: [number, number, number]) => {
			const buf = new Uint8ClampedArray(w * h * 4);
			fillRect(buf, w, 0, 0, w, h, bg);
			if (glyph) fillRect(buf, w, 15, 10, 25, 5, glyph);
			return buf;
		};
		const faultCarbonTag = analyzePriceTagImageContrast(makeSolidBitmap(60, 24, [19, 19, 21]), 60, 24);
		expect(faultCarbonTag.passed, "fault 1a (carbon same-color) MUST fail").toBe(false);
		expect(faultCarbonTag.reason).toContain("same-color");
		const faultMistTag = analyzePriceTagImageContrast(makeSolidBitmap(60, 24, [252, 252, 253]), 60, 24);
		expect(faultMistTag.passed, "fault 1b (mist same-color) MUST fail").toBe(false);
		const controlTag = analyzePriceTagImageContrast(
			makeSolidBitmap(60, 24, [19, 19, 21], [235, 236, 240]),
			60,
			24,
		);
		expect(controlTag.passed, "positive control (high-contrast tag) MUST pass").toBe(true);
		expect(controlTag.contrastingPixels).toBeGreaterThanOrEqual(8);

		// Fault 1c: Composite strip containing bright axis tick digits PLUS invisible same-color solid & outlined pills
		const stripW = 120;
		const stripH = 160;
		const makeStrip = (solidGlyph: [number, number, number], outlinedGlyph: [number, number, number]) => {
			const buf = new Uint8ClampedArray(stripW * stripH * 4);
			fillRect(buf, stripW, 0, 0, stripW, stripH, [19, 19, 21]);
			// Bright unrelated axis tick mark at top
			fillRect(buf, stripW, 75, 12, 30, 6, [235, 236, 240]);
			// Solid blue pill
			fillRect(buf, stripW, 20, 40, 84, 22, [37, 99, 235]);
			fillRect(buf, stripW, 30, 48, 40, 5, solidGlyph);
			// Outlined amber pill with dark interior
			fillRect(buf, stripW, 20, 80, 84, 22, [19, 19, 21]);
			strokeRect(buf, stripW, 20, 80, 84, 22, [245, 158, 11]);
			fillRect(buf, stripW, 30, 88, 40, 5, outlinedGlyph);
			return buf;
		};
		const faultStripSolid = auditPriceTagStripPills(makeStrip([37, 99, 235], [235, 236, 240]), stripW, stripH);
		expect(faultStripSolid.passed, "fault 1c-solid (invisible solid pill despite bright axis tick) MUST fail").toBe(
			false,
		);
		const faultStripOutlined = auditPriceTagStripPills(makeStrip([255, 255, 255], [19, 19, 21]), stripW, stripH);
		expect(
			faultStripOutlined.passed,
			"fault 1c-outlined (invisible outlined pill despite bright border & tick) MUST fail",
		).toBe(false);
		const controlStrip = auditPriceTagStripPills(makeStrip([255, 255, 255], [235, 236, 240]), stripW, stripH);
		expect(controlStrip.passed, `positive control strip MUST pass: ${controlStrip.reason}`).toBe(true);
		expect(controlStrip.pillsChecked).toBe(2);

		// At DPR 2 the dark digit strokes can split one opaque label into two
		// apparently empty bands. They are one label, including its final digits.
		for (const legible of [true, false]) {
			const plate = makeSolidBitmap(360, 160, [19, 19, 21]);
			fillRect(plate, 360, 76, 52, 272, 48, [130, 169, 201]);
			if (legible) for (let x = 88; x < 330; x += 24) fillRect(plate, 360, x, 68, 8, 12, [19, 19, 21]);
			const actual = auditPriceTagStripPills(plate, 360, 160, { dpr: 2 });
			expect(actual.pillsChecked).toBe(1);
			expect(actual.pills[0]).toMatchObject({ x: 76, y: 52, width: 272, height: 48 });
			expect(actual.passed).toBe(legible);
		}

		// Fault 2: 704px overflow:hidden ancestor clipping a 712px time-axis element (reading real computed overflowY)
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.setContent(`
			<div id="outer-clip" style="position:fixed;top:0;left:0;width:800px;height:704px;overflow:hidden;">
				<div id="axis" style="position:absolute;top:690px;left:0;width:800px;height:22px;">15:00</div>
			</div>
		`);
		const injectedClip = await page.evaluate(() => {
			const outerEl = document.getElementById("outer-clip");
			const axisEl = document.getElementById("axis");
			if (!outerEl || !axisEl) return null;
			const outer = outerEl.getBoundingClientRect();
			const axis = axisEl.getBoundingClientRect();
			const st = window.getComputedStyle(outerEl);
			return {
				overflowY: st.overflowY,
				overflowX: st.overflowX,
				outer: {
					top: outer.top,
					left: outer.left,
					right: outer.right,
					bottom: outer.bottom,
					width: outer.width,
					height: outer.height,
				},
				axis: {
					top: axis.top,
					left: axis.left,
					right: axis.right,
					bottom: axis.bottom,
					width: axis.width,
					height: axis.height,
				},
			};
		});
		expect(injectedClip).not.toBeNull();
		const faultClip = evaluateClipChain({
			elementRect: injectedClip!.axis,
			clipAncestors: [
				{
					label: "#outer-clip",
					rect: injectedClip!.outer,
					overflowY: injectedClip!.overflowY,
					overflowX: injectedClip!.overflowX,
				},
			],
			viewportMaxBottom: 736,
		});
		expect(faultClip.ok, "fault 2 (704px clips 712px) MUST fail").toBe(false);
		expect(faultClip.culpritAncestor).toBe("#outer-clip");
		const controlClip = evaluateClipChain({
			elementRect: injectedClip!.axis,
			clipAncestors: [
				{
					label: "#outer-clip",
					rect: { ...injectedClip!.outer, bottom: 736, height: 736 },
					overflowY: injectedClip!.overflowY,
					overflowX: injectedClip!.overflowX,
				},
			],
			viewportMaxBottom: 736,
		});
		expect(controlClip.ok, "positive control (736px contains 712px) MUST pass").toBe(true);

		// Fault 3: 0/2 rewritten as 2/3 denominator lie + non-finite IC guard
		const faultScope = validateStudyScopeHonesty({
			totalMonths: 7,
			eligibleMonths: 2,
			monthlyCalibratedIcs: [0.02, 0.04],
			scope: "failed_only",
			displayedNumerator: 2,
			displayedDenominator: 3,
		});
		expect(faultScope.passed, "fault 3 (0/2 -> 2/3 lie) MUST fail").toBe(false);
		expect(faultScope.reason).toContain("sample mismatch");
		expect(
			validateStudyScopeHonesty({
				totalMonths: 7,
				eligibleMonths: 2,
				monthlyCalibratedIcs: [Number.NaN, 0.04],
				scope: "failed_only",
				displayedNumerator: 0,
				displayedDenominator: 2,
			}).passed,
			"fault 3b (NaN calibrated IC) MUST fail",
		).toBe(false);
		expect(
			validateStudyScopeHonesty({
				totalMonths: 7,
				eligibleMonths: 2,
				monthlyCalibratedIcs: [0.02, 0.04],
				scope: "failed_only",
				displayedNumerator: 0,
				displayedDenominator: 2,
			}).passed,
		).toBe(true);

		// Fault 4: available_cash_cny overwritten by total_equity + NaN guard
		const faultCash = validateStartingCashHonesty({
			availableCash: 85_000,
			positionMarketValue: 215_000,
			totalEquity: 300_000,
			displayedStartingCash: 300_000,
		});
		expect(faultCash.passed, "fault 4 (cash overwritten by equity) MUST fail").toBe(false);
		expect(faultCash.reason).toContain("overwritten by totalEquity");
		expect(
			validateStartingCashHonesty({
				availableCash: 85_000,
				positionMarketValue: 215_000,
				totalEquity: 300_000,
				displayedStartingCash: Number.NaN,
			}).passed,
			"fault 4b (NaN starting cash) MUST fail",
		).toBe(false);
		expect(
			validateStartingCashHonesty({
				availableCash: 0,
				positionMarketValue: 300_000,
				totalEquity: 300_000,
				displayedStartingCash: 0,
			}).passed,
			"positive control (true zero cash) MUST pass",
		).toBe(true);

		// Fault 5: missing/stale plan_id silently selecting activePlans[0] + spurious alert on valid plan
		const faultPlan = validateExplicitPlanIdentity({
			requestedPlanId: "plan-expired",
			activePlanIds: ["plan-a", "plan-b"],
			focusedPlanId: "plan-a",
			missingPlanAlertVisible: false,
		});
		expect(faultPlan.passed, "fault 5 (stale plan selects first row) MUST fail").toBe(false);
		expect(faultPlan.reason).toContain("plan identity violation");
		expect(
			validateExplicitPlanIdentity({
				requestedPlanId: "plan-a",
				activePlanIds: ["plan-a", "plan-b"],
				focusedPlanId: "plan-a",
				missingPlanAlertVisible: true,
			}).passed,
			"fault 5b (spurious missing alert on valid plan) MUST fail",
		).toBe(false);
		expect(
			validateExplicitPlanIdentity({
				requestedPlanId: "plan-expired",
				activePlanIds: ["plan-a", "plan-b"],
				focusedPlanId: null,
				missingPlanAlertVisible: true,
			}).passed,
		).toBe(true);
		expect(
			validateExplicitPlanIdentity({
				requestedPlanId: null,
				activePlanIds: ["plan-a"],
				focusedPlanId: "plan-a",
				missingPlanAlertVisible: false,
			}).passed,
			"positive control (independent scenario) MUST pass",
		).toBe(true);

		// #47 Fault 6: Cost-as-MV valuation deception (missing quote masked as 0.00 residual / reconciled green badge)
		expect(
			validateValuationHonesty({
				missingQuoteCount: 1,
				marketValueUsesCost: true,
				displayedResidual: 0,
				showsReconciledBadge: true,
			}).passed,
			"#47 fault (cost-as-MV valuation deception) MUST fail",
		).toBe(false);
		expect(
			validateValuationHonesty({
				missingQuoteCount: 1,
				marketValueUsesCost: false,
				displayedResidual: 0,
				showsReconciledBadge: true,
			}).passed,
			"#47 fault (reconciled badge with missing quote) MUST fail",
		).toBe(false);
		expect(
			validateValuationHonesty({
				missingQuoteCount: 1,
				marketValueUsesCost: false,
				displayedResidual: Number.NaN,
				showsReconciledBadge: false,
			}).passed,
			"#47 fault (NaN residual) MUST fail",
		).toBe(false);
		expect(
			validateValuationHonesty({
				missingQuoteCount: 0,
				marketValueUsesCost: false,
				displayedResidual: 0,
				showsReconciledBadge: true,
			}).passed,
			"#47 positive control (all quotes present & reconciled) MUST pass",
		).toBe(true);

		// #47 Fault 7: Stale / REIT row leaked into ETF top-N ranking table
		expect(
			validateEtfTopNRankingPurity({
				rows: [
					{ symbol: "510300.SH", isStale: false, assetKind: "etf", observedDate: "2026-06-05" },
					{ symbol: "508000.SH", isStale: false, assetKind: "reit", observedDate: "2026-06-05" },
				],
				expectedDate: "2026-06-05",
				maxRows: 5,
			}).passed,
			"#47 fault (REIT row in ETF top-N) MUST fail",
		).toBe(false);
		expect(
			validateEtfTopNRankingPurity({
				rows: [{ symbol: "510300.SH", isStale: true, assetKind: "etf", observedDate: "2026-06-04" }],
				expectedDate: "2026-06-05",
				maxRows: 5,
			}).passed,
			"#47 fault (stale ETF row in top-N) MUST fail",
		).toBe(false);
		expect(
			validateEtfTopNRankingPurity({
				rows: [
					{ symbol: "510300.SH", isStale: false, assetKind: "etf", observedDate: "2026-06-05" },
					{ symbol: "510500.SH", isStale: false, assetKind: "etf", observedDate: "2026-06-05" },
				],
				expectedDate: "2026-06-05",
				maxRows: 5,
			}).passed,
			"#47 positive control (pure fresh ETF top-N) MUST pass",
		).toBe(true);

		// #47 Fault 8: Ancestor overflow:hidden clipping a visible button (real DOM computed styles)
		await page.setContent(`
			<main>
				<div id="btn-clip" style="position:fixed;top:0;left:0;width:240px;height:60px;overflow:hidden;">
					<button id="clipped-cta" type="button" style="position:absolute;top:40px;left:180px;width:96px;height:32px;">确认执行</button>
				</div>
			</main>
		`);
		const btnClipState = await page.evaluate(() => {
			const wrap = document.getElementById("btn-clip");
			const btn = document.getElementById("clipped-cta");
			if (!wrap || !btn) return null;
			const st = window.getComputedStyle(wrap);
			const wr = wrap.getBoundingClientRect();
			const br = btn.getBoundingClientRect();
			return {
				overflowY: st.overflowY,
				overflowX: st.overflowX,
				wrap: { top: wr.top, left: wr.left, right: wr.right, bottom: wr.bottom, width: wr.width, height: wr.height },
				btn: { top: br.top, left: br.left, right: br.right, bottom: br.bottom, width: br.width, height: br.height },
			};
		});
		expect(btnClipState).not.toBeNull();
		const faultBtnClip = evaluateClipChain({
			elementRect: btnClipState!.btn,
			clipAncestors: [
				{
					label: "#btn-clip",
					rect: btnClipState!.wrap,
					overflowY: btnClipState!.overflowY,
					overflowX: btnClipState!.overflowX,
				},
			],
			viewportMaxBottom: 736,
		});
		expect(faultBtnClip.ok, "#47 fault (overflow:hidden clips visible button) MUST fail").toBe(false);
		expect(faultBtnClip.culpritAncestor).toBe("#btn-clip");

		// #47 Fault 9: Shrunk SVG text (< 11.95px effective CTM font size)
		await page.setContent(`
			<main>
				<svg id="shrunk-svg" data-testid="mutated-shrunk-svg" viewBox="0 0 800 200" style="width:300px;height:75px;display:block;">
					<text x="16" y="48" font-size="12">缩微读数</text>
				</svg>
			</main>
		`);
		const shrunkSvgReport = await page.evaluate(runSvgTextFontSizeAudit, 11.95);
		expect(shrunkSvgReport.passed, `#47 fault (shrunk SVG text) MUST fail: ${shrunkSvgReport.reason}`).toBe(false);
		expect(shrunkSvgReport.violations[0]?.effectivePx).toBeCloseTo(4.5, 1);

		await page.setContent(`
			<main>
				<svg id="native-svg" data-testid="control-native-svg" viewBox="0 0 800 200" style="width:800px;height:200px;display:block;">
					<text x="16" y="48" font-size="12">正常读数</text>
				</svg>
			</main>
		`);
		const nativeSvgReport = await page.evaluate(runSvgTextFontSizeAudit, 11.95);
		expect(nativeSvgReport.passed, `#47 positive control (1:1 SVG text) MUST pass: ${nativeSvgReport.reason}`).toBe(
			true,
		);
		expect(nativeSvgReport.minEffectivePx).toBeCloseTo(12, 1);

		// #47 Fault 10: Histogram zero-count tail bin unreachable / unfocusable
		expect(
			validateHistogramTailBinFocus({
				totalBins: 20,
				zeroCountBucketIndices: [0, 1],
				reachableIndices: [1, 2, 3],
				focusableIndices: [1, 2, 3],
			}).passed,
			"#47 fault (zero-count tail bin unreachable) MUST fail",
		).toBe(false);
		expect(
			validateHistogramTailBinFocus({
				totalBins: 20,
				zeroCountBucketIndices: [0],
				reachableIndices: [0, 1, 2],
				focusableIndices: [1, 2],
			}).passed,
			"#47 fault (zero-count tail bin unfocusable) MUST fail",
		).toBe(false);
		expect(
			validateHistogramTailBinFocus({
				totalBins: 20,
				zeroCountBucketIndices: [0, 1],
				reachableIndices: [0, 1, 2],
				focusableIndices: [0, 1, 2],
			}).passed,
			"#47 positive control (zero-count tail bin reachable & focusable) MUST pass",
		).toBe(true);

		// #47 Fault 11: Step 6 replay occlusion / highlight mismatch
		expect(
			validateReplayHighlightSync({
				activeCaseId: "case-6",
				highlightedTableRowIds: ["case-4"],
				replayTargetOccluded: false,
			}).passed,
			"#47 fault (active case vs linked table row mismatch) MUST fail",
		).toBe(false);
		expect(
			validateReplayHighlightSync({
				activeCaseId: "case-6",
				highlightedTableRowIds: ["case-6"],
				replayTargetOccluded: true,
			}).passed,
			"#47 fault (occluded replay target) MUST fail",
		).toBe(false);
		expect(
			validateReplayHighlightSync({
				activeCaseId: "case-6",
				highlightedTableRowIds: ["case-6"],
				replayTargetOccluded: false,
			}).passed,
			"#47 positive control (unoccluded synced replay highlight) MUST pass",
		).toBe(true);
	});
});

test("the final composite keeps both trial handles on their price line across paints", async ({
	browser,
}, testInfo) => {
	test.setTimeout(150000);
	const url = `${webOrigin}/instruments/${MAOTAI_ID}?tab=chart&source=signals&observeDate=2026-06-05&account_id=manual-n3-primary&plan_id=plan-n3-exit-700&plan_version=1`;
	const chartId = `instrument-candles-${MAOTAI_ID}`;
	for (const dpr of [1, 2]) {
		const page = await browser.newPage({ deviceScaleFactor: dpr, viewport: { width: 1536, height: 920 } });
		try {
			await page.goto(webOrigin, { waitUntil: "domcontentloaded" });
			await page.getByTestId("theme-pair-carbon").click();
			await expect(page.locator("html")).toHaveAttribute("data-theme", "carbon");
			const host = page.locator(`[data-chart-interaction-contract="${chartId}"]`);
			const entry = page.getByTestId(`chart-trial-drag-entry-${chartId}`);
			const stop = page.getByTestId(`chart-trial-drag-stop-${chartId}`);
			const settle = async () =>
				page.evaluate(async () => {
					await document.fonts.ready;
					await new Promise<void>((finish) => requestAnimationFrame(() => requestAnimationFrame(() => finish())));
				});
			const capture = async (stage: string, fault = false) => {
				const shot = await page.screenshot();
				const name = `plan-${dpr}x-${stage}`;
				const metrics = await host.evaluate(
					async (node, { png, id }) => {
						const picture = new Image();
						picture.src = `data:image/png;base64,${png}`;
						await picture.decode();
						const bitmap = document.createElement("canvas");
						bitmap.width = picture.width;
						bitmap.height = picture.height;
						const ctx = bitmap.getContext("2d", { willReadFrequently: true });
						if (!ctx) throw Error("Missing composite");
						ctx.drawImage(picture, 0, 0);
						const ratio = picture.width / innerWidth;
						const rect = node.getBoundingClientRect();
						const layers = [...node.querySelectorAll("canvas")]
							.map((layer) => layer.getBoundingClientRect())
							.filter((r) => r.width > rect.width * 0.6 && r.height > 8)
							.sort((a, b) => a.y - b.y);
						const panes = layers.filter((p, i) => !i || Math.abs(p.top - layers[i - 1]!.top) > 1);
						const main = panes[0];
						if (!main) throw Error("Empty candle pane");
						const labels = ["entry", "stop"].map((kind) => {
							const el = document.querySelector(`[data-testid="chart-trial-drag-${kind}-${id}"]`);
							if (!el) throw Error("Missing handle");
							const box = el.getBoundingClientRect();
							const marker=el.querySelector("[data-price-anchor]")?.getBoundingClientRect();
                            if(!marker)throw Error("Missing price anchor");
                            const center=marker.top+marker.height/2;
							const x = Math.floor((main.left + main.width * 0.31) * ratio);
							const width = Math.floor(main.width * 0.35 * ratio);
							const anchor = main.top + Number(el.getAttribute("data-anchor-y"));
							let matched = 0,
								low = Infinity,
								high = -Infinity;
							// Locate the coloured horizontal stroke in the page bitmap, independently of DOM y.
							const start = Math.floor((anchor - 4) * ratio),
								end = Math.ceil((anchor + 4) * ratio);
							for (let line = start; line <= end; line++) {
								const pixels = ctx.getImageData(x, line, width, 1).data;
								let n = 0;
								for (let k = 0; k < pixels.length; k += 4) {
									const red = pixels[k]!,
										green = pixels[k + 1]!,
										blue = pixels[k + 2]!;
									if (Math.max(red, green, blue) - Math.min(red, green, blue) > 28) n++;
								}
								if (n > matched) {
									matched = n;
									low = high = line;
								} else if (n === matched) high = line;
							}
							const stroke = (low + high + 1) / 2 / ratio;
							// Sample the numeric suffix alone. The diamond, focus ring
							// and colored outline must not count as readable digits.
							const suffix = el.textContent?.trim().split(" ").at(-1) ?? "";
							const text = el.lastChild;
							if (!suffix || !text || text.nodeType !== Node.TEXT_NODE || !text.textContent?.endsWith(suffix))
								throw Error("Missing handle value");
							const range = document.createRange();
							range.setStart(text, text.textContent.length - suffix.length);
							range.setEnd(text, text.textContent.length);
							const digits = range.getBoundingClientRect();
							const dw = Math.ceil(digits.width * ratio),
								dh = Math.ceil(digits.height * ratio);
							const rgba = Array.from(
								ctx.getImageData(Math.floor(digits.x * ratio), Math.floor(digits.y * ratio), dw, dh).data,
							);
							return {
								kind,
								text: el.textContent,
								edge: el.getAttribute("data-edge"),
								center,
								anchor,
								stroke,
								dw,
								dh,
								rgba,
								digits: digits.toJSON(),
								matched,
								width,
								left: box.left,
								right: box.right,
								top: box.top,
								bottom: box.bottom,
							};
						});
						return {
							ratio,
							strip: (() => {
								const w = Math.round(180 * ratio),
									h = Math.round(main.height * ratio);
								const x = Math.round(main.right * ratio) - w;
								const y = Math.round(main.top * ratio);
								const data = ctx.getImageData(x, y, w, h).data;
								const chunks: string[] = [];
								for (let i = 0; i < data.length; i += 8192)
									chunks.push(String.fromCharCode(...data.subarray(i, i + 8192)));
								return { w, h, x, y, bytes: btoa(chunks.join("")) };
							})(),
							theme: document.documentElement.dataset["theme"],
							font: document.fonts.status,
							host: rect.toJSON(),
							panes: panes.map((r) => r.toJSON()),
							labels,
						};
					},
					{ png: shot.toString("base64"), id: chartId },
				);
				await testInfo.attach(name, { body: shot, contentType: "image/png" });
				const { strip, labels, ...frame } = metrics;
				const tagReport = auditPriceTagStripPills(
					new Uint8ClampedArray(Buffer.from(strip.bytes, "base64")),
					strip.w,
					strip.h,
					{ dpr, threshold: 4.5, minContrastPixels: 8 },
				);
				const readings = labels.map(({ rgba, dw, dh, ...row }) => ({
					...row,
					contrast: analyzePriceTagImageContrast(rgba, dw, dh, { insetPx: 0, threshold: 4.5, minContrastPixels: 8 }),
				}));
				const evidence = { ...frame, labels: readings, stripOrigin: [strip.x, strip.y], tagReport };
				await testInfo.attach(name + "-metrics", { body: JSON.stringify(evidence), contentType: "application/json" });
				expect(metrics.ratio).toBe(dpr);
				const aligned = metrics.labels.every(
					(l) => l.edge === "inside" && Math.abs(l.center - l.stroke) * dpr <= 1 && l.matched > l.width * 0.18,
				);
				expect(aligned, JSON.stringify(readings)).toBe(!fault);
				if (fault) return;
				for (const row of readings)
					expect(row.contrast.passed, name + " " + row.kind + " " + row.contrast.reason).toBe(true);
				expect(tagReport.pillsChecked, name + " " + tagReport.reason).toBeGreaterThanOrEqual(2);
				expect(tagReport.passed, name + " " + JSON.stringify(tagReport)).toBe(true);
				expect(metrics.host.y).toBeLessThanOrEqual(175);
				expect(metrics.panes.length).toBeGreaterThanOrEqual(3);
				const height = page.viewportSize()!.height;
				const clip = await collectClipState(page, `[data-chart-interaction-contract="${chartId}"]`, height);
				if (!clip) throw Error("missing clip evidence");
				const actualBounds = evaluateClipChain({
					elementRect: clip.elementRect,
					clipAncestors: clip.ancestors,
					viewportMaxBottom: height - 32,
					viewportBounds: { minTop: 44, minLeft: 0, maxRight: page.viewportSize()!.width, maxBottom: height - 32 },
					fixedOccluders: clip.fixedOccluders,
				});
				await testInfo.attach(name + "-clip", {
					body: JSON.stringify({ clip, actualBounds }),
					contentType: "application/json",
				});
				expect(actualBounds.ok, actualBounds.reason).toBe(true);
				expect(metrics.panes.at(-1).bottom).toBeLessThanOrEqual(height - 32);
				for (const label of metrics.labels) {
					expect(label.right).toBeLessThan(metrics.panes[0].right);
					expect(label.left).toBeGreaterThanOrEqual(metrics.panes[0].left);
					expect(Math.abs(label.center - label.anchor) * dpr).toBeLessThanOrEqual(1);
				}
			};
			await page.goto(url, { waitUntil: "domcontentloaded" });
			await entry.waitFor({ state: "visible" });
			await stop.waitFor({ state: "visible" });
			await capture("open");
			await settle();
			await expect(entry).toContainText("60.00");
			await expect(stop).toContainText("55.00");
			await capture("fonts");
			await host.press("+");
			await settle();
			await capture("zoom");
			await host.press("-");
			await settle();
			await page.setViewportSize({ width: 1366, height: 768 });
			await settle();
			await capture("resize");
			await page.getByTestId("theme-pair-mist").click();
			await expect(page.locator("html")).toHaveAttribute("data-theme", "mist");
			await settle();
			await capture("mist");
			await entry.evaluate((e) => {
				e.style.transform = "translateY(-40px)";
			});
			await capture("displaced", true);
			await entry.evaluate((e) => e.style.removeProperty("transform"));
			await capture("restored");
			await entry.press("ArrowUp");
			await expect(entry).toContainText("60.01");
			await settle();
			await capture("keyboard");
			const previous = await stop.boundingBox();
			if (!previous) throw new Error("stop handle");
			await page.mouse.move(previous.x + 10, previous.y + 10);
			await page.mouse.down();
			await page.mouse.move(previous.x + 10, previous.y - 8, { steps: 4 });
			await page.mouse.up();
			await expect(stop).toContainText(/试算止损 55\.[6-9]\d/);
			await page.mouse.move(40, 40);
			await settle();
			await capture("drag");
		} finally {
			await page.close();
		}
	}
});
