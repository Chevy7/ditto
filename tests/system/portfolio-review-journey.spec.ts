import AxeBuilder from "@axe-core/playwright";
import { expect, type APIRequestContext, type Page, type TestInfo, test } from "@playwright/test";

/**
 * 票 778 事后复盘闭环：Paper 历史查询产出真实证据 → 复盘本期间（预填）→
 * 保存判断/偏差/改进 → 深链重开原期间与证据 → 进入既有研究验证入口（回测
 * 比较）保存带明确策略版本的研究判断 → 回程条返回原复盘 → 复用 #743 同一
 * 入口创建次日计划并回程 → 修订复盘追加新条目而历史不被覆盖。
 * 全程生产 API 与生产 store；种下的账本事实行保持字节不变。
 */

function requiredEnvironment(name: string): string {
	const value = process.env[name]?.trim();
	if (!value) throw new Error(`${name} is required`);
	return value;
}

const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");
const apiOrigin = requiredEnvironment("DITTO_SYSTEM_API_ORIGIN");
const API_HEADERS = { "X-Ditto-API-Contract-Version": "v1" } as const;

// fixture 常量（backtest_nav_app + portfolio_history 种子）
const RUN_A = "sys-fx-nav-001";
const RUN_B = "sys-fx-nav-002";
const WATCHLIST_INSTRUMENT = 2_001_001;

interface ReviewFixture {
	readonly identity: {
		readonly paper_account_id: string;
		readonly paper_session_id: string;
		readonly manual_account_id: string;
		readonly data_version_id: string;
		readonly start_date: string;
		readonly end_date: string;
		readonly knowledge_cutoff: string;
	};
	readonly trading_ledger_hash: string;
}

function captureBrowserErrors(page: Page): string[] {
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));
	page.on("console", (message) => {
		if (message.type() === "error") errors.push(message.text());
	});
	return errors;
}

async function loadFixture(request: APIRequestContext): Promise<ReviewFixture> {
	const response = await request.get(`${apiOrigin}/system-fixture/portfolio-review`);
	expect(response.ok()).toBe(true);
	return (await response.json()) as ReviewFixture;
}

