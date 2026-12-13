import { readFile } from "node:fs/promises";
import { expect, type Page, test } from "@playwright/test";
import { expectNoSeriousA11yBothThemes } from "./axe-helper";

function requiredEnvironment(name: string): string {
	const value = process.env[name]?.trim();
	if (!value) throw new Error(`${name} is required`);
	return value;
}

const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");
const apiOrigin = requiredEnvironment("DITTO_SYSTEM_API_ORIGIN");
const API_HEADERS = { "X-Ditto-API-Contract-Version": "v1" };

const RUN_A = "sys-fx-nav-001";
const RUN_B = "sys-fx-nav-002";

function captureBrowserErrors(page: Page): string[] {
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));
	page.on("console", (message) => {
		if (message.type() === "error") errors.push(message.text());
	});
	return errors;
}

function screenDrawer(page: Page) {
	return page.locator("[role='dialog'], [data-state='open']").filter({ hasText: "成交证据下钻" }).first();
}

async function fetchCalendarAnchor(page: Page): Promise<string> {
	const response = await page.request.get(`${apiOrigin}/api/v1/ingestion/status`, { headers: API_HEADERS });
	expect(response.status()).toBe(200);
	const payload = (await response.json()).data as {
		datasets: Array<{ dataset: string; latest_date: string | null; latest_status: string | null }>;
	};
	const calendar = payload.datasets.find((dataset) => dataset.dataset === "calendar");
	expect(calendar?.latest_status).toBe("success");
	expect(calendar?.latest_date).toBeTruthy();
	return calendar?.latest_date ?? "";
}

