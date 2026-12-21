import { expect, test } from "@playwright/test";
import { expectNoSeriousA11yBothThemes } from "./axe-helper";
import { isEmptyMarketDiagnostic } from "./empty-market";
import { captureBrowserErrors, requiredEnvironment } from "./test-helpers";

const apiOrigin = requiredEnvironment("DITTO_SYSTEM_API_ORIGIN");
const contractHeaders = { "X-Ditto-API-Contract-Version": "v1" } as const;
const LEDGER_CHECK_AS_OF = "2099-12-31";

test("a clean API restart recovers the isolated manual and paper state", async ({
	page,
	request,
}) => {
	const status = await request.get(`${apiOrigin}/api/v1/system/status`, {
		headers: contractHeaders,
	});
	expect(status.status()).toBe(200);
	await expect(status.json()).resolves.toMatchObject({
		status: "running",
		api_contract_version: "v1",
	});

	const manual = await request.get(
		`${apiOrigin}/api/v1/portfolio/accounts/system-manual/ledger?as_of_date=${LEDGER_CHECK_AS_OF}`,
		{ headers: contractHeaders },
	);
	expect(manual.status()).toBe(200);
	await expect(manual.json()).resolves.toMatchObject({
		data: {
			account: { account_id: "system-manual", kind: "manual" },
			events: expect.arrayContaining([
				expect.objectContaining({
					note: "system browser reversal",
					reverses_event_id: expect.stringMatching(/\S/u),
				}),
			]),
		},
	});

	const paper = await request.get(
		`${apiOrigin}/api/v1/portfolio/paper/sessions/system-paper-session`,
		{
			headers: contractHeaders,
		},
	);
	expect(paper.status()).toBe(200);
	await expect(paper.json()).resolves.toMatchObject({
		data: {
			session: { session_id: "system-paper-session", status: "paused" },
			executions: expect.arrayContaining([
				expect.objectContaining({
					order_id: expect.stringMatching(/\S/u),
					order_status: "filled",
					ledger_event_id: expect.stringMatching(/\S/u),
				}),
			]),
			latest_reconciliation: expect.objectContaining({ balanced: true }),
		},
	});

	const browserErrors = captureBrowserErrors(page, isEmptyMarketDiagnostic);
	const todayResponse = page.waitForResponse((response) =>
		response.url().includes("/api/v1/today/summary"),
	);
	await page.goto("/");
	expect((await todayResponse).status()).toBe(200);
	await expect(page.getByTestId("today-canvas")).toBeVisible();
	await expect(page.getByRole("heading", { name: "今日驾驶舱" })).toBeVisible();
	await expectNoSeriousA11yBothThemes(page);

	// Stage N3 SQLite restart persistence verification: Watchlist, Calendar event, Observation, Study Draft, Private Note & Blind Replay
	const wlRes = await request.get(`${apiOrigin}/api/v1/markets/watchlist/items`, { headers: contractHeaders });
	expect(wlRes.status()).toBe(200);
	await expect(wlRes.json()).resolves.toMatchObject({
		data: {
			items: expect.arrayContaining([expect.objectContaining({ instrument_id: 600519 })]),
		},
	});

	const obsRes = await request.get(`${apiOrigin}/api/v1/markets/observations?instrument_id=600519`, {
		headers: contractHeaders,
	});
	expect(obsRes.status()).toBe(200);
	await expect(obsRes.json()).resolves.toMatchObject({
		data: {
			observations: expect.arrayContaining([
				expect.objectContaining({ observation_id: "obs-restart-001", thesis: "重启观察保留验证" }),
			]),
		},
	});

	const draftsRes = await request.get(`${apiOrigin}/api/v1/research/study-drafts`, { headers: contractHeaders });
	expect(draftsRes.status()).toBe(200);
	await expect(draftsRes.json()).resolves.toMatchObject({
		data: {
			drafts: expect.arrayContaining([
				expect.objectContaining({ study_id: "study-restart-001", active_month: "2026-09" }),
			]),
		},
	});

	const notesRes = await request.get(
		`${apiOrigin}/api/v1/research/private-notes?snapshot_as_of_date=2026-09-04&subject_type=backtest`,
		{ headers: contractHeaders },
	);
	expect(notesRes.status()).toBe(200);
	await expect(notesRes.json()).resolves.toMatchObject({
		data: {
			notes: expect.arrayContaining([
				expect.objectContaining({ note_id: "note-restart-001", content: "历史快照下私人研究手记重启持久验证" }),
			]),
		},
	});

	const brRes = await request.get(`${apiOrigin}/api/v1/portfolio/reviews/blind-replay/sessions`, {
		headers: contractHeaders,
	});
	expect(brRes.status()).toBe(200);
	await expect(brRes.json()).resolves.toMatchObject({
		data: {
			sessions: expect.arrayContaining([
				expect.objectContaining({ session_id: "br-restart-001", trade_ref: "trade-restart-001" }),
			]),
		},
	});

	// D1 / trading.sqlite v2 + v4 RPO=0 restart persistence verification:
	// signal_execution_plans (v2), alert_preferences (v4), screener_watched_filters (v4),
	// strategy_specs_v3 (v4) & strategy_portfolios (v4)
	const planRes = await request.get(`${apiOrigin}/api/v1/portfolio/signal-plans?account_id=system-manual`, {
		headers: contractHeaders,
	});
	expect(planRes.status()).toBe(200);
	await expect(planRes.json()).resolves.toMatchObject({
		data: {
			plans: expect.arrayContaining([
				expect.objectContaining({ plan_id: "plan-restart-001", planned_shares: 300 }),
			]),
		},
	});

	const alertPrefsRes = await request.get(`${apiOrigin}/api/v1/system/alerts/preferences`, {
		headers: contractHeaders,
	});
	expect(alertPrefsRes.status()).toBe(200);
	await expect(alertPrefsRes.json()).resolves.toMatchObject({
		data: {
			rules: expect.arrayContaining([
				expect.objectContaining({ rule_key: "ops_wave_failure", email_enabled: false, cooldown_minutes: 90 }),
			]),
		},
	});

	const watchedRes = await request.get(`${apiOrigin}/api/v1/markets/screener/watched`, {
		headers: contractHeaders,
	});
	expect(watchedRes.status()).toBe(200);
	await expect(watchedRes.json()).resolves.toMatchObject({
		data: {
			screeners: expect.arrayContaining([
				expect.objectContaining({ screener_id: "scr-restart-001", name: "重启保留观察筛选器" }),
			]),
		},
	});

	const stratRes = await request.get(`${apiOrigin}/api/v1/strategies`, {
		headers: contractHeaders,
	});
	expect(stratRes.status()).toBe(200);
	await expect(stratRes.json()).resolves.toMatchObject({
		data: {
			strategies: expect.arrayContaining([
				expect.objectContaining({ strategy_id: "strat-restart-a", state: "active" }),
				expect.objectContaining({ strategy_id: "strat-restart-b", state: "active" }),
			]),
		},
	});

	const portRes = await request.get(`${apiOrigin}/api/v1/strategy-portfolios`, {
		headers: contractHeaders,
	});
	expect(portRes.status()).toBe(200);
	await expect(portRes.json()).resolves.toMatchObject({
		data: {
			portfolios: expect.arrayContaining([
				expect.objectContaining({ portfolio_id: "port-restart-001", name: "重启持久化双策略组合" }),
			]),
		},
	});

	// Reload 17th route /markets/calendar in browser and assert personal event survived real API restart
	await page.goto("/markets/calendar", { waitUntil: "networkidle" });
	await expect(
		page.getByRole("region", { name: "即将到来事件倒计时清单" }).getByText("重启持久化复查日"),
	).toBeVisible();
	await expectNoSeriousA11yBothThemes(page);
	expect(browserErrors).toEqual([]);
});
