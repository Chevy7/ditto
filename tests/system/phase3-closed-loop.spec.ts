import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";
import { expectNoSeriousA11yBothThemes } from "./axe-helper";
import { captureBrowserErrors, requiredEnvironment } from "./test-helpers";

const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");
const TINY_PNG = Buffer.from(
	"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
	"base64",
);

test.describe.serial("Phase 3 closed-loop journey: Screener v2 -> Strategy v3 -> Signals -> 3-Account Ledger -> Review Cockpit -> Risk v2", () => {
	test("1. Screener v2 daily changes, J/K+Space split chart, Next-Day Plan save with row preservation, Strategy Studio v3 conversion, 3-state governance, and Dark+Light a11y", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });

		await page.goto(`${webOrigin}/markets/screener`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("screener-v2-page")).toBeVisible();

		// Anchor observation date to seeded D_END (2026-06-05) -> daily changes Added 688001.SH & Exited 600519.SH
		const dateInput = page.getByLabel("选股观察日");
		await dateInput.fill("2026-06-05");
		await dateInput.blur();
		await expect(page.getByTestId("screener-change-status")).toContainText(/新增|移出|变化/);
		await expect(page.getByText("688001.SH").first()).toBeVisible();
		await expect(page.getByText("600519.SH").first()).toBeVisible();

		// Keyboard J/K navigation + Space split-screen quick K-line chart
		const changesTable = page.getByRole("table", { name: "选股器每日新增与退出变化清单" });
		const firstDataRow = changesTable.locator("tbody tr").first();
		await firstDataRow.click();
		await expect(changesTable.locator('tbody tr[data-selected="true"]')).toHaveCount(1);
		const firstRowText = await changesTable.locator('tbody tr[data-selected="true"]').innerText();
		await page.keyboard.press("j");
		const secondRowText = await changesTable.locator('tbody tr[data-selected="true"]').innerText();
		expect(secondRowText).not.toBe(firstRowText);
		await page.keyboard.press("k");
		await expect(changesTable.locator('tbody tr[data-selected="true"]')).toContainText(
			firstRowText.split(/\s+/u)[0] ?? "",
		);

		// Open split-screen linked quick chart via Space, verify K-line cockpit renders, then close with Escape
		await page.keyboard.press("Space");
		const quickChart = page.locator("[aria-label*='联动 K 线快查']").first();
		await expect(quickChart).toBeVisible();
		await page.keyboard.press("Escape");
		await expect(quickChart).toHaveCount(0);

		// Expand 688001.SH row via click + Enter -> open Next-Day Plan modal -> adopt filter rule -> save & verify preservation
		const starRow = changesTable.locator("tbody tr", { hasText: "688001.SH" }).first();
		await starRow.click();
		await page.keyboard.press("Enter");
		const expandedPanel = page.getByTestId("screener-expanded-100003");
		await expect(expandedPanel).toBeVisible();

		const planBtn = expandedPanel.locator("[data-testid^='screener-plan-btn-100003-']").first();
		await planBtn.click();
		const planModal = page.getByTestId("screener-next-day-plan-modal");
		await expect(planModal).toBeVisible();
		await planModal.getByTestId("screener-adopt-filter-rule").click();
		await expect(planModal.getByTestId("screener-structured-condition")).toBeVisible();
		await planModal.locator("#screener-plan-verify-text").fill("明早观察688001回踩FVG不破低点介入");
		await planModal.getByTestId("screener-save-plan-submit").click();
		await expect(planModal).toHaveCount(0);

		// Original row selection & expanded state remain preserved after saving Next-Day Plan
		await expect(expandedPanel).toBeVisible();
		await expect(changesTable.locator('tbody tr[data-selected="true"]')).toContainText("688001.SH");

		// Run live Screener v2 query over Lake v2
		await page.getByTestId("screener-run-button").click();
		await expect(page.getByTestId("screener-feedback")).toContainText("已完成筛选运行");
		await expectNoSeriousA11yBothThemes(page);

		// Convert Screener v2 Block 1+2 losslessly into StrategySpecV3 Draft -> lands on /research/strategies/$id
		await page.getByTestId("screener-to-strategy-draft").click();
		await expect(page).toHaveURL(/\/research\/strategies\/strat-/);
		await expect(page.getByTestId("strategy-studio-v3-page")).toBeVisible();
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText("草稿");

		// Verify /research/strategies catalog lists active strat-v3-live + draft strat-v3-draft
		await page.goto(`${webOrigin}/research/strategies`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("strategy-list-v3-page")).toBeVisible();
		await expect(page.getByRole("link",{name:"A股动量精选 Live",exact:true})).toBeVisible();
		await expect(page.getByRole("link",{name:"趋势反转观察 Draft",exact:true})).toBeVisible();
		await expectNoSeriousA11yBothThemes(page);

		// Open seeded draft strategy in 5-Block Strategy Studio v3 -> Track 2 Full Backtest -> Stale Guard -> Auto-Save No-Revert -> 1:1 Dedicated Paper Activation -> Persisted Run Readback -> Clone -> Archive
		await page.goto(`${webOrigin}/research/strategies/strat-v3-draft`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("strategy-studio-v3-page")).toBeVisible();
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText("草稿");

		await page.getByLabel("回测开始日").fill("2026-01-15");
		await page.getByLabel("回测结束日").fill("2026-06-05");
		await page.getByTestId("strategy-v3-full-backtest").click();
		await expect(page.getByTestId("strategy-v3-backtest-results")).toBeVisible({ timeout: 20_000 });
		await expect(page.getByTestId("strategy-v3-dsr-card")).toBeVisible();
		await expect(page.getByTestId("strategy-v3-backtest-results")).toContainText("Track 2");
		const track2Meta = page.getByTestId("strategy-v3-track2-meta");
		await expect(track2Meta).toContainText(/成交 \d+ 笔 · 版本/);
		const identity = track2Meta.getByRole("button", { expanded: false });
		await expect(identity).toHaveAttribute("title", /^strategy-spec-v3:sha256:[0-9a-f]{64}$/);
		const specHash = await identity.getAttribute("title");
		if (!specHash) throw new Error("Missing strategy version identity");
		await identity.click();
		await expect(track2Meta.locator("code")).toHaveText(specHash);
		await track2Meta.getByRole("button", { expanded: true }).click();
		await expect(page.getByTestId("strategy-v3-wf-summary")).toContainText("样本不足 · 未验证");
		const persistedRunLink = page.getByTestId("strategy-v3-persisted-run-link");
		await expect(persistedRunLink).toBeVisible();
		const persistedRunHref = await persistedRunLink.getAttribute("href");
		expect(persistedRunHref).toMatch(/\/research\/backtests\/.+/);

		// Mutate 单票权重上限 (0.25 -> 0.15): old KPIs immediately mark stale and block activation until re-verified
		const maxWeightInput = page.getByLabel("单票权重上限");
		await maxWeightInput.fill("0.15");
		await expect(page.getByTestId("strategy-v3-stale-badge")).toContainText("配置已变更 · 结果过期");
		await expect(page.getByTestId("strategy-v3-activate")).toBeDisabled();

		// Re-run Track 2 Full Backtest: auto-saves cleanly WITHOUT reverting edited 0.15, clears stale badge, re-enables activation
		await page.getByTestId("strategy-v3-full-backtest").click();
		await expect(page.getByTestId("strategy-v3-stale-badge")).toHaveCount(0, { timeout: 20_000 });
		await expect(maxWeightInput).toHaveValue("0.15");
		await expect(page.getByTestId("strategy-v3-activate")).toBeEnabled();

		// Activate Draft -> Active with 1:1 dedicated Paper account (editable initial cash 300,000) + step readback
		await page.getByLabel("专属模拟盘初始资金").fill("300000");
		await page.getByTestId("strategy-v3-activate").click();
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText("已激活");
		const readback = page.getByTestId("strategy-v3-activation-readback");
		await expect(readback).toBeVisible();
		await expect(readback).toContainText("300,000");
		await expectNoSeriousA11yBothThemes(page);

		// Verify Track 2 persisted backtest run readback page opens cleanly from link
		await page.getByTestId("strategy-v3-persisted-run-link").click();
		await expect(page).toHaveURL(/\/research\/backtests\/.+/);
		await page.goBack({ waitUntil: "networkidle" });
		await expect(page.getByTestId("strategy-studio-v3-page")).toBeVisible();

		await page.getByTestId("strategy-v3-clone").click();
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText("草稿");
		await expect(page.getByTestId("strategy-v3-parent-diff")).toBeVisible();

		// Archive newly cloned Draft with explicit confirmation
		await page.getByTestId("strategy-v3-archive").click();
		await page.getByTestId("strategy-v3-archive-confirm").click();
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText("已归档");

		expect(browserErrors).toEqual([]);
	});

	test("2. Signals Workbench (1R server lot-size rounding, Manual fill & Veto) + Unified 3-Account Ledger (Model/Paper/Manual autocomplete + tags + light snapshot + CSV import + reversal)", async ({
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

		// The calculator can explore a 50,000 scenario, but only the real 500,000 ledger may feed Manual.
		const capitalInput = page.getByLabel("总资金");
		const calcToggle = page.locator("summary", { hasText: "展开 1R 头寸试算器" });
		if ((await calcToggle.count()) > 0 && (await calcToggle.isVisible())) {
			await calcToggle.click();
		}
		await capitalInput.fill("50000");
		await page.getByRole("button", { name: "核算行业集中度" }).click();
		const suggestedShares = page.getByTestId("pre-trade-1r-calculator-shares");
		await expect(suggestedShares).toHaveText("500 股");
		await expect(page.getByTestId("signal-fill-btn-sig-2026-06-05-100001")).toBeDisabled();
		await expect(page.getByTestId("signal-veto-btn-sig-2026-06-05-100003")).toBeDisabled();
		await page.getByRole("button", { name: "恢复账户权益" }).click();
		await expect(capitalInput).toHaveValue("500000");
		await page.getByRole("button", { name: "核算行业集中度" }).click();
		// 500,000 × 1% ÷ (12.00 − 11.04) = 5,208.33, rounded down to 52 lots.
		await expect(suggestedShares).toHaveText("5,200 股");
		const topSharesText = (await suggestedShares.innerText()).trim();
		const topSharesMatch = topSharesText.replace(/,/g, "").match(/(\d+)/u);
		const expectedShares = topSharesMatch?.[1];
		expect(expectedShares).toBeTruthy();
		if (!expectedShares) throw new Error(`Expected numeric share count from: ${topSharesText}`);

		// Open inline fill -> target account pill highlights manual-exec AND planned/actual qty matches top 1R calculator identically
		await page.getByTestId("signal-fill-btn-sig-2026-06-05-100001").click();
		const fillPanel = page.getByTestId("signal-manual-fill-panel");
		await expect(fillPanel).toBeVisible();
		await expect(page.getByTestId("signal-fill-target-account")).toContainText("实盘演练手工账户");
		await expect(page.getByTestId("signal-fill-planned-summary")).toContainText(
			new RegExp(Number(expectedShares).toLocaleString("en-US")),
		);
		await expect(fillPanel.getByLabel("实盘成交股数")).toHaveValue(expectedShares);

		// Draft isolation: switching top Manual account MUST immediately close/clear open fillDraft
		await page.getByLabel("对照 Manual 账户").selectOption("manual-review");
		await expect(fillPanel).toHaveCount(0);

		// Switch back to manual-exec, re-open fill, and submit cleanly
		await page.getByLabel("对照 Manual 账户").selectOption("manual-exec");
		await page.getByTestId("signal-fill-btn-sig-2026-06-05-100001").click();
		await expect(fillPanel).toBeVisible();
		await page.getByTestId("signal-fill-submit").click();
		await expect(page.getByTestId("signals-feedback")).toContainText("已记入 Manual 实盘账本");

		// Veto 688001.SH signal with PA/ICT reason
		await page.getByTestId("signal-veto-btn-sig-2026-06-05-100003").click();
		await expect(page.getByTestId("signal-veto-panel")).toBeVisible();
		await page.getByTestId("signal-veto-submit").click();
		await expect(page.getByTestId("signals-feedback")).toContainText(/否决|Veto/);
		await expectNoSeriousA11yBothThemes(page);

		// Unified 3-Account Workbench: Paper (auto-follow card) -> Model -> Manual (manual-exec)
		await page.goto(`${webOrigin}/portfolio/accounts?tab=paper&account_id=paper-review&session_id=paper-session-review`, {
			waitUntil: "networkidle",
		});
		await expect(page.getByTestId("unified-accounts-page")).toBeVisible();
		await expect(page.getByTestId("paper-auto-follow-panel")).toBeVisible();
		await expect(page.getByTestId("paper-auto-follow-toggle")).toBeVisible();

		await page.getByTestId("accounts-tab-model").click();
		await expect(page.getByTestId("accounts-tab-model")).toHaveAttribute("aria-selected", "true");

		await page.goto(`${webOrigin}/portfolio/accounts?tab=manual&account_id=manual-exec`, {
			waitUntil: "networkidle",
		});
		await expect(page.getByText("实盘演练手工账户", { exact: true }).first()).toBeVisible();

		// Manual order entry via InstrumentAutocomplete + collapsible Advanced Drawer (settlement, 1R, PA/ICT tag, local light PNG snapshot)
		await page.getByLabel("事件类型").selectOption("buy");
		await page.getByLabel("交易日期").fill("2026-06-05");
		const instrumentInput = page.getByLabel("标的（代码 / 中文名 / 拼音）");
		await instrumentInput.fill("600519");
		const option = page.getByRole("option", { name: /600519/ }).first();
		await expect(option).toBeVisible();
		await option.click();
		await page.getByLabel("数量").fill("100");
		await page.getByLabel("价格").fill("12.00");
		await page.getByLabel("费用").fill("5");
		await page.getByTestId("manual-composer-advanced-toggle").click();
		await page.getByLabel("结算日期").fill("2026-06-05");
		await page.getByLabel("计划入场价（1R）").fill("12.00");
		await page.getByLabel("结构止损价（1R）").fill("11.00");
		const fvgTagBtn = page.getByRole("button", { name: "ICT_FVG", exact: true });
		await fvgTagBtn.click();
		await expect(fvgTagBtn).toHaveAttribute("aria-pressed", "true");
		await page.getByLabel("上传本地盘面快照").setInputFiles({
			name: "fvg-setup.png",
			mimeType: "image/png",
			buffer: TINY_PNG,
		});
		await expect(page.locator("button[aria-label^='移除附件']")).toHaveCount(1);
		await page.getByLabel("备注").fill("手动联想录单+标签+快照");
		await page.getByRole("button", { name: "记入不可变流水" }).click();
		await expect(page.getByText("手动联想录单+标签+快照").first()).toBeVisible();

		// CSV statement import parses & imports a real buy row cleanly via V15 drawer
		await page.getByTestId("manual-account-actions-menu").click();
		await page.getByTestId("open-manual-statement-import-drawer").click();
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
		await expect(csvSection).toContainText(/导入完成/);
		await page.keyboard.press("Escape");
		await expect(page.getByText("CSV导入验收").first()).toBeVisible();

		// Reversal preview (reversals:preview) + durable reversal on the manual autocomplete event
		const targetArticle = page.locator("article", { hasText: "手动联想录单+标签+快照" }).first();
		await targetArticle.locator("button[aria-label^='冲正 ']").click();
		const preview = page.getByTestId("manual-reversal-preview");
		await expect(preview).toBeVisible();
		await expect(preview).toContainText("冲正前后现金对比");
		await page.getByLabel("冲正原因").fill("演练核验冲正");
		await page.getByRole("button", { name: "确认追加冲正" }).click();
		await expect(page.getByText("冲正事件已追加；原记录仍可审计")).toBeVisible();
		await expect(page.getByText("演练核验冲正").first()).toBeVisible();

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});

	test("3. Review Cockpit (240,000 + 10,000 - 2,000 = 248,000 identity, 4-leg waterfall click-filter, Brinson, 1R tag matrix, calendar heatmap, deviation-first plans, Trade Replay + Bar Replay stepping, MD/CSV/PNG export) & Risk v2", async ({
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

		// Honest comparability guard: without explicit Paper + Model comparators, hide waterfall & show binding prompt while keeping cash/Brinson/tags
		const comparabilityBanner = page.getByTestId("execution-alpha-waterfall-incomparable");
		await expect(comparabilityBanner).toBeVisible();
		await expect(comparabilityBanner).toContainText("请在三轨对照中选择独立的 Paper 账户");
		await expect(comparabilityBanner).toContainText("请在三轨对照中选择 Model 策略");
		await expect(page.getByTestId("execution-alpha-waterfall")).toHaveCount(0);

		// Bind Paper + Model comparators inline -> 8-step closed Execution Alpha Waterfall renders
		await page.getByLabel("对照 Paper 账户", { exact: true }).selectOption("paper-review");
		await page.getByLabel("对照 Model 策略", { exact: true }).selectOption("strat-v3-live");
		const waterfall = page.getByTestId("execution-alpha-waterfall");
		await expect(waterfall).toBeVisible();
		await expect(page.getByTestId("execution-alpha-waterfall-reconcile")).toBeVisible();
		const tradesSection = page.getByRole("region", { name: "周期逐笔交易复盘表" });
		await expect(tradesSection).toContainText(/（[1-9]\d* 笔）/);

		// Real Chromium unified SVG coordinate hit accuracy across BOTH 1280px and 1600px widths
		for (const width of [1280, 1600]) {
			await page.setViewportSize({ width, height: 860 });
			const vetoVisualRect = page.locator('[data-testid="execution-alpha-waterfall-svg-veto"] rect').first();
			const vetoHitButton = page.getByTestId("execution-alpha-waterfall-svg-hit-veto");
			await vetoVisualRect.scrollIntoViewIfNeeded();
			await expect(vetoVisualRect).toBeVisible();
			const box = await vetoVisualRect.boundingBox();
			const hitBox = await vetoHitButton.boundingBox();
			expect(box).not.toBeNull();
			expect(hitBox).not.toBeNull();
			if (!box || !hitBox) throw new Error("Expected waterfall visual rect and hit slot bounding boxes");
			// Hitbox and visual bar share exact SVG coordinate geometry (visual rect lies strictly inside hit slot)
			expect(box.x).toBeGreaterThanOrEqual(hitBox.x - 1);
			expect(box.x + box.width).toBeLessThanOrEqual(hitBox.x + hitBox.width + 1);
			await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
			const clearFilterBtn = page.getByRole("button", { name: /当前按「主动否决」筛选/ });
			await expect(clearFilterBtn).toBeVisible();
			await clearFilterBtn.click();
			await expect(clearFilterBtn).toHaveCount(0);
		}
		await page.setViewportSize({ width: 1366, height: 768 });
		await expect(tradesSection).toContainText(/（[1-9]\d* 笔）/);

		await page.getByTestId("review-secondary-diagnostics").locator("summary").click();
		const brinson = page.getByTestId("brinson-attribution-chart");
		await expect(brinson).toBeVisible();
		await expect(page.getByTestId("brinson-attribution-chart-identity")).toBeVisible();

		// PA/ICT/Wyckoff 1R Tag Expectancy Matrix lives in the V15 Discipline Tags tab
		await page.getByTestId("review-tab-tags").click();
		const tagSection = page.getByRole("region", { name: "PA/ICT/威科夫标签 1R 期望矩阵" });
		await expect(tagSection).toBeVisible();
		const tagTable = tagSection.getByRole("table", { name: "标签胜率与 1R 期望矩阵" });
		await expect(tagTable).toContainText("ICT_FVG");
		await expect(tagTable).toContainText("违纪_追高");
		await expect(tagTable).toContainText("R");

		// Switch back to Attribution tab for Monthly PnL & Discipline Calendar Heatmap, Next-Day Plans & Trade Replay Drawer
		await page.getByTestId("review-tab-attribution").click();
		const secondaryDiag = page.getByTestId("review-secondary-diagnostics");
		if ((await secondaryDiag.getAttribute("open")) === null) {
			await secondaryDiag.locator("summary").click();
		}
		const calendar = page.getByTestId("monthly-pnl-calendar");
		await expect(calendar).toBeVisible();
		await page.getByTestId("monthly-pnl-calendar-day-2026-06-03").click();
		await expect(page.getByTestId("review-calendar-day-detail")).toBeVisible();

		const planSection = page.getByTestId("review-plan-deviations");
		await expect(planSection).toBeVisible();
		const planItems = planSection.locator("[data-testid^='review-plan-']");
		await expect(planItems.first()).toHaveAttribute("data-expanded", "true");
		await expect(planItems.first()).toContainText("区间有违纪标签");
		await expect(planItems.first()).toContainText("请核实是否涉及本计划");
		await expect(planItems.first()).toContainText("待核账本分录：rev-sell-2");
		await expect(planItems.first()).not.toContainText(/rev-buy-2|确认偏差/);
		await expect(planItems.first()).toContainText("贵州茅台");
		await expect(planItems.first()).toContainText("600519.SH");
		await expect(planItems.first()).not.toContainText("#100002");

		// PA/ICT/Wyckoff Trade Replay Drawer + Bar Replay ([ / ] step index verification without future leakage)
		const firstReplayBtn = page.locator("[data-testid^='review-replay-btn-']").first();
		await expect(firstReplayBtn).toBeVisible();
		await firstReplayBtn.click();
		const drawer = page.getByTestId("review-trade-replay-drawer");
		await expect(drawer).toBeVisible();
		await expect(page.getByTestId("review-replay-header-metrics")).toContainText("MAE");
		await expect(page.getByTestId("review-replay-header-metrics")).toContainText("MFE");
		await expect(page.getByTestId("review-replay-header-metrics")).toContainText("R");
		const fvgToggle = drawer.getByLabel("ICT FVG");
		await fvgToggle.check();
		await expect(fvgToggle).toBeChecked();
		await expect(drawer.locator("[aria-label*='交易 K 线回放']")).toBeVisible();

		// Toggle Bar Replay -> proves future exit & final R are hidden -> step ] / [ and assert step index changes
		const replayToggle = page.getByTestId("review-bar-replay-toggle");
		await replayToggle.click();
		await expect(replayToggle).toContainText("推演中");
		await expect(page.getByTestId("review-replay-header-metrics")).toContainText("未来离场与终态 R 已隐匿");
		const initialText = await replayToggle.innerText();
		const initialMatch = initialText.match(/\((\d+)\/(\d+)\)/u);
		expect(initialMatch).not.toBeNull();
		const initialStep = Number(initialMatch![1]);
		const totalSteps = Number(initialMatch![2]);
		expect(totalSteps).toBeGreaterThan(initialStep);

		await page.keyboard.press("]");
		await expect(replayToggle).toContainText(`(${initialStep + 1}/${totalSteps})`);
		await page.keyboard.press("[");
		await expect(replayToggle).toContainText(`(${initialStep}/${totalSteps})`);

		await drawer.getByRole("button", { name: "关闭回放" }).click();
		await expect(drawer).toHaveCount(0);

		// Downloads retain ledger revision semantics independently from the response envelope.
		await page.getByTestId("review-export-menu-trigger").click();
		const [mdDownload] = await Promise.all([
			page.waitForEvent("download"),
			page.getByTestId("review-export-md").click(),
		]);
		const mdPath = await mdDownload.path();
		expect(mdPath).toBeTruthy();
		const mdContent = await readFile(mdPath!, "utf8");
		expect(mdContent).toContain("240,000");
		expect(mdContent).toContain("248,000");
        expect(mdContent).toContain("最新账本修订");
        expect(mdContent).not.toContain("PIT 口径");

		await page.getByTestId("review-export-menu-trigger").click();
		const [csvDownload] = await Promise.all([
			page.waitForEvent("download"),
			page.getByTestId("review-export-csv").click(),
		]);
		const csvPath = await csvDownload.path();
		expect(csvPath).toBeTruthy();
		const csvContent = await readFile(csvPath!, "utf8");
		expect(csvContent).toContain("# LEDGER=latest_available,ACCOUNT=manual-review,PERIOD=2026-06-01..2026-06-05");

		await page.getByTestId("review-export-menu-trigger").click();
		const [pngDownload] = await Promise.all([
			page.waitForEvent("download"),
			page.getByTestId("review-export-png").click(),
		]);
		expect(pngDownload.suggestedFilename()).toMatch(/\.png$/);

		await expectNoSeriousA11yBothThemes(page);

		// The only open position was bought at 14:45 on June 5. The same equity
		// must not expose its industry before the fill, even on an overnight run.
		const riskUrl = `${webOrigin}/portfolio/risk?as_of_date=2026-06-05`;
		await page.goto(`${riskUrl}&phase=PRE_OPEN&account_id=manual-review`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("risk-basis-revaluation-banner")).toContainText("盘前");
		await expect(page.getByText("¥248,000")).toBeVisible();
		const industry = page.getByRole("region", { name: "申万一级行业暴露" });
		await expect(industry).toContainText("当前评估日暂无持仓暴露");
		await page.goto(`${riskUrl}&phase=POST_CLOSE`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("risk-basis-revaluation-banner")).toContainText("盘后");
		await expect(page.getByTestId("portfolio-risk-v2-page")).toBeVisible();
		await expect(page.getByLabel("风险评估日")).toHaveValue("2026-06-05");
		await expect(page.getByLabel("风险评估日")).toBeDisabled();
		await page.getByLabel("评估账户").selectOption("manual-review");

		await expect(page.getByText("¥248,000")).toBeVisible();
		await expect(page.getByTestId("risk-realized-drawdown")).toBeVisible();
		await expect(page.getByTestId("risk-simulated-120d")).toBeVisible();
		await expect(industry).toContainText("银行");
		const factorHealthBadge = page.getByTestId("factor-health-strat-v3-live-mom_5d");
		await expect(factorHealthBadge).toBeVisible();
		await expect(factorHealthBadge).toContainText("样本不足 · 暂不评价长期状态");
		await expect(factorHealthBadge.locator("xpath=ancestor::tr")).toContainText(/\/\s*252/);

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});

	test("4. Global QueryClock Portal popover & 4-page historical readonly rollback (Screener, Signals, Risk, Review)", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });

		// 1. Open Screener v2, dial QueryClock back via Portal popover to 2026-06-03 POST_CLOSE
		await page.goto(`${webOrigin}/markets/screener`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("screener-v2-page")).toBeVisible();

		await page.getByTestId("query-clock-pill").click();
		const popover = page.getByTestId("query-clock-popover");
		await expect(popover).toBeVisible();
		// Popover mounts outside <header> via Portal to escape header z-10 stacking trap
		const insideHeader = await popover.evaluate((el) => Boolean(el.closest("header")));
		expect(insideHeader).toBe(false);

		await page.getByTestId("query-clock-date-input").fill("2026-06-03");
		await page.getByTestId("query-clock-phase-POST_CLOSE").click();
		await page.keyboard.press("Escape");

		await expect(page.getByTestId("query-clock-time-travel-banner")).toContainText("2026-06-03");
		await expect(page.getByTestId("screener-historical-readonly-badge")).toBeVisible();
		await expect(page.getByTestId("screener-to-strategy-draft")).toBeDisabled();
		expect(await page.getByLabel("选股观察日").inputValue()).toBe("2026-06-03");

		// 2. Signals Workbench: clamps signalDate <= 2026-06-03 & shows readonly badge
		await page.getByRole("link", { name: "组合" }).click();
		await page.getByRole("link", { name: "次日信号" }).click();
		await expect(page.getByTestId("portfolio-signals-page")).toBeVisible();
		await expect(page.getByTestId("signals-historical-readonly-badge")).toBeVisible();
		expect((await page.getByLabel("信号日期").inputValue()) <= "2026-06-03").toBe(true);

		// 3. Portfolio Risk: clamps risk date <= 2026-06-03 & shows readonly badge
		await page.getByRole("link", { name: "组合风险" }).click();
		await expect(page.getByTestId("portfolio-risk-v2-page")).toBeVisible();
		await expect(page.getByTestId("risk-historical-readonly-badge")).toBeVisible();
		expect((await page.getByLabel("风险评估日").inputValue()) <= "2026-06-03").toBe(true);

		// 4. Review Cockpit: clamps end date <= 2026-06-03 & shows readonly badge
		await page.getByRole("link", { name: "深度复盘" }).click();
		await expect(page.getByTestId("review-cockpit-page")).toBeVisible();
		await expect(page.getByTestId("review-historical-readonly-badge")).toBeVisible();
		expect((await page.getByLabel("复盘结束日期").inputValue()) <= "2026-06-03").toBe(true);

		// Return to live clears time-travel banner cleanly
		await page.getByTestId("query-clock-banner-return-live").click();
		await expect(page.getByTestId("query-clock-time-travel-banner")).toHaveCount(0);
		expect(browserErrors).toEqual([]);
	});

	test("Stage N2D: Signals pre-open check + 5-level depth + executed_at fill -> Review Intraday TCA & 5m drill-down", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1366, height: 768 });
		// Synchronize browser clock with fixture backend PRE_OPEN session (2026-06-05 09:24:30 CST) — zero page.route mocks!
		await page.clock.setFixedTime(new Date("2026-06-05T09:24:30+08:00"));

		// 1. Signals: real backend pre-open check -> AuctionPrecheckBadge (×100 verified!) + OrderBookDepthLadder + executed_at input
		await page.goto(`${webOrigin}/portfolio/signals`, { waitUntil: "networkidle" });
		await page.getByLabel("信号日期").fill("2026-06-05");
		const manual = page.getByLabel("对照 Manual 账户");
		await expect(manual).toHaveValue("");
		await expect(page.locator("[data-testid^='signal-fill-btn-']").first()).toBeDisabled();
		await manual.selectOption("manual-exec");
		await expect(manual).toHaveValue("manual-exec");
		const preOpenBtn = page.getByTestId("signals-pre-open-check-btn");
		await expect(preOpenBtn).toBeEnabled();
		const preOpenRespPromise = page.waitForResponse(
			(res) => res.url().endsWith("/api/v1/portfolio/signals/pre-open-check") && res.request().method() === "POST",
		);
		await preOpenBtn.click();
		expect((await preOpenRespPromise).status()).toBe(200);
		await expect(page.getByTestId("signals-pre-open-summary")).toContainText("可执行 1");
		await expect(page.getByTestId("signals-pre-open-summary")).toContainText("追高警示 1");
		// N2-1 end-to-end: backend ratio 0.04 renders as +4.00% (never +0.04%)
		const badges = page.getByTestId("auction-precheck-badge");
		await expect(badges.first()).toBeVisible();
		await expect(page.getByRole("main")).toContainText("+4.00%");
		await page.getByRole("button", { name: /竞价与盘口五档/ }).click();
		await expect(page.getByTestId("order-book-depth-ladder")).toBeVisible();

		// Open manual fill panel and verify executed_at HH:MM:SS input works cleanly
		const firstFillBtn = page.locator("[data-testid^='signal-fill-btn-']").first();
		await firstFillBtn.click();
		const executedAtInput = page.getByTestId("signal-fill-executed-at");
		await expect(executedAtInput).toBeVisible();
		await executedAtInput.fill("10:15:20");
		await expect(executedAtInput).toHaveValue("10:15:20");

		// 2. Review: real backend IntradayTcaQueryService + click trade -> real 5m minute replay drawer
		const tcaRespPromise = page.waitForResponse(
			(res) => res.url().includes("/api/v1/portfolio/reviews/intraday-tca") && res.request().method() === "GET",
		);
		await page.goto(
			`${webOrigin}/portfolio/review?account_id=manual-review&account_kind=manual&start_date=2026-06-01&end_date=2026-06-05`,
			{ waitUntil: "networkidle" },
		);
		const tcaResp = await tcaRespPromise;
		expect(tcaResp.status()).toBe(200);
		const tcaJson = (await tcaResp.json()).data as {
			time_buckets: Array<{ bucket_key: string; trade_count: number; win_rate: number | null; expectancy_r: number | null }>;
		};
		// N2-4 end-to-end: populated session time bucket carries real computed win_rate & expectancy_r (not null)
		const populatedBucket = tcaJson.time_buckets.find((b) => b.trade_count > 0 && b.win_rate !== null);
		expect(populatedBucket).toBeDefined();
		expect(populatedBucket?.expectancy_r).not.toBeNull();

		await page.getByTestId("review-tab-tca").click();
		const tcaCard = page.getByTestId("intraday-tca-card");
		await expect(tcaCard).toBeVisible();
		await expect(tcaCard).toContainText("5/5");
		await expect(tcaCard).toContainText("样本不足");
		await expect(tcaCard).toContainText("10:00-11:30 上午盘");

		const barsRespPromise = page.waitForResponse(
			(res) => res.url().includes("/intraday/bars") && res.request().method() === "GET",
		);
		const opener = tcaCard.getByRole("button", { name: /000001\.SZ/ }).first();
		await opener.focus();
		await page.keyboard.press("Enter");
		expect((await barsRespPromise).status()).toBe(200);
		await expect(page.getByTestId("review-replay-period-5m")).toHaveAttribute("aria-pressed", "true");
		const drawer = page.getByTestId("review-trade-replay-drawer");
		await expect(drawer).toBeFocused();
		await page.keyboard.press("Escape");
		await expect(drawer).toHaveCount(0);
		await expect(opener).toBeFocused();
		await opener.click();
		await expect(drawer).toBeFocused();

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors.filter((line) => !line.includes("status of 422"))).toEqual([]);
	});

	test("An uncertain deposit survives reload. A lost response and a failed summary never duplicate cash", async ({page})=>{
		const path="/api/v1/portfolio/accounts/manual-exec";
		const keys:string[]=[];
		const bodies:string[]=[];
		let dropAfterCommit=false;
		let failSummary=false;
		let summaryFailures=0;
		await page.route("**"+path+"/events",async route=>{
			const request=route.request();
			if(request.method()!=="POST") return route.continue();
			keys.push(request.headers()["idempotency-key"]??"");
			bodies.push(request.postData()??"");
			if(keys.length===1) return route.abort("failed");
			const response=await route.fetch();
			expect(response.status()).toBe(201);
			if(dropAfterCommit) return route.abort("failed");
			await route.fulfill({response});
		});
		await page.route("**"+path+"/performance-summary?*",async route=>{
			if(!failSummary) return route.continue();
			summaryFailures++;
			await route.fulfill({status:503,json:{detail:"汇总暂时失联"}});
		});
		await page.goto(webOrigin+"/portfolio/accounts?tab=manual&account_id=manual-exec",{waitUntil:"networkidle"});
		const submit=page.getByTestId("manual-event-submit-btn");
		const pending=page.getByText(/回执待核对/);
		await page.getByTestId("manual-draft-tab-deposit").click();
		await page.getByLabel("总额",{exact:true}).fill("800");
		await page.getByLabel("备注",{exact:true}).fill("断连前入金");
		await submit.click();
		await expect(pending).toBeVisible();
		await page.getByTestId("manual-draft-tab-withdraw").click();
		await page.getByTestId("manual-draft-tab-deposit").click();
		await page.reload({waitUntil:"networkidle"});
		await expect(pending).toBeVisible();
		await expect(page.getByLabel("总额",{exact:true})).toHaveValue("800");
		expect(keys).toHaveLength(1);
		failSummary=true;
		await submit.click();
		await expect(page.getByText(/入账凭证/)).toBeVisible();
		const retry=page.getByRole("button",{name:"重试业绩汇总"});
		await expect(retry).toBeVisible({timeout:10000});
		expect(summaryFailures).toBeGreaterThan(0);
		expect(keys).toHaveLength(2);
		expect(keys[0]).toMatch(/^manual-event:/);
		expect(keys[1]).toEqual(keys[0]);
		expect(bodies[1]).toEqual(bodies[0]);
		failSummary=false;
		await retry.click();
		await expect(retry).toHaveCount(0);
		expect(keys).toHaveLength(2);
		await expect(page.locator("article",{hasText:"断连前入金"})).toHaveCount(1);
		dropAfterCommit=true;
		await page.getByLabel("备注",{exact:true}).fill("断连后入金");
		await submit.click();
		await expect(pending).toBeVisible();
		await page.reload({waitUntil:"networkidle"});
		await expect(pending).toBeVisible();
		await expect(page.locator("article",{hasText:"断连后入金"})).toHaveCount(1);
		await submit.click();
		await expect(page.getByText(/事件已重放/)).toBeVisible();
		await expect(pending).toHaveCount(0);
		await expect(page.locator("article",{hasText:"断连后入金"})).toHaveCount(1);
		expect(keys).toHaveLength(3);
		expect(keys[2]).not.toEqual(keys[1]);
	});
});
