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
const preparation = { universe: "star_fixture", asset_class: "stock", start: "2019-06-01", trading_from: "2019-07-19", end: "2019-07-30" } as const;

async function repairHistory(page: Page) {
	expect((await page.request.post(`${apiOrigin}/system-fixture/star/repair`)).ok()).toBe(true);
	return prepareHistory(page, preparation);
}

async function submit(page: Page, start: string, end: string, kind = "market_on_close", cash = "250123") {
	const version = await repairHistory(page);
	const form = await openHistoricalBacktest(page, `star_${kind}_fixture`, start, end, cash);
	return submitPublishedBacktest(form, version);
}

test("STAR opening rejects stale bands, recovers with a new snapshot and exports dated execution", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const strategy = "star_market_on_close_fixture";
    const form = await openHistoricalBacktest(page, strategy, preparation.trading_from, preparation.end, "250123");
    await expectMissingHistory(page, form, strategy);
    const disputedVersion = await prepareHistory(page, preparation);
    const originalId = await submitPublishedBacktest(form, disputedVersion);
    await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", { timeout: 60000 });
    const original = (await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${originalId}/request`)).json()).data;
    expect(original.data_version_id).toBe(disputedVersion);
    const disputedRows = await participationRows(page.request, apiOrigin, originalId, original.participation_summary);
    expect(disputedRows).toContainEqual(expect.objectContaining({
        trade_date: "2019-07-29", instrument_id: 1006881, execution_gap: "unverified_price_limit",
    }));
    const repairedVersion = await repairHistory(page);
    expect(repairedVersion).not.toBe(disputedVersion);
    const repaired = await openHistoricalBacktest(page, strategy, preparation.trading_from, preparation.end, "250123", true);
    const id = await submitPublishedBacktest(repaired, repairedVersion);
    expect(id).not.toBe(originalId);
    await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", { timeout: 60000 });
    await page.reload();
    await page.locator("summary").filter({ hasText: "请求与冻结来源" }).press("Enter");
    await page.getByRole("button", { name: "查看逐日明细" }).press("Enter");
    const dates = page.getByLabel("逐日参与日期");
    await dates.fill("2019-07-19");
    await expect(page.getByRole("row", { name: /688001.SH.*尚未上市/ })).toBeVisible();
    await dates.fill("2019-07-26");
    await expect(page.getByRole("row", { name: /688001.SH.*star.*无日涨跌幅限制.*100000 股.*50000 股.*200 股起.*递增 1 股/ })).toBeVisible();
    await dates.focus();
    await dates.fill("2019-07-29");
    await expect(dates).toBeFocused();
    await expect(page.getByRole("row", { name: /688001.SH.*2019-07-29.*涨跌幅 20%.*0.01 元.*T\+1/ })).toBeVisible();
    const report = (await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/report`)).json()).data;
    const fills = report.fee_statement.fills;
    expect(fills.some((fill: { quantity: number }) => fill.quantity >= 200 && fill.quantity % 100 !== 0)).toBe(true);
    expect(fills.every((fill: { trade_date: string }) => fill.trade_date >= "2019-07-22")).toBe(true);
    let cash = 250123;
    for (const fill of fills) {
        const amount = fill.price * fill.quantity;
        expect(fill.stamp_duty).toBeCloseTo(fill.direction === "sell" ? amount * 0.001 : 0, 8);
        expect(fill.transfer_fee).toBeCloseTo(amount * 0.00002, 8);
        cash += (fill.direction === "buy" ? -amount : amount) - fill.total_fee;
    }
    expect(report.fee_statement.final_cash).toBeCloseTo(cash, 8);
    const audit = (await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/audit`)).json()).data;
    expect(audit.some((row: { trade_date: string; instrument_id: number; payload: { reason?: string } }) => row.trade_date === "2019-07-29" && row.instrument_id === 1006881 && row.payload.reason === "limit_up_no_buy")).toBe(true);
    await page.screenshot({ path: test.info().outputPath("star-opening.png"), fullPage: true });
    await page.getByRole("button", { name: "导出报告", exact: true }).click();
    const downloadPromise = page.waitForEvent("download");
    await page.getByRole("button", { name: "下载 JSON", exact: true }).press("Enter");
    const path = await (await downloadPromise).path();
    if (!path) throw new Error("export missing");
    const exported = JSON.parse(await readFile(path, "utf8"));
    expect(exported.report.feeStatement.finalCash).toBe(report.fee_statement.final_cash);
    expect(exported.report.feeStatement.fills.length).toBe(fills.length);
    const saved = (await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/request`)).json()).data;
    expect(saved.data_version_id).toBe(repairedVersion);
    expect(exported.request.runId).toBe(id);
    expect(exported.request.frozenAt).toBe(saved.frozen_at);
    expect(exported.request.sources.map((row: { snapshotId: string }) => row.snapshotId)).toEqual(saved.sources.map((row: { snapshot_id: string }) => row.snapshot_id));
    expect(exported.request.sources.length).toBeGreaterThan(0);
    expect(exported.request.participationSummary).toEqual(saved.participation_summary);
    const participation = await participationRows(page.request, apiOrigin, saved.run_id, saved.participation_summary);
    const rowOn = (day: string) => participation.find((row) => row.trade_date === day && row.symbol === "688001.SH");
    expect(rowOn("2019-07-19")).toMatchObject({ status: "not_listed", execution_rule: null });
    expect(rowOn("2019-07-22")).toMatchObject({ status: "warmup" });
    expect(rowOn("2019-07-26")?.execution_rule).toMatch(/star\/2019-07-22.*无日涨跌幅限制/);
    expect(rowOn("2019-07-29")?.execution_rule).toMatch(/star\/2019-07-29.*涨跌幅 20%.*100000 股.*50000 股.*200 股起.*递增 1 股.*规则依据 docs\/evidence\/star-rules-755.md/);
    expect((await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${originalId}/request`)).json()).data).toEqual(original);
    const accessibility = await new AxeBuilder({ page }).analyze();
    expect(accessibility.violations.filter((v) => ["critical", "serious"].includes(v.impact ?? ""))).toEqual([]);
    expect(errors).toEqual([]);
});

test("STAR IPO also supports the daily market-order model before the sixth session", async ({ page }) => {
    const id = await submit(page, "2019-07-22", "2019-07-26", "market");
    await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", { timeout: 60000 });
    await page.reload();
    const report = (await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/report`)).json()).data;
    expect(report.fee_statement.fills.length).toBeGreaterThan(0);
    expect(report.fee_statement.fills.every((fill: { quantity: number }) => fill.quantity <= 50000)).toBe(true);
});

for (const [cash, reason] of [["1000", "order_quantity_below_dated_minimum"], ["100000000", "order_quantity_exceeds_dated_maximum"]] as const) {
    test(`STAR invalid quantity persists ${reason} without fills`, async ({ page }) => {
        const id = await submit(page, "2019-07-23", "2019-07-26", "market_on_close", cash);
        await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", { timeout: 60000 });
        await page.reload();
        const audit = (await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/audit`)).json()).data;
        expect(audit.some((row: { payload: { reason?: string; final_quantity?: number } }) => row.payload.reason === reason && row.payload.final_quantity === 0)).toBe(true);
        const report = (await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/report`)).json()).data;
        expect(report.fee_statement.fills).toEqual([]);
        await page.getByRole("tab", { name: "审计证据" }).click();
        const rejection = page.locator("details").filter({ hasText: reason }).first();
        await rejection.locator("summary").focus();
        await page.keyboard.press("Enter");
        await expect(rejection.locator("pre")).toBeVisible();
    });
}
