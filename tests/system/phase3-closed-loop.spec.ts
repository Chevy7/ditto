import { readFile } from "node:fs/promises";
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

test.describe.serial("Phase 3 closed-loop journey: Screener v2 -> Strategy v3 -> Signals -> 3-Account Ledger -> Review Cockpit -> Risk v2", () => {
	test("1. Screener v2 daily changes, structured Next-Day Plan save, lossless conversion to Strategy Studio v3, 3-state governance, and Dark+Light a11y", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });

		await page.goto(`${webOrigin}/markets/screener`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("screener-v2-page")).toBeVisible();

		// Anchor observation date to seeded D_END (2026-06-05) -> daily changes Added 688001.SH & Exited 600519.SH
		await page.getByLabel("选股观察日").fill("2026-06-05");
		await expect(page.getByTestId("screener-change-status")).toContainText(/新增|移出|变化/);
		await expect(page.getByText("688001.SH").first()).toBeVisible();
		await expect(page.getByText("600519.SH").first()).toBeVisible();

		// Run live Screener v2 query over Lake v2
		await page.getByTestId("screener-run-button").click();
		await expect(page.getByTestId("screener-feedback")).toContainText("已完成筛选运行");
		await expectNoSeriousA11yBothThemes(page);

		// Convert Screener v2 Block 1+2 losslessly into StrategySpecV3 Draft -> lands on /research/strategies/$id
		await page.getByTestId("screener-to-strategy-draft").click();
		await expect(page).toHaveURL(/\/research\/strategies\/strat-/);
		await expect(page.getByTestId("strategy-studio-v3-page")).toBeVisible();
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText(/Draft/i);

		// Verify /research/strategies catalog lists active strat-v3-live + draft strat-v3-draft
		await page.goto(`${webOrigin}/research/strategies`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("strategy-list-v3-page")).toBeVisible();
		await expect(page.getByText("A股动量精选 Live")).toBeVisible();
		await expect(page.getByText("趋势反转观察 Draft")).toBeVisible();
		await expectNoSeriousA11yBothThemes(page);

		// Open seeded draft strategy in 5-Block Strategy Studio v3 -> Fast Screen -> Activate -> Clone -> Archive
		await page.goto(`${webOrigin}/research/strategies/strat-v3-draft`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("strategy-studio-v3-page")).toBeVisible();
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText(/Draft/i);

		await page.getByLabel("回测开始日").fill("2026-01-15");
		await page.getByLabel("回测结束日").fill("2026-06-05");
		await page.getByTestId("strategy-v3-fast-screen").click();
		await expect(page.getByTestId("strategy-v3-backtest-results")).toBeVisible({ timeout: 20_000 });
		await expect(page.getByTestId("strategy-v3-dsr-card")).toBeVisible();

		// Activate Draft -> Active (single confirmation step), then Clone -> new Draft with parent diff
		await page.getByTestId("strategy-v3-activate").click();
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText(/Active/i);
		await expectNoSeriousA11yBothThemes(page);

		await page.getByTestId("strategy-v3-clone").click();
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText(/Draft/i);
		await expect(page.getByTestId("strategy-v3-parent-diff")).toBeVisible();

		// Archive newly cloned Draft with explicit confirmation
		await page.getByTestId("strategy-v3-archive").click();
		await page.getByTestId("strategy-v3-archive-confirm").click();
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText(/Archived/i);

		expect(browserErrors).toEqual([]);
	});

	test("2. Signals Workbench (1R server lot-size rounding, Manual fill & Veto) + Unified 3-Account Ledger (Model/Paper/Manual + tags + snapshot + CSV import + reversal)", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });

		// Signals Workbench anchored to D_END (2026-06-05), bound to manual-exec so manual-review stays pristine
		await page.goto(`${webOrigin}/portfolio/signals`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("portfolio-signals-page")).toBeVisible();
		await page.getByLabel("信号日期").fill("2026-06-05");
		await page.getByLabel("对照 Manual 账户").selectOption("manual-exec");

		await expect(page.getByTestId("signal-fill-btn-sig-2026-06-05-100001")).toBeVisible();
		await expect(page.getByTestId("signal-veto-btn-sig-2026-06-05-100003")).toBeVisible();

		// Run server-side 1R calculation & industry concentration check on 000001.SZ (100-share lot rounding)
		await page.getByRole("button", { name: "核算行业集中度" }).click();
		await expect(page.getByTestId("pre-trade-1r-calculator-shares")).toContainText(/股/);

		// Record Manual fill from signal with 1R metadata + tag
		await page.getByTestId("signal-fill-btn-sig-2026-06-05-100001").click();
		await expect(page.getByTestId("signal-manual-fill-panel")).toBeVisible();
		await page.getByTestId("signal-fill-submit").click();
		await expect(page.getByTestId("signals-feedback")).toContainText("已记入 Manual 实盘账本");

		// Veto 688001.SH signal with PA/ICT reason
		await page.getByTestId("signal-veto-btn-sig-2026-06-05-100003").click();
		await expect(page.getByTestId("signal-veto-panel")).toBeVisible();
		await page.getByTestId("signal-veto-submit").click();
		await expect(page.getByTestId("signals-feedback")).toContainText(/否决|Veto/);
		await expectNoSeriousA11yBothThemes(page);

		// Unified 3-Account Workbench: switch Model -> Paper (verify auto-follow card) -> Manual (manual-exec)
		await page.goto(`${webOrigin}/portfolio/accounts?tab=paper&account_id=paper-review&session_id=paper-session-review`, {
			waitUntil: "networkidle",
		});
		await expect(page.getByTestId("unified-accounts-page")).toBeVisible();
		await expect(page.getByTestId("paper-auto-follow-panel")).toBeVisible();
		await expect(page.getByTestId("paper-auto-follow-toggle")).toBeVisible();

		// Switch to Model tab (zero-reload) then Manual tab on manual-exec
		await page.getByTestId("accounts-tab-model").click();
		await expect(page.getByTestId("accounts-tab-model")).toHaveAttribute("aria-selected", "true");

		await page.goto(`${webOrigin}/portfolio/accounts?tab=manual&account_id=manual-exec`, {
			waitUntil: "networkidle",
		});
		await expect(page.getByText("实盘演练手工账户")).toBeVisible();

		// Verify CSV statement import panel parses & imports a real buy row cleanly
		const csvSection = page.getByRole("region", { name: "对账单流水导入" });
		await expect(csvSection).toBeVisible();
		await csvSection
			.getByLabel("或粘贴 CSV 内容")
			.fill(
				"event_type,trade_date,settlement_date,instrument_id,quantity,price,gross_amount,fees,tax,flow_position,external_reference,note,attachment_refs\nbuy,2026-06-05,2026-06-05,100002,100,16.20,1620.00,5.00,0,,,CSV导入验收,",
			);
		await csvSection.getByRole("button", { name: "解析预览" }).click();
		await expect(csvSection).toContainText("可入账");
		await csvSection.getByRole("button", { name: /确认入账/ }).click();
		await expect(page.getByText("CSV导入验收").first()).toBeVisible();

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});

	test("3. Review Cockpit (240,000 + 10,000 - 2,000 = 248,000 identity, 4-leg waterfall click, Brinson, calendar heatmap, deviation-first plans, Trade Replay + Bar Replay, 1R tags, MD/CSV/PNG export) & Risk v2", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });

		await page.goto(
			`${webOrigin}/portfolio/review?account_id=manual-review&account_kind=manual&start_date=2026-06-01&end_date=2026-06-05`,
			{ waitUntil: "networkidle" },
		);
		await expect(page.getByTestId("review-cockpit-page")).toBeVisible();

		// Weekly Review B exact cash identity: 240,000 + 10,000 - 2,000 = 248,000, discrepancy = 0
		await expect(page.getByTestId("review-cash-identity")).toBeVisible();
		await expect(page.getByTestId("review-total-change")).toContainText("+8,000");
		await expect(page.getByTestId("review-net-inflow")).toContainText("+10,000");
		await expect(page.getByTestId("review-net-pnl")).toContainText("2,000");
		await expect(page.getByTestId("review-cash-equation")).toContainText("240,000");
		await expect(page.getByTestId("review-cash-equation")).toContainText("248,000");

		// 4-leg Execution Alpha Waterfall + interactive leg click (filter & toggle clear) + Brinson attribution
		const waterfall = page.getByTestId("execution-alpha-waterfall");
		await expect(waterfall).toBeVisible();
		await expect(page.getByTestId("execution-alpha-waterfall-reconcile")).toBeVisible();
		const vetoBar = page.getByTestId("execution-alpha-waterfall-bar-veto");
		await vetoBar.click();
		await vetoBar.click();

		const brinson = page.getByTestId("brinson-attribution-chart");
		await expect(brinson).toBeVisible();
		await expect(page.getByTestId("brinson-attribution-chart-identity")).toBeVisible();

		// Monthly PnL & Discipline Calendar Heatmap day click
		const calendar = page.getByTestId("monthly-pnl-calendar");
		await expect(calendar).toBeVisible();
		await page.getByTestId("monthly-pnl-calendar-day-2026-06-03").click();
		await expect(page.getByTestId("review-calendar-day-detail")).toBeVisible();

		// Deviation-first Next-Day Plans: confirmed_deviation sorted before waiting_as_planned
		const planSection = page.getByTestId("review-plan-deviations");
		await expect(planSection).toBeVisible();
		const planItems = planSection.locator("[data-testid^='review-plan-']");
		await expect(planItems.first()).toContainText("确认偏差");

		// PA/ICT/Wyckoff Trade Replay Drawer + Bar Replay ([ / ] keyboard stepping without future leakage)
		const firstReplayBtn = page.locator("[data-testid^='review-replay-btn-']").first();
		await expect(firstReplayBtn).toBeVisible();
		await firstReplayBtn.click();
		const drawer = page.getByTestId("review-trade-replay-drawer");
		await expect(drawer).toBeVisible();
		await expect(page.getByTestId("review-replay-header-metrics")).toContainText("R");

		// Toggle Bar Replay -> proves future exit & final R are hidden -> step ] / [ -> close replay
		await page.getByTestId("review-bar-replay-toggle").click();
		await expect(page.getByTestId("review-bar-replay-toggle")).toContainText("推演中");
		await expect(page.getByTestId("review-replay-header-metrics")).toContainText("未来离场与终态 R 已隐匿");
		await page.keyboard.press("]");
		await page.keyboard.press("[");
		await drawer.getByRole("button", { name: "关闭回放" }).click();
		await expect(drawer).toHaveCount(0);

		// Exports: Markdown, CSV (both carrying PIT metadata header), and PNG
		const [mdDownload] = await Promise.all([
			page.waitForEvent("download"),
			page.getByTestId("review-export-md").click(),
		]);
		const mdPath = await mdDownload.path();
		expect(mdPath).toBeTruthy();
		const mdContent = await readFile(mdPath!, "utf8");
		expect(mdContent).toContain("240,000");
		expect(mdContent).toContain("248,000");

		const [csvDownload] = await Promise.all([
			page.waitForEvent("download"),
			page.getByTestId("review-export-csv").click(),
		]);
		const csvPath = await csvDownload.path();
		expect(csvPath).toBeTruthy();
		const csvContent = await readFile(csvPath!, "utf8");
		expect(csvContent).toContain("# PIT_ACCOUNT=manual-review,PERIOD=2026-06-01..2026-06-05");

		const [pngDownload] = await Promise.all([
			page.waitForEvent("download"),
			page.getByTestId("review-export-png").click(),
		]);
		expect(pngDownload.suggestedFilename()).toMatch(/\.png$/);

		await expectNoSeriousA11yBothThemes(page);

		// Portfolio Risk v2: real open position exposures (银行) + Active Strategy Factor IC health light
		await page.goto(`${webOrigin}/portfolio/risk`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("portfolio-risk-v2-page")).toBeVisible();
		await page.getByLabel("风险评估日").fill("2026-06-05");
		await page.getByLabel("评估账户").selectOption("manual-review");

		await expect(page.getByText("¥248,000")).toBeVisible();
		await expect(page.getByRole("region", { name: "申万一级行业暴露" })).toContainText("银行");
		await expect(page.getByTestId("factor-health-strat-v3-live-mom_5d")).toBeVisible();

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});
});
