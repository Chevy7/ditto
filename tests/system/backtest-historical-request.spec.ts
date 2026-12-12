import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { participationRows } from "./published-history";

const webOrigin = process.env["DITTO_SYSTEM_WEB_ORIGIN"];
const apiOrigin = process.env["DITTO_SYSTEM_API_ORIGIN"];
if (!webOrigin || !apiOrigin)
	throw new Error("isolated system origins are required");

const etfPreparation = {
	universe: "csi_etf_broad",
	asset_class: "etf",
	start: "2014-01-01",
	end: "2014-11-07",
	trading_from: "2014-10-13",
	benchmark: { "000300.SH": 3000001 },
};
const stockPreparation = {
	universe: "mainboard_ipo_fixture",
	asset_class: "stock",
	start: "2026-09-01",
	end: "2026-10-16",
	trading_from: "2026-10-08",
	include_fundamentals: true,
	benchmark: { "000300.SH": 3000001 },
};

test("ordinary request requires explicit preparation and recovers a real engine run after a lost receipt", async ({
	page,
}) => {
	const incomplete = await page.request.post(
		`${apiOrigin}/system-fixture/history/prepare`,
		{ data: etfPreparation },
	);
	expect(incomplete.status()).toBe(422);
	expect(await incomplete.text()).toContain("missing retained fund_adj");
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));
	await page.goto(
		`${webOrigin}/research/strategies/seed_etf_industry_rotation`,
	);
	await page.getByRole("button", { name: "提交回测", exact: true }).click();
	const form = page.getByRole("dialog", { name: "提交回测" });
	await form.getByLabel("历史请求用途").selectOption("reconstruction");
	const versions = form.getByLabel("策略版本");
	await expect(versions).toHaveValue("2");
	await versions.selectOption("1");
	await form.getByLabel("开始日期").fill("2014-10-13");
	await form.getByLabel("结束日期").fill("2014-11-07");
	await form.getByLabel("初始资金（元）").fill("250000");
	const firstSubmit = form.getByRole("button", { name: "提交回测", exact: true });
	await expect(firstSubmit).toBeDisabled();
	await expect(form.getByRole("alert")).toContainText("csi_etf_broad");
	await expect(form.getByRole("link", { name: "查看本次回测" })).toHaveCount(0);
	const repair = await page.request.post(
		`${apiOrigin}/system-fixture/history/repair`,
	);
	expect(repair.ok()).toBeTruthy();
	const prepared = await page.request.post(
		`${apiOrigin}/system-fixture/history/prepare`,
		{ data: etfPreparation },
	);
	expect(prepared.ok(), await prepared.text()).toBeTruthy();
	await form.getByRole("button", { name: "重新核对覆盖范围" }).click();
	await expect(firstSubmit).toBeEnabled();
	const runsEndpoint = "**/api/v1/backtests/runs";
	await expect(form.getByText("实际调仓频率 monthly · 2 个计划决策日")).toBeVisible();
	const submissions: { key: string | undefined; body: unknown; runId: string }[] = [];
	await page.route(runsEndpoint, async (route) => {
		const request = route.request();
		if (request.method() !== "POST") return route.continue();
		const response = await route.fetch();
		expect(response.status()).toBe(202);
		submissions.push({
			key: request.headers()["idempotency-key"],
			body: request.postDataJSON(),
			runId: (await response.json()).data.run_id,
		});
		if (submissions.length === 1) return route.abort("failed");
		return route.fulfill({ response });
	});
	await firstSubmit.focus();
	await page.keyboard.press("Enter");
	await expect(form.getByRole("alert")).toBeVisible();
	expect(submissions).toHaveLength(1);
	await page.reload();
	await page.getByRole("button", { name: "提交回测", exact: true }).click();
	await expect(versions).toHaveValue("1");
	await expect(form.getByLabel("初始资金（元）")).toHaveValue("250000");
	await firstSubmit.focus();
	await page.keyboard.press("Enter");
	const next = form.getByRole("link", { name: "查看本次回测" });
	const newId = submissions[0]?.runId;
	await expect(next).toHaveAttribute("href", `/research/backtests/${newId}`);
	expect(submissions).toHaveLength(2);
	expect(submissions[0]?.key).toBeTruthy();
	expect(submissions[0]?.body).toMatchObject({
		strategy_id: "seed_etf_industry_rotation",
		strategy_version: 1,
		historical_reconstruction: true,
		data_version_id: (await prepared.json()).data_version_id,
	});
	expect(submissions[1]).toEqual(submissions[0]);
	await next.click();
	await expect(page.getByTestId("backtest-detail-meta")).toContainText(
		"completed",
		{ timeout: 60000 },
	);
	await expect(page.getByTestId("backtest-detail-meta")).toContainText("v1");
	await page.reload();
	const disclosure = page
		.locator("summary")
		.filter({ hasText: "请求与冻结来源" });
	await disclosure.focus();
	await page.keyboard.press("Enter");
	await expect(page.getByText(/输入预检通过/)).toBeVisible();
	await expect(page.getByText(/请求区间 2014-10-13/)).toBeVisible();
	const [newRequest, nav, report] = await Promise.all([
		page.request.get(`${apiOrigin}/api/v1/backtests/runs/${newId}/request`),
		page.request.get(`${apiOrigin}/api/v1/backtests/runs/${newId}/nav`),
		page.request.get(`${apiOrigin}/api/v1/backtests/runs/${newId}/report`),
	]);
	const saved = (await newRequest.json()).data;
	expect(saved).toMatchObject({
		purpose: "historical_reconstruction",
		input_status: "ready",
		start_date: "2014-10-13",
		end_date: "2014-11-07",
		initial_cash: 250000,
		rebalance_freq: "monthly",
		decision_dates: ["2014-10-13", "2014-11-03"],
		members: expect.arrayContaining(["510300.SH", "510500.SH", "510050.SH"]),
	});
	expect(saved.participation).toBeUndefined();
	expect(saved.data_version_id).toMatch(
		/^(?:[a-f0-9]{64}|lake-v2:[a-z0-9_]+:gen-[0-9]+)$/,
	);
	const participation = await participationRows(
		page.request,
		apiOrigin,
		newId ?? "",
		saved.participation_summary,
	);
	expect(participation.every((row) => row.evaluated)).toBe(true);
	expect(
		participation.find(
			(row: { instrument_id: number; trade_date: string }) =>
				row.instrument_id === 2001004 && row.trade_date === "2014-10-13",
		)?.status,
	).toBe("not_listed");
	expect(
		participation.find(
			(row: { instrument_id: number; trade_date: string }) =>
				row.instrument_id === 2001004 && row.trade_date === "2014-10-14",
		)?.status,
	).toBe("warmup");
	expect(
		participation.find(
			(row: { instrument_id: number; trade_date: string }) =>
				row.instrument_id === 2001002 && row.trade_date === "2014-10-20",
		)?.status,
	).toBe("outside_universe");
	await page.getByRole("button", { name: "查看逐日明细" }).click();
	const dateSelector = page.getByLabel("逐日参与日期");
	await dateSelector.focus();
	await expect(dateSelector).toBeFocused();
	await dateSelector.fill("2014-10-14");
	await expect(dateSelector).toHaveValue("2014-10-14");
	await expect(dateSelector).toBeFocused();
	await expect(
		page.getByRole("row", { name: /510050.SH.*有效行情预热不足/ }),
	).toBeVisible();
	await dateSelector.fill("2014-10-20");
	await expect(
		page.getByRole("row", { name: /510500.SH.*当日不在证券池/ }),
	).toBeVisible();
	const tradesResponse = await page.request.get(
		`${apiOrigin}/api/v1/backtests/runs/${newId}/trades`,
	);
	const trades = (await tradesResponse.json()).data;
	expect(
		trades.some(
			(trade: { instrument_id: number }) => trade.instrument_id === 2001004,
		),
	).toBe(false);
	expect((await nav.json()).data.length).toBeGreaterThan(0);
	const savedReport = (await report.json()).data;
	expect(savedReport).toMatchObject({
		rebalance_freq: saved.rebalance_freq,
		decision_dates: saved.decision_dates,
		strategy_decision_dates: saved.decision_dates,
	});
	expect(savedReport.aggregated_trade_stats.total_trades).toBeGreaterThan(0);
	expect(savedReport.fee_statement.fills.length).toBeGreaterThan(0);
	for (const fill of savedReport.fee_statement.fills) {
		expect(fill.stamp_duty).toBe(0);
		expect(fill.transfer_fee).toBe(0);
		expect(fill.total_fee).toBe(fill.commission);
	}

	const accessibility = await new AxeBuilder({ page }).analyze();
	expect(
		accessibility.violations.filter((v) =>
			["critical", "serious"].includes(v.impact ?? ""),
		),
	).toEqual([]);
	expect(errors).toEqual([]);
});

