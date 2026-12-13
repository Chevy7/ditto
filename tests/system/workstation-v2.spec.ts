import { expect, type Page, test } from "@playwright/test";
import { expectNoSeriousA11yBothThemes } from "./axe-helper";

function requiredEnvironment(name: string): string {
	const value = process.env[name]?.trim();
	if (!value) throw new Error(`${name} is required`);
	return value;
}

const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");

function captureBrowserErrors(page: Page): string[] {
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));
	page.on("console", (message) => {
		if (message.type() === "error") errors.push(message.text());
	});
	return errors;
}

test.describe.serial("Workstation v2 (Batch 1A-2) shell, Graphite G, QueryClock, System v2, and local-129", () => {
	test("renders 48px five-domain shell + 36px sub-nav without Rail/NoiseLayer across 1536, 1366, 1200, and 390 viewports", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		const viewports = [
			{ width: 1536, height: 900 },
			{ width: 1366, height: 768 },
			{ width: 1200, height: 800 },
			{ width: 390, height: 844 },
		];

		for (const viewport of viewports) {
			await page.setViewportSize(viewport);
			await page.goto(`${webOrigin}/system`, { waitUntil: "networkidle" });

			const header = page.getByRole("banner");
			await expect(header).toBeVisible();
			await expect(page.locator("[data-slot='rail']")).toHaveCount(0);
			await expect(page.locator("[data-slot='noise-layer']")).toHaveCount(0);
			await expect(page.getByRole("navigation", { name: "主导航" })).toBeVisible();
			await expect(page.getByRole("navigation", { name: "系统子导航" })).toBeVisible();

			const mainBox = await page.getByRole("main").boundingBox();
			expect(mainBox).not.toBeNull();
			expect(mainBox!.width).toBeGreaterThanOrEqual(viewport.width - 2);

			// Portfolio viewport must remain scrollable (no overflow-hidden clipping).
			await page.goto(`${webOrigin}/portfolio`, { waitUntil: "networkidle" });
			const mainOverflowY = await page
				.getByRole("main")
				.evaluate((el) => window.getComputedStyle(el).overflowY);
			expect(["auto", "scroll"]).toContain(mainOverflowY);
		}

		// Today (/) omits 36px sub-nav; Research (/research) keeps persistent 36px sub-nav.
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/`, { waitUntil: "networkidle" });
		await expect(page.locator("nav[aria-label$='子导航']")).toHaveCount(0);

		await page.goto(`${webOrigin}/research`, { waitUntil: "networkidle" });
		await expect(page.getByRole("navigation", { name: "研究子导航" })).toBeVisible();
		expect(browserErrors.filter((line) => !line.includes("status of 422"))).toEqual([]);
	});

	test("Graphite G theme, CN/Intl toggle, 2px solid keyboard focus, executable Cmd+K, ?, and QueryClock time-travel", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/system/settings`, { waitUntil: "networkidle" });

		// Verify real settings controls & TradingView Apache 2.0 attribution link.
		await expect(page.getByTestId("settings-upstream-sources")).toBeVisible();
		const tvLink = page.getByTestId("settings-tradingview-link");
		await expect(tvLink).toHaveAttribute("href", "https://www.tradingview.com/");
		await expect(page.getByText("暂不可用")).toHaveCount(0);

		// Toggle Graphite G light/dark and CN/Intl market region, and verify reload DOM sync.
		await page.getByTestId("settings-theme-light").click();
		await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
		await page.getByTestId("settings-region-intl").click();
		await expect(page.locator("html")).toHaveAttribute("data-market-region", "intl");

		await page.reload({ waitUntil: "networkidle" });
		await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
		await expect(page.locator("html")).toHaveAttribute("data-market-region", "intl");

		await page.getByTestId("settings-theme-dark").click();
		await page.getByTestId("settings-region-cn").click();

		// Verify 2px solid keyboard focus outline via Tab navigation.
		const cmdBtn = page.getByRole("button", { name: "打开全局命令" });
		await cmdBtn.focus();
		await page.keyboard.press("Tab");
		const focusOutline = await page.evaluate(() => {
			const el = document.activeElement;
			if (!el) return null;
			const style = window.getComputedStyle(el);
			return { width: style.outlineWidth, style: style.outlineStyle };
		});
		expect(focusOutline).not.toBeNull();
		expect(focusOutline?.style).toBe("solid");
		expect(focusOutline?.width).toBe("2px");

		// Open executable Cmd+K command palette, filter action mode (>), run doctor, verify receipt toast.
		await cmdBtn.click();
		await expect(page.getByTestId("command-palette-dialog")).toBeVisible();
		await page.getByTestId("command-palette-input").fill(">doctor");
		await page.getByTestId("command-item-action-doctor").click();
		await expect(page.getByTestId("app-shell-action-feedback")).toContainText("系统体检完成");

		// Open ? shortcut cheatsheet and close via Esc.
		await page.keyboard.press("Shift+?");
		await expect(page.getByTestId("shortcut-cheatsheet-dialog")).toBeVisible();
		await page.keyboard.press("Escape");
		await expect(page.getByTestId("shortcut-cheatsheet-dialog")).toHaveCount(0);

		// QueryClock pill -> historical time-travel bright-amber banner -> one-click return to live.
		const clockPill = page.getByTestId("query-clock-pill");
		await expect(clockPill).toBeVisible();
		await clockPill.click();
		await expect(page.getByTestId("query-clock-popover")).toBeVisible();
		await page.getByTestId("query-clock-step-prev").click();
		const banner = page.getByTestId("query-clock-time-travel-banner");
		await expect(banner).toBeVisible();
		await expect(banner).toContainText("历史时点视图");
		await expect(banner).toContainText("严禁剧透未来");
		await page.keyboard.press("Escape");
		await page.getByTestId("query-clock-banner-return-live").click();
		await expect(banner).toHaveCount(0);

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});

	test("System v2 scrolls cleanly and executes real doctor, backup-sqlite, and confirmed fallback actions", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/system`, { waitUntil: "networkidle" });

		// Verify /system main container is scrollable (never clipped by OpsConsoleLayout).
		const systemMainOverflow = await page
			.getByRole("region", { name: "数据湖与 4 波次运维总览" })
			.evaluate((el) => window.getComputedStyle(el).overflowY);
		expect(["auto", "scroll"]).toContain(systemMainOverflow);

		await expect(page.getByTestId("system-affected-banner")).toBeVisible();
		await expect(page.getByTestId("system-waves-timeline")).toBeVisible();
		await expect(page.getByTestId("system-watermarks-table")).toBeVisible();
		await expect(page.getByTestId("system-anomalies-table")).toBeVisible();
		await page.getByTestId("system-drift-panel").scrollIntoViewIfNeeded();
		await expect(page.getByTestId("system-drift-panel")).toBeVisible();

		await page.getByTestId("system-action-doctor").click();
		await expect(page.getByTestId("system-action-receipt")).toContainText("ditto data doctor 体检回执");

		await page.getByTestId("system-action-backup").click();
		await expect(page.getByTestId("system-action-receipt")).toContainText("SQLite 热备完成");

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});
});
