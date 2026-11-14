import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { createHash } from "node:crypto";

function requiredEnvironment(name: string): string {
	const value = process.env[name]?.trim();
	if (!value) throw new Error(`${name} is required`);
	return value;
}

const apiOrigin = requiredEnvironment("DITTO_SYSTEM_API_ORIGIN");
const contractHeaders = { "X-Ditto-API-Contract-Version": "v1" } as const;

interface ManualFixture {
	existing_account_id: string;
	existing_account_name: string;
	as_of: string;
}

interface CatalogPayload {
	data: { accounts: Array<{ account_id: string; account_name: string }> };
}

interface PositionPayload {
	available_quantity: string;
	average_cost: string;
	instrument_id: number;
	quantity: string;
}

interface CashFlowPayload {
	opening_cash: string;
	external_inflows: string;
	external_outflows: string;
	fees: string;
	taxes: string;
	interest: string;
	dividends: string;
	trade_net_cash: string;
	security_transfer_count: number;
	corporate_action_count: number;
	derived_cash_total: string;
	snapshot_cash_total: string;
	reconciles: boolean;
}

interface LedgerPayload {
	data: {
		account: { account_id: string; name: string };
		events: Array<{
			event_type: string;
			event_id: string;
			corrects_event_id: string | null;
			reverses_event_id: string | null;
			idempotency_key: string;
			instrument_id: number | null;
			quantity: string;
			price: string;
			gross_amount: string;
			fees: string;
			tax: string;
			trade_date: string;
			settlement_date: string;
			flow_position: string | null;
		}>;
		cash_flow: CashFlowPayload;
		snapshot: {
			cash: { available: string | number; total: string | number };
			realized_pnl: string;
			unrealized_pnl: string;
			positions: PositionPayload[];
			event_count: number;
			ledger_hash: string;
		};
	};
}

function captureBrowserErrors(page: Page): string[] {
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));
	page.on("console", (message) => {
		if (message.type() === "error") errors.push(message.text());
	});
	return errors;
}

async function loadFixture(request: APIRequestContext): Promise<ManualFixture> {
	const response = await request.get(`${apiOrigin}/system-fixture/portfolio-manual`);
	expect(response.ok()).toBe(true);
	return (await response.json()) as ManualFixture;
}

test("manual journey: select an existing account, create one without an internal id, leave and find back", async ({
	page,
	request,
}) => {
	const errors = captureBrowserErrors(page);
	const fixture = await loadFixture(request);
	const asOf = fixture.as_of;

	await page.goto(`/portfolio/manual?as_of=${asOf}`, { waitUntil: "networkidle" });
	// 入口即账户选择器：发现已有账户；正常路径没有手填内部 ID 的输入。
	const entry = page.getByRole("region", { name: "选择 MANUAL 账户" });
	await expect(entry).toBeVisible();
	await expect(entry.getByText(fixture.existing_account_name)).toBeVisible();
	expect(await page.getByLabel("账户 ID").count()).toBe(0);
	await expect(page.getByLabel("系统身份（自动生成，无需填写）")).toHaveValue(/^manual-/);
	const entryAccessibility = await new AxeBuilder({ page }).analyze();
	expect(
		entryAccessibility.violations.filter((violation) =>
			["critical", "serious"].includes(violation.impact ?? ""),
		),
	).toEqual([]);

	// 键盘打开存量账户：真实键盘操作，非截图代验。
	await entry.getByRole("button", { name: `打开 ${fixture.existing_account_name}` }).focus();
	await page.keyboard.press("Enter");
	const existingStrip = page.locator('[data-account-kind="manual"]');
	await expect(existingStrip).toContainText(fixture.existing_account_id);
	await expect(existingStrip).toContainText(fixture.existing_account_name);
	await expect(page.getByText("250,000.00").first()).toBeVisible();

	// 切换账户回到选择器；URL 不再携带账户身份。
	await page.getByRole("button", { name: /切换账户/ }).click();
	await expect(entry).toBeVisible();
	expect(new URL(page.url()).searchParams.has("account_id")).toBe(false);

	// 创建路径只填名称与期初现金；系统身份自动生成并只读展示。
	await page.getByLabel("账户名称").fill("浏览器建户验收");
	await page.getByLabel("期初现金").fill("120000");
	const accountCreated = page.waitForResponse(
		(response) =>
			response.request().method() === "POST" &&
			response.url() === `${apiOrigin}/api/v1/manual/accounts`,
	);
	await page.getByRole("button", { name: "创建 MANUAL 账户并入账" }).focus();
	await page.keyboard.press("Enter");
	const created = await accountCreated;
	expect(created.status()).toBe(201);
	const accountId = ((await created.json()) as LedgerPayload).data.account.account_id;
	expect(accountId).toMatch(/^manual-/u);
	await expect
		.poll(() => new URL(page.url()).searchParams.get("account_id"))
		.toBe(accountId);

	// 开户视图只需要本账户事实：现金快照与空持仓，不要求 Model 或三组合对比。
	await expect(existingStrip).toContainText(accountId);
	await expect(existingStrip).toContainText("浏览器建户验收");
	await expect(page.getByText("120,000.00").first()).toBeVisible();
	await expect(page.getByText("暂无持仓；可录入期初持仓、买入或证券转入。")).toBeVisible();

	// 直接 API 复核：UI 数字与真实 API 同值（真实持久化，非浏览器暂存）。
	const ledger = await request.get(
		`${apiOrigin}/api/v1/manual/accounts/${accountId}/ledger?as_of=${asOf}`,
		{ headers: contractHeaders },
	);
	expect(ledger.status()).toBe(200);
	const ledgerData = (await ledger.json()) as LedgerPayload;
	expect(Number(ledgerData.data.snapshot.cash.available)).toBe(120_000);
	expect(ledgerData.data.snapshot.positions).toEqual([]);
	expect(ledgerData.data.events).toHaveLength(1);
	expect(ledgerData.data.events[0]?.event_type).toBe("opening_cash");

	// 同会话内切换账户（不整页刷新）：新建账户必须立即可见（正确性轴：60s 缓存失效）。
	await page.getByRole("button", { name: /切换账户/ }).click();
	const inSessionEntry = page.getByRole("region", { name: "选择 MANUAL 账户" });
	await expect(inSessionEntry.getByText("浏览器建户验收")).toBeVisible();
	await inSessionEntry.getByRole("button", { name: "打开 浏览器建户验收" }).focus();
	await page.keyboard.press("Enter");
	await expect(page.locator('[data-account-kind="manual"]')).toContainText(accountId);

	// 离开应用后不带任何 URL 身份重新进入：仅凭选择器找回同一账户与事实。
	await page.goto("about:blank");
	await page.goto(`/portfolio/manual?as_of=${asOf}`, { waitUntil: "networkidle" });
	const reopened = page.getByRole("region", { name: "选择 MANUAL 账户" });
	await expect(reopened.getByText("浏览器建户验收")).toBeVisible();
	await expect(reopened.getByText(fixture.existing_account_name)).toBeVisible();
	await reopened.getByRole("button", { name: "打开 浏览器建户验收" }).focus();
	await page.keyboard.press("Enter");
	await expect(page.locator('[data-account-kind="manual"]')).toContainText(accountId);
	await expect(page.getByText("120,000.00").first()).toBeVisible();

	// 刷新：URL 身份持久，账户事实从服务端再次读取。
	await page.reload({ waitUntil: "networkidle" });
	await expect(page.locator('[data-account-kind="manual"]')).toContainText(accountId);
	await expect(page.locator('[data-account-kind="manual"]')).toContainText("浏览器建户验收");
	await expect(page.getByText("120,000.00").first()).toBeVisible();

	const workspaceAccessibility = await new AxeBuilder({ page }).analyze();
	expect(
		workspaceAccessibility.violations.filter((violation) =>
			["critical", "serious"].includes(violation.impact ?? ""),
		),
	).toEqual([]);
	expect(errors).toEqual([]);
});

