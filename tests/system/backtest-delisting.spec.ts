import {
	expectMissingHistory,
	openHistoricalBacktest,
	participationRows,
	prepareHistory,
	submitPublishedBacktest,
} from "./published-history";
import { readFile } from "node:fs/promises";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const apiOrigin = process.env["DITTO_SYSTEM_API_ORIGIN"];
if (!apiOrigin) throw new Error("isolated system origins are required");

type Fill = { instrument_id: number; trade_date: string; direction: string; quantity: number; price: number };

async function request(page: Page, id: string) {
	return (await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/request`)).json()).data;
}

async function report(page: Page, id: string) {
	return (await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/report`)).json()).data;
}

function exitHeld(result: { final_account_state?: { positions?: { instrument_id: number; quantity: number; market_value: number }[]; cash_available: number; nav: number } }, instrumentId: number) {
	const state = result.final_account_state;
	if (!state) throw new Error("missing final account state");
	const held = (state.positions ?? []).find(position => position.instrument_id === instrumentId);
	if (!held) throw new Error(`missing exit-held position ${instrumentId}`);
	expect(state.nav).toBeCloseTo(
		(state.positions ?? []).reduce((sum, position) => sum + position.market_value, 0) + state.cash_available,
		6,
	);
	return held;
}

test("delisted holding survives exit with evidenced anchor; missing final-status evidence recovers along the original config", async ({ page }) => {
	const errors: string[] = [];
	page.on("pageerror", error => errors.push(error.message));
	const preparation = { universe: "delisting_fixture", asset_class: "stock", start: "2017-06-01", trading_from: "2017-07-03", end: "2017-07-10" } as const;
	const form = await openHistoricalBacktest(page, preparation.universe, preparation.trading_from, preparation.end, "1000000");
	await prepareHistory(page, preparation, /unknown stock status.*1005603.*2017-07/);
	await expectMissingHistory(page, form, preparation.universe);
	expect((await page.request.post(`${apiOrigin}/system-fixture/delisting/repair-status`)).ok()).toBe(true);
	const version = await prepareHistory(page, preparation);
	const runId = await submitPublishedBacktest(form, version);
	await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", { timeout: 60000 });

	// The frozen exit fact is traceable in the saved daily participation.
	const saved = await request(page, runId);
	expect(saved.data_version_id).toBe(version);
	const rows = await participationRows(page.request, apiOrigin, runId, saved.participation_summary);
	const delistedDays = rows.filter(
		(row: { instrument_id: number; status: string; execution_rule: string | null }) =>
			row.instrument_id === 1005603 && row.status === "delisted",
	);
	expect(delistedDays.map((row: { trade_date: string }) => row.trade_date)).toEqual(["2017-07-07", "2017-07-10"]);
	for (const row of delistedDays)
		expect(row.execution_rule).toContain("已退出上市 2017-07-07; 持仓保留, 估值锚定 2017-07-06 收盘 1.7 元; 无退市清算会计证据");

	const result = await report(page, runId);
	const fills: Fill[] = result.fee_statement.fills;
	const entry = fills.filter(fill => fill.instrument_id === 1005603);
	expect(entry.some(fill => fill.direction === "buy" && fill.trade_date === "2017-07-03")).toBe(true);
	// Before the exit the stock still trades: rebalancing sells are honest.
	expect(entry.some(fill => fill.direction === "sell" && fill.trade_date < "2017-07-07")).toBe(true);
	// On and after the frozen exit day there is no market: no sell can fill
	// and none is invented.
	expect(entry.some(fill => fill.direction === "sell" && fill.trade_date >= "2017-07-07")).toBe(false);
	expect(fills.some(fill => fill.instrument_id === 1007561 && fill.direction === "buy")).toBe(true);

	const held = exitHeld(result, 1005603);
	expect(held.quantity).toBe(
		entry.reduce(
			(sum, fill) => sum + (fill.direction === "buy" ? fill.quantity : -fill.quantity),
			0,
		),
	);
	expect(held.market_value).toBeCloseTo(held.quantity * 1.7, 6);

	await page.reload();
	await page.locator("summary").filter({ hasText: "请求与冻结来源" }).press("Enter");
	await page.getByRole("button", { name: "查看逐日明细" }).press("Enter");
	const dates = page.getByLabel("逐日参与日期");
	await dates.fill("2017-07-07");
	const exitRow = page.getByRole("row", { name: /000033\.SZ.*已退出上市 2017-07-07; 持仓保留, 估值锚定 2017-07-06 收盘 1\.7 元/ });
	await expect(exitRow).toBeVisible();
	// The bounded ledger is keyboard-scrollable by design; a full-page raster
	// clips it, so bring the row fully into view the way a reading user would.
	await exitRow.scrollIntoViewIfNeeded();
	await page.screenshot({ path: test.info().outputPath("delisting-exit-note.png"), fullPage: true });
	await dates.focus();
	await expect(dates).toBeFocused();

	await page.getByRole("button", { name: "导出报告", exact: true }).click();
	const downloaded = page.waitForEvent("download");
	await page.getByRole("button", { name: "下载 JSON", exact: true }).press("Enter");
	const path = await (await downloaded).path();
	if (!path) throw new Error("export missing");
	const exported = JSON.parse(await readFile(path, "utf8"));
	expect(exported.request.runId).toBe(runId);
	expect(exported.request.participationSummary).toEqual((await request(page, runId)).participation_summary);
	await page.keyboard.press("Escape");
	await expect(page.getByRole("button", { name: "导出报告", exact: true })).toBeFocused();
	expect((await new AxeBuilder({ page }).analyze()).violations.filter(v => ["critical", "serious"].includes(v.impact ?? ""))).toEqual([]);
	expect(errors).toEqual([]);
});

