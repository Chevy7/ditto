import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { readFile } from "node:fs/promises";

function requiredEnvironment(name: string): string {
	const value = process.env[name]?.trim();
	if (!value) throw new Error(`${name} is required`);
	return value;
}

const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");

// fixture 常量（tests/system/fixtures/factor_series_app.py）：
// 因子秩与次日收益严格同向（IC=1.0），20 只 ETF × 80 交易日；
// fx-empty-window 只有 catalog 记录、无物化分区（MATERIALIZED_INPUT_MISSING 旅程）。
const FACTOR_ID = "fx-momentum-20";
const EMPTY_FACTOR_ID = "fx-empty-window";
const SCOPE_QUERY = new URLSearchParams({
	snapshotId: "snap-fx",
	startDate: "2026-01-05",
	endDate: "2026-04-24",
	registryHash: "f".repeat(64),
}).toString();

function captureBrowserErrors(page: Page): string[] {
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));
	page.on("console", (message) => {
		if (message.type() === "error") errors.push(message.text());
	});
	return errors;
}

async function expectNoSeriousAccessibilityViolations(page: Page): Promise<void> {
	const accessibility = await new AxeBuilder({ page }).analyze();
	const serious = accessibility.violations.filter((violation) =>
		["critical", "serious"].includes(violation.impact ?? ""),
	);
	expect(serious).toEqual([]);
}

async function generateRun(
	page: Page,
	overrides: { note?: string; holdingPeriod?: string } = {},
): Promise<string> {
	await page.getByTestId("open-create-evaluation-run").click();
	if (overrides.note) await page.getByLabel("人工备注（可选）").fill(overrides.note);
	if (overrides.holdingPeriod) {
		await page.getByLabel("持有期（交易日）").fill(overrides.holdingPeriod);
	}
	await page.getByRole("button", { name: "评估并保存运行" }).click();
	const successBox = page.locator("[data-state='create-succeeded']");
	await expect(successBox).toBeVisible({ timeout: 10_000 });
	const runId = (await successBox.getByText(/factor-evaluation:sha256:/).textContent())?.trim() ?? "";
	expect(runId).toContain("factor-evaluation:sha256:");
	await page.getByRole("button", { name: "读取该运行序列" }).click();
	await expect(page.getByTestId("factor-evaluation-runs-table")).toBeVisible();
	return runId;
}

async function selectRunsForCompare(page: Page, count: number): Promise<void> {
	const checkboxes = page.getByRole("checkbox", { name: /选择运行/ });
	await expect(checkboxes).toHaveCount(count);
	for (const box of await checkboxes.all()) {
		await box.click();
	}
}

