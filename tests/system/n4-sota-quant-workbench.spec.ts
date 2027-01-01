import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";
import { expectNoSeriousA11yBothThemes } from "./axe-helper";
import { captureBrowserErrors, requiredEnvironment } from "./test-helpers";

const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");

// Seeded 145-trading-day window in tests/system/fixtures/n4_sota_workbench_app.py:
// 2024-07-15 .. 2025-01-31 (2 calendar years: 2024 & 2025)
const EVAL_START = "2024-08-05";
const EVAL_END = "2025-01-31";
const REVIEW_START = "2024-12-02";
const REVIEW_END = "2025-01-31";

// Real GBK-encoded Tonghuashun TSV statement (20250107 split buy 200+300 under order THS9001 on 600101 + 20250108 dividend 150)
const TONGHUASHUN_GBK_B64 =
	"s8m9u8jVxtoJs8m9u8qxvOQJ1qTIr7T6wusJ1qTIr8P7s8YJ0rXO8cP7s8YJs8m9u8r9wb8Js8m9u775vNsJs8m9u73wtu4J07a98AnTobuoy7AJuf27p7fRCbrPzayx4LrFCbG416IKPSIyMDI1MDEwNyIJPSIwOTozNTowMCIJPSI2MDAxMDEiCU400fmxvrnJMDEJ1qTIr8LyyOsJMjAwCTE0LjAwCTI4MDAuMDAJNS4wMAkwCTAuMDMJPSJUSFM5MDAxIgm31rHKMQo9IjIwMjUwMTA3Igk9IjA5OjM2OjEwIgk9IjYwMDEwMSIJTjTR+bG+uckwMQnWpMivwvLI6wkzMDAJMTUuMDAJNDUwMC4wMAk1LjAwCTAJMC4wNQk9IlRIUzkwMDEiCbfWscoyCj0iMjAyNTAxMDgiCSIiCT0iNjAwMTAxIglONNH5sb65yTAxCbnJz6LI69XLCTAJMAkxNTAuMDAJMAkwCTAJPSIiCc/WvfC31rrs";

