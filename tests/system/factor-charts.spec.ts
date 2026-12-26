import { expect, type Page, test } from "@playwright/test";
import { expectNoSeriousA11yBothThemes } from "./axe-helper";

function requiredEnvironment(name: string): string {
	const value = process.env[name]?.trim();
	if (!value) throw new Error(`${name} is required`);
	return value;
}

const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");

// fixture 常量（tests/system/fixtures/factor_series_app.py）：
// 20 只 ETF × 80 个交易日（2026-01-05 ~ 2026-04-24）落盘于 Lake v2 etf_daily。
const FACTOR_ID = "fx-momentum-20";
const START_DATE = "2026-01-05";
const END_DATE = "2026-04-24";

function captureBrowserErrors(page: Page): string[] {
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));
	page.on("console", (message) => {
		if (message.type() === "error") errors.push(message.text());
	});
	return errors;
}

const expectNoSeriousAccessibilityViolations = expectNoSeriousA11yBothThemes;

test.describe.serial("Factor Lab v2 live evaluation stack & retired /research/factors/$id guard", () => {
	test("retired /research/factors/$id route returns Not Found cleanly", async ({ page }) => {
		const browserErrors = captureBrowserErrors(page);
		await page.goto(`${webOrigin}/research/factors/${FACTOR_ID}`);
		await expect(page.getByText("Not Found")).toBeVisible();
		expect(browserErrors).toEqual([]);
	});

	test("evaluates real ETF DSL expression on Factor Lab v2, verifies isolated statistics palette, scratchpad, and a11y", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/research/factors`, { waitUntil: "networkidle" });

		await expect(page.getByTestId("factor-lab-page")).toBeVisible();

		// Switch to ETF lane and enter the real seeded date range
		await page.getByTestId("factor-asset-etf").click();
		await page.getByLabel("评估起始日").fill(START_DATE);
		await page.getByLabel("评估截止日").fill(END_DATE);

		// Dictionary drawer click inserts field at cursor (collapsed by default in V15)
		await page.getByRole("button", { name: "展开字段字典" }).click();
		const closeBtn = page.getByTestId("factor-insert-field-etf.close");
		await expect(closeBtn).toBeVisible();
		const textarea = page.getByLabel(/Polars 跨表 DSL 表达式/u);
		await textarea.fill("ts_slope(etf.close, 10)");

		// Run live evaluation via real POST /api/v1/research/factors/evaluate
		await page.getByTestId("factor-eval-run").click();
		await expect(page.getByTestId("factor-quadrant-diagnostics")).toBeVisible({ timeout: 20_000 });
		await expect(page.getByTestId("factor-collapsed-summary-bar")).toBeVisible();
		await expect(page.getByTestId("factor-collapsed-summary-bar")).toContainText("ETF 池");
		await expect(page.getByTestId("factor-save-study-draft")).toBeInViewport({ ratio: 1 });
		await expect(page.getByTestId("factor-horizon-decay-zero-bars")).toBeInViewport({ ratio: 1 });
		await test.info().attach("etf-evaluation", { body: await page.screenshot(), contentType: "image/png" });
		await page.getByTestId("factor-view-tab-secondary").click();

		// Isolated statistics diverging palette invariant across CN/Intl toggle + real Lake v2 evaluation rows
		const monthlyHeatmap = page.getByTestId("factor-monthly-ic-heatmap");
		await expect(monthlyHeatmap).toBeVisible();
		await expect(monthlyHeatmap).toHaveAttribute("data-palette", "statistics-diverging");
		await expect(monthlyHeatmap).not.toContainText("暂无可用矩阵数据");
		await page.getByTestId("factor-mask-preprocess-trigger").click();
		await expect(page.getByTestId("factor-mask-summary")).toContainText("1,600");
		await page.getByTestId("factor-mask-preprocess-trigger").click();
		await expect(page.locator("body")).not.toContainText("红正绿负");

		// Horizon decay click updates holding period
		await page.getByTestId("factor-view-tab-primary").click();
		await page.getByTestId("factor-decay-horizon-10").click();
		await expect(page.getByTestId("factor-horizon-btn-10")).toHaveAttribute("aria-pressed", "true");

		// Scratchpad records evaluated expression
		await page.getByTestId("factor-view-tab-secondary").click();
		await page.getByTestId("factor-subtab-scratchpad").click();
		await expect(page.getByTestId("factor-scratchpad-panel")).toBeVisible();
		await expect(page.getByTestId("factor-scratchpad-panel")).toContainText("ts_slope(etf.close, 10)");

		// Factor catalog drawer loads seeded factor catalog
		await page.getByTestId("factor-expand-editor-btn").click();
		await page.getByTestId("factor-open-catalog-drawer").click();
		await expect(page.getByRole("dialog")).toBeVisible();
		await page.keyboard.press("Escape");
		await expect(page.getByRole("dialog")).toBeHidden();

		// Factor Lab resume from Today: navigating to / shows saved factor snapshot & clicking '一键续研 →' restores full state
		await page.goto(`${webOrigin}/`, { waitUntil: "networkidle" });
		const continueRail = page.getByTestId("today-continue-rail");
		await expect(continueRail).toContainText("ts_slope(etf.close, 10)");
		await continueRail.getByRole("link", { name: /一键续研/ }).click();
		await expect(page).toHaveURL(/\/research\/factors\?.*resume=(?:1|%221%22)/);
		const resumedBanner = page.getByTestId("factor-lab-resumed-banner");
		await expect(resumedBanner).toBeVisible();
		await expect(resumedBanner).toContainText("ts_slope(etf.close, 10)");
		await expect(resumedBanner).toContainText(START_DATE);
		await expect(resumedBanner).toContainText(END_DATE);
		await expect(page.getByTestId("factor-asset-etf")).toHaveAttribute("aria-pressed", "true");

		await expectNoSeriousAccessibilityViolations(page);
		expect(browserErrors).toEqual([]);
	});
});
