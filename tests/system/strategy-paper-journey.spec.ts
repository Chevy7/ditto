import { expect, test } from "@playwright/test";

const apiOrigin = process.env["DITTO_SYSTEM_API_ORIGIN"];
if (!apiOrigin) throw new Error("DITTO_SYSTEM_API_ORIGIN is required");

type Fixture = {
	strategy_id: string;
	draft_version: number;
	published_version: number;
	account_id: string;
	intended_trade_date: string;
};

async function loadFixture(request: import("@playwright/test").APIRequestContext): Promise<Fixture> {
	const response = await request.get(`${apiOrigin}/system-fixture/strategy-paper`);
	expect(response.ok()).toBe(true);
	return (await response.json()) as Fixture;
}

test("published strategy version hands off into a bound running Paper session", async ({
	page,
	request,
}) => {
	const fixture = await loadFixture(request);
	await page.goto(`/portfolio/paper?as_of=${fixture.intended_trade_date}`, {
		waitUntil: "networkidle",
	});
	await page.getByRole("tab", { name: "策略交接会话" }).click();

	const strategySelect = page.getByLabel("交接策略");
	await expect(strategySelect).toBeVisible();
	await strategySelect.selectOption(fixture.strategy_id);
	const versionSelect = page.getByLabel("交接版本");
	// 未发布版本禁选并说明：draft 不能交接（业务选择阶段就拒绝）。
	const draftOption = versionSelect.locator(`option[value="${fixture.draft_version}"]`);
	// Playwright 的 enabled 判定不识别 option 的 disabled 语义，直接断言属性。
	await expect(draftOption).toHaveAttribute("disabled");
	await expect(draftOption).toContainText("未发布不可交接");
	await versionSelect.selectOption(String(fixture.published_version));
	await page.getByLabel("交接 Paper 账户").selectOption(fixture.account_id);
	await page.getByLabel("策略 Paper 授权人").fill("browser operator");
	await page.getByLabel("策略 Paper 授权理由").fill("hand off the published governance version");

	await page.getByRole("button", { name: "授权此版本进入 Paper" }).click();
	await expect(page.getByText(/已授权，授权工件 strategy:/)).toBeVisible();

	await page.getByRole("button", { name: "创建策略 Paper 会话" }).click();
	await expect(page.getByText("策略 Paper 会话已创建并启动")).toBeVisible();
	const sessionStrategyId = `strategy:${fixture.strategy_id}:v${fixture.published_version}`;
	// 会话身份同时出现在交接结果块与工作台策略指标，取首个即可。
	await expect(page.getByText(sessionStrategyId).first()).toBeVisible();

	await page.getByRole("button", { name: "进入 Paper 工作台" }).click();
	await expect(page.getByText("PAPER 模拟账户")).toBeVisible();
	await expect(page.getByText("RUNNING", { exact: true }).first()).toBeVisible();
	const workspace = new URL(page.url());
	const sessionId = workspace.searchParams.get("session_id");
	expect(workspace.searchParams.get("account_id")).toBe(fixture.account_id);
	expect(sessionId).toMatch(/^strategy-session-/);
	// 策略交接会话保留人工条件模拟语义：血统说明如实，不声称行情核验。
	await expect(page.getByText(/本会话由策略交接链创建并绑定已发布策略版本/u)).toBeVisible();
	await expect(page.getByText(/未经行情核验/u).first()).toBeVisible();

	// 正式 UI→真实 API→持久化→再次读取：经真实会话端点读回同一身份。
	const persisted = await request.get(`${apiOrigin}/api/v1/paper/sessions/${sessionId}`);
	expect(persisted.status()).toBe(200);
	const payload = (await persisted.json()) as {
		data: {
			session: {
				strategy_id: string;
				account_id: string;
				trade_date: string;
				status: string;
			};
		};
	};
	expect(payload.data.session).toMatchObject({
		strategy_id: sessionStrategyId,
		account_id: fixture.account_id,
		trade_date: fixture.intended_trade_date,
		status: "running",
	});
});