test("main-board IPO replay isolates disputed limits and trades after source repair", async ({
	page,
}) => {
	const initial = await page.request.post(
		`${apiOrigin}/system-fixture/history/prepare`,
		{ data: stockPreparation },
	);
	expect(initial.ok(), await initial.text()).toBe(true);
	const firstVersion = (await initial.json()).data_version_id;
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));
	async function submit(another: boolean) {
		await page.goto(`${webOrigin}/research/strategies/mainboard_ipo_fixture`);
		await page.getByRole("button", { name: "提交回测", exact: true }).click();
		const form = page.getByRole("dialog", { name: "提交回测" });
		if (another)
			await form.getByRole("button", { name: "开始另一回测" }).click();
		await form.getByLabel("历史请求用途").selectOption("reconstruction");
		await form.getByLabel("策略版本").selectOption("1");
		await form.getByLabel("开始日期").fill("2026-10-08");
		const end = form.getByLabel("结束日期");
		const submitButton = form.getByRole("button", { name: "提交回测", exact: true });
		if (!another) {
			await end.fill("2026-10-19");
			await expect(form.getByText("当前规范数据覆盖至 2026-10-16。")).toBeVisible();
			await expect(form.getByRole("alert")).toContainText("首个尚未覆盖的开市日为 2026-10-19");
			await expect(submitButton).toBeDisabled();
			await expect(form.getByRole("link", { name: "查看本次回测" })).toHaveCount(0);
			await end.fill("2026-10-18");
			await expect(form.getByText("开市区间 2026-10-08 至 2026-10-16。")).toBeVisible();
			await expect(submitButton).toBeEnabled();
		}
		await end.fill(stockPreparation.end);
		await form.getByLabel("初始资金（元）").fill("250000");
		await expect(submitButton).toBeEnabled();
		await submitButton.focus();
		await page.keyboard.press("Enter");
		const link = form.getByRole("link", { name: "查看本次回测" });
		await expect(link).toBeVisible();
		const id = (await link.getAttribute("href"))?.split("/").at(-1);
		await link.click();
		if (!id) throw new Error("missing persisted main-board run");
		return id;
	}
	const uncovered = await page.request.post(`${apiOrigin}/api/v1/backtests/runs`, {
		data: {
			strategy_id: "mainboard_ipo_fixture",
			strategy_version: 1,
			start_date: "2026-10-08",
			end_date: "2026-10-19",
			historical_reconstruction: true,
		},
	});
	expect(uncovered.status(), await uncovered.text()).toBe(422);
	expect(await uncovered.json()).toMatchObject({
		error_code: "BACKTEST_INPUT_REFUSED",
		detail: expect.stringContaining("本次规范数据覆盖至 2026-10-16"),
	});
	const originalId = await submit(false);
	await expect(page.getByTestId("backtest-detail-meta")).toContainText(
		"completed",
		{ timeout: 60000 },
	);
	await page.reload();
	const oldRequest = (
		await (
			await page.request.get(
				`${apiOrigin}/api/v1/backtests/runs/${originalId}/request`,
			)
		).json()
	).data;
	const originalRows = await participationRows(
		page.request,
		apiOrigin,
		originalId,
		oldRequest.participation_summary,
	);
	expect(originalRows).toEqual(
		expect.arrayContaining([
			expect.objectContaining({
				instrument_id: 1001002,
				trade_date: "2026-10-14",
				execution_gap: "unverified_price_limit",
			}),
		]),
	);
	const firstReport = (
		await (
			await page.request.get(
				`${apiOrigin}/api/v1/backtests/runs/${originalId}/report`,
			)
		).json()
	).data;
	expect(
		firstReport.fee_statement.fills.filter(
			(row: { instrument_id: number; trade_date: string }) =>
				row.instrument_id === 1001002 && row.trade_date >= "2026-10-14",
		),
	).toEqual([]);
	expect(
		(
			await page.request.post(`${apiOrigin}/system-fixture/mainboard/repair`)
		).ok(),
	).toBe(true);
	const prepared = await page.request.post(
		`${apiOrigin}/system-fixture/history/prepare`,
		{ data: stockPreparation },
	);
	expect(prepared.ok(), await prepared.text()).toBeTruthy();
	expect((await prepared.json()).data_version_id).not.toBe(firstVersion);
	const newId = await submit(true);
	expect(newId).not.toBe(originalId);
	await expect(page.getByTestId("backtest-detail-meta")).toContainText(
		"completed",
		{ timeout: 60000 },
	);
	await page.reload();
	await page.locator("summary").filter({ hasText: "请求与冻结来源" }).click();
	await page.getByRole("button", { name: "查看逐日明细" }).click();
	const dates = page.getByLabel("逐日参与日期");
	await dates.focus();
	await expect(dates).toBeFocused();
	await dates.fill("2026-10-13");
	await expect(
		page.getByRole("row", { name: /001246.SZ.*无日涨跌幅限制/ }),
	).toBeVisible();
	await dates.fill("2026-10-14");
	await expect(dates).toBeFocused();
	await expect(
		page.getByRole("row", {
			name: /001246.SZ.*涨跌幅 10%.*100 股.*0.01 元.*T\+1/,
		}),
	).toBeVisible();
	const trades = (
		await (
			await page.request.get(
				`${apiOrigin}/api/v1/backtests/runs/${newId}/trades`,
			)
		).json()
	).data;
	expect(
		trades.some(
			(row: { instrument_id: number; entry_date: string }) =>
				row.instrument_id === 1001002 && row.entry_date === "2026-10-08",
		),
	).toBe(true);
	// The second purchase is still open, so it belongs to saved holdings, not closed round trips.
	const report = (
		await (
			await page.request.get(
				`${apiOrigin}/api/v1/backtests/runs/${newId}/report`,
			)
		).json()
	).data;
	// 报告路由带出清单里的引擎版本，比较页据此把新旧报告分开。
	expect(report.engine_version).toBe("0.3.0");
	expect(report.final_account_state.positions).toEqual([
		expect.objectContaining({ instrument_id: 1001002, quantity: 1900 }),
	]);
	const audit = (
		await (
			await page.request.get(
				`${apiOrigin}/api/v1/backtests/runs/${newId}/audit`,
			)
		).json()
	).data;
	expect(
		audit.some(
			(row: {
				trade_date: string;
				instrument_id: number;
				payload: { reason?: string };
			}) =>
				row.trade_date === "2026-10-14" &&
				row.instrument_id === 1001002 &&
				row.payload.reason === "limit_up_no_buy",
		),
		).toBe(true);
		// 引擎 0.2.0 起按提交前已见的参考昨收 13.2 定量：买入 1,800 股。
		// 按执行日收盘 13.0 定量是 1,900 股，那是 0.1.0 的口径。
		expect(audit).toEqual(
			expect.arrayContaining([
				expect.objectContaining({
					trade_date: "2026-10-15",
					instrument_id: 1001002,
					payload: expect.objectContaining({
						decision: "accepted",
						final_quantity: 1800,
					}),
				}),
			]),
		);
		expect(trades).toEqual(
		expect.arrayContaining([
			expect.objectContaining({
				instrument_id: 1001001,
				entry_date: "2026-10-13",
				exit_date: "2026-10-14",
			}),
		]),
	);
	expect(
		(
			await (
				await page.request.get(
					`${apiOrigin}/api/v1/backtests/runs/${originalId}/request`,
				)
			).json()
		).data,
	).toEqual(oldRequest);
	const accessibility = await new AxeBuilder({ page }).analyze();
	expect(
		accessibility.violations.filter((v) =>
			["critical", "serious"].includes(v.impact ?? ""),
		),
	).toEqual([]);
	expect(errors).toEqual([]);
});

