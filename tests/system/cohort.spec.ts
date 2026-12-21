import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { type APIResponse, expect, type Page, test } from "@playwright/test";
import { expectNoSeriousA11yBothThemes } from "./axe-helper";
import {
	expectEmptyMarketResponse,
	isEmptyMarketDiagnostic,
} from "./empty-market";
import { captureBrowserErrors as baseCaptureBrowserErrors, requiredEnvironment } from "./test-helpers";

const apiOrigin = requiredEnvironment("DITTO_SYSTEM_API_ORIGIN");
const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");
const productVersion = requiredEnvironment("DITTO_PRODUCT_VERSION");
const gitSha = requiredEnvironment("DITTO_GIT_SHA");
const contractSha256 = createHash("sha256")
	.update(readFileSync("contracts/openapi/v1.json"))
	.digest("hex");
const contractHeaders = { "X-Ditto-API-Contract-Version": "v1" } as const;

async function expectJson(
	response: APIResponse,
	status: number,
): Promise<Record<string, unknown>> {
	expect(response.status()).toBe(status);
	expect(response.headers()["content-type"]).toContain("application/json");
	expect(response.headers()["x-request-id"]).toMatch(/^[0-9a-f-]{36}$/u);
	expect(response.headers()["x-trace-id"]).toMatch(/^[0-9a-f-]{36}$/u);
	const payload: unknown = await response.json();
	expect(payload).not.toBeNull();
	expect(typeof payload).toBe("object");
	return payload as Record<string, unknown>;
}

function objectField(
	source: Record<string, unknown>,
	name: string,
): Record<string, unknown> {
	const value = source[name];
	expect(value, `${name} must be an object`).not.toBeNull();
	expect(typeof value, `${name} must be an object`).toBe("object");
	expect(Array.isArray(value), `${name} must not be an array`).toBe(false);
	return value as Record<string, unknown>;
}

function stringField(source: Record<string, unknown>, name: string): string {
	const value = source[name];
	expect(typeof value, `${name} must be a string`).toBe("string");
	return value as string;
}

function arrayField(source: Record<string, unknown>, name: string): unknown[] {
	const value = source[name];
	expect(Array.isArray(value), `${name} must be an array`).toBe(true);
	return value as unknown[];
}

function captureBrowserErrors(page: Page): string[] {
	return baseCaptureBrowserErrors(page, isEmptyMarketDiagnostic);
}

const expectNoSeriousAccessibilityViolations = expectNoSeriousA11yBothThemes;
const LEDGER_CHECK_AS_OF = "2099-12-31";