test("a mid-way opening write failure replays the same identity without duplicating the account", async ({
	page,
	request,
}) => {
	const errors = captureBrowserErrors(page);
	const fixture = await loadFixture(request);
	const arm = await request.post(`${apiOrigin}/system-fixture/portfolio-manual/arm-opening-failure`);
	expect(arm.ok()).toBe(true);

	await page.goto(`/portfolio/manual?as_of=${fixture.as_of}`, { waitUntil: "networkidle" });
	await page.getByLabel("账户名称").fill("中途失败验收");
	await page.getByLabel("期初现金").fill("80000");
	await page.getByRole("button", { name: "创建 MANUAL 账户并入账" }).click();

	// 期初写入被注入一次失败：界面如实报错，不假装成功。
	await expect(page.getByRole("status")).toContainText("fixture injected opening write failure");

	// 服务端事实：账户已建（一次），期初事件未写入。
	const namedAccounts = (payload: CatalogPayload) =>
		payload.data.accounts.filter((account) => account.account_name === "中途失败验收");
	const afterFailure = (await (
		await request.get(`${apiOrigin}/api/v1/manual/accounts`, { headers: contractHeaders })
	).json()) as CatalogPayload;
	expect(namedAccounts(afterFailure)).toHaveLength(1);
	const accountId = namedAccounts(afterFailure)[0]?.account_id ?? "";
	const ledgerAfterFailure = (await (
		await request.get(`${apiOrigin}/api/v1/manual/accounts/${accountId}/ledger?as_of=${fixture.as_of}`, {
			headers: contractHeaders,
		})
	).json()) as LedgerPayload;
	expect(ledgerAfterFailure.data.events).toHaveLength(0);

	// 同一表单重试：复用同一系统身份与幂等键，服务端精确重放，不重复建账。
	await page.getByRole("button", { name: "创建 MANUAL 账户并入账" }).click();
	await expect(page.locator('[data-account-kind="manual"]')).toContainText("中途失败验收");
	await expect(page.getByText("80,000.00").first()).toBeVisible();

	const afterRetry = (await (
		await request.get(`${apiOrigin}/api/v1/manual/accounts`, { headers: contractHeaders })
	).json()) as CatalogPayload;
	expect(namedAccounts(afterRetry).map((account) => account.account_id)).toEqual([accountId]);
	const ledgerAfterRetry = (await (
		await request.get(`${apiOrigin}/api/v1/manual/accounts/${accountId}/ledger?as_of=${fixture.as_of}`, {
			headers: contractHeaders,
		})
	).json()) as LedgerPayload;
	expect(ledgerAfterRetry.data.events).toHaveLength(1);
	expect(ledgerAfterRetry.data.events[0]).toMatchObject({
		event_type: "opening_cash",
		idempotency_key: `${accountId}:opening-cash:v1`,
	});
	expect(Number(ledgerAfterRetry.data.snapshot.cash.available)).toBe(80_000);

	// 唯一允许的控制台错误是注入的那一次 500（真实失败，非静默假成功）。
	const unexpected = errors.filter((line) => !line.includes("status of 500"));
	expect(unexpected).toEqual([]);
});