test.describe.serial("post-period account review journey（票 778）", () => {
	let reviewId = "";
	let judgmentId = "";

	test("saves a review from the paper history evidence, reopens it, verifies, plans, and keeps history", async ({
		page,
		request,
	}, testInfo: TestInfo) => {
		test.setTimeout(240_000);
		const browserErrors = captureBrowserErrors(page);
		const fixture = await loadFixture(request);
		const identity = fixture.identity;

		// 1) Paper 工作面查询历史：真实 result_id 成为复盘证据。
		await page.goto(
			`${webOrigin}/portfolio/paper?account_id=${identity.paper_account_id}&session_id=${identity.paper_session_id}`,
		);
		await page.getByLabel("历史开始日期").fill(identity.start_date);
		await page.getByLabel("历史结束日期").fill(identity.end_date);
		await page.getByLabel("知识截止").fill(identity.knowledge_cutoff);
		await page.getByLabel("规范数据版本").fill(identity.data_version_id);
		await page.getByRole("button", { name: "查询历史" }).click();
		await expect(page.getByTestId("account-history-risk-panel")).toBeVisible();
		// 身份行是「result_id · method · policy」：证据只取 result_id 本身。
		const identityLine =
			(await page.locator('[aria-label="历史收益"] p.font-data button[title]').first().getAttribute("title")) ?? "";
		const resultId = (identityLine.match(/paper-history:sha256:[0-9a-f]+/u) ?? [""])[0] ?? "";
		expect(resultId).not.toBe("");

		// 2) 复盘本期间：入口携带账户+期间+result_id 预填。
		const entry = page.getByTestId("account-review-entry-paper");
		await expect(entry).toHaveAttribute(
			"href",
			`/portfolio/reviews?account_kind=paper&account_id=${identity.paper_account_id}&session_id=${identity.paper_session_id}&start_date=${identity.start_date}&end_date=${identity.end_date}&evidence=${encodeURIComponent(resultId ?? "")}`,
		);
		await entry.click();
		await expect(page.getByRole("heading", { name: "事后复盘（账户期间）" })).toBeVisible();
		// 职责边界：事前信号复核与事后复盘入口文案分清。
		await expect(page.getByText(/事前的信号复核入口在/)).toBeVisible();
		await expect(page.getByTestId("review-account-id")).toHaveValue(identity.paper_account_id);
		await expect(page.getByTestId("review-start-date")).toHaveValue(identity.start_date);
		await expect(page.getByTestId("review-evidence")).toHaveValue(resultId ?? "");

		// 3) 填判断/偏差/改进并保存：得到内容寻址复盘身份。
		await page.getByTestId("review-judgment").fill("区间 600519 提价推动两连阳，与信号假设一致");
		await page.getByTestId("review-deviation").fill("510300 缺价日造成估值缺口，期间少一个可估值点");
		await page.getByTestId("review-improvement").fill("次日先核对快照覆盖再下结论");
		await page.getByTestId("review-save").click();
		await expect(page.getByText(/account-review:sha256:/).first()).toBeVisible();
		reviewId = (await page.getByRole("button", { name: /account-review:sha256:/ }).first().getAttribute("title")) ?? "";
		expect(reviewId).toMatch(/^account-review:sha256:[0-9a-f]{64}$/u);
		const reopenLink = page.getByRole("link", { name: "重开本复盘" }).first();
		await expect(reopenLink).toHaveAttribute(
			"href",
			`/portfolio/reviews?id=${encodeURIComponent(reviewId)}`,
		);

		// 4) 深链重开：原期间、会话、证据与三段文本全部读回。
		await page.goto(`${webOrigin}/portfolio/reviews?id=${encodeURIComponent(reviewId)}`);
		const reopened = page.getByTestId("account-review-reopened");
		await expect(reopened).toBeVisible();
		await expect(reopened).toContainText(`${identity.start_date} ~ ${identity.end_date}`);
		await expect(reopened).toContainText(identity.paper_session_id);
		await expect(reopened.getByRole("button").filter({ hasText: /paper-history:sha256:/ })).toHaveAttribute("title", resultId);
		await expect(reopened).toContainText("区间 600519 提价推动两连阳，与信号假设一致");
		await expect(reopened).toContainText("510300 缺价日造成估值缺口，期间少一个可估值点");
		await expect(reopened).toContainText("次日先核对快照覆盖再下结论");

		// 5) 进入既有研究验证入口（回测比较），回程条带原期间与证据。
		await page.getByTestId("review-enter-research").click();
		await expect(page).toHaveURL(
			new RegExp(`/research/backtests\\?fromReview=${encodeURIComponent(reviewId)}`),
		);
		const strip = page.getByTestId("review-return-strip");
		await expect(strip).toContainText("复盘验证入口");
		await expect(strip).toContainText(`paper/${identity.paper_account_id}`);
		await expect(strip.getByRole("button").filter({ hasText: /paper-history:sha256:/ })).toHaveAttribute("title", resultId);

		// 在既有比较入口保存带明确策略版本的研究判断（真实双 run）。
		await page.getByRole("checkbox", { name: `加入对比 ${RUN_A}` }).check();
		await page.getByRole("checkbox", { name: `加入对比 ${RUN_B}` }).check();
		await page.getByRole("button", { name: "回测对比", exact: true }).click();
		const dialog = page.getByRole("dialog", { name: "回测对比" });
		await expect(dialog).toBeVisible();
		const section = dialog.getByTestId("research-judgment-section");
		await section.getByTestId("judgment-text").fill("复盘转入：区间结论需在双 run 上复核提价贡献");
		await section.getByTestId("judgment-strategy").selectOption("sys-fx-etf-rotation@1");
		await section.getByRole("button", { name: "保存研究判断" }).click();
		await expect(section.getByText(/research-judgment:sha256:/).first()).toBeVisible();
		judgmentId = (await section.getByText(/research-judgment:sha256:/).first().textContent()) ?? "";
		expect(judgmentId).toMatch(/^research-judgment:sha256:[0-9a-f]{64}$/u);
		const judgment = (await (
			await request.get(`${apiOrigin}/api/v1/research/judgments/${judgmentId}`, {
				headers: API_HEADERS,
			})
		).json()) as { data: { run_ids: string[]; strategy_id: string; strategy_version: number } };
		expect(judgment.data.run_ids).toEqual([RUN_A, RUN_B]);
		expect(judgment.data.strategy_id).toBe("sys-fx-etf-rotation");
		expect(judgment.data.strategy_version).toBe(1);

		// 回程条返回原复盘：先收起比较对话框，回程条链接可达。
		await page.keyboard.press("Escape");
		await expect(dialog).not.toBeVisible();
		await strip.getByRole("link", { name: "返回复盘" }).click();
		await expect(page).toHaveURL(
			new RegExp(`/portfolio/reviews\\?id=${encodeURIComponent(reviewId)}`),
		);
		await expect(page.getByTestId("account-review-reopened").getByRole("button").filter({ hasText: /paper-history:sha256:/ })).toHaveAttribute("title", resultId);

		// 6) 创建次日计划：复用 #743 同一对象与入口，回程返回原复盘。
		await page.getByTestId("review-create-plan").click();
		await expect(page).toHaveURL(
			new RegExp(`/markets/watchlist\\?fromReview=${encodeURIComponent(reviewId)}`),
		);
		const planReturn = page.getByTestId("plan-return-review");
		await expect(planReturn).toContainText(reviewId);
		// 该复盘证据未引用判断：不虚构判断来源，计划以无来源保存。
		await expect(page.getByTestId("plan-source-judgment")).toHaveCount(0);
		// 自选本地清单预置一只注册标的，走同一候选理由与计划保存入口。
		await page.evaluate((instrumentId: number) => {
			window.localStorage.setItem("ditto.market-watchlist.v1", JSON.stringify([instrumentId]));
		}, WATCHLIST_INSTRUMENT);
		await page.reload();
		await expect(planReturn).toContainText(reviewId);
		await page.getByRole("checkbox", { name: /510300/ }).first().check();
		await page.getByLabel("510300 候选理由").fill("复盘改进：先核对快照覆盖再决定加减仓");
		await page.getByLabel("观察日期").fill(identity.end_date);
		await page.getByLabel("次日计划", { exact: true }).fill("次日按复盘改进核对 510300 快照覆盖");
		await page.getByRole("button", { name: "保存理由与次日计划" }).click();
		await expect(page.getByText(/next-day-plan:sha256:/).first()).toBeVisible();
		const planId = (await page.getByText(/next-day-plan:sha256:/).first().textContent()) ?? "";
		expect(planId).toMatch(/^next-day-plan:sha256:[0-9a-f]{64}$/u);
		// 已保存条目回溯来源复盘（票 local-009 持久引用）：展示并直达原复盘。
		const planSourceReview = page.getByText(/来源复盘/).first();
		await expect(planSourceReview).toContainText(reviewId);
		await expect(page.getByRole("link", { name: "查看复盘" }).first()).toHaveAttribute(
			"href",
			`/portfolio/reviews?id=${encodeURIComponent(reviewId)}`,
		);
		await page.getByRole("link", { name: "返回复盘" }).click();
		await expect(page).toHaveURL(
			new RegExp(`/portfolio/reviews\\?id=${encodeURIComponent(reviewId)}`),
		);
		await expect(page.getByTestId("account-review-reopened")).toContainText(
			"区间 600519 提价推动两连阳，与信号假设一致",
		);

		// 7) 历史不被覆盖：同一期间保存修订复盘，两条都存在且原文不变。
		await page.goto(
			`${webOrigin}/portfolio/reviews?account_kind=paper&account_id=${identity.paper_account_id}&session_id=${identity.paper_session_id}&start_date=${identity.start_date}&end_date=${identity.end_date}&evidence=${encodeURIComponent(resultId ?? "")}`,
		);
		await page.getByTestId("review-judgment").fill("修订：提价贡献低于初判，区间结论改为中性");
		await page.getByTestId("review-deviation").fill("缺口影响大于初判");
		await page.getByTestId("review-improvement").fill("次日先核对快照覆盖再下结论");
		await page.getByTestId("review-save").click();
		await expect(page.getByText(/account-review:sha256:/).first()).toBeVisible();
		const entries = page.getByTestId("account-review-entry");
		await expect(entries).toHaveCount(2, { timeout: 10_000 });
		await page.goto(`${webOrigin}/portfolio/reviews?id=${encodeURIComponent(reviewId)}`);
		await expect(page.getByTestId("account-review-reopened")).toContainText(
			"区间 600519 提价推动两连阳，与信号假设一致",
		);

		// 8) 引用判断证据的复盘：判断身份已在 #5 步真实保存，可被引用。
		await page.goto(
			`${webOrigin}/portfolio/reviews?account_kind=paper&account_id=${identity.paper_account_id}&session_id=${identity.paper_session_id}&start_date=${identity.start_date}&end_date=${identity.end_date}&evidence=${encodeURIComponent(judgmentId)}`,
		);
		await expect(page.getByTestId("review-evidence")).toHaveValue(judgmentId);
		await page.getByTestId("review-judgment").fill("双 run 复核结论并入本期复盘");
		await page.getByTestId("review-deviation").fill("验证与实盘期间存在一日错位");
		await page.getByTestId("review-improvement").fill("次日对齐验证窗口");
		await page.getByTestId("review-save").click();
		await expect(page.getByText(/account-review:sha256:/).first()).toBeVisible();
		// 重开后计划入口携带判断来源（该复盘证据含判断身份）：
		// 用保存成功行内的重开链接定位刚保存的这条，避免列表异步刷新错点旧条目。
		await page.getByLabel("新建复盘").getByRole("link", { name: "重开本复盘" }).click();
		const judgmentReviewId = (await page
			.getByTestId("account-review-reopened")
			.getByText(/account-review:sha256:/)
			.textContent()) ?? "";
		expect(judgmentReviewId).toMatch(/^account-review:sha256:[0-9a-f]{64}$/u);
		const planHref = await page.getByTestId("review-create-plan").getAttribute("href");
		expect(planHref ?? "").toContain(`judgment=${encodeURIComponent(judgmentId)}`);
		await page.goto(`${webOrigin}${planHref ?? ""}`);
		await expect(page.getByTestId("plan-source-judgment")).toContainText(judgmentId);

		const accessibility = await new AxeBuilder({ page }).analyze();
		const serious = accessibility.violations.filter((violation) =>
			["critical", "serious"].includes(violation.impact ?? ""),
		);
		expect(serious).toEqual([]);

		// 9) 只读边界：种下的账本事实行字节不变；浏览器无意外错误。
		const after = await loadFixture(request);
		expect(after.trading_ledger_hash).toBe(fixture.trading_ledger_hash);
		expect(browserErrors).toEqual([]);
		expect(testInfo.errors).toEqual([]);
	});
});