test.describe.serial("Stage N4 SOTA Quant Workbench: CNE6-Lite/Ridge, Risk 120d Corr/DTL/VaR Recompute, ALL_MANUAL, Tonghuashun GBK, StrategyPortfolio Netting, Robustness 3-Pack & Review SOTA", () => {
	test("1. Factor Lab N4.1: CNE6-Lite 6-style neutralization, Fama-MacBeth HAC, multi-year Annual IC matrix, real 4-quadrant Macro Regime & Walk-Forward Rolling Ridge weights", async ({
		page,
	}) => {
		test.setTimeout(90_000);
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1440, height: 860 });

		await page.goto(`${webOrigin}/research/factors`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("factor-lab-page")).toBeVisible();

		await page.getByLabel("评估起始日").fill(EVAL_START);
		await page.getByLabel("评估截止日").fill(EVAL_END);
		await page.getByLabel(/Polars 跨表 DSL 表达式/u).fill("ts_pct_change(eq.close, 5)");

		// Select CNE6-Lite 6-style + SW L1 industry neutralization (inside V15 collapsed mask/preprocess popover)
		await page.getByTestId("factor-mask-preprocess-trigger").click();
		const cne6Btn = page.getByTestId("factor-neutralization-cne6_lite");
		await expect(cne6Btn).toContainText("CNE6-Lite");
		await cne6Btn.click();
		await expect(cne6Btn).toHaveAttribute("aria-pressed", "true");

		await page.getByTestId("factor-eval-run").click();
		await expect(page.getByTestId("factor-quadrant-diagnostics")).toBeVisible({ timeout: 30_000 });
		await expect(page.getByTestId("factor-collapsed-summary-bar")).toBeVisible();
		await page.getByTestId("factor-view-tab-secondary").click();

		// Fama-MacBeth Newey-West HAC card
		const fmCard = page.getByTestId("factor-fama-macbeth-card");
		await expect(fmCard).toBeVisible();
		await expect(fmCard).not.toContainText("样本不足");

		// Multi-year Annual IC/IR Stability Matrix (2024 + 2025)
		const annualMatrix = page.getByTestId("factor-annual-ic-matrix");
		await expect(annualMatrix).toBeVisible();
		await expect(annualMatrix).toContainText("2024");
		await expect(annualMatrix).toContainText("2025");

		// Real 4-quadrant Macro Regime IC (ERP quadrant active from Lake index_valuation + macro_cn_macro)
		await expect(page.getByTestId("factor-regime-source-badge")).toContainText("真实宏观四象限");
		// Switch dimension to breadth and verify live re-evaluation succeeds
		await page.getByTestId("factor-regime-dim-breadth").click();
		await expect(page.getByTestId("factor-regime-dim-breadth")).toHaveAttribute("aria-pressed", "true");

		// Multi-factor Combiner -> Walk-Forward Rolling Ridge -> pure-SVG rolling weights curve
		await page.getByTestId("factor-subtab-combiner").click();
		const ridgeBtn = page.getByTestId("combiner-method-rolling_ridge");
		await expect(ridgeBtn).toContainText("滚动岭回归");
		await ridgeBtn.click();
		await page.getByTestId("factor-run-combine").click();

		const ridgeChart = page.getByTestId("factor-rolling-ridge-chart");
		await expect(ridgeChart).toBeVisible({ timeout: 30_000 });
		await expect(ridgeChart.locator("svg[role='img']")).toBeVisible();
		await expect(ridgeChart).toContainText("α=");

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});

	test("2. Portfolio Risk N4.1 + N4.3: 120d correlation matrix, 10% ADV days-to-liquidate, on-demand Scenario VaR recompute from '未重算' -> '已重算', and ALL_MANUAL consolidated read-only view", async ({
		page,
	}) => {
		test.setTimeout(90_000);
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1440, height: 860 });

		await page.goto(`${webOrigin}/portfolio/risk?account_id=manual-n4-main`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("portfolio-risk-v2-page")).toBeVisible();
		await page.getByLabel("风险评估日").fill(EVAL_END);
		await page.getByLabel("评估账户").selectOption("manual-n4-main");

		// 120d Pairwise Correlation Matrix (Scale 2 statistics-diverging palette + Top-3 high-corr pair 600101/600102)
		const corrSection = page.getByTestId("risk-correlation-matrix-section");
		await expect(corrSection).toBeVisible();
		await expect(corrSection.getByTestId("risk-correlation-heatmap")).toHaveAttribute(
			"data-palette",
			"statistics-diverging",
		);
		const topPairs = page.getByTestId("risk-correlation-top-pairs");
		await expect(topPairs).toContainText("600101.SH");
		await expect(topPairs).toContainText("600102.SH");

		// 10% ADV_20 Liquidity Days-to-Liquidate (by SW L1 industry + individual holdings with 600101 low-ADV bottleneck)
		const dtlSection = page.getByTestId("risk-liquidity-dtl-section");
		await expect(dtlSection).toBeVisible();
		await expect(page.getByTestId("risk-liquidity-by-industry")).toContainText("银行");
		await expect(page.getByTestId("risk-liquidity-holdings")).toContainText("600101.SH");

		// Custom Scenario Covariance VaR & Stress: expand V15 advanced panel -> strictly "未重算" before click -> click recompute
		await page.getByTestId("risk-advanced-recompute-toggle").click();
		const recomputePanel = page.getByTestId("risk-scenario-recompute-panel");
		await expect(recomputePanel).toContainText("VaR：未重算");
		await expect(recomputePanel).toContainText("压力测试：未重算");

		const scenarioAutocomplete = page.getByTestId("risk-scenario-instrument-autocomplete");
		const scenarioInput = scenarioAutocomplete.getByRole("combobox");
		await scenarioInput.click();
		await scenarioInput.fill("600101");
		const scenarioOpt = scenarioAutocomplete.getByRole("option", { name: /600101/ }).first();
		await expect(scenarioOpt).toBeVisible();
		await scenarioOpt.click();
		await page.getByLabel("拟变动金额").fill("100000");
		await page.getByTestId("risk-recompute-scenario-btn").click();

		await expect(page.getByTestId("risk-scenario-var-summary")).toBeVisible({ timeout: 20_000 });
		await expect(recomputePanel).toContainText("已重算");
		const stressTable = page.getByTestId("risk-scenario-stress-shocks");
		await expect(stressTable).toContainText("温和回调");
		await expect(stressTable).toContainText("中度下跌");
		await expect(stressTable).toContainText("极端尾部冲击");

		// Switch to ALL_MANUAL consolidated read-only view across manual-n4-main + manual-n4-sub
		await page.getByTestId("risk-all-manual-toggle").click();
		await expect(page.getByTestId("risk-consolidated-readonly-badge")).toContainText("ALL_MANUAL");
		await expect(page.getByTestId("risk-correlation-matrix-section")).toBeVisible();

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});

	test("3. Accounts N4.3 + N4.4: ALL_MANUAL consolidated read-only view (STRICTLY ZERO write buttons/forms) & Tonghuashun GBK binary statement preview + idempotent import", async ({
		page,
	}) => {
		test.setTimeout(90_000);
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1440, height: 860 });

		// 1. ALL_MANUAL consolidated read-only view
		await page.goto(`${webOrigin}/portfolio/accounts?tab=manual`, { waitUntil: "networkidle" });
		const consolidatedBtn = page.getByTestId("open-all-manual-consolidated");
		await expect(consolidatedBtn).toBeVisible();
		await consolidatedBtn.click();

		const banner = page.getByTestId("manual-consolidated-readonly-banner");
		await expect(banner).toBeVisible();
		await expect(banner).toContainText("ALL_MANUAL");
		await expect(banner).toContainText("只读");
		await expect(page.getByTestId("manual-consolidated-summary")).toBeVisible();
		await expect(page.getByTestId("manual-consolidated-industry-exposure")).toBeVisible();

		// STRICT ZERO WRITE CONTROLS GUARD
		await expect(page.getByRole("button", { name: "记入不可变流水" })).toHaveCount(0);
		await expect(page.getByLabel("事件类型")).toHaveCount(0);
		await expect(page.getByRole("region", { name: "对账单流水导入" })).toHaveCount(0);
		await expect(page.getByRole("button", { name: /^更正/ })).toHaveCount(0);
		await expect(page.getByRole("button", { name: /^冲正/ })).toHaveCount(0);
		await expectNoSeriousA11yBothThemes(page);

		// 2. Tonghuashun GBK TSV statement preview -> split-order merge -> commit -> idempotent re-preview
		await page.goto(`${webOrigin}/portfolio/accounts?tab=manual&account_id=manual-n4-sub`, {
			waitUntil: "networkidle",
		});
		await expect(page.getByText("N4 同花顺副账户", { exact: true }).first()).toBeVisible();

		await page.getByTestId("manual-account-actions-menu").click();
		await page.getByTestId("open-manual-statement-import-drawer").click();
		const importRegion = page.getByRole("region", { name: "对账单流水导入" });
		await importRegion.getByTestId("statement-parser-format").selectOption("tonghuashun");
		await expect(importRegion.getByTestId("statement-merge-same-order")).toBeChecked();

		await importRegion.getByLabel("选择对账单 CSV 文件").setInputFiles({
			name: "ths-n4-gbk.xls",
			mimeType: "text/tab-separated-values",
			buffer: Buffer.from(TONGHUASHUN_GBK_B64, "base64"),
		});
		await importRegion.getByRole("button", { name: "解析预览" }).click();

		const previewBox = importRegion.getByTestId("statement-import-preview");
		await expect(previewBox).toBeVisible();
		await expect(previewBox).toContainText("同花顺交割单");
		await expect(previewBox).toContainText(/gb18030|gbk/i);
		await expect(previewBox).toContainText("合并同委托 1 组");
		await expect(previewBox).toContainText("600101");
		await expect(previewBox).toContainText("股息入账");

		await importRegion.getByTestId("statement-confirm-import-btn").click();
		await expect(importRegion).toContainText(/导入完成：新入账 2 条/);

		// Re-upload identical GBK file -> idempotent duplicate fingerprint detection (0 new, 2 duplicate)
		await importRegion.getByRole("button", { name: "再导入一份" }).click();
		await importRegion.getByLabel("选择对账单 CSV 文件").setInputFiles({
			name: "ths-n4-gbk.xls",
			mimeType: "text/tab-separated-values",
			buffer: Buffer.from(TONGHUASHUN_GBK_B64, "base64"),
		});
		await importRegion.getByRole("button", { name: "解析预览" }).click();
		await expect(previewBox).toContainText("重复指纹");

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});

	test("4. Strategy Studio Block 3/4 Defense & StrategyPortfolio N4.2: HWM/ATR/Vol-Target/Defensive ETF/CVXPY save + backtest, and multi-strategy portfolio creation, analytics & Wave 2 netted signals", async ({
		page,
	}) => {
		test.setTimeout(90_000);
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1440, height: 860 });

		// 1. Strategy Studio Block 3/4 Defense + CVXPY turnover-penalized optimizer
		await page.goto(`${webOrigin}/research/strategies/strat-n4-draft`, { waitUntil: "networkidle" });
		await expect(page.getByTestId("strategy-studio-v3-page")).toBeVisible();

		await page.getByLabel("追踪止损模式").selectOption("hwm_pct");
		await page.getByLabel(/追踪止损阈值/).fill("0.08");
		await page.getByLabel("追踪止损模式").selectOption("atr_multiple");
		await page.getByLabel(/追踪止损阈值/).fill("2.5");
		await page.getByLabel(/目标波动率/).fill("0.15");
		const defensiveAutocomplete = page.getByTestId("strategy-v3-defensive-asset-autocomplete");
		const defensiveInput = defensiveAutocomplete.getByRole("combobox");
		await defensiveInput.click();
		await defensiveInput.fill("511010");
		const defensiveOpt = defensiveAutocomplete.getByRole("option", { name: /511010/ }).first();
		await expect(defensiveOpt).toBeVisible();
		await defensiveOpt.click();

		await page.getByLabel("配权算法").selectOption("cvxpy_turnover_penalized");
		await page.getByLabel(/换手惩罚系数/).fill("0.02");
		await page.getByLabel(/行业集中度上限/).fill("0.35");

		await page.getByTestId("strategy-v3-save").click();
		// A navigation before acknowledgement deliberately leaves the local draft pending.
		await expect(page.getByTestId("strategy-v3-feedback")).toContainText("已保存草稿 v1");
		await page.reload({ waitUntil: "networkidle" });
		await expect(page.getByTestId("strategy-v3-draft-restore-banner")).toHaveCount(0);
		await expect(page.getByLabel("追踪止损模式")).toHaveValue("atr_multiple");
		await expect(page.getByLabel("配权算法")).toHaveValue("cvxpy_turnover_penalized");
		await expect(page.getByLabel(/防御替代资产/)).toHaveValue(/511010/);

		await page.getByLabel("回测开始日").fill(EVAL_START);
		await page.getByLabel("回测结束日").fill(EVAL_END);
		await page.getByTestId("strategy-v3-full-backtest").click();
		await expect(page.getByTestId("strategy-v3-backtest-results")).toBeVisible({ timeout: 30_000 });
		await expect(page.getByTestId("strategy-v3-rule-triggers")).toBeVisible();

		// 2. StrategyPortfolio workspace inside /research/strategies (zero route expansion!)
		await page.goto(`${webOrigin}/research/strategies`, { waitUntil: "networkidle" });
		await page.getByTestId("strategy-workspace-tab-portfolios").click();
		const spWorkspace = page.getByTestId("strategy-portfolio-workspace");
		await expect(spWorkspace).toBeVisible();

		await page.getByTestId("portfolio-create-open").click();
		await page.getByLabel("组合名称").fill("N4 双策略对冲组合");
		await page.getByLabel("策略配权模式").selectOption("inverse_vol");
		await page.getByTestId("portfolio-member-toggle-strat-n4-mom").click();
		await page.getByTestId("portfolio-member-toggle-strat-n4-rev").click();
		await page.getByTestId("portfolio-form-submit").click();

		await expect(spWorkspace).toContainText("N4 双策略对冲组合");
		const analyticsPanel = page.getByTestId("portfolio-analytics-panel");
		await expect(analyticsPanel).toBeVisible({ timeout: 30_000 });
		await expect(page.getByTestId("portfolio-correlation-matrix")).toBeVisible();

		// Generate Wave 2 cross-strategy netted signals -> real gross vs net turnover & netting savings!
		await page.getByTestId("portfolio-generate-netted-signals").click();
		const nettedResult = page.getByTestId("portfolio-netted-signals-result");
		await expect(nettedResult).toBeVisible({ timeout: 25_000 });
		await expect(nettedResult).toContainText("600101.SH");
		await expect(nettedResult).toContainText("600102.SH");
		await expect(nettedResult).toContainText("2025-01-31 → 2025-02-03");
		await expect(nettedResult.getByText("15.00", { exact: true })).toHaveCount(2);

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});

	test("5. Backtest Robustness 3-Pack N4.3: Rebalance-Timing Matrix (Mon-Fri), Cost Sensitivity Curve (1x-3x SVG) & 10-Day Block Bootstrap", async ({
		page,
	}) => {
		test.setTimeout(120_000);
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1440, height: 860 });

		await page.goto(`${webOrigin}/research/backtests/bt-n4-rob-001`, { waitUntil: "networkidle" });
		await page.getByTestId("backtest-tab-robustness").click();
		const panel = page.getByTestId("backtest-robustness-panel");
		await expect(panel).toBeVisible();

		// 1. Rebalance-Timing Luck Matrix (Mon-Fri 5 slots)
		await page.getByTestId("robustness-run-timing").click();
		const timingResult = page.getByTestId("robustness-timing-result");
		await expect(timingResult).toBeVisible({ timeout: 40_000 });
		await expect(timingResult).toContainText("周一");
		await expect(timingResult).toContainText("周五");
		await expect(page.getByTestId("robustness-timing-grade-badge")).toBeVisible();

		// 2. Cost Sensitivity Curve (1x / 1.5x / 2x / 3x pure SVG + breakeven)
		await page.getByTestId("robustness-run-cost").click();
		const costResult = page.getByTestId("robustness-cost-result");
		await expect(costResult).toBeVisible({ timeout: 40_000 });
		await expect(costResult.locator("svg[role='img']")).toBeVisible();
		await expect(costResult).toContainText("1.5×");
		await expect(costResult).toContainText("3×");

		// 3. 10-Day Block Bootstrap Monte Carlo with deterministic seed
		await page.getByLabel("随机种子 (Seed)").fill("2026");
		await page.getByTestId("robustness-run-bootstrap").click();
		const bootResult = page.getByTestId("robustness-bootstrap-result");
		await expect(bootResult).toBeVisible({ timeout: 30_000 });
		await expect(bootResult).toContainText("p95");
		await expect(bootResult).toContainText("p99");

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});

	test("6. Review SOTA N4.1 + N4.3: 6-Style CNE6-Lite Attribution, Live-vs-Backtest Drift Reconciliation & Markdown Periodic Report Modal/Export", async ({
		page,
	}) => {
		test.setTimeout(90_000);
		const browserErrors = captureBrowserErrors(page);
		await page.setViewportSize({ width: 1440, height: 860 });

		await page.goto(
			`${webOrigin}/portfolio/review?account_id=manual-n4-main&account_kind=manual&start_date=${REVIEW_START}&end_date=${REVIEW_END}`,
			{ waitUntil: "networkidle" },
		);
		await expect(page.getByTestId("review-cockpit-page")).toBeVisible();

		// 1. CNE6-Lite 6-Style Carino Attribution Panel (lives inside collapsible secondary diagnostics)
		const secondaryDiag = page.getByTestId("review-secondary-diagnostics");
		if ((await secondaryDiag.getAttribute("open")) === null) {
			await secondaryDiag.locator("summary").click();
		}
		const stylePanel = page.getByTestId("review-style-attribution-panel");
		await expect(stylePanel).toBeVisible({ timeout: 25_000 });
		for (const styleName of ["size", "beta", "momentum", "volatility", "value", "liquidity"]) {
			await expect(stylePanel).toContainText(styleName);
		}

		// 2. Bind Paper + Model comparators -> Live-vs-Backtest Drift Reconciliation panel renders real isolated Track 2 comparison!
		await page.getByLabel("对照 Paper 账户", { exact: true }).selectOption("paper-n4-live");
		await page.getByLabel("对照 Model 策略", { exact: true }).selectOption("strat-n4-mom");
		if ((await secondaryDiag.getAttribute("open")) === null) {
			await secondaryDiag.locator("summary").click();
		}
		const driftPanel = page.getByTestId("review-live-backtest-drift-panel");
		await expect(driftPanel).toBeVisible({ timeout: 30_000 });
		await expect(driftPanel.getByTestId("review-drift-nav-chart").locator("polyline").first()).toBeVisible();
		const decomp = driftPanel.getByTestId("review-drift-decomposition");
		await expect(decomp).toContainText("上游数据修订");
		await expect(decomp).toContainText("成交价差");
		await expect(decomp).toContainText("停牌 / 涨跌停漏单");

		// 3. Structured Markdown Periodic Review Report Preview Modal & .md Download (via consolidated V15 Export Menu)
		await page.getByTestId("review-export-menu-trigger").click();
		await page.getByTestId("review-export-report-markdown").click();
		const mdModal = page.getByTestId("review-markdown-report-modal");
		await expect(mdModal).toBeVisible();
		const mdContent = mdModal.getByTestId("review-markdown-report-content");
		await expect(mdContent).toContainText("## 1. 资金恒等式");
		await expect(mdContent).toContainText("## 3. Brinson 行业/选股归因与 CNE6-Lite 六大风格归因");
		await expect(mdContent).toContainText("## 7. 未解复查清单");

		const [mdDownload] = await Promise.all([
			page.waitForEvent("download"),
			mdModal.getByTestId("review-markdown-download-btn").click(),
		]);
		expect(mdDownload.suggestedFilename()).toMatch(/\.md$/);
		const downloadedText = await readFile((await mdDownload.path())!, "utf8");
		expect(downloadedText).toContain("## 1. 资金恒等式");

		await page.keyboard.press("Escape");
		await expect(mdModal).toHaveCount(0);

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});
});
