import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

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

interface LedgerPayload {
	data: {
		account: { account_id: string; name: string };
		events: Array<{ event_type: string; idempotency_key: string }>;
		snapshot: {
			cash: { available: string | number };
			positions: unknown[];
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
