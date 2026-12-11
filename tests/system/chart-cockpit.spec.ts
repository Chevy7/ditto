import { expect, type Page, test } from "@playwright/test";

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

test.describe
	.serial("dev-only showcase route isolation on the production web build", () => {
		test("blocks /showcase with notFound on production builds without console errors", async ({
			page,
		}) => {
			const browserErrors = captureBrowserErrors(page);
			await page.goto(`${webOrigin}/showcase`);

			await expect(page.getByText("Not Found")).toBeVisible();
			await expect(page.locator('[data-chart-interaction-contract="showcase-daily-close"]')).toHaveCount(0);
			await expect(page.locator('[data-chart-interaction-contract="showcase-freshness"]')).toHaveCount(0);
			await expect(page.getByText("Phase 1 共享组件展示")).toHaveCount(0);
			expect(browserErrors).toEqual([]);
		});
	});
