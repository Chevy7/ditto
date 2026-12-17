import { readFile } from "node:fs/promises";
import { expect, type Page, test } from "@playwright/test";
import { expectNoSeriousA11yBothThemes, expectNoSeriousA11yFourWay } from "./axe-helper";
import { captureBrowserErrors, requiredEnvironment } from "./test-helpers";

const webOrigin = requiredEnvironment("DITTO_SYSTEM_WEB_ORIGIN");
const apiOrigin = requiredEnvironment("DITTO_SYSTEM_API_ORIGIN");

// Shared fixture identities (tests/system/fixtures/watchlist_chart_app.py)
const ETF_ID = 2_000_001;
const ETF_NO_NAV_ID = 2_000_002;
const STOCK_ID = 1_000_001;
const FAR_STOCK_ID = 3_000_115;
const FAR_STOCK_NAME = "目录样本股115";
const WATCH_ETF_NAME = "样本ETF观察";
const DELISTED_ID = 3_000_121;
const DELISTED_NAME = "已退市样本";
const WATCHLIST_STORAGE_KEY = "ditto.market-watchlist.v1";

async function openAddOverlay(page: Page): Promise<void> {
	await page.goto(`${webOrigin}/markets/watchlist`);
	await page.getByRole("button", { name: "添加标的" }).click();
}

async function searchAndAssertCandidate(
	page: Page,
	term: string,
	candidateName: string,
	{ submitViaKeyboard = false }: { readonly submitViaKeyboard?: boolean } = {},
): Promise<void> {
	const input = page.getByLabel("搜索代码或名称");
	await input.fill(term);
	if (submitViaKeyboard) {
		await input.press("Enter");
	} else {
		await page.getByRole("button", { name: "检索" }).click();
	}
	await expect(page.getByRole("button", { name: `加入自选 ${candidateName}` })).toBeVisible();
}