test.describe
	.serial("saved factor evaluation runs over the real evaluation stack", () => {
		test("no-artifact empty state gives the missing reason and explicit create entry", async ({
			page,
		}) => {
			const browserErrors = captureBrowserErrors(page);
			await page.goto(`${webOrigin}/research/factors/${FACTOR_ID}?${SCOPE_QUERY}`);

			const empty = page.locator("[data-state='runs-empty']");
			await expect(empty).toBeVisible();
			await expect(empty).toContainText("缺失原因");
			await expect(empty).toContainText("不会即时计算前向收益");
			await expect(page.getByTestId("create-evaluation-run-entry")).toBeVisible();
			expect(
				browserErrors.filter(
					(line) => !line.includes("status of 404") && !line.includes("status of 422"),
				),
			).toEqual([]);
		});

		test("generate a run through the real POST and read the saved series back", async ({
			page,
		}) => {
			const browserErrors = captureBrowserErrors(page);
			await page.goto(`${webOrigin}/research/factors/${FACTOR_ID}?${SCOPE_QUERY}`);

			await page.getByTestId("create-evaluation-run-entry").click();
			await page.getByRole("button", { name: "评估并保存运行" }).click();
			const successBox = page.locator("[data-state='create-succeeded']");
			await expect(successBox).toBeVisible({ timeout: 10_000 });
			const firstRunId =
				(await successBox.getByText(/factor-evaluation:sha256:/).textContent())?.trim() ?? "";
			await page.getByRole("button", { name: "读取该运行序列" }).click();

			// 完成态读取：真实 GET 重读已保存工件，图表/汇总来自存储而非重算。
			const table = page.getByTestId("factor-evaluation-runs-table");
			await expect(table).toBeVisible();
			await expect(table.locator("tbody tr")).toHaveCount(1);

			const icHost = page.locator(`[data-chart-interaction-contract="factor-ic-${FACTOR_ID}"]`);
			await expect(icHost).toBeVisible();
			await expect(icHost.locator("canvas").first()).toBeVisible();
			await expect(
				page.locator(`[data-testid='chart-readout-factor-ic-${FACTOR_ID}-ic']`),
			).toContainText(/1\.000/);
			await expect(
				page.getByTestId(`factor-ic-chart-${FACTOR_ID}`).getByText("Rank IC"),
			).toBeVisible();
			await expect(page.getByText("滚动IR(20d)")).toBeVisible();

			const quantileHost = page.locator(
				`[data-chart-interaction-contract="factor-quantile-${FACTOR_ID}"]`,
			);
			await expect(quantileHost).toBeVisible();
			for (const id of ["q_1", "q_2", "q_3", "q_4", "q_5", "ls_spread"]) {
				await expect(
					page.locator(`[data-testid='chart-readout-factor-quantile-${FACTOR_ID}-${id}']`),
				).toBeVisible();
			}

			const heatmap = page.getByTestId(`factor-monthly-ic-${FACTOR_ID}`);
			await expect(heatmap).toBeVisible();
			expect((await heatmap.textContent()) ?? "").toContain("1.000");

			// 序列轴 = 已成熟标签日期（80 个收盘 − 1 个下一可用交易日 − 5 个持有期交易日）；汇总与图同源同值。
			await expect(page.getByText(/74 个有标签交易日/)).toBeVisible();
			await expect(page.getByText(/79 个因子评估日/)).toBeVisible();
			await expect(page.getByText(/74 个交易日标签已到期/)).toBeVisible();
			const summary = page.getByTestId("factor-run-ic-summary");
			await expect(summary).toContainText("1.0000");
			await expect(page.getByText("5 交易日分位毛前向收益与分位差", { exact: true })).toBeVisible();
			await expect(page.getByText(/评估窗口.*信息截止.*标签终点/)).toBeVisible();
			const csvDownloaded = page.waitForEvent("download");
			await page.getByRole("button", { name: "导出评价明细 CSV" }).click();
			const seriesCsv = await readFile(await (await csvDownloaded).path(), "utf8");
			expect(seriesCsv).toContain("trade_date,label_end_date,rank_ic");
			expect(seriesCsv).toContain("2026-04-24T07:00:00Z");
			expect(seriesCsv).toContain("q_5_gross_forward_return");
			expect(seriesCsv).toContain("record_type,source_observation");
			const [columns = "", ...rows] = seriesCsv.split("\r\n");
			const typeColumn = columns.split(",").indexOf("record_type");
			const recordTypes = rows.map((row) => row.split(",")[typeColumn]);
			expect(recordTypes.filter((type) => type === "observation")).toHaveLength(74);
			expect(recordTypes).toContain("source_observation");
			expect(recordTypes).toContain("daily_coverage");
			expect(recordTypes).toContain("label_exclusion");

			// 重复提交幂等：同请求身份再次生成 → 同一 run id，列表仍只有一行。
			const duplicateRunId = await generateRun(page);
			expect(duplicateRunId).toBe(firstRunId);
			await expect(table.locator("tbody tr")).toHaveCount(1);

			await expectNoSeriousAccessibilityViolations(page);
			expect(
				browserErrors.filter(
					(line) => !line.includes("status of 404") && !line.includes("status of 422"),
				),
			).toEqual([]);
		});

		test("missing materialized input fails closed without fake artifacts", async ({ page }) => {
			const browserErrors = captureBrowserErrors(page);
			await page.goto(`${webOrigin}/research/factors/${EMPTY_FACTOR_ID}?${SCOPE_QUERY}`);

			await page.getByTestId("create-evaluation-run-entry").click();
			await page.getByRole("button", { name: "评估并保存运行" }).click();

			const failure = page.locator("[data-state='create-failed']");
			await expect(failure).toBeVisible();
			await expect(failure).toContainText("MATERIALIZED_INPUT_MISSING");
			await expect(failure).toContainText("重试按钮会重发上一次请求");
			// 失败后无已保存运行（诚实空态仍在）。
			await expect(page.locator("[data-state='runs-empty']")).toBeVisible();
			expect(
				browserErrors.filter((line) => !line.includes("status of 422")),
			).toEqual([]);
		});

		test("compare partitions compatible runs and exports same-value CSV", async ({ page }) => {
			const browserErrors = captureBrowserErrors(page);
			await page.goto(`${webOrigin}/research/factors/${FACTOR_ID}?${SCOPE_QUERY}`);
			await expect(page.getByTestId("factor-evaluation-runs-table")).toBeVisible();

			// 运行 B：持有期 10（收益定义不同 → 不相容）；运行 C：人工备注变化（相容）。
			await generateRun(page, { holdingPeriod: "10" });
			await generateRun(page, { note: "对照备注" });
			const table = page.getByTestId("factor-evaluation-runs-table");
			await expect(table.locator("tbody tr")).toHaveCount(3);

			await selectRunsForCompare(page, 3);

			// 口径核对：B 分开解释（收益定义不同），A/C 并入比较。
			const incompatible = page.getByTestId("factor-run-incompatible");
			await expect(incompatible).toBeVisible();
			await expect(incompatible).toContainText("不并入比较");
			await expect(incompatible).toContainText("收益定义");

			const metrics = page.getByTestId("factor-run-compare-metrics");
			await expect(metrics).toBeVisible();
			await expect(metrics).toContainText("并入比较");
			await expect(metrics).toContainText("分开解释");

			// 相容成员 IC 叠加（真实保存序列重读）。
			await expect(page.getByTestId(`factor-run-ic-overlay-${FACTOR_ID}`)).toBeVisible();

			// 一致导出：CSV 与表同值（同一格式化串），携带身份与口径结论。
			const exportButton = page.getByRole("button", { name: /导出比较 CSV/ });
			await exportButton.focus();
			const downloaded = page.waitForEvent("download");
			await page.keyboard.press("Enter");
			const download = await downloaded;
			expect(download.suggestedFilename()).toBe(`factor-evaluation-runs-${FACTOR_ID}.csv`);
			const csvPath = await download.path();
			if (!csvPath) throw new Error("factor run comparison CSV download missing");
			const csv = await readFile(csvPath, "utf8");
			const comparisonLine = csv.split("\r\n")[0] ?? "";
			expect(comparisonLine).toContain("# factor_run_comparison=");
			for (const row of await table.locator("tbody tr").all()) {
				const runId = (await row.getAttribute("data-run-id")) ?? "";
				expect(comparisonLine).toContain(runId);
			}
			expect(csv).toContain("并入比较");
			expect(csv).toContain("未并入比较");
			expect(csv).toContain("收益定义");
			// 与表同值：表格里呈现的 IC 均值串（1.0000）与 Lake v2 身份/截止时间原样出现在导出中。
			expect(csv).toContain("1.0000");
			expect(csv).toContain("lake-v2:etf_daily:gen-");
			expect(csv).toContain("2026-04-24T07:00:00Z");

			await expectNoSeriousAccessibilityViolations(page);
			expect(
				browserErrors.filter(
					(line) => !line.includes("status of 404") && !line.includes("status of 422"),
				),
			).toEqual([]);
		});

		test("keyboard journey: pan the IC chart without leaving focus", async ({ page }) => {
			const browserErrors = captureBrowserErrors(page);
			await page.goto(`${webOrigin}/research/factors/${FACTOR_ID}?${SCOPE_QUERY}`);
			const host = page.locator(`[data-chart-interaction-contract="factor-ic-${FACTOR_ID}"]`);
			await expect(host).toBeVisible();
			await host.focus();
			const initial = (await host.getAttribute("data-chart-visible-range")) ?? "";
			await page.keyboard.press("ArrowRight");
			await expect
				.poll(async () => (await host.getAttribute("data-chart-visible-range")) ?? "")
				.not.toBe(initial);
			expect(
				browserErrors.filter(
					(line) => !line.includes("status of 404") && !line.includes("status of 422"),
				),
			).toEqual([]);
		});

		test("opens strategy backtests with explicit input choices", async ({ page }) => {
			await page.goto(`${webOrigin}/research/factors/${FACTOR_ID}?${SCOPE_QUERY}`);
			await page.getByRole("button", { name: "前往策略回测" }).click();
			const drawer = page.getByRole("dialog", { name: "前往策略回测" });
			await expect(drawer).toContainText("选择策略版本、数据版本和区间");
			await drawer.getByRole("link", { name: "前往回测列表" }).click();
			await expect(page).toHaveURL(`${webOrigin}/research/backtests`);
		});

	});