test("trade journey: buy with fee, partial sell with fee and tax, honest oversell rejection, retry without duplication", async ({
	page,
	request,
}) => {
	const errors = captureBrowserErrors(page);
	const fixture = await loadFixture(request);
	const asOf = fixture.as_of;
	const accountId = fixture.existing_account_id;
	// 旅程内的账本复核：UI 数字必须与真实 API 同值，准备数据不代替被验收操作。
	const readLedger = async () => {
		const response = await request.get(`${apiOrigin}/api/v1/manual/accounts/${accountId}/ledger?as_of=${asOf}`, {
			headers: contractHeaders,
		});
		expect(response.ok()).toBe(true);
		return (await response.json()) as LedgerPayload;
	};

	await page.goto(`/portfolio/manual?as_of=${asOf}`, { waitUntil: "networkidle" });
	// 键盘打开存量账户：真实键盘操作进入交易工作面。
	const entry = page.getByRole("region", { name: "选择 MANUAL 账户" });
	await entry.getByRole("button", { name: `打开 ${fixture.existing_account_name}` }).focus();
	await page.keyboard.press("Enter");
	await expect(page.locator('[data-account-kind="manual"]')).toContainText(accountId);
	await expect(page.getByText("250,000.00").first()).toBeVisible();

	// 买入：费用进入预览与净现金；日期预填验收口径（票 770）。
	await expect(page.getByLabel("交易日期", { exact: true })).toHaveValue(asOf);
	await expect(page.getByLabel("结算日期", { exact: true })).toHaveValue(asOf);
	await page.getByLabel("Instrument ID", { exact: true }).fill("42");
	await page.getByLabel("数量", { exact: true }).fill("200");
	await page.getByLabel("价格", { exact: true }).fill("100");
	await page.getByLabel("费用", { exact: true }).fill("18");
	await expect(page.getByText("-20,018.00 CNY")).toBeVisible();
	await expect(page.getByText("+200")).toBeVisible();

	const buyPosted = page.waitForResponse(
		(response) =>
			response.request().method() === "POST" &&
			response.url() === `${apiOrigin}/api/v1/manual/accounts/${accountId}/events`,
	);
	await page.getByRole("button", { name: "记入不可变流水" }).focus();
	await page.keyboard.press("Enter");
	expect((await buyPosted).status()).toBe(201);

	// 持仓与现金核对：UI 展示真实重建值（成本含费用）。
	await expect(page.getByText("229,982.00").first()).toBeVisible();
	const afterBuy = await readLedger();
	expect(Number(afterBuy.data.snapshot.cash.available)).toBe(229_982);
	expect(afterBuy.data.snapshot.positions).toHaveLength(1);
	expect(afterBuy.data.events).toHaveLength(2);
	const boughtPosition = afterBuy.data.snapshot.positions[0];
	expect(boughtPosition?.instrument_id).toBe(42);
	// UI 与 API 同值：账本数量是规范化科学计数（200 → 2E+2），持仓表按票 770
	// 视觉门以千分位数值呈现（禁止科学计数直显）；成本列保持服务端原字符串。
	expect(Number(boughtPosition?.quantity)).toBe(200);
	expect(Number(boughtPosition?.available_quantity)).toBe(200);
	await expect(page.locator("tbody")).toContainText("200 / 200");
	await expect(page.locator("tbody")).toContainText(boughtPosition?.average_cost ?? "");

	// 卖出：费用与税费同时入账；数量旁如实展示可用数量（票 770）。
	await page.getByLabel("事件类型", { exact: true }).selectOption("sell");
	await expect(page.getByText("当前可用 200")).toBeVisible();
	await page.getByLabel("数量", { exact: true }).fill("120");
	await page.getByLabel("价格", { exact: true }).fill("101");
	await page.getByLabel("费用", { exact: true }).fill("5");
	await page.getByLabel("税费", { exact: true }).fill("10");
	await expect(page.getByText("+12,105.00 CNY")).toBeVisible();
	await expect(page.getByText("-120")).toBeVisible();
	await page.getByRole("button", { name: "记入不可变流水" }).click();

	await expect(page.getByText("242,087.00").first()).toBeVisible();
	await expect(page.getByText("94.20").first()).toBeVisible();
	const afterSell = await readLedger();
	expect(Number(afterSell.data.snapshot.cash.available)).toBe(242_087);
	expect(afterSell.data.events).toHaveLength(3);
	expect(afterSell.data.snapshot.positions).toHaveLength(1);
	const soldPosition = afterSell.data.snapshot.positions[0];
	expect(Number(soldPosition?.quantity)).toBe(80);
	expect(Number(soldPosition?.available_quantity)).toBe(80);
	await expect(page.locator("tbody")).toContainText("80 / 80");

	// 不合法卖出：预提交警告如实呈现，但不拦截提交；服务端账本拒绝且原因上屏。
	await page.getByLabel("数量", { exact: true }).fill("81");
	const oversellWarning = page.getByRole("alert");
	await expect(oversellWarning).toContainText("超过可用 80");
	const oversellPosted = page.waitForResponse(
		(response) =>
			response.request().method() === "POST" &&
			response.url() === `${apiOrigin}/api/v1/manual/accounts/${accountId}/events`,
	);
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	expect((await oversellPosted).status()).toBe(422);
	await expect(page.getByRole("status")).toContainText("insufficient available position for sell: 42");
	const afterOversell = await readLedger();
	expect(afterOversell.data.events).toHaveLength(3);
	expect(Number(afterOversell.data.snapshot.cash.available)).toBe(242_087);

	// 失败重试：注入一次 500 后同一草稿重试，两次请求必须携带同一幂等键（票 770）。
	const arm = await request.post(`${apiOrigin}/system-fixture/portfolio-manual/arm-opening-failure`);
	expect(arm.ok()).toBe(true);
	await page.getByLabel("事件类型", { exact: true }).selectOption("buy");
	await page.getByLabel("数量", { exact: true }).fill("10");
	await page.getByLabel("价格", { exact: true }).fill("5");
	await page.getByLabel("费用", { exact: true }).fill("0");
	await page.getByLabel("税费", { exact: true }).fill("0");
	const firstAttempt = page.waitForResponse(
		(response) =>
			response.request().method() === "POST" &&
			response.url() === `${apiOrigin}/api/v1/manual/accounts/${accountId}/events`,
	);
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	const failed = await firstAttempt;
	expect(failed.status()).toBe(500);
	const firstKey = (failed.request().postDataJSON() as { idempotency_key: string }).idempotency_key;
	await expect(page.getByRole("status")).toContainText("fixture injected opening write failure");

	const retryAttempt = page.waitForResponse(
		(response) =>
			response.request().method() === "POST" &&
			response.url() === `${apiOrigin}/api/v1/manual/accounts/${accountId}/events`,
	);
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	const retried = await retryAttempt;
	expect(retried.status()).toBe(201);
	const retryKey = (retried.request().postDataJSON() as { idempotency_key: string }).idempotency_key;
	expect(retryKey).toBe(firstKey);

	// 服务端事实：同一笔买入只入账一次，无重复事件；刷新也不重复入账。
	const afterRetry = await readLedger();
	expect(afterRetry.data.events).toHaveLength(4);
	const retryEvents = afterRetry.data.events.filter(
		(event) => event.event_type === "buy" && event.idempotency_key === retryKey,
	);
	expect(retryEvents).toHaveLength(1);
	await page.reload({ waitUntil: "networkidle" });
	await expect(page.locator('[data-account-kind="manual"]')).toContainText(accountId);
	await expect(page.getByText("242,037.00").first()).toBeVisible();
	const afterReload = await readLedger();
	expect(afterReload.data.events).toHaveLength(4);

	const journeyAccessibility = await new AxeBuilder({ page }).analyze();
	expect(
		journeyAccessibility.violations.filter((violation) =>
			["critical", "serious"].includes(violation.impact ?? ""),
		),
	).toEqual([]);
	// 允许的控制台错误只有注入的 500 与被账本拒绝的 422（真实失败，非静默假成功）。
	const unexpected = errors.filter((line) => !line.includes("status of 500") && !line.includes("status of 422"));
	expect(unexpected).toEqual([]);
});

