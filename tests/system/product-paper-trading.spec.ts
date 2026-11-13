import { expect, test, type APIResponse, type Page, type Response } from "@playwright/test";

function requiredEnvironment(name: string): string {
	const value = process.env[name]?.trim();
	if (!value) throw new Error(`${name} is required`);
	return value;
}

const apiOrigin = requiredEnvironment("DITTO_SYSTEM_API_ORIGIN");
const contractHeaders = { "X-Ditto-API-Contract-Version": "v1" } as const;

function captureBrowserErrors(page: Page): string[] {
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));
	page.on("console", (message) => {
		if (message.type() === "error") errors.push(message.text());
	});
	return errors;
}

async function jsonObject(response: APIResponse | Response): Promise<Record<string, unknown>> {
	const payload: unknown = await response.json();
	expect(typeof payload).toBe("object");
	expect(payload).not.toBeNull();
	return payload as Record<string, unknown>;
}

test.describe("real product flow: paper onboarding, order, and readback", () => {
	test("creates a paper workspace through the form, trades, and reads state back", async ({
		page,
		request,
	}) => {
		// Fixed identity + pinned as_of keeps every run deterministic and consistent
		// with the shared cohort fixtures; each run uses a fresh isolated state root.
		const accountId = "flow-paper-e2e";
		const sessionId = "flow-session-e2e";
		const errors = captureBrowserErrors(page);

		await page.goto("/portfolio/paper?as_of=2026-09-04", { waitUntil: "networkidle" });
		await expect(
			page.getByRole("heading", { name: "创建隔离的模拟账户" }),
		).toBeVisible();
		// The restart-resume catalog is part of onboarding (票 776). The empty
		// catalog wording is covered by component tests because the CI cohort
		// order creates a paper account in this shared state root beforehand.
		await expect(page.getByText("重启后找回已有会话")).toBeVisible();
		// The pinned as_of must drive both the onboarding form's 交易日 and the
		// order composer's trade date so the fill cannot hit a date mismatch.
		await expect(page.getByLabel("交易日")).toHaveValue("2026-09-04");

		await page.getByLabel("Paper 账户 ID").fill(accountId);
		await page.getByLabel("Paper 账户名称").fill("产品流验收账户");
		await page.getByLabel("Paper 会话 ID").fill(sessionId);
		await page.getByLabel("策略 ID").fill("flow-strategy");
		await page.getByLabel("期初现金").fill("100000");

		const sessionCreated = page.waitForResponse(
			(response) =>
				response.request().method() === "POST" &&
				response.url() === `${apiOrigin}/api/v1/paper/sessions`,
		);
		await page
			.getByRole("button", { name: "创建 PAPER 账户并启动会话" })
			.click();
		expect((await sessionCreated).status()).toBe(201);
		// The onboarding view hands off to the live workspace immediately.
		await expect(page.getByText("PAPER 模拟账户")).toBeVisible();
		await expect(page.getByText("RUNNING", { exact: true }).first()).toBeVisible();

		const workspace = new URL(page.url());
		expect(workspace.searchParams.get("account_id")).toBe(accountId);
		expect(workspace.searchParams.get("session_id")).toBe(sessionId);

		// The manual-condition simulation mode must be the visible operating
		// contract (composer and execution area), and no market-verification
		// claim may appear anywhere in the workspace.
		await expect(page.getByText("人工条件模拟", { exact: true })).toHaveCount(2);
		await expect(
			page.getByText(/全部由人工给定，作为撮合的确定输入/u).first(),
		).toBeVisible();
		await expect(page.getByText(/未经行情核验/u).first()).toBeVisible();
		expect(await page.getByText(/行情认证|已认证/u).count()).toBe(0);

		// Stage not-executed: a close at or above the up limit defers the buy
		// (limit_up_no_buy). The triage panel must name the cause and the next
		// step from the server read, with no fill and no ledger event (票 776).
		await page.getByLabel("Paper 收盘价").fill("11.00");
		await page.getByRole("button", { name: "提交模拟订单" }).click();
		await expect(page.getByText("订单未成交：limit_up_no_buy")).toBeVisible();
		await expect(
			page.getByText(/未执行 1 · 回执丢失 0 · 已入账 0 · 服务端拒绝 0 · 日终对账：尚未执行/u),
		).toBeVisible();
		await expect(page.getByText("原因：limit_up_no_buy")).toBeVisible();
		await expect(
			page.getByText(/撮合条件未满足而推迟，未生成成交与账本事件；以相同或修正后的条件再次提交是一笔新订单（可能真实成交），仅响应丢失后的重试按幂等键重放不重复写入。/u),
		).toBeVisible();

		// Stage one lost response: the server persists the first submission,
		// but the browser never sees the receipt, exactly like a dropped
		// connection after commit.
		await page.getByLabel("Paper 收盘价").fill("10.00");
		const submittedOrders: Record<string, unknown>[] = [];
		let dropNextOrderResponse = true;
		await page.route(
			`**/api/v1/paper/sessions/${sessionId}/orders`,
			async (route) => {
				const request = route.request();
				if (request.method() !== "POST") {
					await route.continue();
					return;
				}
				const response = await route.fetch();
				submittedOrders.push(request.postDataJSON() as Record<string, unknown>);
				if (dropNextOrderResponse) {
					dropNextOrderResponse = false;
					await route.abort("connectionreset");
					return;
				}
				await route.fulfill({ response });
			},
		);

		await page.getByRole("button", { name: "提交模拟订单" }).click();
		await expect.poll(() => submittedOrders.length).toBe(1);
		// The dropped receipt must not be reported as a persisted fill.
		await expect(page.getByText(/模拟成交已持久化/u)).toHaveCount(0);

		// Retrying the unchanged draft reuses the same order id and
		// idempotency key, so the server replays the existing receipt instead
		// of writing a second execution.
		const retryPosted = page.waitForResponse(
			(response) =>
				response.request().method() === "POST" &&
				response.url() ===
					`${apiOrigin}/api/v1/paper/sessions/${sessionId}/orders`,
		);
		await page.getByRole("button", { name: "提交模拟订单" }).click();
		const retryResponse = await retryPosted;
		expect(retryResponse.status()).toBe(201);
		const receipt = await jsonObject(retryResponse);
		const receiptData = receipt["data"] as Record<string, unknown>;
		expect(receiptData).toMatchObject({
			order_status: "filled",
			ledger_event_id: expect.any(String),
			status: "replayed",
		});
		const orderId = receiptData["order_id"] as string;
		const ledgerEventId = receiptData["ledger_event_id"] as string;
		expect(submittedOrders).toHaveLength(2);
		expect(submittedOrders[1]?.["order_id"]).toBe(orderId);
		expect(submittedOrders[1]?.["idempotency_key"]).toBe(
			submittedOrders[0]?.["idempotency_key"],
		);
		await expect(
			page.getByText(/模拟订单已重放（未重复写入）/u).first(),
		).toBeVisible();
		// Two executions are persisted now (one deferred attempt + the replayed
		// fill), of which exactly one filled.
		await expect(page.getByText("2 / 1", { exact: true }).first()).toBeVisible();
		// The selected execution's lineage view names the operator-snapshot source.
		await expect(
			page.getByText(/快照与规则为人工给定（operator-snapshot/u).first(),
		).toBeVisible();
		// Triage reads the same server state: one ledgered fill, one deferred
		// attempt, no missing receipts, no refusals (票 776).
		await expect(
			page.getByText(/未执行 1 · 回执丢失 0 · 已入账 1 · 服务端拒绝 0 · 日终对账：尚未执行/u),
		).toBeVisible();

		// Stage end-of-day reconciliation: the explicit button must reach the
		// balanced verdict, and the triage panel echoes the one-to-one
		// correspondence with the exact counts (票 776).
		await page.getByRole("button", { name: "日终对账" }).click();
		await expect(page.getByText("日终对账通过：1/1 笔成交已入账")).toBeVisible();
		await expect(
			page.getByText(/日终对账平衡：1\/1 笔成交已入账，账本与执行一一对应。/u),
		).toBeVisible();
		await expect(
			page.getByText(/未执行 1 · 回执丢失 0 · 已入账 1 · 服务端拒绝 0 · 日终对账：平衡/u),
		).toBeVisible();

		await page.reload({ waitUntil: "networkidle" });
		await expect(page.getByText("PAPER 模拟账户")).toBeVisible();
		await expect(page.getByText("RUNNING", { exact: true }).first()).toBeVisible();
		await expect(page.getByText("2 / 1", { exact: true }).first()).toBeVisible();
		await expect(page.getByText(orderId, { exact: true }).first()).toBeVisible();
		// The manual-condition labels survive the reload with the read-back state.
		await expect(page.getByText("人工条件模拟", { exact: true })).toHaveCount(2);
		await expect(page.getByText(/未经行情核验/u).first()).toBeVisible();
		expect(await page.getByText(/行情认证|已认证/u).count()).toBe(0);
		// The triage verdicts survive the reload too: read from the server,
		// not from in-memory page state (票 776).
		await expect(
			page.getByText(/未执行 1 · 回执丢失 0 · 已入账 1 · 服务端拒绝 0 · 日终对账：平衡/u),
		).toBeVisible();

		// Stage restart resume: drop the URL identity and return to the
		// onboarding; the account and session catalogs must bring the exact
		// workspace back without hand-typed internal ids (票 776).
		await page.goto("/portfolio/paper?as_of=2026-09-04", { waitUntil: "networkidle" });
		await expect(
			page.getByRole("heading", { name: "创建隔离的模拟账户" }),
		).toBeVisible();
		await expect(page.getByText("重启后找回已有会话")).toBeVisible();
		const resumeButton = page.getByRole("button", { name: `查看会话 ${accountId}` });
		await expect(resumeButton).toBeVisible();
		await resumeButton.click();
		const enterButton = page.getByRole("button", { name: `进入 ${sessionId}` });
		await expect(enterButton).toBeVisible();
		await expect(page.getByText(/2026-09-04 · 运行中 · flow-strategy/u)).toBeVisible();
		await enterButton.click();

		await expect(page.getByText("PAPER 模拟账户")).toBeVisible();
		await expect(page.getByText("RUNNING", { exact: true }).first()).toBeVisible();
		const resumed = new URL(page.url());
		expect(resumed.searchParams.get("account_id")).toBe(accountId);
		expect(resumed.searchParams.get("session_id")).toBe(sessionId);
		// The resumed workspace reads the durable state back: the ledgered fill
		// and its ledger event are exactly one-to-one after the restart.
		await expect(page.getByText(orderId, { exact: true }).first()).toBeVisible();
		await expect(
			page.getByText(/未执行 1 · 回执丢失 0 · 已入账 1 · 服务端拒绝 0 · 日终对账：平衡/u),
		).toBeVisible();

		const persisted = await request.get(
			`${apiOrigin}/api/v1/paper/sessions/${sessionId}`,
			{ headers: contractHeaders },
		);
		expect(persisted.status()).toBe(200);
		const persistedPayload = await jsonObject(persisted);
		const sessionData = persistedPayload["data"] as Record<string, unknown>;
		expect(sessionData).toMatchObject({
			session: { status: "running" },
			executions: expect.arrayContaining([
				expect.objectContaining({
					order_id: orderId,
					order_status: "filled",
					ledger_event_id: expect.any(String),
				}),
				expect.objectContaining({
					reality_status: "deferred",
					reason: "limit_up_no_buy",
					ledger_event_id: null,
				}),
			]),
		});
		// The dropped-response retry must not have written a second execution.
		expect(sessionData["executions"]).toHaveLength(2);
		const tradeDate = (sessionData["session"] as Record<string, unknown>)["trade_date"] as string;

		const ledger = await request.get(
			`${apiOrigin}/api/v1/paper/accounts/${accountId}/ledger?as_of=${tradeDate}`,
			{ headers: contractHeaders },
		);
		expect(ledger.status()).toBe(200);
		const ledgerPayload = (await ledger.json()) as {
			data: { account: { account_id: string }; events: { event_id: string }[] };
		};
		expect(ledgerPayload.data.account).toMatchObject({ account_id: accountId });
		// Exactly one ledger event backs the replayed fill: no duplicate write.
		expect(
			ledgerPayload.data.events.filter((event) => event.event_id === ledgerEventId),
		).toHaveLength(1);

		// Exactly one connection reset is tolerated — the staged one — and any
		// other page or console error fails the journey, so a regression that
		// resets secondary connections cannot hide behind the staged fault.
		const resetErrors = errors.filter((message) => message.includes("net::ERR_CONNECTION_RESET"));
		expect(resetErrors).toHaveLength(1);
		expect(errors.filter((message) => !message.includes("net::ERR_CONNECTION_RESET"))).toEqual(
			[],
		);
	});
});