test.describe.serial("backtest research loop: multi-run NAV compare, research judgment -> Strategy Studio v3 / Next-Day Plan, and trade drill-down", () => {
	test("overlays two completed runs with legend toggles, caliber table, common-window CSV export, and Dark+Light a11y", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.goto(`${webOrigin}/research/backtests`);

		await page.getByRole("checkbox", { name: `加入对比 ${RUN_B}` }).check();
		await page.getByRole("button", { name: `选择回测 ${RUN_A}` }).click();
		await page.getByRole("link", { name: "打开回测结果" }).click();
		await page.getByRole("button", { name: "加入对比", exact: true }).click();
		await expect(page.getByRole("status")).toContainText("已加入对比");
		await page.reload();
		await expect(page.getByRole("button", { name: "移出对比", exact: true })).toBeVisible();

		const detailCompare = page.getByRole("button", { name: "对比视图", exact: true });
		await detailCompare.focus();
		await page.keyboard.press("Enter");
		const detailComparePanel = page.getByTestId("backtest-compare-tab-panel");
		await expect(detailComparePanel).toBeVisible();
		await expect(detailComparePanel.getByTestId("compare-interval-diff-pp")).toBeVisible();

		await page.goto(`${webOrigin}/research/backtests`);
		await expect(page.getByTestId("compare-selection-count")).toContainText("2/8");
		await page.getByRole("button", { name: "回测对比" }).click();
		const dialog = page.getByRole("dialog", { name: "回测对比" });
		await expect(dialog).toBeVisible();

		const chartHost = page.locator('[data-chart-interaction-contract="backtest-multi-run-nav"]');
		await expect(chartHost.locator("canvas").first()).toBeVisible();

		const legend = dialog.getByTestId("multi-run-legend");
		await expect(legend.getByRole("button", { name: RUN_A })).toHaveAttribute("data-legend-visible", "true");
		await legend.getByRole("button", { name: RUN_B }).click();
		await expect(legend.getByRole("button", { name: RUN_B })).toHaveAttribute("data-legend-visible", "false");

		const table = dialog.getByTestId("multi-run-metrics");
		for (const runId of [RUN_A, RUN_B]) {
			await expect(table.locator(`tr[data-run-id='${runId}']`)).toHaveAttribute("data-report-published", "true");
		}
		const caliber = dialog.getByTestId("multi-run-caliber");
		for (const runId of [RUN_A, RUN_B]) {
			await expect(caliber.locator(`tr[data-run-id='${runId}']`)).toHaveAttribute("data-caliber-comparable", "true");
		}

		const shared = dialog.getByRole("region", { name: "共同区间收益" });
		await shared.getByLabel("开始").fill("2026-01-06");
		await shared.getByLabel("结束").fill("2026-01-08");
		await expect(shared).toContainText("2026-01-06 至 2026-01-08 · 3 个交易日");

		const exportButton = dialog.getByRole("button", { name: "导出对比 CSV" });
		await exportButton.focus();
		const downloaded = page.waitForEvent("download");
		await page.keyboard.press("Enter");
		const download = await downloaded;
		expect(download.suggestedFilename()).toBe("backtest-compare.csv");
		const csv = await readFile((await download.path())!, "utf8");
		expect(csv).toContain("# shared_window=2026-01-06 至 2026-01-08 · 3 个交易日");
		expect(csv).toContain(RUN_A);
		expect(csv).toContain(RUN_B);

		await expectNoSeriousA11yBothThemes(page);
		await page.keyboard.press("Escape");
		expect(browserErrors).toEqual([]);
	});

	test("saves research judgment from comparison and hands off to Strategy Studio v3 and sourced Next-Day Plan", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.goto(`${webOrigin}/research/backtests`);
		await page.getByRole("checkbox", { name: `加入对比 ${RUN_A}` }).check();
		await page.getByRole("checkbox", { name: `加入对比 ${RUN_B}` }).check();
		await page.getByRole("button", { name: "回测对比" }).click();
		const section = page.getByRole("dialog", { name: "回测对比" }).getByTestId("research-judgment-section");

		await section.getByLabel("判断结论").fill("两个 run 同口径可比；001 回撤更浅但收益略低，次日优先观察放量修复");
		await section.getByLabel("后续验证策略版本").selectOption("sys-fx-etf-rotation@1");
		await section.getByRole("button", { name: "保存研究判断" }).click();
		const judgmentId = (await section.getByText(/research-judgment:sha256:/).first().textContent()) ?? "";
		expect(judgmentId).toMatch(/^research-judgment:sha256:[0-9a-f]{64}$/u);

		await page.reload();
		await page.getByRole("button", { name: "回测对比" }).click();
		const entry = page
			.getByRole("dialog", { name: "回测对比" })
			.getByTestId("research-judgment-section")
			.getByTestId("research-judgment-entry");
		await expect(entry).toContainText(judgmentId);

		// Hand off to 5-Block Strategy Studio v3
		await entry.getByRole("link", { name: /进入验证 sys-fx-etf-rotation@v1/ }).click();
		await expect(page.getByTestId("strategy-studio-v3-page")).toBeVisible();

		// Convert judgment into sourced Next-Day Plan on Watchlist
		await page.goto(`${webOrigin}/markets/watchlist?judgment=${encodeURIComponent(judgmentId)}`);
		const panel = page.locator('[data-info-unit="watchlist-next-day-plan"]');
		const anchor = await fetchCalendarAnchor(page);
		await expect(panel.getByLabel("观察日期")).toHaveValue(anchor);
		await expect(panel.getByTestId("plan-source-judgment")).toContainText(judgmentId);

		await page.getByRole("button", { name: "添加标的" }).click();
		await page.getByLabel("搜索代码或名称").fill("510300");
		await page.getByRole("button", { name: "检索" }).click();
		await page.getByRole("button", { name: "加入自选 沪深300ETF-回测验收" }).click();
		await panel.getByRole("checkbox", { name: /回测验收/ }).check();
		await panel.getByLabel("510300 候选理由").fill("按判断结论执行观察：放量收复则保留");
		await panel.getByLabel("次日计划", { exact: true }).fill("次日开盘观察放量修复是否延续");
		await panel.getByRole("button", { name: "保存理由与次日计划" }).click();
		await expect(panel.getByText(/next-day-plan:sha256:/)).toBeVisible();
		expect(browserErrors).toEqual([]);
	});

	test("drills trade report row -> evidence drawer -> instrument chart focus, paginates & exports closed trades CSV, and keeps drill banner unclipped", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/research/backtests/${RUN_A}`);
		await expectNoSeriousA11yBothThemes(page);

		await page.getByRole("tab", { name: "成交" }).click();
		await expect(page.locator("[data-info-unit='trade-record']")).toHaveCount(20);
		await expect(page.getByText("显示 1–20 / 31 笔已平仓交易")).toBeVisible();
		await page.getByRole("button", { name: "下一页" }).press("Enter");
		await expect(page.getByText("显示 21–31 / 31 笔已平仓交易")).toBeVisible();

		const exportButton = page.getByRole("button", { name: "导出全部已平仓交易 CSV" });
		await exportButton.focus();
		const downloaded = page.waitForEvent("download");
		await page.keyboard.press("Enter");
		const download = await downloaded;
		expect(download.suggestedFilename()).toBe(`${RUN_A}-trades.csv`);
		const csv = await readFile((await download.path())!, "utf8");
		const dataRows = csv
			.split("\n")
			.filter((line) => line && !line.startsWith("#") && !line.startsWith("trade_date,"));
		expect(dataRows).toHaveLength(31);

		// Keyboard drill-down: evidence drawer -> instrument chart buy marker -> return link
		const firstEvidence = page.locator("[data-testid^='trade-evidence-']").first();
		await firstEvidence.focus();
		await page.keyboard.press("Enter");
		await expect(screenDrawer(page)).toBeVisible();
		await expect(page.getByTestId("trade-evidence-rows")).toBeVisible();

		const buyLink = page.locator("[data-testid^='drill-link-buy-']").first();
		await buyLink.focus();
		await page.keyboard.press("Enter");

		const banner = page.locator("[data-state='drill-focus']").first();
		await expect(banner).toBeVisible();
		await expect(banner).toContainText(RUN_A);
		const host = page.locator("[data-chart-interaction-contract^='instrument-candles-']");
		await expect(host).toHaveAttribute("data-chart-marker-times", /\d+/);

		// Visual gate: drill banner height is content-driven and never clipped
		const clipState = await banner.evaluate((element) => {
			const box = element.getBoundingClientRect();
			const lineHeight = Number.parseFloat(window.getComputedStyle(element).lineHeight);
			return { rectH: box.height, scrollH: element.scrollHeight, clientH: element.clientHeight, lineHeight };
		});
		expect(clipState.rectH).toBeGreaterThanOrEqual(clipState.lineHeight + 16);
		expect(clipState.scrollH - clipState.clientH).toBeLessThanOrEqual(2);

		await expectNoSeriousA11yBothThemes(page);

		const backLink = page.getByRole("link", { name: `返回回测 ${RUN_A}` });
		await backLink.focus();
		await page.keyboard.press("Enter");
		await expect(page.getByTestId("backtest-detail-identity")).toContainText(RUN_A);
		expect(browserErrors).toEqual([]);
	});
});