test("non-trade journey: funding, income, fees, transfers, and a split decompose without faking returns", async ({
	page,
	request,
}) => {
	const errors = captureBrowserErrors(page);
	const fixture = await loadFixture(request);
	const asOf = fixture.as_of;

	await page.goto(`/portfolio/manual?as_of=${asOf}`, { waitUntil: "networkidle" });
	// 全新账户：旅程从零开始，准备数据不代替被验收操作。
	await page.getByLabel("账户名称").fill("非交易事件验收");
	await page.getByLabel("期初现金").fill("100000");
	await page.getByRole("button", { name: "创建 MANUAL 账户并入账" }).click();
	await expect(page.getByRole("region", { name: "资金构成与来源" })).toBeVisible();
	await expect
		.poll(() => new URL(page.url()).searchParams.get("account_id"))
		.toMatch(/^manual-/u);
	const accountId = new URL(page.url()).searchParams.get("account_id") ?? "";

	// 分解卡片行级对拍辅助（票 771）：定位 dt 所属的整行（dt + dd）。
	const cashCard = page.getByRole("region", { name: "资金构成与来源" });
	const flowRow = (label: string) => cashCard.getByText(label, { exact: true }).locator("xpath=..");
	const readLedger = async () => {
		const response = await request.get(
			`${apiOrigin}/api/v1/manual/accounts/${accountId}/ledger?as_of=${asOf}`,
			{ headers: contractHeaders },
		);
		expect(response.ok()).toBe(true);
		return (await response.json()) as LedgerPayload;
	};

	// 期初现金即入分解并立即对平。
	await expect(flowRow("期初现金")).toContainText("100,000.00");
	await expect(cashCard.getByText("现金构成对平")).toBeVisible();

	// 期初持仓（证券过户，现金 0）：100 股 @ 成本 10。
	await page.getByLabel("事件类型", { exact: true }).selectOption("opening_position");
	await page.getByLabel("Instrument ID", { exact: true }).fill("77");
	await page.getByLabel("数量", { exact: true }).fill("100");
	await page.getByLabel("价格", { exact: true }).fill("10");
	await page.getByLabel("总额", { exact: true }).fill("1000");
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	await expect(flowRow("证券过户（期初持仓/转入/转出）")).toContainText("1 笔 · 现金影响 0");

	// 锚定一小笔交易损益：卖出 10 股 @11，已实现 +10.00，现金 100,110.00。
	await page.getByLabel("事件类型", { exact: true }).selectOption("sell");
	await page.getByLabel("数量", { exact: true }).fill("10");
	await page.getByLabel("价格", { exact: true }).fill("11");
	await page.getByLabel("总额", { exact: true }).fill("");
	await page.getByLabel("费用", { exact: true }).fill("0");
	await page.getByLabel("税费", { exact: true }).fill("0");
	await expect(page.getByText("+110.00 CNY")).toBeVisible();
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	await expect(flowRow("交易净现金流（买入-卖出）")).toContainText("+110.00");
	await expect(cashCard.getByText("10.00", { exact: true })).toBeVisible();

	// 入金 50,000（键盘提交）：现金涨到 150,110.00，已实现损益仍是 10.00——入金不计收益。
	await page.getByLabel("事件类型", { exact: true }).selectOption("deposit");
	await page.getByLabel("总额", { exact: true }).fill("50000");
	await page.getByLabel("资金流时点").selectOption("start_of_day");
	await expect(page.getByText("+50,000.00 CNY")).toBeVisible();
	await page.getByRole("button", { name: "记入不可变流水" }).focus();
	await page.keyboard.press("Enter");
	await expect(flowRow("外部资金流入（存入）")).toContainText("+50,000.00");
	await expect(page.getByText("150,110.00").first()).toBeVisible();
	await expect(cashCard.getByText("10.00", { exact: true })).toBeVisible();

	// 出金 20,000：现金 130,110.00。
	await page.getByLabel("事件类型", { exact: true }).selectOption("withdrawal");
	await page.getByLabel("总额", { exact: true }).fill("20000");
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	await expect(flowRow("外部资金流出（取出）")).toContainText("-20,000.00");
	await expect(page.getByText("130,110.00").first()).toBeVisible();

	// 分红 500（持仓 77）：现金收入单列，已实现损益不变——分红不重复计作收益。
	await page.getByLabel("事件类型", { exact: true }).selectOption("dividend");
	await page.getByLabel("Instrument ID", { exact: true }).fill("77");
	await page.getByLabel("总额", { exact: true }).fill("500");
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	await expect(flowRow("分红")).toContainText("+500.00");
	await expect(page.getByText("130,610.00").first()).toBeVisible();
	await expect(cashCard.getByText("10.00", { exact: true })).toBeVisible();

	// 独立费用 30：现金 130,580.00。
	await page.getByLabel("事件类型", { exact: true }).selectOption("fee");
	await page.getByLabel("总额", { exact: true }).fill("30");
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	await expect(flowRow("独立费用事件")).toContainText("-30.00");
	await expect(page.getByText("130,580.00").first()).toBeVisible();

	// 证券转入 88：200 股 @5，现金不动。
	await page.getByLabel("事件类型", { exact: true }).selectOption("transfer_in");
	await page.getByLabel("Instrument ID", { exact: true }).fill("88");
	await page.getByLabel("数量", { exact: true }).fill("200");
	await page.getByLabel("价格", { exact: true }).fill("5");
	await page.getByLabel("总额", { exact: true }).fill("1000");
	await expect(page.getByText("0.00 CNY")).toBeVisible();
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	await expect(flowRow("证券过户（期初持仓/转入/转出）")).toContainText("2 笔 · 现金影响 0");

	// 拆分 77：+90 股 → 180 股，现金与损益都不动（键盘提交）。
	await page.getByLabel("事件类型", { exact: true }).selectOption("split");
	await page.getByLabel("Instrument ID", { exact: true }).fill("77");
	await page.getByLabel("数量", { exact: true }).fill("90");
	await page.getByLabel("总额", { exact: true }).fill("");
	await page.getByRole("button", { name: "记入不可变流水" }).focus();
	await page.keyboard.press("Enter");
	await expect(flowRow("公司行动（拆分/合并）")).toContainText("1 笔 · 不产生交易损益");
	await expect(cashCard.getByText("10.00", { exact: true })).toBeVisible();

	// 证券转出 88：全部 200 股离开，现金不动、不制造交易收益。
	await page.getByLabel("事件类型", { exact: true }).selectOption("transfer_out");
	await page.getByLabel("Instrument ID", { exact: true }).fill("88");
	await page.getByLabel("数量", { exact: true }).fill("200");
	await expect(page.getByText("当前可用 200")).toBeVisible();
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	await expect(flowRow("证券过户（期初持仓/转入/转出）")).toContainText("3 笔 · 现金影响 0");

	// 分解对拍：期初 + 外部流 + 费用 + 分红 + 交易净额 = 期末现金，与账面同值。
	await expect(flowRow("推导期末现金（以上合计）")).toContainText("130,580.00");
	await expect(flowRow("账面现金（账本快照）")).toContainText("130,580.00");
	await expect(cashCard.getByText("现金构成对平")).toBeVisible();
	await expect(page.getByText("投资损益（单列，不属于现金来源）")).toBeVisible();
	await expect(page.getByText("已实现损益")).toBeVisible();

	// UI 与真实 API 同值复读（票 771 最高边界）：分解、拆分后持仓、入金不计收益。
	const finalLedger = await readLedger();
	const cashFlow = finalLedger.data.cash_flow;
	expect(finalLedger.data.events).toHaveLength(10);
	expect(Number(cashFlow.opening_cash)).toBe(100_000);
	expect(Number(cashFlow.external_inflows)).toBe(50_000);
	expect(Number(cashFlow.external_outflows)).toBe(-20_000);
	expect(Number(cashFlow.fees)).toBe(-30);
	expect(Number(cashFlow.taxes)).toBe(0);
	expect(Number(cashFlow.interest)).toBe(0);
	expect(Number(cashFlow.dividends)).toBe(500);
	expect(Number(cashFlow.trade_net_cash)).toBe(110);
	expect(cashFlow.security_transfer_count).toBe(3);
	expect(cashFlow.corporate_action_count).toBe(1);
	expect(Number(cashFlow.derived_cash_total)).toBe(130_580);
	expect(cashFlow.reconciles).toBe(true);
	expect(Number(cashFlow.snapshot_cash_total)).toBe(130_580);
	expect(Number(finalLedger.data.snapshot.cash.available)).toBe(130_580);
	// 已实现损益只来自那笔卖出：入金与分红从未进入收益。
	expect(Number(finalLedger.data.snapshot.realized_pnl)).toBe(10);
	expect(Number(finalLedger.data.snapshot.unrealized_pnl)).toBe(0);
	const positions = finalLedger.data.snapshot.positions;
	expect(positions).toHaveLength(1);
	expect(positions[0]?.instrument_id).toBe(77);
	// 拆分后 90 + 90 = 180 股，成本摊薄为 5。
	expect(Number(positions[0]?.quantity)).toBe(180);
	expect(Number(positions[0]?.average_cost)).toBe(5);
	// 持仓表以千分位数值呈现同一数量（票 770 视觉门口径），88 已随转出离开。
	await expect(page.locator("tbody")).toContainText("180 / 180");
	expect(page.getByRole("cell", { name: "88", exact: true })).toHaveCount(0);

	const journeyAccessibility = await new AxeBuilder({ page }).analyze();
	expect(
		journeyAccessibility.violations.filter((violation) =>
			["critical", "serious"].includes(violation.impact ?? ""),
		),
	).toEqual([]);
	expect(errors).toEqual([]);
});

const IMPORT_CSV_HEADER =
	"event_type,trade_date,settlement_date,instrument_id,quantity,price,gross_amount,fees,tax,flow_position,external_reference,note,attachment_refs";

