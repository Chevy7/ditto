import { expect, type Page, test } from "@playwright/test";
import { expectNoSeriousA11yBothThemes, expectNoSeriousA11yFourWay } from "./axe-helper";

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

test("narrow shell keeps keyboard focus inside scrolling tabs and the footer on one line", async ({ page }) => {
	await page.setViewportSize({ width: 768, height: 768 });
	await page.goto(`${webOrigin}/portfolio/accounts`);
	const nav = page.locator('[data-slot="domain-sub-nav"]');
	const tabs = nav.locator("a");
	await expect(tabs).toHaveCount(4);
	const status = page.locator('[data-slot="status-bar"]');
	const connection = status.getByText(/^API 最近检查通过/);
	await expect(connection).toBeVisible();
	await page.evaluate(() => document.fonts.ready);

	await tabs.nth(1).focus();
	let previous = 1;
	for (const index of [0, 1, 2, 3, 2, 1, 0]) {
		await page.keyboard.press(index < previous ? "Shift+Tab" : "Tab");
		previous = index;
		const tab = tabs.nth(index);
		await expect(tab).toBeFocused();
		const ringFits = await tab.evaluate((el) => {
			const nav = el.closest("nav");
			if (!nav) return false;
			const { left, top } = nav.getBoundingClientRect();
			const box = el.getBoundingClientRect();
			const css = getComputedStyle(el);
			const width = Number.parseFloat(css.outlineWidth);
			const edge = width + Number.parseFloat(css.outlineOffset);
			return (
				css.outlineStyle === "solid" &&
				width >= 2 &&
				box.left - edge >= left &&
				box.right + edge <= left + nav.clientWidth &&
				box.top - edge >= top &&
				box.bottom + edge <= top + nav.clientHeight
			);
		});
		expect.soft(ringFits, `tab ${index + 1} focus ring`).toBe(true);
		if (index === 3) expect(await nav.evaluate((el) => el.scrollLeft)).toBeGreaterThan(0);
	}

	const footer = await status.evaluate((el) => {
		const { top, bottom } = el.getBoundingClientRect();
		return { top, bottom };
	});
	for (const item of [
		connection,
		status.getByTestId("status-bar-shortcut-hint"),
		status.getByRole("button", { name: "检查 API 连接" }),
	]) {
		await expect(item).toBeVisible();
		const fits = await item.evaluate(
			(el, bounds) => {
				const box = el.getBoundingClientRect();
				return el.scrollWidth <= el.clientWidth && box.top >= bounds.top && box.bottom <= bounds.bottom;
			},
			footer,
		);
		expect.soft(fits, await item.innerText()).toBe(true);
	}
});