test("an unlimited SZSE IPO refuses market orders and reopens the saved reason", async ({
	page,
}) => {
	const prepared = await page.request.post(
		`${apiOrigin}/system-fixture/history/prepare`,
		{
			data: { ...stockPreparation, end: "2026-10-13" },
		},
	);
	expect(prepared.ok(), await prepared.text()).toBeTruthy();
	await page.goto(`${webOrigin}/research/strategies/mainboard_market_fixture`);
	await page.getByRole("button", { name: "提交回测", exact: true }).click();
	const form = page.getByRole("dialog", { name: "提交回测" });
	await form.getByLabel("历史请求用途").selectOption("reconstruction");
	await form.getByLabel("策略版本").selectOption("1");
	await form.getByLabel("开始日期").fill("2026-10-08");
	await form.getByLabel("结束日期").fill("2026-10-13");
	await form.getByLabel("初始资金（元）").fill("250000");
	await form.getByRole("button", { name: "提交回测", exact: true }).click();
	const link = form.getByRole("link", { name: "查看本次回测" });
	await expect(link).toBeVisible();
	const id = (await link.getAttribute("href"))?.split("/").at(-1);
	await link.click();
	await expect(page.getByTestId("backtest-detail-meta")).toContainText(
		"completed",
		{ timeout: 60000 },
	);
	await page.reload();
	const audit = (
		await (
			await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/audit`)
		).json()
	).data;
	expect(audit).toEqual(
		expect.arrayContaining([
			expect.objectContaining({
				trade_date: "2026-10-08",
				instrument_id: 1001002,
				payload: expect.objectContaining({
					decision: "rejected",
					reason: "unsupported_order_type",
					final_quantity: 0,
				}),
			}),
		]),
	);
	const report = (
		await (
			await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/report`)
		).json()
	).data;
	await page.getByRole("tab", { name: "审计证据" }).click();
	const rejection = page
		.locator("details")
		.filter({ hasText: "unsupported_order_type" })
		.first();
	await rejection.locator("summary").focus();
	await page.keyboard.press("Enter");
	await expect(rejection.locator("pre")).toBeVisible();
	await expect(rejection.locator("pre")).toContainText(
		"unsupported_order_type",
	);
	expect(
		report.final_account_state.positions.some(
			(row: { instrument_id: number }) => row.instrument_id === 1001002,
		),
	).toBe(false);
});