function statementFileHash(content: string): string {
	// 与实现侧 hashStatementContent 同一规范化（CRLF→LF、去 BOM、去尾换行）：
	// 幂等键按逻辑内容而非原始字节派生，同一账单跨行尾风格仍精确重放（票 772 语义，票 773 复核对齐）。
	const normalized = content.replace(/\r\n?/g, "\n").replace(/^\uFEFF/u, "").replace(/\n+$/u, "");
	return createHash("sha256").update(normalized, "utf8").digest("hex");
}

test("statement import: preview with per-row validation and duplicate marks, confirm posts once, same file replays", async ({
	page,
	request,
}) => {
	const errors = captureBrowserErrors(page);
	const fixture = await loadFixture(request);
	const asOf = fixture.as_of;

	// 全新账户：导入旅程从零开始，准备数据不代替被验收操作。
	await page.goto(`/portfolio/manual?as_of=${asOf}`, { waitUntil: "networkidle" });
	await page.getByLabel("账户名称").fill("流水导入验收");
	await page.getByLabel("期初现金").fill("100000");
	await page.getByRole("button", { name: "创建 MANUAL 账户并入账" }).click();
	const importPanel = page.getByRole("region", { name: "对账单流水导入" });
	await expect(importPanel).toBeVisible();
	await expect
		.poll(() => new URL(page.url()).searchParams.get("account_id"))
		.toMatch(/^manual-/u);
	const accountId = new URL(page.url()).searchParams.get("account_id") ?? "";
	const readLedger = async () => {
		const response = await request.get(
			`${apiOrigin}/api/v1/manual/accounts/${accountId}/ledger?as_of=${asOf}`,
			{ headers: contractHeaders },
		);
		expect(response.ok()).toBe(true);
		return (await response.json()) as LedgerPayload;
	};

	// 4 行对账单：买入/入金/分红 + 1 行未知类型（解析错误）。
	const importCsv = [
		IMPORT_CSV_HEADER,
		"buy,2026-06-10,2026-06-10,42,100,10.00,1000.00,5.00,0,,,STMT-BUY,stmt.pdf",
		"deposit,2026-06-11,2026-06-11,,,,20000.00,0,0,start_of_day,,STMT-DEP,",
		"dividend,2026-06-12,,77,,,500.00,0,0,,,STMT-DIV,",
		"wire_transfer,2026-06-13,,,,,999.00,0,0,,,,",
	].join("\r\n");

	// 上传 → 预览：3 行可入账、1 行解析错误明确标错（不静默丢弃），错误行没有入账勾选。
	await page.getByLabel("选择对账单 CSV 文件").setInputFiles({
		name: "statement-import.csv",
		mimeType: "text/csv",
		buffer: Buffer.from(importCsv, "utf8"),
	});
	await page.getByRole("button", { name: "解析预览" }).click();
	await expect(importPanel.getByText(/共 4 行：3 行可入账、1 行解析错误/)).toBeVisible();
	await expect(importPanel.getByText("解析失败：未知事件类型「wire_transfer」")).toBeVisible();
	expect(await importPanel.getByLabel("排除第 5 行").count()).toBe(0);
	const templateDownload = importPanel.getByRole("button", { name: "下载模板 CSV" });
	await expect(templateDownload).toBeVisible();

	// 键盘旅程：焦点 + Enter 确认入账（真实键盘操作，非截图代验）。
	const postedBodies: Array<{ idempotency_key: string; event_type: string }> = [];
	page.on("request", (requestEvent) => {
		if (
			requestEvent.method() === "POST" &&
			requestEvent.url() === `${apiOrigin}/api/v1/manual/accounts/${accountId}/events`
		) {
			postedBodies.push(requestEvent.postDataJSON() as { idempotency_key: string; event_type: string });
		}
	});
	await page.getByRole("button", { name: "确认入账（3 行）" }).focus();
	await page.keyboard.press("Enter");
	await expect(importPanel.getByText(/导入完成：新入账 3 行、重放 0 行。/)).toBeVisible();

	// API 复核：只有 3 条新事件，值与导入行一致；解析错误行从未提交。
	const fileHash = statementFileHash(importCsv);
	const afterImport = await readLedger();
	expect(afterImport.data.events).toHaveLength(4);
	const importedKeys = afterImport.data.events
		.map((event) => event.idempotency_key)
		.filter((key) => key.startsWith(`import:${fileHash}:`));
	expect(importedKeys).toEqual([`import:${fileHash}:0`, `import:${fileHash}:1`, `import:${fileHash}:2`]);
	const buyEvent = afterImport.data.events.find((event) => event.idempotency_key === `import:${fileHash}:0`);
	expect(buyEvent).toMatchObject({
		event_type: "buy",
		instrument_id: 42,
		trade_date: "2026-06-10",
		gross_amount: "1000.00",
		fees: "5.00",
	});
	expect(Number(buyEvent?.quantity)).toBe(100);
	expect(Number(buyEvent?.price)).toBe(10);
	const depositEvent = afterImport.data.events.find(
		(event) => event.idempotency_key === `import:${fileHash}:1`,
	);
	expect(depositEvent).toMatchObject({ event_type: "deposit", flow_position: "start_of_day" });
	// 结算日期缺省回填交易日（票 772 格式规则）。
	const dividendEvent = afterImport.data.events.find(
		(event) => event.idempotency_key === `import:${fileHash}:2`,
	);
	expect(dividendEvent).toMatchObject({
		event_type: "dividend",
		instrument_id: 77,
		settlement_date: "2026-06-12",
	});
	// 现金核对：期初 100000 - 买入净额 1005 + 入金 20000 + 分红 500 = 119495。
	expect(Number(afterImport.data.snapshot.cash.available)).toBe(119_495);
	expect(postedBodies.map((body) => body.idempotency_key)).toEqual([
		`import:${fileHash}:0`,
		`import:${fileHash}:1`,
		`import:${fileHash}:2`,
	]);

	// 同一文件重复导入：先回到上传入口再传同一份文件；预览对照账本把 3 行全部标
	// 「疑似重复」；确认后精确重放零双记。
	await importPanel.getByRole("button", { name: "再导入一份" }).click();
	await page.getByLabel("选择对账单 CSV 文件").setInputFiles({
		name: "statement-import.csv",
		mimeType: "text/csv",
		buffer: Buffer.from(importCsv, "utf8"),
	});
	await page.getByRole("button", { name: "解析预览" }).click();
	await expect(
		importPanel.getByText(/共 4 行：3 行可入账（其中 3 行疑似重复）、1 行解析错误/),
	).toBeVisible();
	await expect(importPanel.getByText("疑似重复（与账本已有事件一致）").first()).toBeVisible();
	// 重复标记状态下无障碍不回退（票 772 视觉面：预览态 + 疑似重复态）。
	const duplicateAccessibility = await new AxeBuilder({ page }).analyze();
	expect(
		duplicateAccessibility.violations.filter((violation) =>
			["critical", "serious"].includes(violation.impact ?? ""),
		),
	).toEqual([]);
	await page.getByRole("button", { name: "确认入账（3 行）" }).click();
	await expect(importPanel.getByText(/导入完成：新入账 0 行、重放 3 行。/)).toBeVisible();
	const afterReimport = await readLedger();
	expect(afterReimport.data.events).toHaveLength(4);
	expect(Number(afterReimport.data.snapshot.cash.available)).toBe(119_495);

	// 错误修正后重新预览：只修未知类型行的新文件（内容不同=新哈希=新键）→ 1 行新入账。
	const correctedCsv = [
		IMPORT_CSV_HEADER,
		"deposit,2026-06-13,2026-06-13,,,,999.00,0,0,,STMT-FIX,,",
	].join("\r\n");
	await page.getByRole("button", { name: "重新选择文件" }).click();
	await page.getByLabel("选择对账单 CSV 文件").setInputFiles({
		name: "statement-corrected.csv",
		mimeType: "text/csv",
		buffer: Buffer.from(correctedCsv, "utf8"),
	});
	await page.getByRole("button", { name: "解析预览" }).click();
	await expect(importPanel.getByText(/共 1 行：1 行可入账、0 行解析错误/)).toBeVisible();
	await page.getByRole("button", { name: "确认入账（1 行）" }).click();
	await expect(importPanel.getByText(/导入完成：新入账 1 行、重放 0 行。/)).toBeVisible();
	const afterFix = await readLedger();
	expect(afterFix.data.events).toHaveLength(5);
	const correctedHash = statementFileHash(correctedCsv);
	expect(
		afterFix.data.events.some(
			(event) => event.idempotency_key === `import:${correctedHash}:0`,
		),
	).toBe(true);
	expect(Number(afterFix.data.snapshot.cash.available)).toBe(120_494);

	const journeyAccessibility = await new AxeBuilder({ page }).analyze();
	expect(
		journeyAccessibility.violations.filter((violation) =>
			["critical", "serious"].includes(violation.impact ?? ""),
		),
	).toEqual([]);
	expect(errors).toEqual([]);
});