test.describe.serial("Workstation V15 shell (52px/44px/28px), Mist/Carbon, QueryClock, and System v2", () => {
	test("renders V15 52px five-domain rail + 44px topbar + 28px status bar with single scroll pane across desktop viewports", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		const viewports = [
			{ width: 1536, height: 920 },
			{ width: 1366, height: 768 },
			{ width: 1200, height: 800 },
		];

		for (const viewport of viewports) {
			await page.setViewportSize(viewport);
			await page.goto(`${webOrigin}/system`, { waitUntil: "networkidle" });

			const rail = page.locator("[data-slot='rail']");
			const header = page.getByRole("banner");
			const statusBar = page.locator("[data-slot='status-bar']");
			await expect(rail).toBeVisible();
			await expect(header).toBeVisible();
			await expect(statusBar).toBeVisible();
			await expect(page.locator("[data-slot='noise-layer']")).toHaveCount(0);
			await expect(page.getByRole("navigation", { name: "主导航" })).toBeVisible();
			await expect(page.getByRole("navigation", { name: "系统子导航" })).toBeVisible();

			// Exact V15 desktop geometry: 52px rail, 44px topbar, 28px status bar
			const railBox = await rail.boundingBox();
			const headerBox = await header.boundingBox();
			const statusBox = await statusBar.boundingBox();
			expect(railBox).not.toBeNull();
			expect(headerBox).not.toBeNull();
			expect(statusBox).not.toBeNull();
			expect(Math.round(railBox!.width)).toBe(52);
			expect(Math.round(headerBox!.height)).toBe(44);
			expect(Math.round(statusBox!.height)).toBe(28);

			const mainBox = await page.getByRole("main").boundingBox();
			expect(mainBox).not.toBeNull();
			expect(Math.round(mainBox!.width)).toBeGreaterThanOrEqual(viewport.width - 54);

			// Single scroll container: [data-scroll-pane="main"] scrolls, body has no overflow scrollbar
			await page.goto(`${webOrigin}/portfolio`, { waitUntil: "networkidle" });
			const scrollInfo = await page.evaluate(() => {
				const pane = document.querySelector("[data-scroll-pane='main']");
				const paneStyle = pane ? window.getComputedStyle(pane) : null;
				return {
					paneOverflowY: paneStyle?.overflowY ?? null,
					docHorizontalOverflow: document.documentElement.scrollWidth > window.innerWidth + 1,
				};
			});
			expect(["auto", "scroll"]).toContain(scrollInfo.paneOverflowY);
			expect(scrollInfo.docHorizontalOverflow).toBe(false);
		}

		// 200% zoom check (683x384 viewport): zero horizontal overflow on / and /system/settings
		await page.setViewportSize({ width: 683, height: 384 });
		for (const route of ["/", "/system/settings"]) {
			await page.goto(`${webOrigin}${route}`, { waitUntil: "networkidle" });
			const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
			expect(overflow).toBe(false);
		}

		// Today (/) displays Today tab cleanly without domain sub-nav; Research (/research) keeps research sub-nav.
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("today-subtab")).toBeVisible();
		await expect(page.locator("nav[aria-label$='子导航']")).toHaveCount(0);

		await page.goto(`${webOrigin}/research`, { waitUntil: "networkidle" });
		await expect(page.getByRole("navigation", { name: "研究子导航" })).toBeVisible();
		expect(browserErrors.filter((line) => !line.includes("status of 422"))).toEqual([]);
	});

	test("V15 Mist/Carbon theme + T toggle, CN/Intl toggle, 2px solid focus, Cmd+K lossless focus restore, ?, and QueryClock time-travel", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/system/settings`, { waitUntil: "networkidle" });

		// Verify real settings controls, persistent right-pane live preview, alerts panel & TradingView attribution link.
		const preview = page.getByTestId("settings-live-corner-preview");
		await expect(preview).toBeVisible();
		await expect(preview).toContainText("¥8,530.00");
		await expect(page.getByTestId("settings-alerts-panel")).toBeVisible();
		await expect(page.getByTestId("settings-upstream-sources")).toBeVisible();
		const tvLink = page.getByTestId("settings-tradingview-link");
		await expect(tvLink).toHaveAttribute("href", "https://www.tradingview.com/");
		await expect(page.getByText("暂不可用")).toHaveCount(0);

		// Default Mist -> toggle Carbon via button, verify reload persistence, then test T key toggle.
		await page.getByTestId("settings-theme-carbon").click();
		await expect(page.locator("html")).toHaveAttribute("data-theme", "carbon");
		await page.getByTestId("settings-region-intl").click();
		await expect(page.locator("html")).toHaveAttribute("data-market-region", "intl");

		await page.reload({ waitUntil: "networkidle" });
		await expect(page.locator("html")).toHaveAttribute("data-theme", "carbon");
		await expect(page.locator("html")).toHaveAttribute("data-market-region", "intl");

		// Right-pane live preview immediately reflects density changes without opening any dev drawer
		await expect(preview).toContainText("国泰中证全指证券公司交易型开放式指数证券投资基金");
		await page.getByTestId("settings-density-relaxed").click();
		await expect(preview).toContainText("宽松 (50px)");
		await page.getByTestId("settings-density-standard").click();

		// Expand collapsible alerts rules matrix and verify toggle persistence
		await page.getByTestId("settings-alerts-toggle").click();
		const ruleToggle = page.getByTestId("alert-rule-enabled-ops_wave_failure");
		await expect(ruleToggle).toBeVisible();
		const beforeChecked = await ruleToggle.getAttribute("aria-checked");
		await ruleToggle.click();
		await expect(ruleToggle).toHaveAttribute("aria-checked", beforeChecked === "true" ? "false" : "true");
		// Restore original toggle state
		await ruleToggle.click();
		await expect(ruleToggle).toHaveAttribute("aria-checked", beforeChecked ?? "true");

		await page.getByTestId("settings-send-test-alert").click();
		await expect(page.getByTestId("settings-test-alert-receipt")).toBeVisible();

		// Press T key (outside input) to instant-toggle Carbon -> Mist (avoid clicking inside 52px rail!)
		await page.getByRole("heading", { name: "偏好设置", level: 1 }).click();
		await page.keyboard.press("t");
		await expect(page.locator("html")).toHaveAttribute("data-theme", "mist");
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

		// Cmd+K open & cancel restores focus losslessly to prior trigger
		await cmdBtn.focus();
		await cmdBtn.click();
		await expect(page.getByTestId("command-palette-dialog")).toBeVisible();
		await page.keyboard.press("Escape");
		await expect(page.getByTestId("command-palette-dialog")).toHaveCount(0);
		await expect(cmdBtn).toBeFocused();

		// Executable Cmd+K command palette: filter action mode (>), run doctor, verify receipt toast.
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

		// QueryClock pill -> historical time-travel banner -> one-click return to live.
		const clockPill = page.getByTestId("query-clock-pill");
		await expect(clockPill).toBeVisible();
		await clockPill.click();
		await expect(page.getByTestId("query-clock-popover")).toBeVisible();
		await page.getByTestId("query-clock-step-prev").click();
		const banner = page.getByTestId("query-clock-time-travel-banner");
		await expect(banner).toBeVisible();
		await expect(banner).toContainText("历史视界");
		await expect(banner).toContainText("严禁剧透未来");
		await page.keyboard.press("Escape");
		await page.getByTestId("query-clock-banner-return-live").click();
		await expect(banner).toHaveCount(0);

		await expectNoSeriousA11yFourWay(page);
		expect(browserErrors).toEqual([]);
	});

	test("all four density previews retain keyboard access, exact prices and one full row", async ({
		page,
	}, testInfo) => {
		await page.goto(`${webOrigin}/system/settings`, { waitUntil: "networkidle" });
		const preview = page.getByTestId("settings-live-corner-preview");
		const detail = page.getByTestId("settings-row-detail");
		for (const [width, height] of [
			[1366, 768],
			[1536, 920],
		] as const) {
			await page.setViewportSize({ width, height });
			for (const theme of ["mist", "carbon"]) {
				await page.getByTestId(`settings-theme-${theme}`).click();
				for (const [density, px] of [
					["ultra-compact", 28],
					["compact", 35],
					["standard", 42],
					["relaxed", 50],
				] as const) {
					await page.getByTestId(`settings-density-${density}`).click();
					const row = page.getByTestId("preview-name-512880.SH");
					await row.focus();
					await page.keyboard.press("Tab");
					await page.keyboard.press("Shift+Tab");
					await expect(row).toBeFocused();
					await expect(detail).toContainText("交易型开放式指数证券投资基金");
					await expect(preview).toContainText("+0.003536%");
					for (const condition of ["报价缺测", "停牌冻结", "超限 9.1 个百分点"])
						await expect(preview).toContainText(condition);
					const measured = await preview.locator("tbody tr").evaluateAll((rows) =>
						rows.map((row) => {
							const cc = Array.from(row.querySelectorAll("td"));
							return {
								height: row.getBoundingClientRect().height,
								clipped: cc.some((c) => c.scrollWidth > c.clientWidth + 1),
								text: row.textContent,
							};
						}),
					);
					const tag = `settings-${width}-${theme}-${density}`;
					await testInfo.attach(tag + "-rows", { body: JSON.stringify(measured), contentType: "application/json" });
					await testInfo.attach(tag, {
						body: await preview.screenshot({ animations: "disabled" }),
						contentType: "image/png",
					});
					for (const m of measured) {
						expect(m.clipped, tag + " " + m.text).toBe(false);
						expect(Math.abs(m.height - px), tag + " " + m.text).toBeLessThanOrEqual(1);
					}
				}
			}
		}
		const connection = page.getByRole("button", { name: /定位.*连接/ });
		await connection.focus();
		await page.keyboard.press("Enter");
		await expect(page.getByTestId("settings-upstream-sources")).toBeInViewport();
		expect(
			await page
				.getByTestId("settings-upstream-sources")
				.evaluate((section) => section.contains(document.activeElement)),
		).toBe(true);
	});

	test("System v2 renders business hero, 08:00-23:00 clock axis, intraday health, cache prune, doctor, and backup", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/system`, { waitUntil: "networkidle" });

		// Verify V15 /system single-screen overview + secondary tabs (watermarks, dq, drift)
		await expect(page.getByTestId("system-business-status-hero")).toBeVisible();
		await expect(page.getByTestId("system-affected-banner")).toBeVisible();
		await expect(page.getByTestId("system-waves-timeline")).toBeVisible();
		await expect(page.getByTestId("system-proportional-clock-axis")).toBeVisible();

		await page.getByTestId("system-action-doctor").click();
		await expect(page.getByTestId("system-action-receipt")).toContainText("系统体检回执");

		await page.getByTestId("system-action-backup").click();
		await expect(page.getByTestId("system-action-receipt")).toContainText("本地热备完成");

		// Intraday telemetry & one-click cache prune
		const intradayPanel = page.getByTestId("system-intraday-health-panel");
		await expect(intradayPanel).toBeVisible();
		await page.getByTestId("system-prune-intraday-cache").click();
		await expect(page.getByTestId("system-action-receipt")).toContainText("日内缓存清理完成");

		// Switch secondary tabs to inspect watermarks, dq_anomalies, and drift log
		await page.getByTestId("system-tab-watermarks").click();
		await expect(page.getByTestId("system-watermarks-table")).toBeVisible();
		await page.getByTestId("system-tab-dq").click();
		await expect(page.getByTestId("system-anomalies-table")).toBeVisible();
		await page.getByTestId("system-tab-drift").click();
		await expect(page.getByTestId("system-drift-panel")).toBeVisible();
		await page.getByTestId("system-tab-overview").click();

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});
});