test("a missing exit fact blocks submission until its source is repaired", async ({ page }) => {
	const errors: string[] = [];
	page.on("pageerror", error => errors.push(error.message));
	const preparation = { universe: "delisting_exit_fact_fixture", asset_class: "stock", start: "2016-04-01", trading_from: "2016-05-09", end: "2016-05-16" } as const;
	const form = await openHistoricalBacktest(page, preparation.universe, preparation.trading_from, preparation.end, "1000000");
	await prepareHistory(page, preparation, /stock_daily gap lacks a verified source pull.*1005762.*2016-05-13/);
	await expectMissingHistory(page, form, preparation.universe);
	await page.screenshot({ path: test.info().outputPath("delisting-exit-fact-refused.png"), fullPage: true });
	expect((await page.request.post(`${apiOrigin}/system-fixture/delisting/repair-exit-fact`)).ok()).toBe(true);
	const version = await prepareHistory(page, preparation);
	const runId = await submitPublishedBacktest(form, version);
	await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", { timeout: 60000 });

	const saved = await request(page, runId);
	expect(saved).toMatchObject({
		data_version_id: version, rebalance_freq: "monthly", decision_dates: ["2016-05-09"],
	});
	const rows = await participationRows(page.request, apiOrigin, runId, saved.participation_summary);
	const delistedDays = rows.filter(
		(row: { instrument_id: number; status: string; execution_rule: string | null }) =>
			row.instrument_id === 1005762 && row.status === "delisted",
	);
	expect(delistedDays.map((row: { trade_date: string }) => row.trade_date)).toEqual(["2016-05-13", "2016-05-16"]);
	for (const row of delistedDays)
		expect(row.execution_rule).toContain("已退出上市 2016-05-13; 持仓保留, 估值锚定 2016-05-12 收盘 4.4 元; 无退市清算会计证据");

	const result = await report(page, runId);
	const fills: Fill[] = result.fee_statement.fills;
	const entry = fills.filter(fill => fill.instrument_id === 1005762);
	expect(entry.length).toBeGreaterThan(0);
	expect(entry.every(fill => fill.direction === "buy")).toBe(true);
	const held = exitHeld(result, 1005762);
	expect(held.quantity).toBe(entry.reduce((sum, fill) => sum + fill.quantity, 0));
	expect(held.market_value).toBeCloseTo(held.quantity * 4.4, 6);

	expect(errors).toEqual([]);
});