// 更正与冲正旅程（票 773）：原事件与追溯链保留、提交前载荷对比、
// 事后解释条与资金构成分解如实反映更正/冲正后的重建结果。
test("correction journey: preview payload deltas, keep the original, and explain the rebuilt result", async ({
	page,
	request,
}) => {
	const errors = captureBrowserErrors(page);
	const fixture = await loadFixture(request);
	const asOf = fixture.as_of;

	// 全新账户：旅程从零开始，准备数据不代替被验收操作。
	await page.goto(`/portfolio/manual?as_of=${asOf}`, { waitUntil: "networkidle" });
	await page.getByLabel("账户名称").fill("更正旅程验收");
	await page.getByLabel("期初现金").fill("100000");
	await page.getByRole("button", { name: "创建 MANUAL 账户并入账" }).click();
	await expect
		.poll(() => new URL(page.url()).searchParams.get("account_id"))
		.toMatch(/^manual-/u);
	const accountId = new URL(page.url()).searchParams.get("account_id") ?? "";
	const readLedger = async () => {
		const response = await request.get(
			`${apiOrigin}/api/v1/manual/accounts/${accountId}/ledger?as_of=${asOf}`,
			{ headers: contractHeaders },
		);
		expect(response.ok()).toBe(true);
		return (await response.json()) as LedgerPayload;
	};
	const cashCard = page.getByRole("region", { name: "资金构成与来源" });
	const flowRow = (label: string) => cashCard.getByText(label, { exact: true }).locator("xpath=..");

	// 记一笔买入：100 股 @10，费用 5 → 现金 98,995，交易净现金流 -1,005。
	await page.getByLabel("Instrument ID", { exact: true }).fill("42");
	await page.getByLabel("数量", { exact: true }).fill("100");
	await page.getByLabel("价格", { exact: true }).fill("10");
	await page.getByLabel("费用", { exact: true }).fill("5");
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	await expect(page.getByText("98,995.00").first()).toBeVisible();
	await expect(flowRow("交易净现金流（买入-卖出）")).toContainText("-1,005.00");
	const afterBuy = await readLedger();
	expect(afterBuy.data.events).toHaveLength(2);
	const buyEventId = afterBuy.data.events.find((event) => event.event_type === "buy")?.event_id ?? "";

	// 打开更正：载荷对比预览原事件 vs 替换草稿的字段差值（非余额影响）。
	await page.getByRole("button", { name: `更正 ${buyEventId}` }).click();
	await expect(page.getByText(`更正 ${buyEventId}`)).toBeVisible();
	const payloadCard = page.getByText("更正载荷对比（字段差值，非余额影响）").locator("xpath=..");
	await expect(payloadCard).toContainText("数量");
	await expect(payloadCard).toContainText("100 → 100");
	// 改价格与总额（账本以显式总额优先，只改价格不改总额不改变金额口径）：
	// 预览行如实给出两行差值。
	await page.getByLabel("价格", { exact: true }).fill("12");
	await page.getByLabel("总额", { exact: true }).fill("1200");
	await expect(payloadCard).toContainText("价格");
	await expect(payloadCard).toContainText("10.00 → 12.00（+2.00）");
	await expect(payloadCard).toContainText("总额");
	await expect(payloadCard).toContainText("1,000.00 → 1,200.00（+200.00）");

	// 键盘提交更正：追加替换事件，原事件保留。
	const correctionPosted = page.waitForResponse(
		(response) =>
			response.request().method() === "POST" &&
			response.url() === `${apiOrigin}/api/v1/manual/accounts/${accountId}/corrections`,
	);
	await page.getByRole("button", { name: "追加更正事件" }).focus();
	await page.keyboard.press("Enter");
	expect((await correctionPosted).status()).toBe(201);

	// 现金反映更正值：100000 - 100×12 - 5 = 98,795。
	await expect(page.getByText("98,795.00").first()).toBeVisible();
	// 追溯链可见：原事件仍在流水且标注已更正；更正事件指向原事件。
	await expect(page.getByText(`更正自 ${buyEventId}`)).toBeVisible();
	await expect(page.getByText("已更正：按更正事件重建，原文保留可审计")).toBeVisible();

	// 解释条：目标、账本修订前进、资金构成桶变化与账面现金前后读数。
	const impact = page.getByRole("region", { name: "本次更正影响" });
	await expect(impact).toContainText(buyEventId);
	await expect(impact).toContainText("账本事件 2 → 3");
	await expect(impact).toContainText("交易净现金流（买入-卖出） -1,005.00 → -1,205.00（-200.00）");
	await expect(impact).toContainText("账面现金 98,995.00 → 98,795.00");
	// 分解卡片同步为更正后读数（服务端重建，非前端重算）。
	await expect(flowRow("交易净现金流（买入-卖出）")).toContainText("-1,205.00");

	// API 复核：原事件+更正事件共 3 条，链字段与现金同值。
	const afterCorrection = await readLedger();
	expect(afterCorrection.data.events).toHaveLength(3);
	const correctionEvent = afterCorrection.data.events.find((event) => event.event_type === "correction");
	expect(correctionEvent?.corrects_event_id).toBe(buyEventId);
	expect(Number(afterCorrection.data.snapshot.cash.available)).toBe(98_795);
	expect(Number(afterCorrection.data.cash_flow.trade_net_cash)).toBe(-1_205);

	const journeyAccessibility = await new AxeBuilder({ page }).analyze();
	expect(
		journeyAccessibility.violations.filter((violation) =>
			["critical", "serious"].includes(violation.impact ?? ""),
		),
	).toEqual([]);
	expect(errors).toEqual([]);
});