test.describe
	.serial("one production cohort over real HTTP", () => {
		test("binds the production Web build to the exact API and OpenAPI snapshot", async ({
			page,
			request,
		}) => {
			const browserErrors = captureBrowserErrors(page);
			const health = await expectJson(
				await request.get(`${apiOrigin}/healthz`),
				200,
			);
			expect(health).toMatchObject({ status: "ok", service: "ditto-api" });
			const ready = await expectJson(
				await request.get(`${apiOrigin}/readyz`),
				200,
			);
			expect(ready).toMatchObject({ status: "ready", service: "ditto-api" });

			const status = await expectJson(
				await request.get(`${apiOrigin}/api/v1/system/status`),
				200,
			);
			expect(status).toMatchObject({
				status: "running",
				product_version: productVersion,
				git_sha: gitSha,
				api_contract_version: "v1",
				api_contract_sha256: contractSha256,
			});

			await page.goto("/");
			await expect(page.locator("#root")).not.toBeEmpty();
			await expect(page.getByTestId("today-canvas")).toBeVisible();
			await expect(page.getByRole("heading", { name: "今日驾驶舱" })).toBeVisible();
			await expectNoSeriousAccessibilityViolations(page);
			expect(browserErrors).toEqual([]);
		});

		test("Today and Markets fail closed when completed market snapshots are absent", async ({
			page,
		}) => {
			const browserErrors = captureBrowserErrors(page);
			const contextResponse = page.waitForResponse((response) =>
				response.url().includes("/api/v1/markets/context?"),
			);
			await page.goto("/markets/");
			await expectEmptyMarketResponse(await contextResponse);
			await expect(page.getByText("市场覆盖")).toBeVisible();
			await expect(page.getByRole("alert")).toContainText(
				"没有回退到 latest 数据",
			);
			await expectNoSeriousAccessibilityViolations(page);
			expect(browserErrors).toEqual([]);
		});

		test("keeps local context blocking separate from API outage and recovers through the UI", async ({ page, context }) => {
			const pageErrors: string[] = [];
			page.on("pageerror", (error) => pageErrors.push(error.message));
			await page.goto("/markets/", { waitUntil: "networkidle" });
			const status = page.getByRole("status", { name: "系统状态" });
			await expect(status).toContainText("API 最近检查通过");
			await expect(page.locator('[data-info-unit="market-context-error"]')).toContainText("市场上下文加载失败");
			await expect(status).not.toContainText(/LIVE|12ms|⌘K/);
			// Batch 1A-2: fake disabled buttons & unavailable overlays are retired;
			// Cmd+K command palette and ? cheatsheet are live executable shell capabilities.
			await expect(page.getByRole("button", { name: "固定视角", exact: true })).toHaveCount(0);
			await expect(page.getByRole("button", { name: "通知", exact: true })).toHaveCount(0);
			await expect(page.getByRole("button", { name: "帮助", exact: true })).toHaveCount(0);
			const commandBtn = page.getByRole("button", { name: "打开全局命令" });
			await expect(commandBtn).toBeVisible();
			await commandBtn.click();
			await expect(page.getByTestId("command-palette-dialog")).toBeVisible();
			await page.keyboard.press("Escape");
			await expect(page.getByTestId("command-palette-dialog")).toHaveCount(0);
			await expect(commandBtn).toBeFocused();
			await context.setOffline(true);
			const check = page.getByRole("button", { name: "检查 API 连接" });
			await check.focus();
			await page.keyboard.press("Enter");
			await expect(status).toContainText("API 连接失败");
			await expect(status).not.toContainText("最近检查通过");
			await context.setOffline(false);
			await expect(status).toContainText("API 最近检查通过");
			await expect(page.locator('[data-info-unit="market-context-error"]')).toContainText("市场上下文加载失败");
			expect(pageErrors).toEqual([]);
		});

		test("Today v2 fails closed on empty lake, blocks dev /showcase, and resolves /research & /portfolio redirects", async ({ page }) => {
			const browserErrors = captureBrowserErrors(page);
			await page.goto("/", { waitUntil: "networkidle" });
			await expect(page.getByTestId("today-canvas")).toBeVisible();
			await expect(page.getByTestId("today-data-unavailable")).toBeVisible();
			await expect(page.getByTestId("today-macro-pulse-strip")).toHaveAttribute("href", "/markets?view=macro");

			// Dev-only /showcase isolation on production build
			await page.goto(`${webOrigin}/showcase`);
			await expect(page.getByText("Not Found")).toBeVisible();
			await expect(page.getByText("Phase 1 共享组件展示")).toHaveCount(0);

			// /research/ redirects to /research/factors and answers live control-plane queries
			const researchStatuses = new Map<string, number>();
			page.on("response", (response) => {
				for (const path of [
					"/api/v1/research/factors/schema-dictionary",
					"/api/v1/research/factors/presets",
				] as const) {
					if (response.url() === `${apiOrigin}${path}`) {
						researchStatuses.set(path, response.status());
					}
				}
			});
			await page.goto("/research/", { waitUntil: "networkidle" });
			await expect(page).toHaveURL(/\/research\/factors/u);
			await expect(page.getByTestId("factor-lab-page")).toBeVisible();
			expect(researchStatuses.get("/api/v1/research/factors/schema-dictionary")).toBe(200);
			expect(researchStatuses.get("/api/v1/research/factors/presets")).toBe(200);

			// /portfolio/ redirects to unified /portfolio/accounts
			await page.goto("/portfolio/", { waitUntil: "networkidle" });
			await expect(page).toHaveURL(/\/portfolio\/accounts/u);
			await expect(page.getByTestId("unified-accounts-page")).toBeVisible();

			// /portfolio/risk renders Portfolio Risk v2 cleanly even with empty accounts
			await page.goto("/portfolio/risk", { waitUntil: "networkidle" });
			await expect(page.getByTestId("portfolio-risk-v2-page")).toBeVisible();
			await expectNoSeriousAccessibilityViolations(page);
			expect(browserErrors).toEqual([]);
		});

		for (const route of [
			"/portfolio/accounts?tab=manual",
			"/research/factors",
			"/research/backtests",
		]) {
			test(`has no serious Dark+Light accessibility violations on ${route}`, async ({
				page,
			}) => {
				const browserErrors = captureBrowserErrors(page);
				await page.goto(route, { waitUntil: "networkidle" });
				await expect(page.locator("#root")).not.toBeEmpty();
				await expectNoSeriousAccessibilityViolations(page);
				expect(browserErrors).toEqual([]);
			});
		}

		test("enforces exact CORS, contract-version, and structured error boundaries", async ({
			request,
		}) => {
			const allowed = await request.get(`${apiOrigin}/api/v1/system/status`, {
				headers: { Origin: webOrigin, ...contractHeaders },
			});
			await expectJson(allowed, 200);
			expect(allowed.headers()["access-control-allow-origin"]).toBe(webOrigin);

			const denied = await request.fetch(`${apiOrigin}/api/v1/system/status`, {
				method: "OPTIONS",
				headers: {
					Origin: "https://public.example.invalid",
					"Access-Control-Request-Method": "GET",
				},
			});
			expect(denied.status()).toBe(400);
			expect(denied.headers()["access-control-allow-origin"]).toBeUndefined();

			const incompatible = await expectJson(
				await request.get(`${apiOrigin}/api/v1/system/status`, {
					headers: { "X-Ditto-API-Contract-Version": "v2" },
				}),
				422,
			);
			expect(incompatible).toMatchObject({
				detail: "Invalid request parameters",
				error: "VALIDATION_ERROR",
				status_code: 422,
				success: false,
			});

			const missing = await expectJson(
				await request.get(`${apiOrigin}/api/v1/portfolio/paper/sessions/missing`, {
					headers: contractHeaders,
				}),
				404,
			);
			expect(missing).toMatchObject({
				success: false,
				status_code: 404,
				error_code: "NOT_FOUND",
			});
		});

		test("creates, corrects, reverses, and rebuilds an isolated manual ledger", async ({
			page,
			request,
		}) => {
			const created = await expectJson(
				await request.post(`${apiOrigin}/api/v1/portfolio/accounts`, {
					headers: contractHeaders,
					data: {
						account_id: "system-manual",
						name: "System Manual",
						opened_at: "2026-09-04T00:00:00Z",
						currency: "CNY",
					},
				}),
				201,
			);
			expect(objectField(created, "data")).toMatchObject({
				status: "created",
				account: { account_id: "system-manual", kind: "manual" },
				event: null,
			});

			const openingBody = {
				event_type: "opening_cash",
				trade_date: "2026-09-04",
				settlement_date: "2026-09-04",
				actor: "system-e2e",
				gross_amount: "100000",
			};
			const opening = await expectJson(
				await request.post(
					`${apiOrigin}/api/v1/portfolio/accounts/system-manual/events`,
					{
						headers: { ...contractHeaders, "Idempotency-Key": "system-manual-opening" },
						data: openingBody,
					},
				),
				201,
			);
			expect(objectField(opening, "data")).toMatchObject({ status: "created" });
			const openingEventId = stringField(
				objectField(objectField(opening, "data"), "event"),
				"event_id",
			);

			const buyBody = {
				event_type: "buy",
				trade_date: "2026-09-04",
				settlement_date: "2026-09-07",
				actor: "system-e2e",
				instrument_id: 600519,
				quantity: "100",
				price: "100",
				fees: "5",
			};
			const buy = await expectJson(
				await request.post(
					`${apiOrigin}/api/v1/portfolio/accounts/system-manual/events`,
					{
						headers: { ...contractHeaders, "Idempotency-Key": "system-manual-buy" },
						data: buyBody,
					},
				),
				201,
			);
			const buyEventId = stringField(
				objectField(objectField(buy, "data"), "event"),
				"event_id",
			);

			const browserErrors = captureBrowserErrors(page);
			await page.goto(
				"/portfolio/accounts?tab=manual&account_id=system-manual",
				{
					waitUntil: "networkidle",
				},
			);
			await expect(page.getByText("MANUAL 手工实际账户")).toBeVisible();
			await expect(
				page.getByText("system-manual", { exact: true }),
			).toBeVisible();
			await expect(
				page.getByText("System Manual", { exact: true }),
			).toBeVisible();
			// No certified price was seeded, so the ledger is durable but its
			// valuation correctly remains fail-closed instead of fabricating a mark.
			await expect(page.getByText("需要核对", { exact: true })).toBeVisible();

			// Correction and reversal are both driven through production React.
			// Their HTTP receipts plus refreshed ledger rows prove typed transport,
			// real handlers, append-only SQLite persistence, and query invalidation.
			await page
				.getByRole("button", { name: `更正 ${openingEventId}` })
				.click();
			await expect(
				page.getByText(`更正 ${openingEventId}`, { exact: true }),
			).toBeVisible();
			await page.getByLabel("总额").fill("120000");
			await page.getByLabel("备注").fill("system browser correction");
			const browserCorrection = page.waitForResponse(
				(response) =>
					response.request().method() === "POST" &&
					response.url() ===
						`${apiOrigin}/api/v1/portfolio/accounts/system-manual/corrections`,
			);
			await page.getByRole("button", { name: "追加更正事件" }).click();
			const correctionResponse = await browserCorrection;
			expect(correctionResponse.status()).toBe(201);
			const correctionPayload = (await correctionResponse.json()) as Record<
				string,
				unknown
			>;
			expect(
				objectField(objectField(correctionPayload, "data"), "event"),
			).toMatchObject({
				corrects_event_id: openingEventId,
				note: "system browser correction",
			});
			await expect(
				page.getByText("更正事件已追加；原记录保持不变"),
			).toBeVisible();
			await expect(
				page
					.locator("article")
					.getByText("system browser correction", { exact: true }),
			).toBeVisible();

			await page.getByRole("button", { name: `冲正 ${buyEventId}` }).click();
			await page.getByLabel("冲正原因").fill("system browser reversal");
			const browserReversal = page.waitForResponse(
				(response) =>
					response.request().method() === "POST" &&
					response.url() ===
						`${apiOrigin}/api/v1/portfolio/accounts/system-manual/reversals`,
			);
			await page.getByRole("button", { name: "确认追加冲正" }).click();
			const reversalResponse = await browserReversal;
			expect(reversalResponse.status()).toBe(201);
			const reversalPayload = (await reversalResponse.json()) as Record<
				string,
				unknown
			>;
			expect(
				objectField(objectField(reversalPayload, "data"), "event"),
			).toMatchObject({
				reverses_event_id: buyEventId,
				note: "system browser reversal",
			});
			await expect(
				page.getByText("冲正事件已追加；原记录仍可审计"),
			).toBeVisible();
			await expect(
				page
					.locator("article")
					.getByText("system browser reversal", { exact: true }),
			).toBeVisible();

			const ledger = await expectJson(
				await request.get(
					`${apiOrigin}/api/v1/portfolio/accounts/system-manual/ledger?as_of_date=${LEDGER_CHECK_AS_OF}`,
					{ headers: contractHeaders },
				),
				200,
			);
			const ledgerData = objectField(ledger, "data");
			expect(arrayField(ledgerData, "events")).toHaveLength(4);
			const cash = objectField(objectField(ledgerData, "snapshot"), "cash");
			expect(Number(cash["available"])).toBe(120_000);

			await page.reload({ waitUntil: "networkidle" });
			await expect(
				page.getByText("system browser correction", { exact: true }),
			).toBeVisible();
			await expect(
				page.getByText("system browser reversal", { exact: true }),
			).toBeVisible();
			expect(browserErrors).toEqual([]);
		});

		test("executes, replays, reconciles, pauses, and recovers a paper session", async ({
			page,
			request,
		}) => {
			const account = await expectJson(
				await request.post(`${apiOrigin}/api/v1/portfolio/paper/accounts`, {
					headers: { ...contractHeaders, "Idempotency-Key": "system-paper-create" },
					data: {
						account_id: "system-paper",
						name: "System Paper",
						opened_at: "2026-09-04T00:00:00Z",
						trade_date: "2026-09-04",
						initial_cash: "100000",
					},
				}),
				201,
			);
			expect(objectField(account, "data")).toMatchObject({
				account_id: "system-paper",
				account_kind: "paper",
				status: "created",
			});

			const session = await expectJson(
				await request.post(`${apiOrigin}/api/v1/portfolio/paper/sessions`, {
					headers: { ...contractHeaders, "Idempotency-Key": "system-paper-session-create" },
					data: {
						session_id: "system-paper-session",
						account_id: "system-paper",
						strategy_id: "system-strategy",
						trade_date: "2026-09-04",
						start_immediately: true,
					},
				}),
				201,
			);
			expect(objectField(session, "data")).toMatchObject({
				action: "start",
				session: { session_id: "system-paper-session", status: "running" },
			});

			const browserErrors = captureBrowserErrors(page);
			await page.goto(
				"/portfolio/accounts?tab=paper&account_id=system-paper&session_id=system-paper-session",
				{ waitUntil: "networkidle" },
			);
			await expect(page.getByText("PAPER 模拟账户", { exact: true })).toBeVisible();
			const browserOrder = page.waitForResponse(
				(response) =>
					response.request().method() === "POST" &&
					response.url() ===
						`${apiOrigin}/api/v1/portfolio/paper/sessions/system-paper-session/orders`,
			);
			await page.getByRole("button", { name: "提交模拟订单" }).click();
			const orderResponse = await browserOrder;
			expect(orderResponse.status()).toBe(201);
			const orderPayload = (await orderResponse.json()) as Record<
				string,
				unknown
			>;
			const orderReceipt = objectField(orderPayload, "data");
			const orderId = stringField(orderReceipt, "order_id");
			expect(orderReceipt).toMatchObject({
				status: "created",
				order_status: "filled",
				ledger_event_id: expect.any(String),
			});
			await expect(page.getByText(/模拟成交已持久化/u)).toBeVisible();

			const browserReconcile = page.waitForResponse(
				(response) =>
					response.request().method() === "POST" &&
					response.url() ===
						`${apiOrigin}/api/v1/portfolio/paper/sessions/system-paper-session/reconcile`,
			);
			await page.getByRole("button", { name: "日终对账" }).click();
			const reconciliationResponse = await browserReconcile;
			expect(reconciliationResponse.status()).toBe(200);
			const reconciliationPayload =
				(await reconciliationResponse.json()) as Record<string, unknown>;
			expect(objectField(reconciliationPayload, "data")).toMatchObject({
				balanced: true,
				fill_count: 1,
				ledger_fill_count: 1,
			});
			await expect(
				page.getByText("日终对账通过：1/1 笔成交已入账"),
			).toBeVisible();
			await expect(page.getByText("日终已平衡", { exact: true })).toBeVisible();

			const browserRecover = page.waitForResponse(
				(response) =>
					response.request().method() === "POST" &&
					response.url() ===
						`${apiOrigin}/api/v1/portfolio/paper/sessions/system-paper-session/recover`,
			);
			await page.getByRole("button", { name: "恢复账本缺口" }).click();
			const recoveredResponse = await browserRecover;
			expect(recoveredResponse.status()).toBe(200);
			const recoveredPayload = (await recoveredResponse.json()) as Record<
				string,
				unknown
			>;
			expect(objectField(recoveredPayload, "data")).toMatchObject({
				recovered_execution_count: expect.any(Number),
			});
			await expect(
				page.getByText(/恢复检查完成：\d+ 条执行记录已核验/u),
			).toBeVisible();

			const browserPause = page.waitForResponse(
				(response) =>
					response.request().method() === "POST" &&
					response.url() ===
						`${apiOrigin}/api/v1/portfolio/paper/sessions/system-paper-session/pause`,
			);
			await page.getByRole("button", { name: "暂停会话" }).click();
			const pausedResponse = await browserPause;
			expect(pausedResponse.status()).toBe(200);
			const pausedPayload = (await pausedResponse.json()) as Record<
				string,
				unknown
			>;
			expect(objectField(pausedPayload, "data")).toMatchObject({
				session: { status: "paused", revision: 2 },
			});
			await expect(page.getByText("PAUSED", { exact: true })).toBeVisible();

			const persistedSession = await expectJson(
				await request.get(
					`${apiOrigin}/api/v1/portfolio/paper/sessions/system-paper-session`,
					{
						headers: contractHeaders,
					},
				),
				200,
			);
			expect(objectField(persistedSession, "data")).toMatchObject({
				session: { status: "paused", revision: 2 },
				latest_reconciliation: {
					balanced: true,
					fill_count: 1,
					ledger_fill_count: 1,
				},
			});

			await page.goto(
				"/portfolio/accounts?tab=paper&account_id=system-paper&session_id=system-paper-session",
				{ waitUntil: "networkidle" },
			);
			await expect(page.getByText("PAPER 模拟账户", { exact: true })).toBeVisible();
			await expect(
				page.getByText("system-paper", { exact: true }),
			).toBeVisible();
			await expect(page.getByText("PAUSED", { exact: true })).toBeVisible();
			await expect(page.getByText("日终已平衡", { exact: true })).toBeVisible();
			await expect(page.getByText(orderId, { exact: true })).toBeVisible();
			expect(browserErrors).toEqual([]);
		});

		test("exposes empty research control-plane truth without fabricated live results", async ({
			request,
		}) => {
			for (const path of [
				"/api/v1/research/judgments",
				"/api/v1/backtests/runs",
			] as const) {
				const payload = await expectJson(
					await request.get(`${apiOrigin}${path}`, {
						headers: contractHeaders,
					}),
					200,
				);
				expect(arrayField(payload, "data")).toEqual([]);
			}
		});

		test("persists Stage N3 SQLite Watchlist (import-legacy), personal Calendar event, Observation, Study Draft, Private Note & Blind Replay before restart", async ({
			page,
			request,
		}) => {
			const browserErrors = captureBrowserErrors(page);

			// 1. SQLite Watchlist import-legacy from localStorage
			await page.addInitScript(() => {
				if (!window.sessionStorage.getItem("__n3_legacy_seeded")) {
					window.sessionStorage.setItem("__n3_legacy_seeded", "1");
					window.localStorage.setItem("ditto.market-watchlist.v1", JSON.stringify([600519]));
				}
			});
			await page.goto("/markets/watchlist", { waitUntil: "networkidle" });
			await expect
				.poll(async () => page.evaluate(() => window.localStorage.getItem("ditto.market-watchlist.v1")))
				.toBeNull();
			const wlRes = await expectJson(
				await request.get(`${apiOrigin}/api/v1/markets/watchlist/items`, { headers: contractHeaders }),
				200,
			);
			expect(arrayField(objectField(wlRes, "data"), "items")).toEqual(
				expect.arrayContaining([expect.objectContaining({ instrument_id: 600519 })]),
			);

			// 2. 17th route /markets/calendar: create personal event via V15 drawer + dual-theme Axe
			await page.goto("/markets/calendar", { waitUntil: "networkidle" });
			await page.getByTestId("calendar-open-personal-drawer").click();
			await page.getByLabel("事件标题").fill("重启持久化复查日");
			await page.getByLabel("事件备注").fill("重启后端后仍须从 SQLite 完整读回");
			await page.getByTestId("calendar-personal-submit").click();
			await expect(
				page.getByRole("region", { name: "即将到来事件倒计时清单" }).getByText("重启持久化复查日"),
			).toBeVisible();
			await expectNoSeriousAccessibilityViolations(page);

			// 3. Observation, Study Draft, Private Research Note & Blind Replay Session persisted in SQLite
			await expectJson(
				await request.post(`${apiOrigin}/api/v1/markets/observations`, {
					headers: contractHeaders,
					data: {
						observation_id: "obs-restart-001",
						instrument_id: 600519,
						basis_close_date: "2026-09-04",
						earliest_executable_date: "2026-09-07",
						source_view: "chart",
						thesis: "重启观察保留验证",
						invalidation_condition: "跌破前低",
					},
				}),
				201,
			);
			await expectJson(
				await request.post(`${apiOrigin}/api/v1/research/study-drafts`, {
					headers: contractHeaders,
					data: {
						study_id: "study-restart-001",
						preset_key: "restart-topic",
						formula: "cs_rank(fin.roe_ttm)",
						universe_scope: "csi800",
						start_date: "2025-01-01",
						end_date: "2026-09-04",
						cost_bps: 15,
						question_type: "crash_breadth",
						regime_highlight: "急跌",
						validation_scope: "all_crash_3of3",
						observation_months: ["2026-03", "2026-06", "2026-09"],
						active_month: "2026-09",
					},
				}),
				201,
			);
			await expectJson(
				await request.post(`${apiOrigin}/api/v1/research/private-notes`, {
					headers: contractHeaders,
					data: {
						note_id: "note-restart-001",
						snapshot_as_of_date: "2026-09-04",
						subject_type: "backtest",
						subject_id: "restart-run",
						content: "历史快照下私人研究手记重启持久验证",
					},
				}),
				201,
			);
			await expectJson(
				await request.post(`${apiOrigin}/api/v1/portfolio/reviews/blind-replay/sessions`, {
					headers: contractHeaders,
					data: {
						session_id: "br-restart-001",
						account_id: "system-manual",
						trade_ref: "trade-restart-001",
						instrument_id: 600519,
						entry_bar_index: 1,
						bars: [
							{ bar_index: 0, timestamp: "2026-09-04T09:35:00+08:00", open: 100, high: 101, low: 99, close: 100.5, volume: 1000 },
							{ bar_index: 1, timestamp: "2026-09-04T09:40:00+08:00", open: 100.5, high: 102, low: 100, close: 101.5, volume: 1200 },
							{ bar_index: 2, timestamp: "2026-09-04T09:45:00+08:00", open: 101.5, high: 103, low: 101, close: 102.5, volume: 1400 },
						],
					},
				}),
				201,
			);

			// 4. D1/v2+v4 trading.sqlite RPO=0 restart persistence seed:
			//    signal_execution_plans (v2), alert_preferences (v4), screener_watched_filters (v4),
			//    strategy_specs_v3 (v4) & strategy_portfolios (v4)
			await expectJson(
				await request.post(`${apiOrigin}/api/v1/portfolio/signal-plans`, {
					headers: contractHeaders,
					data: {
						plan_id: "plan-restart-001",
						account_id: "system-manual",
						signal_date: "2026-09-04",
						basis_close_date: "2026-09-03",
						earliest_executable_date: "2026-09-04",
						instrument_id: 600519,
						side: "buy",
						planned_shares: 300,
						plan_price: "1520.00",
						stop_price: "1460.00",
						target_price: "1640.00",
						risk_1r: "18000.00",
					},
				}),
				200,
			);
			await expectJson(
				await request.put(`${apiOrigin}/api/v1/system/alerts/preferences`, {
					headers: contractHeaders,
					data: {
						rules: [
							{
								rule_key: "ops_wave_failure",
								enabled: true,
								macos_enabled: true,
								email_enabled: false,
								cooldown_minutes: 90,
							},
						],
					},
				}),
				200,
			);
			await expectJson(
				await request.post(`${apiOrigin}/api/v1/markets/screener/watched`, {
					headers: contractHeaders,
					data: {
						spec: {
							screener_id: "scr-restart-001",
							name: "重启保留观察筛选器",
							description: "验证 trading.sqlite v4 持久化",
							universe: { asset_class: "stock", exclude_st: true, exclude_suspended: true, min_listing_days: 60 },
							alpha: { composite_expression: "cs_rank(eq.close)", top_k: 20 },
							filter_rules: [],
						},
						enabled: true,
					},
				}),
				201,
			);
			for (const [sid, sname] of [
				["strat-restart-a", "重启持久化策略甲"],
				["strat-restart-b", "重启持久化策略乙"],
			] as const) {
				await expectJson(
					await request.post(`${apiOrigin}/api/v1/strategies`, {
						headers: contractHeaders,
						data: {
							strategy_id: sid,
							name: sname,
							description: "trading.sqlite v4 RPO=0 重启持久验证",
							universe: { asset_class: "stock", exclude_st: true, exclude_suspended: true, min_listing_days: 60 },
							alpha: { composite_expression: "cs_rank(eq.close)", top_k: 10 },
						},
					}),
					201,
				);
				await expectJson(
					await request.post(`${apiOrigin}/api/v1/strategies/${sid}/activate`, {
						headers: contractHeaders,
						data: { auto_follow_paper: false },
					}),
					200,
				);
			}
			await expectJson(
				await request.post(`${apiOrigin}/api/v1/strategy-portfolios`, {
					headers: contractHeaders,
					data: {
						portfolio_id: "port-restart-001",
						name: "重启持久化双策略组合",
						weighting_mode: "fixed",
						rebalance_sync_mode: "unified",
						members: [
							{ strategy_id: "strat-restart-a", fixed_weight: 0.6, enabled: true },
							{ strategy_id: "strat-restart-b", fixed_weight: 0.4, enabled: true },
						],
					},
				}),
				201,
			);
			expect(browserErrors.filter((line) => !line.includes("status of 404"))).toEqual([]);
		});
	});