test.describe.serial("watchlist search, exact-identity reopen, and instrument chart / capital profile", () => {
	test("watchlist searches beyond limit 100, paginates, persists across reload, and explains unknown/delisted rows", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await openAddOverlay(page);

		const firstPage = await page.request.get(`${apiOrigin}/api/v1/metadata/instruments`, {
			params: { limit: 100, offset: 0 },
			headers: { "X-Ditto-API-Contract-Version": "v1" },
		});
		expect(firstPage.status()).toBe(200);
		const firstPageIds = ((await firstPage.json()).data as Array<{ instrument_id: number }>).map(
			(item) => item.instrument_id,
		);
		expect(firstPageIds).not.toContain(FAR_STOCK_ID);

		// Name search (Enter keyboard path) -> save -> reload -> exact identity reopen
		await searchAndAssertCandidate(page, FAR_STOCK_NAME, FAR_STOCK_NAME, { submitViaKeyboard: true });
		await page.getByRole("button", { name: `加入自选 ${FAR_STOCK_NAME}` }).click();
		await expect(page.getByRole("link", { name: FAR_STOCK_NAME })).toBeVisible();
		await expect(page.locator('[data-row-state="active"]')).toContainText("600115 · SSE");

		await page.reload();
		await expect(page.getByRole("link", { name: FAR_STOCK_NAME })).toBeVisible();
		await expect(page.locator('[data-info-unit="watchlist-row"]')).toHaveCount(1);
		// Stage N3B: Watchlist persists in SQLite (not legacy localStorage)
		const sqliteRes = await page.request.get(`${apiOrigin}/api/v1/market/watchlist/items`, {
			headers: { "X-Ditto-API-Contract-Version": "v1" },
		});
		expect(sqliteRes.status()).toBe(200);
		const sqliteItems = ((await sqliteRes.json()).data.items as Array<{ instrument_id: number }>).map(
			(item) => item.instrument_id,
		);
		expect(sqliteItems).toEqual([FAR_STOCK_ID]);

		// Stage N3B: Edit PriceRuler levels + thesis/invalidation and verify SQLite reload persistence
		await page.getByTestId(`watchlist-edit-plan-${FAR_STOCK_ID}`).click();
		await page.getByLabel("计划入场价").fill("100");
		await page.getByLabel("计划止损价").fill("92");
		await page.getByLabel("计划目标价").fill("120");
		await page.getByLabel("关注逻辑").fill("突破量能确认回踩");
		await page.getByLabel("失效条件").fill("跌破 92 放量");
		await page.getByTestId(`watchlist-save-plan-${FAR_STOCK_ID}`).click();
		await expect(page.getByText("突破量能确认回踩")).toBeVisible();
		await expect(page.getByRole("img", { name: /止损 92\.00.*入场 100\.00.*目标 120\.00/ })).toBeVisible();
		await page.reload();
		await expect(page.getByText("突破量能确认回踩")).toBeVisible();
		await expect(page.getByRole("img", { name: /止损 92\.00.*入场 100\.00.*目标 120\.00/ })).toBeVisible();

		// Round-trip into instrument detail and back preserves watchlist state
		await page.getByRole("link", { name: FAR_STOCK_NAME }).click();
		await expect(page).toHaveURL(new RegExp(`/instruments/${FAR_STOCK_ID}`));
		await page.goBack();
		await expect(page).toHaveURL(/\/markets\/watchlist/);
		await expect(page.getByRole("link", { name: FAR_STOCK_NAME })).toBeVisible();

		// Code search, no-match empty state, and 120-row pagination
		await page.getByRole("button", { name: "添加标的" }).click();
		await searchAndAssertCandidate(page, "510777", WATCH_ETF_NAME);
		await page.getByLabel("搜索代码或名称").fill("不存在的标的字样");
		await page.getByRole("button", { name: "检索" }).click();
		await expect(page.getByText(/没有匹配的标的/)).toBeVisible();

		await page.getByLabel("搜索代码或名称").fill("目录样本股");
		await page.getByRole("button", { name: "检索" }).click();
		const evidence = page.getByTestId("watchlist-search-evidence");
		await expect(evidence).toContainText("共 120 项 · 已加载 20");
		await page.getByRole("button", { name: "加载更多" }).click();
		await expect(evidence).toContainText("共 120 项 · 已加载 40");
		await page.keyboard.press("Escape");

		// Stage N3B: Automatic one-time import-legacy from localStorage into SQLite + unknown/delisted handling
		await page.evaluate(
			([key, ids]: [string, string]) => window.localStorage.setItem(key, ids),
			[WATCHLIST_STORAGE_KEY, JSON.stringify([9999999, DELISTED_ID])] as [string, string],
		);
		await page.reload();
		await expect
			.poll(async () => page.evaluate((key: string) => window.localStorage.getItem(key), WATCHLIST_STORAGE_KEY))
			.toBeNull();
		const unknownRow = page.locator('[data-info-unit="watchlist-row"][data-row-state="unknown"]');
		await expect(unknownRow).toBeVisible();
		await expect(unknownRow).toContainText("目录中未找到");
		const delistedRow = page.locator('[data-info-unit="watchlist-row"][data-row-state="delisted"]');
		await expect(delistedRow).toBeVisible();
		await expect(delistedRow).toContainText(DELISTED_NAME);
		await expect(delistedRow.getByText("已退出")).toBeVisible();
		const migratedRes = await page.request.get(`${apiOrigin}/api/v1/market/watchlist/items`, {
			headers: { "X-Ditto-API-Contract-Version": "v1" },
		});
		expect(migratedRes.status()).toBe(200);
		const migratedIds = ((await migratedRes.json()).data.items as Array<{ instrument_id: number }>).map(
			(item) => item.instrument_id,
		);
		expect(migratedIds).toEqual(expect.arrayContaining([FAR_STOCK_ID, 9999999, DELISTED_ID]));

		await expectNoSeriousA11yBothThemes(page);
		// Unknown instrument id 9999999 intentionally probes GET /api/v1/metadata/instruments/9999999 -> 404.
		expect(browserErrors.filter((line) => !line.includes("status of 404"))).toEqual([]);
	});

	test("renders ETF candles, PIT knowledge sentinel, indicators, weekly partial period, CSV/PNG exports, and NAV unavailable degradation", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.goto(`${webOrigin}/instruments/${ETF_ID}?tab=chart`);

		const host = page.locator(`[data-chart-interaction-contract="instrument-candles-${ETF_ID}"]`);
		await expect(host).toBeVisible();
		await expect(host.locator("canvas").first()).toBeVisible();
		await expect(host).toHaveAttribute("data-chart-affordances", /zoom-pan/u);

		await host.focus();
		const beforeRange = (await host.getAttribute("data-chart-visible-range")) ?? "";
		await page.keyboard.press("+");
		await expect
			.poll(async () => (await host.getAttribute("data-chart-visible-range")) ?? "")
			.not.toBe(beforeRange);

		await expect(page.locator("[data-primary-answer]")).toContainText(/收盘/);
		await expect(page.getByTestId(`chart-gaps-${ETF_ID}`)).toContainText("缺失交易日");

		// PIT future knowledge-date sentinel (ADR 0020)
		const sentinelResponse = await page.request.post(`${apiOrigin}/api/v1/market/chart`, {
			headers: { "X-Ditto-API-Contract-Version": "v1" },
			data: {
				instrument_id: ETF_ID,
				start_date: "2026-01-05",
				end_date: "2026-03-08",
				period: "daily",
				adjustment: "none",
			},
		});
		expect(sentinelResponse.status()).toBe(200);
		const sentinel = (await sentinelResponse.json()).data as {
			bars: Array<{ high: number }>;
			missing_sessions: string[];
		};
		expect(sentinel.missing_sessions).toContain("2026-03-04");
		expect(Math.max(...sentinel.bars.map((bar) => bar.high))).toBeLessThan(1_000_000);
		expect(sentinel.missing_sessions).not.toContain("2026-03-03");
		expect(sentinel.bars.map((bar) => bar.high)).toContain(123.5);

		// Daily indicators + NAV overlay persistence across reload
		await expect(host).toHaveAttribute("data-chart-panes", "2");
		await page.getByTestId("indicator-toggle-macd").check();
		await page.getByTestId("indicator-toggle-rsi").check();
		await expect(host).toHaveAttribute("data-chart-panes", "4");
		await page.getByTestId("indicator-toggle-nav").check();
		await expect(page.locator('[data-state="nav-unavailable"]')).toHaveCount(0);
		await page.reload();
		await expect(host).toHaveAttribute("data-chart-panes", "4");
		await expect(page.getByTestId("indicator-toggle-nav")).toBeChecked();

		// Weekly period, cutoff, CSV & PNG export
		await page.getByRole("button", { name: "周" }).click();
		await expect(host).toHaveAttribute("aria-label", /周K 线/);
		await expect(page.getByText("部分周期不完整")).toBeVisible();
		const [csvDownload] = await Promise.all([
			page.waitForEvent("download"),
			page.getByTestId(`chart-export-csv-instrument-candles-${ETF_ID}`).click(),
		]);
		const csv = await readFile((await csvDownload.path())!, "utf8");
		expect(csv).toContain("calendar_snapshot_ids");
		expect(csv).toContain("weekly");
		const [pngDownload] = await Promise.all([
			page.waitForEvent("download"),
			page.getByTestId(`chart-export-png-instrument-candles-${ETF_ID}`).click(),
		]);
		expect(pngDownload.suggestedFilename()).toMatch(/\.png$/);

		await expectNoSeriousA11yBothThemes(page);

		// ETF without NAV degrades explicitly
		await page.goto(`${webOrigin}/instruments/${ETF_NO_NAV_ID}?tab=chart`);
		await page.getByTestId("indicator-toggle-nav").check();
		await expect(page.locator('[data-state="nav-unavailable"]')).toBeVisible();
		expect(browserErrors.filter((line) => !line.includes("status of 400"))).toEqual([]);
	});

	test("stocks apply retained QFQ adjustment factors and capital profile refreshes newest ten facts", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		await page.goto(`${webOrigin}/instruments/${STOCK_ID}?tab=chart`);

		const host = page.locator(`[data-chart-interaction-contract="instrument-candles-${STOCK_ID}"]`);
		await expect(host).toBeVisible();
		const answer = page.locator("[data-primary-answer]");
		const rawScope = (await answer.locator("[data-answer-scope]").innerText()).trim();

		await page.getByLabel("截至日期").fill("2026-05-15");
		const anchoredClose = (await answer.locator("[data-answer-metric]").first().innerText()).trim();
		await page.getByRole("button", { name: "前复权" }).click();
		await expect(page.getByText(/复权：qfq/)).toBeVisible();
		await expect(answer.locator("[data-answer-metric]").first()).toHaveText(anchoredClose);
		await expect
			.poll(async () => (await answer.locator("[data-answer-scope]").innerText()).trim())
			.not.toBe(rawScope);

		// Capital profile tab: newest 10 facts + live refresh
		await page.goto(`${webOrigin}/instruments/${STOCK_ID}?tab=capital`);
		await page.getByLabel("开始日期").fill("2026-10-19");
		await page.getByLabel("截至日期").fill("2026-11-06");
		const block = page.locator('[data-info-unit="capital-block-两融"]');
		await expect(block).toContainText("2026-11-03");
		await expect(block).toContainText("2026-10-21");
		await expect(block).not.toContainText("2026-10-20");

		const response = page.waitForResponse(
			(res) => res.url().endsWith("/capital/profile") && res.request().method() === "POST",
		);
		await page.getByRole("button", { name: "刷新资金画像" }).click();
		const payload = (await (await response).json()).data.margin_trading;
		expect(payload.read_semantics).toBe("latest_available");
		expect(payload.rows).toHaveLength(12);
		await expect(block.locator("tbody tr")).toHaveCount(10);

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});

	test("Stage N2D: 5-tier intraday switcher (日→60m→15m→5m), overlays, [/] replay non-leakage, and source failure fallback + retry", async ({
		page,
	}) => {
		const browserErrors = captureBrowserErrors(page);
		let shouldFailIntraday = false;

		await page.route("**/api/v1/market/intraday/bars", async (route) => {
			if (shouldFailIntraday) {
				await route.fulfill({
					status: 503,
					contentType: "application/json",
					body: JSON.stringify({ detail: "eltdx & tencent intraday source offline" }),
				});
				return;
			}
			const reqBody = route.request().postDataJSON() as { period?: string };
			const period = reqBody?.period ?? "5m";
			await route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({
					data: {
						instrument_id: STOCK_ID,
						ts_code: "600519.SH",
						name: "样本股",
						period,
						adjustment: "none",
						as_of_date: "2026-05-15",
						freshness_semantics: "intraday_live_overlay",
						source: "eltdx",
						fallback_to_daily: false,
						cache_hit: true,
						is_partial_depth: false,
						degraded_reason: null,
						fetched_at: "2026-05-15T09:45:00+08:00",
						bars: [
							{
								trade_date: "2026-05-15",
								bar_end: "2026-05-15T09:35:00+08:00",
								open: 100.0,
								high: 101.2,
								low: 99.6,
								close: 100.9,
								volume: 120_000,
								amount: 12_100_000,
								is_complete: true,
							},
							{
								trade_date: "2026-05-15",
								bar_end: "2026-05-15T09:40:00+08:00",
								open: 100.9,
								high: 102.0,
								low: 100.5,
								close: 101.8,
								volume: 150_000,
								amount: 15_250_000,
								is_complete: true,
							},
							{
								trade_date: "2026-05-15",
								bar_end: "2026-05-15T09:45:00+08:00",
								open: 101.8,
								high: 103.5,
								low: 101.5,
								close: 103.1,
								volume: 180_000,
								amount: 18_540_000,
								is_complete: false,
							},
						],
						session_reference_levels: [
							{
								trade_date: "2026-05-15",
								pdh: 102.5,
								pdl: 98.4,
								pdc: 99.8,
								orb15_high: 102.0,
								orb15_low: 99.6,
								orb15_confirmed_at: "2026-05-15T09:45:00+08:00",
							},
						],
						vwap_bands: [
							{
								trade_date: "2026-05-15",
								bar_end: "2026-05-15T09:35:00+08:00",
								vwap: 100.83,
								std: 0.3,
								upper_1s: 101.4,
								lower_1s: 100.2,
								upper_2s: 102.0,
								lower_2s: 99.6,
								cumulative_volume: 120_000,
								caliber: "bar_5m_typical",
							},
							{
								trade_date: "2026-05-15",
								bar_end: "2026-05-15T09:40:00+08:00",
								vwap: 101.3,
								std: 0.35,
								upper_1s: 102.0,
								lower_1s: 100.6,
								upper_2s: 102.7,
								lower_2s: 99.9,
								cumulative_volume: 270_000,
								caliber: "bar_5m_typical",
							},
							{
								trade_date: "2026-05-15",
								bar_end: "2026-05-15T09:45:00+08:00",
								vwap: 102.0,
								std: 0.4,
								upper_1s: 102.8,
								lower_1s: 101.2,
								upper_2s: 103.6,
								lower_2s: 100.4,
								cumulative_volume: 450_000,
								caliber: "bar_5m_typical",
							},
						],
						structure_events: { fvgs: [], sweeps: [], wyckoff_events: [] },
					},
				}),
			});
		});

		await page.route("**/api/v1/market/intraday/volume-profile", async (route) => {
			await route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({
					data: {
						instrument_id: STOCK_ID,
						ts_code: "600519.SH",
						name: "样本股",
						trade_date: "2026-05-15",
						freshness_semantics: "intraday_cached_non_pit",
						degraded_reason: null,
						fetched_at: "2026-05-15T09:45:00+08:00",
						profile: {
							trade_date: "2026-05-15",
							num_bins: 3,
							tick_count: 150,
							total_volume: 450_000,
							total_amount: 45_720_000,
							tick_vwap: 101.6,
							vpoc_price: 101.5,
							vah_price: 102.8,
							val_price: 100.1,
							value_area_pct: 0.7,
							bins: [
								{ bin_index: 0, price_low: 99.5, price_high: 101.0, price_mid: 100.25, total_volume: 120_000, buy_volume_est: 60_000, sell_volume_est: 60_000, volume_share: 0.27 },
								{ bin_index: 1, price_low: 101.0, price_high: 102.5, price_mid: 101.75, total_volume: 210_000, buy_volume_est: 130_000, sell_volume_est: 80_000, volume_share: 0.46 },
								{ bin_index: 2, price_low: 102.5, price_high: 104.0, price_mid: 103.25, total_volume: 120_000, buy_volume_est: 70_000, sell_volume_est: 50_000, volume_share: 0.27 },
							],
						},
					},
				}),
			});
		});

		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/instruments/${STOCK_ID}?tab=chart`, { waitUntil: "networkidle" });

		// Switch 日 → 60m → 15m → 5m
		await page.getByRole("button", { name: "60m", exact: true }).click();
		await expect(page.getByRole("button", { name: "60m", exact: true })).toHaveAttribute("aria-pressed", "true");
		await page.getByRole("button", { name: "15m", exact: true }).click();
		await expect(page.getByRole("button", { name: "15m", exact: true })).toHaveAttribute("aria-pressed", "true");
		await page.getByRole("button", { name: "5m", exact: true }).click();
		await expect(page.getByRole("button", { name: "5m", exact: true })).toHaveAttribute("aria-pressed", "true");

		// Asia/Shanghai MM-DD HH:mm readout in ChartCockpit Data Window
		const mainRegion = page.getByRole("main");
		await expect(mainRegion).toContainText("05-15 09:45");

		// [/] minute replay strictly truncates future bars (non-leakage!)
		const replayBtn = page.getByTestId("instrument-bar-replay-toggle");
		await replayBtn.click();
		await expect(replayBtn).toHaveAttribute("aria-pressed", "true");
		await page.keyboard.press("[");
		await expect(mainRegion).toContainText("05-15 09:35");
		await expect(mainRegion).not.toContainText("05-15 09:45");
		await page.keyboard.press("]");
		await expect(mainRegion).toContainText("05-15 09:40");
		await expect(mainRegion).not.toContainText("05-15 09:45");
		await replayBtn.click();

		// Source failure degrades gracefully to daily while keeping 5m selected, then one-click retry recovers
		shouldFailIntraday = true;
		await page.reload({ waitUntil: "networkidle" });
		await page.getByRole("button", { name: "5m", exact: true }).click();
		const fallbackBanner = page.getByTestId("intraday-fallback-banner");
		await expect(fallbackBanner).toBeVisible();
		await expect(page.getByRole("button", { name: "5m", exact: true })).toHaveAttribute("aria-pressed", "true");

		shouldFailIntraday = false;
		await page.getByTestId("intraday-retry-button").click();
		await expect(fallbackBanner).toHaveCount(0);
		await expect(mainRegion).toContainText("05-15 09:45");

		await expectNoSeriousA11yFourWay(page);
		expect(browserErrors.filter((line) => !line.includes("status of 503"))).toEqual([]);
	});
});