// 冲正旅程（票 773）：理由必填、原事件保留、分解桶反映移除、账本修订与哈希前进。
test("reversal journey: require a reason, remove the effect, advance the ledger revision", async ({
	page,
	request,
}) => {
	const errors = captureBrowserErrors(page);
	const fixture = await loadFixture(request);
	const asOf = fixture.as_of;

	await page.goto(`/portfolio/manual?as_of=${asOf}`, { waitUntil: "networkidle" });
	await page.getByLabel("账户名称").fill("冲正旅程验收");
	await page.getByLabel("期初现金").fill("100000");
	await page.getByRole("button", { name: "创建 MANUAL 账户并入账" }).click();
	await expect
		.poll(() => new URL(page.url()).searchParams.get("account_id"))
		.toMatch(/^manual-/u);
	const accountId = new URL(page.url()).searchParams.get("account_id") ?? "";
	const readLedger = async () => {
		const response = await request.get(
			`${apiOrigin}/api/v1/manual/accounts/${accountId}/ledger?as_of=${asOf}`,
			{ headers: contractHeaders },
		);
		expect(response.ok()).toBe(true);
		return (await response.json()) as LedgerPayload;
	};
	const cashCard = page.getByRole("region", { name: "资金构成与来源" });
	const flowRow = (label: string) => cashCard.getByText(label, { exact: true }).locator("xpath=..");

	// 记一笔入金 500（开盘前时点）：现金 100,500。
	await page.getByLabel("事件类型", { exact: true }).selectOption("deposit");
	await page.getByLabel("总额", { exact: true }).fill("500");
	await page.getByLabel("资金流时点").selectOption("start_of_day");
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	await expect(page.getByText("100,500.00").first()).toBeVisible();
	await expect(flowRow("外部资金流入（存入）")).toContainText("+500.00");
	const afterDeposit = await readLedger();
	expect(afterDeposit.data.events).toHaveLength(2);
	const depositEventId = afterDeposit.data.events.find((event) => event.event_type === "deposit")?.event_id ?? "";

	// 冲正：理由必填（空理由按钮禁用），确认追加。
	await page.getByRole("button", { name: `冲正 ${depositEventId}` }).click();
	await expect(page.getByRole("button", { name: "确认追加冲正" })).toBeDisabled();
	await page.getByLabel("冲正原因").fill("重复入账，冲正移除");
	const reversalPosted = page.waitForResponse(
		(response) =>
			response.request().method() === "POST" &&
			response.url() === `${apiOrigin}/api/v1/manual/accounts/${accountId}/reversals`,
	);
	await page.getByRole("button", { name: "确认追加冲正" }).click();
	expect((await reversalPosted).status()).toBe(201);

	// 解释条：目标、修订 2 → 3、外部流入桶移除、账面现金回落。
	const impact = page.getByRole("region", { name: "本次冲正影响" });
	await expect(impact).toContainText(depositEventId);
	await expect(impact).toContainText("账本事件 2 → 3");
	await expect(impact).toContainText("外部资金流入（存入） 500.00 → 0.00（-500.00）");
	await expect(impact).toContainText("账面现金 100,500.00 → 100,000.00");
	// 追溯链可见：冲正事件指向原事件；原事件标注已冲正。
	await expect(page.getByText(`冲正 ${depositEventId}`).first()).toBeVisible();
	await expect(page.getByText("已冲正：不再参与重建，原文保留可审计")).toBeVisible();
	// 分解桶反映移除（服务端重建）。
	await expect(flowRow("外部资金流入（存入）")).toContainText("0.00");

	// API 复核：账本哈希与修订前进，原事件保留，现金恢复。
	const afterReversal = await readLedger();
	expect(afterReversal.data.events).toHaveLength(3);
	const reversalEvent = afterReversal.data.events.find((event) => event.event_type === "reversal");
	expect(reversalEvent?.reverses_event_id).toBe(depositEventId);
	expect(afterReversal.data.events.some((event) => event.event_id === depositEventId)).toBe(true);
	expect(Number(afterReversal.data.cash_flow.external_inflows)).toBe(0);
	expect(Number(afterReversal.data.snapshot.cash.available)).toBe(100_000);
	expect(afterReversal.data.snapshot.event_count).toBe(3);
	expect(afterReversal.data.snapshot.ledger_hash).not.toBe(afterDeposit.data.snapshot.ledger_hash);

	const journeyAccessibility = await new AxeBuilder({ page }).analyze();
	expect(
		journeyAccessibility.violations.filter((violation) =>
			["critical", "serious"].includes(violation.impact ?? ""),
		),
	).toEqual([]);
	expect(errors).toEqual([]);
});

// 冲正重试旅程（票 773）：注入一次冲正 500 后，同一对话框重试必须携带同一幂等键，
// 服务端只追加一条冲正事件，无重复。
test("a lost reversal response retries the same idempotency key without duplicating the reversal", async ({
	page,
	request,
}) => {
	const errors = captureBrowserErrors(page);
	const fixture = await loadFixture(request);
	const asOf = fixture.as_of;

	await page.goto(`/portfolio/manual?as_of=${asOf}`, { waitUntil: "networkidle" });
	await page.getByLabel("账户名称").fill("冲正重试验收");
	await page.getByLabel("期初现金").fill("100000");
	await page.getByRole("button", { name: "创建 MANUAL 账户并入账" }).click();
	await expect
		.poll(() => new URL(page.url()).searchParams.get("account_id"))
		.toMatch(/^manual-/u);
	const accountId = new URL(page.url()).searchParams.get("account_id") ?? "";
	const readLedger = async () => {
		const response = await request.get(
			`${apiOrigin}/api/v1/manual/accounts/${accountId}/ledger?as_of=${asOf}`,
			{ headers: contractHeaders },
		);
		expect(response.ok()).toBe(true);
		return (await response.json()) as LedgerPayload;
	};

	// 记一笔独立费用 30 → 现金 99,970。
	await page.getByLabel("事件类型", { exact: true }).selectOption("fee");
	await page.getByLabel("总额", { exact: true }).fill("30");
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	await expect(page.getByText("99,970.00").first()).toBeVisible();
	const afterFee = await readLedger();
	const feeEventId = afterFee.data.events.find((event) => event.event_type === "fee")?.event_id ?? "";

	// 注入一次冲正 500：界面如实报错；同一对话框重试复用同一幂等键。
	const arm = await request.post(`${apiOrigin}/system-fixture/portfolio-manual/arm-reversal-failure`);
	expect(arm.ok()).toBe(true);
	const reversalKeys: string[] = [];
	page.on("request", (requestEvent) => {
		if (
			requestEvent.method() === "POST" &&
			requestEvent.url() === `${apiOrigin}/api/v1/manual/accounts/${accountId}/reversals`
		) {
			reversalKeys.push((requestEvent.postDataJSON() as { idempotency_key: string }).idempotency_key);
		}
	});
	await page.getByRole("button", { name: `冲正 ${feeEventId}` }).click();
	await page.getByLabel("冲正原因").fill("费用金额记错");
	await page.getByRole("button", { name: "确认追加冲正" }).click();
	await expect(page.getByRole("status").first()).toContainText("fixture injected reversal write failure");
	await page.getByRole("button", { name: "确认追加冲正" }).focus();
	await page.keyboard.press("Enter");
	await expect(page.getByRole("status").first()).toContainText("冲正事件已追加");
	expect(reversalKeys).toHaveLength(2);
	expect(reversalKeys[1]).toBe(reversalKeys[0]);

	// 服务端事实：只有一条冲正事件（同键），账本只前进一格，费用桶移除。
	const afterReversal = await readLedger();
	const reversals = afterReversal.data.events.filter((event) => event.event_type === "reversal");
	expect(reversals).toHaveLength(1);
	expect(reversals[0]?.idempotency_key).toBe(reversalKeys[0]);
	expect(afterReversal.data.events).toHaveLength(3);
	expect(Number(afterReversal.data.cash_flow.fees)).toBe(0);
	expect(Number(afterReversal.data.snapshot.cash.available)).toBe(100_000);

	// 唯一允许的控制台错误是注入的那一次 500（真实失败，非静默假成功）。
	const unexpected = errors.filter((line) => !line.includes("status of 500"));
	expect(unexpected).toEqual([]);
});

