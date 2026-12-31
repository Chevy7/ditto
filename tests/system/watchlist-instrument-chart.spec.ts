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

		const firstPage = await page.request.get(`${apiOrigin}/api/v1/instruments`, {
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
		const sqliteRes = await page.request.get(`${apiOrigin}/api/v1/markets/watchlist/items`, {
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

		// Stage N3B: SQLite batch watchlist persistence + unknown/delisted handling
		const seedBatch = await page.request.put(`${apiOrigin}/api/v1/markets/watchlist/items`, {
			headers: { "X-Ditto-API-Contract-Version": "v1" },
			data: {
				items: [
					{ instrument_id: 9999999, sort_order: 10 },
					{ instrument_id: DELISTED_ID, sort_order: 11 },
				],
			},
		});
		expect(seedBatch.status()).toBe(200);
		await page.reload();
		const unknownRow = page.locator('[data-info-unit="watchlist-row"][data-row-state="unknown"]');
		await expect(unknownRow).toBeVisible();
		await expect(unknownRow).toContainText("目录中未找到");
		const delistedRow = page.locator('[data-info-unit="watchlist-row"][data-row-state="delisted"]');
		await expect(delistedRow).toBeVisible();
		await expect(delistedRow).toContainText(DELISTED_NAME);
		await expect(delistedRow.getByText("已退出")).toBeVisible();
		const migratedRes = await page.request.get(`${apiOrigin}/api/v1/markets/watchlist/items`, {
			headers: { "X-Ditto-API-Contract-Version": "v1" },
		});
		expect(migratedRes.status()).toBe(200);
		const migratedIds = ((await migratedRes.json()).data.items as Array<{ instrument_id: number }>).map(
			(item) => item.instrument_id,
		);
		expect(migratedIds).toEqual(expect.arrayContaining([FAR_STOCK_ID, 9999999, DELISTED_ID]));

		await expectNoSeriousA11yBothThemes(page);
		// Unknown instrument id 9999999 intentionally probes GET /api/v1/instruments/9999999 -> 404.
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
		const sentinelResponse = await page.request.get(
			`${apiOrigin}/api/v1/instruments/${ETF_ID}/chart?start_date=2026-01-05&end_date=2026-03-08&period=daily&adjustment=none`,
			{
				headers: { "X-Ditto-API-Contract-Version": "v1" },
			},
		);
		expect(sentinelResponse.status()).toBe(200);
		const sentinel = (await sentinelResponse.json()).data as {
			bars: Array<{ high: number }>;
			missing_sessions: string[];
		};
		expect(sentinel.missing_sessions).toContain("2026-03-04");
		expect(Math.max(...sentinel.bars.map((bar) => bar.high))).toBeLessThan(1_000_000);
		expect(sentinel.missing_sessions).not.toContain("2026-03-03");
		expect(sentinel.bars.map((bar) => bar.high)).toContain(123.5);

		// Daily indicators + NAV overlay persistence across reload (V15 2-row toolbar indicator popover)
		await expect(host).toHaveAttribute("data-chart-panes", "2");
		await page.getByTestId("chart-indicators-popover-trigger").click();
		await page.getByTestId("indicator-toggle-macd").click();
		await page.getByTestId("indicator-toggle-rsi").click();
		await expect(host).toHaveAttribute("data-chart-panes", "4");
		await page.getByTestId("indicator-toggle-nav").click();
		await page.keyboard.press("Escape");
		await expect(page.locator('[data-state="nav-unavailable"]')).toHaveCount(0);
		await page.reload();
		await expect(host).toHaveAttribute("data-chart-panes", "4");
		await page.getByTestId("chart-indicators-popover-trigger").click();
		await expect(page.getByTestId("indicator-toggle-nav")).toBeChecked();
		await page.keyboard.press("Escape");

		// Weekly period, cutoff, CSV & PNG export
		await page.getByRole("button", { name: "周" }).click();
		await expect(host).toHaveAttribute("aria-label", /周K 线/);
		await expect(page.getByText("部分周期不完整")).toBeVisible();
		const toolsTrigger = page.getByTestId(`chart-tools-export-trigger-instrument-candles-${ETF_ID}`);
		const csvBtn = page.getByTestId(`chart-export-csv-instrument-candles-${ETF_ID}`);
		if (!(await csvBtn.isVisible())) await toolsTrigger.click();
		const [csvDownload] = await Promise.all([page.waitForEvent("download"), csvBtn.click()]);
		const csv = await readFile((await csvDownload.path())!, "utf8");
		expect(csv).toContain("calendar_snapshot_ids");
		expect(csv).toContain("weekly");
		const pngBtn = page.getByTestId(`chart-export-png-instrument-candles-${ETF_ID}`);
		if (!(await pngBtn.isVisible())) await toolsTrigger.click();
		const [pngDownload] = await Promise.all([page.waitForEvent("download"), pngBtn.click()]);
		expect(pngDownload.suggestedFilename()).toMatch(/\.png$/);
		if (await pngBtn.isVisible()) await page.keyboard.press("Escape");

		await expectNoSeriousA11yBothThemes(page);

		// ETF without NAV degrades explicitly
		await page.goto(`${webOrigin}/instruments/${ETF_NO_NAV_ID}?tab=chart`);
		await page.getByTestId("chart-indicators-popover-trigger").click();
		await page.getByTestId("indicator-toggle-nav").check();
		await page.keyboard.press("Escape");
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

		await page.getByTestId("chart-range-adj-popover-trigger").click();
		await page.getByLabel("截至日期").fill("2026-05-15");
		const anchoredClose = (await answer.locator("[data-answer-metric]").first().innerText()).trim();
		await page.getByRole("button", { name: "前复权" }).click();
		await page.keyboard.press("Escape");
		await expect(page.getByTestId("chart-range-adj-popover-trigger")).toContainText("前复权");
		await expect(answer.locator("[data-answer-metric]").first()).toHaveText(anchoredClose);
		await expect
			.poll(async () => (await answer.locator("[data-answer-scope]").innerText()).trim())
			.not.toBe(rawScope);

		// The unbound API sees November. The page must use the same May 15
		// business clock as the chart, including on a manual refresh.
		const direct = await page.request.get(`${apiOrigin}/api/v1/instruments/${STOCK_ID}/capital-profile`, {
			params: { start_date: "2026-10-19", end_date: "2026-11-06" },
			headers: { "X-Ditto-API-Contract-Version": "v1" },
		});
		expect(direct.ok()).toBe(true);
		const november = (await direct.json()).data.margin_trading;
		expect(november.read_semantics).toBe("latest_available");
		expect(november.rows).toHaveLength(12);
		expect(november.rows[0].trade_date).toBe("2026-11-03");
		expect(november.rows[9].trade_date).toBe("2026-10-21");
		expect(november.rows[10].trade_date).toBe("2026-10-20");

		const requests: URLSearchParams[] = [];
		const endpoint = `/api/v1/instruments/${STOCK_ID}/capital-profile`;
		page.on("request", (req) => {
			const url = new URL(req.url());
			if (url.pathname === endpoint && req.method() === "GET") requests.push(url.searchParams);
		});
		await page.goto(`${webOrigin}/instruments/${STOCK_ID}?tab=capital`, { waitUntil:"networkidle" });
		await expect(page.getByTestId("query-clock-pill")).toContainText("05-15");
		await expect(page.getByLabel("截至日期")).toHaveValue("2026-05-14");
		await page.getByLabel("开始日期").fill("2026-04-23");
		const block = page.locator('[data-info-unit="capital-block-两融"]');
		// The margin window is resolved at May 14 close. D+1 availability
		// makes the 14th pending, not an observed margin balance.
		await expect(page.getByTestId("capital-margin-pending")).toContainText("2026-05-14");
		await expect(block).toContainText("2026-05-13");
		await expect(block).toContainText("2026-04-27");
		await expect(block).not.toContainText("2026-04-24");
		await expect(block).not.toContainText("2026-11-03");
		const response = page.waitForResponse(
			(res) => res.url().includes(endpoint) && res.request().method() === "GET" && new URL(res.url()).searchParams.get("start_date")==="2026-04-23",
		);
		await page.getByRole("button", { name: "刷新资金画像" }).click();
		const reply = await (await response).json();
		expect(reply.read_semantics).toBe("pit_asof");
		expect(reply.data.window.end).toBe("2026-05-14");
		expect(reply.data.margin_trading.read_semantics).toBe("latest_available");
		expect(reply.data.margin_trading.rows).toHaveLength(12);
		expect(reply.data.margin_trading.rows[0].trade_date).toBe("2026-05-13");
		expect(requests.length).toBeGreaterThanOrEqual(3);
		for (const params of requests) {
			expect(params.get("as_of_date")).toBe("2026-05-15");
			expect(params.get("phase")).toBe("PRE_OPEN");
		}
		await expect(block.locator("tbody tr")).toHaveCount(10);

		await expectNoSeriousA11yBothThemes(page);
		expect(browserErrors).toEqual([]);
	});

	test("510300 keeps distinct daily and provisional 15-minute quotes at full precision", async ({ page }) => {
		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/instruments/${ETF_ID}?tab=chart&observeDate=2026-05-15`, {
			waitUntil: "networkidle",
		});
		const response = page.waitForResponse(
			(r) => r.url().includes(`/instruments/${ETF_ID}/intraday/bars`) && r.url().includes("period=15m"),
		);
		await page.getByRole("button", { name: "15m", exact: true }).click();
		const reply = await response;
		expect(reply.ok()).toBe(true);
		const data = (await reply.json()).data;
		const complete = data.bars.find((bar: { bar_end: string }) => bar.bar_end.startsWith("2026-05-14T15:00"));
		expect(complete).toMatchObject({ close: 3.978, is_complete: true });
		expect(data.bars.at(-1)).toMatchObject({ close: 3.984, is_complete: false });
		const basis = page.getByTestId("chart-quote-basis");
		await expect(basis).toContainText("日线 05-14 收盘 3.978");
		await expect(basis).toContainText("15m 05-15 09:45 3.984");
		await expect(basis).toContainText("未完柱");
		await expect(basis).toContainText("无计划用价");
        await expect(page.getByTestId("query-clock-pill")).toContainText("05-15");
        await expect(page.getByTestId("chart-observation-state")).toContainText("05-15 盘中");
        await expect(page.getByTestId("chart-observation-state")).not.toContainText("待 05-15 日线发布");
		await test
			.info()
			.attach("etf-15m", { body: await page.screenshot({ animations: "disabled" }), contentType: "image/png" });
		await test
			.info()
			.attach("etf-quotes", {
				body: JSON.stringify({ url: reply.url(), data, text: await basis.innerText() }),
				contentType: "application/json",
			});
		await page.getByTestId("query-clock-pill").click();
		await page.getByTestId("query-clock-date-input").fill("2026-05-15");
		await page.getByTestId("query-clock-phase-PRE_OPEN").click();
		await page.keyboard.press("Escape");
		await expect(basis).toContainText("15m 05-14 15:00 3.978");
		await expect(basis).toContainText("已完柱");
		await expect(basis).not.toContainText("3.984");
		await expect(page.getByTestId("chart-save-observation-btn")).toBeDisabled();
		await test
			.info()
			.attach("etf-pre-open", { body: await page.screenshot({ animations: "disabled" }), contentType: "image/png" });
		await page.getByTestId("query-clock-pill").click();
		await page.getByTestId("query-clock-date-input").fill("2026-05-09");
		await page.getByTestId("query-clock-phase-PRE_OPEN").click();
		await page.keyboard.press("Escape");
		const observation = page.getByTestId("chart-observation-state");
		// A historical calendar selection snaps back to the preceding trading day.
        await expect(page.getByTestId("query-clock-pill")).toContainText("05-08");
        await expect(observation).toContainText("05-08 未见筛选候选");
        await page.getByTestId("query-clock-banner-return-live").click();
        // Opening an explicit observation date uses the actual calendar day.
        const holiday=page.waitForResponse(r=>r.url().includes("/dual-context?") && r.url().includes("as_of_date=2026-05-09"));
        await page.goto(`${webOrigin}/instruments/${ETF_ID}?tab=chart&observeDate=2026-05-09`);
        expect((await holiday).status()).toBe(200);
        await expect(observation).toContainText("05-09 休市");
		await expect(observation).toContainText("下一交易日 05-11");
		await expect(page.locator(`[data-chart-interaction-contract="instrument-candles-${ETF_ID}"]`)).toBeVisible();
        await expect(page.getByText(/日线截至 2026-05-08/).first()).toBeVisible();
        await page.evaluate(()=>document.fonts.ready.then(()=>undefined));
        await test
			.info()
			.attach("etf-holiday", { body: await page.screenshot({ animations: "disabled" }), contentType: "image/png" });
	});

	test("Stage N2D: 5-tier intraday switcher (日→60m→15m→5m), overlays, [/] replay non-leakage, and source failure fallback + retry", async ({
		page,
		request,
	}) => {
		const browserErrors = captureBrowserErrors(page);

		await page.setViewportSize({ width: 1366, height: 768 });
		await page.goto(`${webOrigin}/instruments/${STOCK_ID}?tab=chart&observeDate=2026-05-15`, {
			waitUntil: "networkidle",
		});

		// Switch 日 → 60m → 15m → 5m against REAL FastAPI /api/v1/instruments/{id}/intraday/bars & Parquet cache (zero page.route mocks)
		await page.getByRole("button", { name: "60m", exact: true }).click();
		await expect(page.getByRole("button", { name: "60m", exact: true })).toHaveAttribute("aria-pressed", "true");
		await page.getByRole("button", { name: "15m", exact: true }).click();
		await expect(page.getByRole("button", { name: "15m", exact: true })).toHaveAttribute("aria-pressed", "true");
		await page.getByRole("button", { name: "5m", exact: true }).click();
		await expect(page.getByRole("button", { name: "5m", exact: true })).toHaveAttribute("aria-pressed", "true");

		// Asia/Shanghai MM-DD HH:mm readout in ChartCockpit Data Window
		const mainRegion = page.getByRole("main");
		await expect(mainRegion).toContainText("05-15 09:45");

		// Toggle real backend VPOC distribution (/api/v1/instruments/{id}/intraday/volume-profile)
		const vpRespPromise = page.waitForResponse(
			(res) =>
				res.url().includes(`/api/v1/instruments/${STOCK_ID}/intraday/volume-profile`) &&
				res.request().method() === "GET",
		);
		await page.getByTestId("intraday-toggle-vpoc").click();
		expect((await vpRespPromise).status()).toBe(200);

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

		// Real backend upstream failure degrades gracefully to daily while keeping 5m selected, then one-click retry recovers
		const failToggle = await request.post(`${apiOrigin}/__fixture__/intraday-outage`, {
			data: { fail_bars: true, clear_cache: true },
		});
		expect(failToggle.status()).toBe(200);
		await page.reload({ waitUntil: "networkidle" });
		await page.getByRole("button", { name: "5m", exact: true }).click();
		const fallbackBanner = page.getByTestId("intraday-fallback-banner");
		await expect(fallbackBanner).toBeVisible();
		await expect(page.getByRole("button", { name: "5m", exact: true })).toHaveAttribute("aria-pressed", "true");

		const recoverToggle = await request.post(`${apiOrigin}/__fixture__/intraday-outage`, {
			data: { fail_bars: false, clear_cache: false },
		});
		expect(recoverToggle.status()).toBe(200);
		await page.getByTestId("intraday-retry-button").click();
		await expect(fallbackBanner).toHaveCount(0);
		await expect(mainRegion).toContainText("05-15 09:45");
		const quotes = page.getByTestId("instrument-chart-toolbar-row1");
		await expect(quotes).toContainText("采集 05-15 09:42");
		await expect.poll(() => quotes.evaluate((row) => row.scrollWidth - row.clientWidth)).toBe(0);

		await expectNoSeriousA11yFourWay(page);
		expect(browserErrors).toEqual([]);
	});
});