test("refusals stay structured and replays do not rebuild the session", async ({ request }) => {
	const fixture = await loadFixture(request);
	const base = `${apiOrigin}/api/v1/strategies/${fixture.strategy_id}/versions`;
	// 独立交易日避免与 UI 旅程占用同一 (版本, 账户, 交易日) 授权范围。
	const identity = {
		account_id: fixture.account_id,
		session_id: "strategy-session-api",
		intended_trade_date: "2026-09-03",
	};
	// 直接对未发布版本发起交接：422 结构化证据（不是普通回测/泛化失败）。
	const draftAuthorize = await request.post(
		`${base}/${fixture.draft_version}/paper-authorizations`,
		{
			headers: { "Idempotency-Key": "draft-authorize" },
			data: { ...identity, actor: "api operator", reason: "draft refusal evidence" },
		},
	);
	expect(draftAuthorize.status()).toBe(422);
	await expect(draftAuthorize.json()).resolves.toMatchObject({
		error_code: "STRATEGY_VERSION_NOT_PUBLISHED",
	});
	// 无授权工件的交接：409 族冲突。
	const unauthorized = await request.post(`${base}/${fixture.published_version}/paper-handoffs`, {
		headers: { "Idempotency-Key": "handoff-unauthorized" },
		data: { ...identity, authorization_id: "missing-authorization" },
	});
	expect(unauthorized.status()).toBe(409);
	await expect(unauthorized.json()).resolves.toMatchObject({
		error_code: "STRATEGY_PAPER_CONFLICT",
	});

	// 授权与交接各自幂等：同键重放既有回执，不重复创建会话。
	const authorized = await request.post(
		`${base}/${fixture.published_version}/paper-authorizations`,
		{
			headers: { "Idempotency-Key": "authorize-replay" },
			data: { ...identity, actor: "api operator", reason: "replay scope" },
		},
	);
	expect(authorized.status()).toBe(201);
	const authorizationId = ((await authorized.json()) as {
		data: { authorization_id: string };
	}).data.authorization_id;
	const replayedAuthorize = await request.post(
		`${base}/${fixture.published_version}/paper-authorizations`,
		{
			headers: { "Idempotency-Key": "authorize-replay" },
			data: { ...identity, actor: "api operator", reason: "replay scope" },
		},
	);
	expect(replayedAuthorize.status()).toBe(201);
	expect(await replayedAuthorize.json()).toEqual(await authorized.json());

	const handoff = async () =>
		request.post(`${base}/${fixture.published_version}/paper-handoffs`, {
			headers: { "Idempotency-Key": "handoff-replay" },
			data: { ...identity, authorization_id: authorizationId },
		});
	const first = await handoff();
	expect(first.status()).toBe(201);
	const firstPayload = (await first.json()) as {
		data: { status: string; session: { session_id: string; strategy_id: string } };
	};
	expect(firstPayload.data.session.strategy_id).toBe(
		`strategy:${fixture.strategy_id}:v${fixture.published_version}`,
	);
	const second = await handoff();
	expect(second.status()).toBe(201);
	const secondPayload = (await second.json()) as typeof firstPayload;
	expect(secondPayload.data.status).toBe("replayed");
	expect(secondPayload.data.session).toEqual(firstPayload.data.session);

	// 兄弟会话不能复用同一 (版本, 账户, 交易日) 授权范围。
	const sibling = await request.post(
		`${base}/${fixture.published_version}/paper-authorizations`,
		{
			headers: { "Idempotency-Key": "authorize-sibling" },
			data: {
				...identity,
				session_id: "strategy-session-sibling",
				actor: "api operator",
				reason: "sibling scope conflict",
			},
		},
	);
	expect(sibling.status()).toBe(409);
	await expect(sibling.json()).resolves.toMatchObject({
		error_code: "STRATEGY_PAPER_CONFLICT",
	});
});