// 再冲正旅程（票 local-004）：已更正未冲正的原事件只开放再冲正入口；
// 确认条展示更正链与「本次影响」预览；确认后服务端 kill chain 整条废止更正。
test("re-reversal journey: reverse a corrected original and kill the correction chain", async ({
	page,
	request,
}) => {
	const errors = captureBrowserErrors(page);
	const fixture = await loadFixture(request);
	const asOf = fixture.as_of;

	await page.goto(`/portfolio/manual?as_of=${asOf}`, { waitUntil: "networkidle" });
	await page.getByLabel("账户名称").fill("再冲正旅程验收");
	await page.getByLabel("期初现金").fill("100000");
	await page.getByRole("button", { name: "创建 MANUAL 账户并入账" }).click();
	await expect
		.poll(() => new URL(page.url()).searchParams.get("account_id"))
		.toMatch(/^manual-/u);
	const accountId = new URL(page.url()).searchParams.get("account_id") ?? "";
	const readLedger = async () => {
		const response = await request.get(
			`${apiOrigin}/api/v1/manual/accounts/${accountId}/ledger?as_of=${asOf}`,
			{ headers: contractHeaders },
		);
		expect(response.ok()).toBe(true);
		return (await response.json()) as LedgerPayload;
	};
	const cashCard = page.getByRole("region", { name: "资金构成与来源" });
	const flowRow = (label: string) => cashCard.getByText(label, { exact: true }).locator("xpath=..");

	// 记一笔买入：100 股 @10，费用 5 → 现金 98,995，交易净现金流 -1,005。
	await page.getByLabel("Instrument ID", { exact: true }).fill("42");
	await page.getByLabel("数量", { exact: true }).fill("100");
	await page.getByLabel("价格", { exact: true }).fill("10");
	await page.getByLabel("费用", { exact: true }).fill("5");
	await page.getByRole("button", { name: "记入不可变流水" }).click();
	await expect(page.getByText("98,995.00").first()).toBeVisible();
	const afterBuy = await readLedger();
	const buyEventId = afterBuy.data.events.find((event) => event.event_type === "buy")?.event_id ?? "";

	// 更正该买入：价格 12、总额 1200 → 现金 98,795。
	await page.getByRole("button", { name: `更正 ${buyEventId}` }).click();
	await page.getByLabel("价格", { exact: true }).fill("12");
	await page.getByLabel("总额", { exact: true }).fill("1200");
	const correctionPosted = page.waitForResponse(
		(response) =>
			response.request().method() === "POST" &&
			response.url() === `${apiOrigin}/api/v1/manual/accounts/${accountId}/corrections`,
	);
	await page.getByRole("button", { name: "追加更正事件" }).focus();
	await page.keyboard.press("Enter");
	expect((await correctionPosted).status()).toBe(201);
	await expect(page.getByText("98,795.00").first()).toBeVisible();
	const afterCorrection = await readLedger();
	expect(afterCorrection.data.events).toHaveLength(3);
	const correctionEventId =
		afterCorrection.data.events.find((event) => event.event_type === "correction")?.event_id ?? "";

	// 已更正未冲正：仅再冲正入口，更正入口不再出现；状态标注如实提示。
	await expect(page.getByRole("button", { name: `冲正 ${buyEventId}` })).toBeVisible();
	await expect(page.getByRole("button", { name: `更正 ${buyEventId}` })).toHaveCount(0);
	await expect(page.getByText("已更正：按更正事件重建，原文保留可审计")).toBeVisible();
	await expect(page.getByText("可再冲正：冲正原事件将一并废止其更正，用于撤销错误更正")).toBeVisible();

	// 再冲正确认条守卫：更正链可视 +「本次影响」预览 + 理由必填。
	await page.getByRole("button", { name: `冲正 ${buyEventId}` }).click();
	const chainLine = page.getByText(/将一并废止的更正：/u);
	await expect(chainLine).toContainText(correctionEventId);
	await expect(
		page.getByText("本次影响：冲正将使原事件与其更正一并退出重建，原文保留可审计。"),
	).toBeVisible();
	await expect(page.getByRole("button", { name: "确认追加冲正" })).toBeDisabled();
	await page.getByLabel("冲正原因").fill("更正改错了，撤销整条更正链");
	const reversalPosted = page.waitForResponse(
		(response) =>
			response.request().method() === "POST" &&
			response.url() === `${apiOrigin}/api/v1/manual/accounts/${accountId}/reversals`,
	);
	await page.getByRole("button", { name: "确认追加冲正" }).click();
	expect((await reversalPosted).status()).toBe(201);

	// 解释条：更正链废止后的重建读数——交易净现金流与账面现金回到更正前口径。
	const impact = page.getByRole("region", { name: "本次冲正影响" });
	await expect(impact).toContainText(buyEventId);
	await expect(impact).toContainText("账本事件 3 → 4");
	await expect(impact).toContainText("交易净现金流（买入-卖出） -1,205.00 → 0.00（+1,205.00）");
	await expect(impact).toContainText("账面现金 98,795.00 → 100,000.00");
	// 原事件标注已冲正（整条链死亡），再冲正提示消失，无任何残留控制入口。
	await expect(page.getByText("已冲正：不再参与重建，原文保留可审计")).toBeVisible();
	await expect(page.getByText(/可再冲正/u)).toHaveCount(0);
	await expect(page.getByRole("button", { name: `冲正 ${buyEventId}` })).toHaveCount(0);
	await expect(page.getByRole("button", { name: `更正 ${buyEventId}` })).toHaveCount(0);
	await expect(flowRow("交易净现金流（买入-卖出）")).toContainText("0.00");

	// API 复核：4 条事件，冲正指向原买入；更正链整体退出重建，现金恢复 100,000。
	const afterReversal = await readLedger();
	expect(afterReversal.data.events).toHaveLength(4);
	const reversalEvent = afterReversal.data.events.find((event) => event.event_type === "reversal");
	expect(reversalEvent?.reverses_event_id).toBe(buyEventId);
	expect(Number(afterReversal.data.cash_flow.trade_net_cash)).toBe(0);
	expect(Number(afterReversal.data.snapshot.cash.available)).toBe(100_000);
	expect(afterReversal.data.snapshot.event_count).toBe(4);

	const journeyAccessibility = await new AxeBuilder({ page }).analyze();
	expect(
		journeyAccessibility.violations.filter((violation) =>
			["critical", "serious"].includes(violation.impact ?? ""),
		),
	).toEqual([]);
	expect(errors).toEqual([]);
});
