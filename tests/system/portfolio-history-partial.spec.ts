import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";

/**
 * 票 777 两腿旅程：环境没有任何 MANUAL 账户。从 Paper 工作面查看
 * 历史与风险（真实 API 值），经入口带身份进入三账户比较；已有腿
 * 照常比较，缺腿给出占位解释，全程不整面阻塞、不写任何账本。
 */

function requiredEnvironment(name: string): string {
	const value = process.env[name]?.trim();
	if (!value) throw new Error(`${name} is required`);
	return value;
}

const apiOrigin = requiredEnvironment("DITTO_SYSTEM_API_ORIGIN");

function captureBrowserErrors(page: Page): string[] {
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));
	page.on("console", (message) => {
		if (message.type() === "error") errors.push(message.text());
	});
	return errors;
}

interface PartialIdentity {
	readonly strategy_id: string;
	readonly paper_account_id: string;
	readonly paper_session_id: string;
	readonly manual_account_id: string;
	readonly data_version_id: string;
	readonly start_date: string;
	readonly end_date: string;
	readonly knowledge_cutoff: string;
}

test.describe.serial("portfolio two-leg journey without any MANUAL account", () => {
	test("shows paper history risk, enters comparison prefilled, explains the missing leg", async ({
		page,
		request,
	}) => {
		test.setTimeout(120_000);
		const browserErrors = captureBrowserErrors(page);
		const fixture = await (
			await request.get(`${apiOrigin}/system-fixture/portfolio-history-partial`)
		).json();
		const identity = fixture.identity as PartialIdentity;
		expect(identity.manual_account_id).toBe("");

		// 1) 缺第三类不阻止看已有账户：Paper 工作面照常渲染历史面板。
		await page.goto(
			`/portfolio/paper?account_id=${identity.paper_account_id}&session_id=${identity.paper_session_id}`,
		);
		const historySection = page.locator('section[aria-label="历史收益"]');
		await expect(historySection).toBeVisible();

		// 2) 真实 API 的风险块：Paper 100→105→110.50，区间 TWR +10.50%。
		await page.getByLabel("历史开始日期").fill(identity.start_date);
		await page.getByLabel("历史结束日期").fill(identity.end_date);
		await page.getByLabel("知识截止").fill(identity.knowledge_cutoff);
		await page.getByLabel("规范数据版本").fill(identity.data_version_id);
		await page.getByRole("button", { name: "查询历史" }).click();
		const riskPanel = page.getByTestId("account-history-risk-panel");
		await expect(riskPanel).toBeVisible();
		await expect(riskPanel).toContainText("account-history-risk-v1");
		await expect(page.getByTestId("account-risk-window-twr")).toContainText("+10.50%");
		await expect(page.getByTestId("account-risk-drawdown")).toContainText("0.00%");

		// 3) 按需入口带身份：链接预填 Paper 腿与会话。
		const entry = page.getByTestId("account-comparison-entry-paper");
		await expect(entry).toHaveAttribute(
			"href",
			`/portfolio/?mode=comparison&comparisonFocus=paper%3A${identity.paper_account_id}&paperSession=${identity.paper_session_id}`,
		);
		await entry.click();
		await expect(page).toHaveURL(/portfolio\?mode=comparison/);
		const comparisonPanel = page.getByTestId("history-comparison-panel");
		await expect(comparisonPanel).toBeVisible();
		await expect(page.getByLabel("Paper 账户")).toHaveValue(identity.paper_account_id);
		await expect(page.getByLabel("Paper 会话")).toHaveValue(identity.paper_session_id);
		// Manual 目录为空：选择器明说「暂无实盘账户」，不整面阻塞。
		await expect(page.getByLabel("Manual 账户")).toHaveValue("");

		// 4) 提交双腿比较：已有腿出数，缺腿解释为什么不可比。
		await page.getByLabel("比较开始日期").fill(identity.start_date);
		await page.getByLabel("比较结束日期").fill(identity.end_date);
		await page.getByLabel("比较知识截止").fill(identity.knowledge_cutoff);
		await page.getByLabel("比较规范数据版本").fill(identity.data_version_id);
		await page.getByTestId("history-comparison-submit").click();

		const result = page.getByTestId("history-comparison-result");
		await expect(result).toBeVisible();
		await expect(page.getByTestId("history-comparison-window-return-model")).toContainText("+21.00%");
		await expect(page.getByTestId("history-comparison-window-return-paper")).toContainText("+10.50%");
		await expect(page.getByTestId("history-comparison-window-return-manual")).toHaveCount(0);
		await expect(page.getByTestId("history-comparison-line-manual")).toHaveCount(0);
		const absentCard = page.getByTestId("history-comparison-leg-absent-manual");
		await expect(absentCard).toBeVisible();
		await expect(absentCard).toContainText("未选择 Manual 账户");
		await expect(absentCard).toContainText("不参与共同窗口计算");
		// Model 腿与 Paper 腿的来源下钻仍然引用真实 result_id。
		await expect(page.getByTestId("history-comparison-leg-paper")).toContainText(
			"paper-history:sha256:",
		);

		const accessibility = await new AxeBuilder({ page }).analyze();
		const serious = accessibility.violations.filter((violation) =>
			["critical", "serious"].includes(violation.impact ?? ""),
		);
		expect(serious).toEqual([]);

		// 5) 全程只读：业务行字节不变；浏览器无意外错误。
		const after = await (
			await request.get(`${apiOrigin}/system-fixture/portfolio-history-partial`)
		).json();
		expect(after.business_hashes).toEqual(fixture.business_hashes);
		expect(browserErrors).toEqual([]);
	});
});
