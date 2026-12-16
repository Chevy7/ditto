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
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText(/Draft/i);

		// Verify /research/strategies catalog lists active strat-v3-live + draft strat-v3-draft
		await page.goto(`${webOrigin}/research/strategies`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("strategy-list-v3-page")).toBeVisible();
		await expect(page.getByText("A股动量精选 Live")).toBeVisible();
		await expect(page.getByText("趋势反转观察 Draft")).toBeVisible();
		await expectNoSeriousA11yBothThemes(page);

		// Open seeded draft strategy in 5-Block Strategy Studio v3 -> Track 2 Full Backtest -> Stale Guard -> Auto-Save No-Revert -> 1:1 Dedicated Paper Activation -> Persisted Run Readback -> Clone -> Archive
		await page.goto(`${webOrigin}/research/strategies/strat-v3-draft`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("strategy-studio-v3-page")).toBeVisible();
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText(/Draft/i);

		await page.getByLabel("回测开始日").fill("2026-01-15");
		await page.getByLabel("回测结束日").fill("2026-06-05");
		await page.getByTestId("strategy-v3-full-backtest").click();
		await expect(page.getByTestId("strategy-v3-backtest-results")).toBeVisible({ timeout: 20_000 });
		await expect(page.getByTestId("strategy-v3-dsr-card")).toBeVisible();
		await expect(page.getByTestId("strategy-v3-backtest-results")).toContainText("Track 2");
		await expect(page.getByTestId("strategy-v3-track2-meta")).toContainText(/成交 \d+ 笔/);
		await expect(page.getByTestId("strategy-v3-track2-meta")).toContainText("spec_hash");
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
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText(/Active/i);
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
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText(/Draft/i);
		await expect(page.getByTestId("strategy-v3-parent-diff")).toBeVisible();

		// Archive newly cloned Draft with explicit confirmation
		await page.getByTestId("strategy-v3-archive").click();
		await page.getByTestId("strategy-v3-archive-confirm").click();
		await expect(page.getByTestId("strategy-v3-state-pill")).toContainText(/Archived/i);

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

		// Signals 1R single-source parity: change total capital to 50,000 in top calculator, verify inline fill matches identically
		const capitalInput = page.getByLabel("总资金");
		await capitalInput.fill("50000");
		await page.getByRole("button", { name: "核算行业集中度" }).click();
		const topSharesText = (await page.getByTestId("pre-trade-1r-calculator-shares").innerText()).trim();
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
		await expect(page.getByText("实盘演练手工账户")).toBeVisible();

		// Manual order entry via InstrumentAutocomplete + PA/ICT tag + local light PNG snapshot upload
		await page.getByLabel("事件类型").selectOption("buy");
		await page.getByLabel("交易日期").fill("2026-06-05");
		await page.getByLabel("结算日期").fill("2026-06-05");
		const instrumentInput = page.getByLabel("标的（代码 / 中文名 / 拼音）");
		await instrumentInput.fill("600519");
		const option = page.getByRole("option", { name: /600519/ }).first();
		await expect(option).toBeVisible();
		await option.click();
		await page.getByLabel("数量").fill("100");
		await page.getByLabel("价格").fill("12.00");
		await page.getByLabel("费用").fill("5");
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

		// CSV statement import parses & imports a real buy row cleanly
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

		// Keep synthetic 19.50 fixture offline from live internet intraday tick fetches during L1 calibration
		await page.route("**/api/v1/portfolio/review/intraday-tca**", async (route) => {
			await route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({
					data: {
						account_id: "manual-review",
						start_date: "2026-06-01",
						end_date: "2026-06-05",
						as_of_date: null,
						freshness_semantics: "intraday_cached_non_pit",
						generated_at: "2026-06-05T15:10:00+08:00",
						degraded_trade_count: 0,
						total_trades: 2,
						with_executed_at_count: 2,
						missing_executed_at_count: 0,
						executed_at_coverage_ratio: 1.0,
						vwap_sample_count: 2,
						insufficient_sample_warning: true,
						insufficient_sample_message: "样本不足（N=2 < 20），统计置信度受限，仅供个案复核",
						equal_weighted_vs_vwap_bps: 6.5,
						equal_weighted_net_excess_bps: 3.5,
						equal_weighted_vs_vwap_ci95: null,
						value_weighted_vs_vwap_bps: 7.2,
						value_weighted_net_excess_bps: 4.2,
						value_weighted_vs_vwap_ci95: null,
						avg_overnight_gap_bps: 10.0,
						avg_timing_vs_open_bps: -2.0,
						avg_t0_lockin_mae_pct: -0.005,
						avg_t0_lockin_mae_r: -0.2,
						avg_t0_lockin_mfe_pct: 0.012,
						avg_t0_lockin_mfe_r: 0.45,
						t0_lockin_sample_count: 2,
						total_price_diff_cny: 120.0,
						total_fees_cny: 30.0,
						total_net_excess_cny: 90.0,
						orthogonality_note: "与四腿执行 Alpha 瀑布正交：拆解已发生成交的日内执行微观质量。",
						time_buckets: [],
						trades: [],
					},
				}),
			});
		});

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
		await expect(comparabilityBanner).toContainText("独立 Paper 模拟账户");
		await expect(comparabilityBanner).toContainText("对照 Model 策略基线");
		await expect(page.getByTestId("execution-alpha-waterfall")).toHaveCount(0);

		// Bind Paper + Model comparators inline -> 8-step closed Execution Alpha Waterfall renders
		await page.getByLabel("绑定对照 Paper 账户").selectOption("paper-review");
		await page.getByLabel("绑定对照 Model 策略").selectOption("strat-v3-live");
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
			const clearFilterBtn = page.getByRole("button", { name: /当前按瀑布腿「veto」过滤/ });
			await expect(clearFilterBtn).toBeVisible();
			await clearFilterBtn.click();
			await expect(clearFilterBtn).toHaveCount(0);
		}
		await page.setViewportSize({ width: 1366, height: 768 });
		await expect(tradesSection).toContainText(/（[1-9]\d* 笔）/);

		const brinson = page.getByTestId("brinson-attribution-chart");
		await expect(brinson).toBeVisible();
		await expect(page.getByTestId("brinson-attribution-chart-identity")).toBeVisible();

		// PA/ICT/Wyckoff 1R Tag Expectancy Matrix renders exact seeded tags & R metrics
		const tagSection = page.getByRole("region", { name: "PA/ICT/威科夫标签 1R 期望矩阵" });
		await expect(tagSection).toBeVisible();
		const tagTable = tagSection.getByRole("table", { name: "标签胜率与 1R 期望矩阵" });
		await expect(tagTable).toContainText("ICT_FVG");
		await expect(tagTable).toContainText("违纪_追高");
		await expect(tagTable).toContainText("R");

		// Monthly PnL & Discipline Calendar Heatmap day click
		const calendar = page.getByTestId("monthly-pnl-calendar");
		await expect(calendar).toBeVisible();
		await page.getByTestId("monthly-pnl-calendar-day-2026-06-03").click();
		await expect(page.getByTestId("review-calendar-day-detail")).toBeVisible();

		// Deviation-first Next-Day Plans: confirmed_deviation sorted before waiting_as_planned & displays real security name/code (no bare #100002)
		const planSection = page.getByTestId("review-plan-deviations");
		await expect(planSection).toBeVisible();
		const planItems = planSection.locator("[data-testid^='review-plan-']");
		await expect(planItems.first()).toContainText("确认偏差");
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
		await expect(page.getByTestId("risk-realized-drawdown")).toBeVisible();
		await expect(page.getByTestId("risk-simulated-120d")).toBeVisible();
		await expect(page.getByRole("region", { name: "申万一级行业暴露" })).toContainText("银行");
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

		await page.route("**/api/v1/portfolio/review/intraday-tca**", async (route) => {
			await route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({
					data: {
						account_id: "manual-review",
						start_date: "2026-05-27",
						end_date: "2026-06-03",
						as_of_date: "2026-06-03",
						freshness_semantics: "intraday_cached_non_pit",
						generated_at: "2026-06-03T15:10:00+08:00",
						degraded_trade_count: 0,
						total_trades: 0,
						with_executed_at_count: 0,
						missing_executed_at_count: 0,
						executed_at_coverage_ratio: 0,
						vwap_sample_count: 0,
						insufficient_sample_warning: true,
						insufficient_sample_message: "样本不足（N=0 < 20）",
						equal_weighted_vs_vwap_bps: null,
						equal_weighted_net_excess_bps: null,
						equal_weighted_vs_vwap_ci95: null,
						value_weighted_vs_vwap_bps: null,
						value_weighted_net_excess_bps: null,
						value_weighted_vs_vwap_ci95: null,
						avg_overnight_gap_bps: null,
						avg_timing_vs_open_bps: null,
						avg_t0_lockin_mae_pct: null,
						avg_t0_lockin_mae_r: null,
						avg_t0_lockin_mfe_pct: null,
						avg_t0_lockin_mfe_r: null,
						t0_lockin_sample_count: 0,
						total_price_diff_cny: 0,
						total_fees_cny: 0,
						total_net_excess_cny: 0,
						orthogonality_note: "与四腿执行 Alpha 瀑布正交。",
						time_buckets: [],
						trades: [],
					},
				}),
			});
		});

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
		await page.getByRole("link", { name: "今日信号" }).click();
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

		await page.route("**/api/v1/portfolio/signals/pre-open-check", async (route) => {
			await route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({
					data: {
						as_of_date: "2026-06-04",
						account_id: null,
						market_session: "PRE_OPEN",
						freshness_semantics: "intraday_live_ephemeral",
						short_circuited: false,
						short_circuit_reason: null,
						degraded_reason: null,
						fetched_at: "2026-06-04T09:24:30+08:00",
						executable_count: 1,
						chase_warning_count: 0,
						tight_liquidity_count: 0,
						blocked_count: 0,
						items: [
							{
								instrument_id: 100001,
								ts_code: "600519.SH",
								name: "贵州茅台",
								side: "buy",
								verdict: "executable",
								last_price: 1512.0,
								open_price: 1511.0,
								pre_close: 1508.0,
								gap_pct: 0.002,
								atr_20: 18.0,
								gap_atr: 0.17,
								auction_vol_ratio: 1.05,
								auction_trend_0920_0925: "flat",
								auction_price_change_0920_0925_pct: 0.001,
								auction_unmatched_bias: "balanced",
								spread_bps: 2.5,
								obi_5: 0.12,
								bid_depth_5_cny: 1_500_000,
								ask_depth_5_cny: 1_300_000,
								same_side_depth_5_cny: 1_300_000,
								planned_order_cny: 151_200,
								order_to_depth_ratio: 0.116,
								is_suspended: false,
								is_st: false,
								is_one_word_limit: false,
								is_limit_up_blocked: false,
								is_limit_down_blocked: false,
								reasons: [],
							},
						],
					},
				}),
			});
		});

		await page.route("**/api/v1/market/live/microstructure", async (route) => {
			const body = route.request().postDataJSON() as { instrument_ids?: number[] };
			const instId = body?.instrument_ids?.[0] ?? 100001;
			await route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({
					data: {
						market_session: "PRE_OPEN",
						freshness_semantics: "intraday_live_ephemeral",
						short_circuited: false,
						short_circuit_reason: null,
						degraded_reason: null,
						fetched_at: "2026-06-04T09:24:30+08:00",
						items: [
							{
								instrument_id: instId,
								ts_code: "600519.SH",
								name: "贵州茅台",
								side: "buy",
								last_price: 1512.0,
								pre_close: 1508.0,
								spread_bps: 2.5,
								obi_5: 0.12,
								bid_depth_5_cny: 1_500_000,
								ask_depth_5_cny: 1_300_000,
								same_side_depth_5_cny: 1_300_000,
								order_to_depth_ratio: 0.116,
								liquidity_warning: false,
								warning_reasons: [],
								buy_levels: [{ price: 1511.8, volume_shares: 200, amount_cny: 302_360 }],
								sell_levels: [{ price: 1512.2, volume_shares: 200, amount_cny: 302_440 }],
								auction_summary: null,
								source: "eltdx",
							},
						],
					},
				}),
			});
		});

		await page.route("**/api/v1/portfolio/review/intraday-tca**", async (route) => {
			await route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({
					data: {
						account_id: "manual-phase3",
						start_date: "2026-05-20",
						end_date: "2026-06-04",
						as_of_date: null,
						freshness_semantics: "intraday_cached_non_pit",
						generated_at: "2026-06-04T15:10:00+08:00",
						degraded_trade_count: 0,
						total_trades: 12,
						with_executed_at_count: 10,
						missing_executed_at_count: 2,
						executed_at_coverage_ratio: 10 / 12,
						vwap_sample_count: 12,
						insufficient_sample_warning: true,
						insufficient_sample_message: "样本不足（N=12 < 20），统计置信度受限，仅供个案复核",
						equal_weighted_vs_vwap_bps: 12.4,
						equal_weighted_net_excess_bps: 7.2,
						equal_weighted_vs_vwap_ci95: { point_estimate: 12.4, lower: -2.0, upper: 26.8, sample_size: 12 },
						value_weighted_vs_vwap_bps: 15.1,
						value_weighted_net_excess_bps: 9.8,
						value_weighted_vs_vwap_ci95: { point_estimate: 15.1, lower: 1.5, upper: 28.7, sample_size: 12 },
						avg_overnight_gap_bps: 18.0,
						avg_timing_vs_open_bps: -4.2,
						avg_t0_lockin_mae_pct: -0.006,
						avg_t0_lockin_mae_r: -0.25,
						avg_t0_lockin_mfe_pct: 0.015,
						avg_t0_lockin_mfe_r: 0.62,
						t0_lockin_sample_count: 10,
						total_price_diff_cny: 1820.0,
						total_fees_cny: 420.0,
						total_net_excess_cny: 1400.0,
						orthogonality_note: "与四腿执行 Alpha 瀑布正交：拆解已发生成交的日内执行微观质量。",
						time_buckets: [
							{
								bucket_key: "morning_mid",
								label: "早盘中段 10:00-11:30",
								trade_count: 5,
								equal_weighted_vs_vwap_bps: 16.0,
								value_weighted_vs_vwap_bps: 17.5,
								vs_vwap_ci95: null,
								win_rate: 0.8,
								expectancy_r: 0.55,
								avg_t0_lockin_mae_r: -0.2,
								insufficient_sample_warning: true,
							},
						],
						trades: [
							{
								trade_id: "tca-e2e-1",
								instrument_id: 100001,
								ts_code: "600519.SH",
								name: "贵州茅台",
								side: "buy",
								trade_date: "2026-06-04",
								executed_at: "10:15:20",
								has_exact_timestamp: true,
								session_bucket: "morning_mid",
								quantity: 100,
								fill_price: 1510.0,
								notional_cny: 151_000.0,
								day_vwap: 1514.5,
								vwap_caliber: "tick_exact",
								timing_vs_vwap_bps: 29.7,
								price_diff_cny: 450.0,
								fees_cny: 45.3,
								fees_bps: 3.0,
								net_excess_cny: 404.7,
								t0_lockin_mae_pct: -0.004,
								t0_lockin_mae_r: -0.18,
								t0_lockin_mfe_pct: 0.018,
								t0_lockin_mfe_r: 0.72,
								fill_va_position: "inside_va",
							},
						],
					},
				}),
			});
		});

		await page.route("**/api/v1/market/intraday/bars", async (route) => {
			await route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({
					data: {
						instrument_id: 100001,
						ts_code: "600519.SH",
						name: "贵州茅台",
						period: "5m",
						adjustment: "none",
						as_of_date: "2026-06-04",
						freshness_semantics: "intraday_cached_non_pit",
						source: "eltdx",
						fallback_to_daily: false,
						cache_hit: true,
						is_partial_depth: false,
						degraded_reason: null,
						fetched_at: "2026-06-04T15:00:00+08:00",
						bars: [
							{
								trade_date: "2026-06-04",
								bar_end: "2026-06-04T10:15:00+08:00",
								open: 1508.0,
								high: 1512.0,
								low: 1507.0,
								close: 1510.0,
								volume: 10_000,
								amount: 15_100_000,
								is_complete: true,
							},
							{
								trade_date: "2026-06-04",
								bar_end: "2026-06-04T10:20:00+08:00",
								open: 1510.0,
								high: 1516.0,
								low: 1509.0,
								close: 1515.0,
								volume: 12_000,
								amount: 18_150_000,
								is_complete: true,
							},
						],
						session_reference_levels: [],
						vwap_bands: [],
						structure_events: { fvgs: [], sweeps: [], wyckoff_events: [] },
					},
				}),
			});
		});

		// 1. Signals: pre-open check -> AuctionPrecheckBadge + OrderBookDepthLadder + executed_at input
		await page.goto(`${webOrigin}/portfolio/signals`, { waitUntil: "networkidle" });
		await page.getByLabel("信号日期").fill("2026-06-05");
		const preOpenBtn = page.getByTestId("signals-pre-open-check-btn");
		await expect(preOpenBtn).toBeEnabled();
		await preOpenBtn.click();
		await expect(page.getByTestId("signals-pre-open-summary")).toContainText("可执行 1");
		await expect(page.getByTestId("order-book-depth-ladder")).toBeVisible();

		// Open manual fill panel and verify executed_at HH:MM:SS input works cleanly
		const firstFillBtn = page.locator("[data-testid^='signal-fill-btn-']").first();
		await firstFillBtn.click();
		const executedAtInput = page.getByTestId("signal-fill-executed-at");
		await expect(executedAtInput).toBeVisible();
		await executedAtInput.fill("10:15:20");
		await expect(executedAtInput).toHaveValue("10:15:20");

		// 2. Review: IntradayTcaCard + click trade -> minute replay drawer in 5m mode
		await page.goto(`${webOrigin}/portfolio/review`, { waitUntil: "networkidle" });
		const tcaCard = page.getByTestId("intraday-tca-card");
		await expect(tcaCard).toBeVisible();
		await expect(tcaCard).toContainText("10/12");
		await expect(tcaCard).toContainText("样本不足");

		await tcaCard.getByRole("button", { name: /600519\.SH/ }).click();
		await expect(page.getByTestId("review-replay-period-5m")).toHaveAttribute("aria-pressed", "true");

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors.filter((line) => !line.includes("status of 422"))).toEqual([]);
	});
});