test("a report-only index gap preserves the stock account when submitted and reopened", async ({ page }) => {
	const prepared = await page.request.post(`${apiOrigin}/system-fixture/history/prepare`, {
		data: { ...stockPreparation, end: "2026-10-28", trading_from: "2026-10-13", include_fundamentals: false },
	});
	expect(prepared.ok(), await prepared.text()).toBeTruthy();
	const full = (await prepared.json()).data_version_id as string;
	const published = await page.request.post(`${apiOrigin}/system-fixture/mainboard/benchmark-gap`, {
		params: { version_id: full },
	});
	expect(published.ok(), await published.text()).toBeTruthy();
	const gap = (await published.json()).data_version_id as string;
	expect(gap).not.toBe(full);

	async function submit(version: string, another: boolean) {
		await page.goto(`${webOrigin}/research/strategies/mainboard_momentum_fixture`);
		await page.getByRole("button", { name: "提交回测", exact: true }).click();
		const form = page.getByRole("dialog", { name: "提交回测" });
		if (another) await form.getByRole("button", { name: "开始另一回测" }).click();
		await form.getByLabel("历史请求用途").selectOption("reconstruction");
		await form.getByLabel("开始日期").fill("2026-10-14");
		await form.getByLabel("结束日期").fill("2026-10-28");
		const preview = page.waitForResponse((response) => {
			const url = new URL(response.url());
			return (
				url.pathname.endsWith("/historical-coverage") &&
				url.searchParams.get("data_version_id") === version &&
				url.searchParams.get("preview") === "true"
			);
		});
		await form.getByLabel("规范数据版本（选填）").fill(version);
		expect((await (await preview).json()).data).toMatchObject({ data_version_id: version, preview_only: true });
		await form.getByRole("button", { name: "提交回测", exact: true }).click();
		const link = form.getByRole("link", { name: "查看本次回测" });
		await link.click();
		await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", { timeout: 60_000 });
		const id = new URL(page.url()).pathname.split("/").filter(Boolean).at(-1);
		if (!id) throw new Error("Missing reopened stock run ID");
		return id;
	}
	const completeRun = await submit(full, false);
	const gapRun = await submit(gap, true);
	// Publish the restored price through the same preparation entry point as the user.
	const repaired = await page.request.post(`${apiOrigin}/system-fixture/history/prepare`, {
		data: { ...stockPreparation, end: "2026-10-29", trading_from: "2026-10-13", include_fundamentals: false },
	});
	expect(repaired.ok(), await repaired.text()).toBeTruthy();
	const repairedVersion = (await repaired.json()).data_version_id;
	expect([gap, full]).not.toContain(repairedVersion);
	const current = await page.request.get(`${apiOrigin}/api/v1/backtests/historical-coverage`, {
		params: {
			strategy_id: "mainboard_momentum_fixture",
			strategy_version: 1,
			preview: true,
			start_date: "2026-10-14",
			end_date: "2026-10-28",
		},
	});
	expect((await current.json()).data).toMatchObject({ data_version_id: repairedVersion, eligible: true });
	await page.reload();
	const benchmarkGap = /基准 000300\.SH.*2026-10-15/;
	await expect(page.getByText(benchmarkGap).filter({ visible: true }).first()).toBeVisible();
	const coverage = page.getByTestId("backtest-actual-coverage");
	await coverage.locator("summary").click();
	await expect(coverage.getByText(benchmarkGap)).toBeVisible();
	const runNav = async (id: string) =>
		(await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/nav`)).json()).data;
	const completeNav = await runNav(completeRun);
	expect(completeNav.length).toBeGreaterThan(1);
	expect(await runNav(gapRun)).toEqual(completeNav);

	await page.goto(`${webOrigin}/research/backtests`);
	for (const id of [completeRun, gapRun]) {
		await page.getByRole("checkbox", { name: `加入对比 ${id}` }).check();
	}
	await page.getByRole("button", { name: "回测对比" }).click();
	await expect(
		page
			.getByRole("dialog", { name: "回测对比" })
			.getByText(benchmarkGap)
			.filter({ visible: true })
			.first(),
	).toBeVisible();
});
