import {
	expectMissingHistory,
	openHistoricalBacktest,
	prepareHistory,
	submitPublishedBacktest,
} from "./published-history";
import { readFile } from "node:fs/promises";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const apiOrigin = process.env["DITTO_SYSTEM_API_ORIGIN"];
if (!apiOrigin) throw new Error("isolated system origins are required");
const preparation = { universe: "status_fixture", asset_class: "stock", start: "2014-10-01", trading_from: "2014-10-20", end: "2014-10-24" } as const;

async function request(page: Page, id: string) {
    return (await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/request`)).json()).data;
}

test("unknown state requires source repair; a verified quote gap can publish before halted holdings and ST facts are reconfirmed", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", error => errors.push(error.message));
    const form = await openHistoricalBacktest(page, preparation.universe, preparation.trading_from, preparation.end, "1000000");
    await prepareHistory(page, preparation, /unknown stock status.*1007561.*2014/);
    await expectMissingHistory(page, form, preparation.universe);
    expect((await page.request.post(`${apiOrigin}/system-fixture/status/repair-status`)).ok()).toBe(true);
    const gapVersion = await prepareHistory(page, preparation);
    const missingId = await submitPublishedBacktest(form, gapVersion);
    await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", { timeout: 60000 });
    const missing = await request(page, missingId);
    expect(missing.data_version_id).toBe(gapVersion);
    expect((await page.request.post(`${apiOrigin}/system-fixture/status/repair-quote`)).ok()).toBe(true);
    const repairedVersion = await prepareHistory(page, preparation);
    expect(repairedVersion).not.toBe(gapVersion);
    const repaired = await openHistoricalBacktest(page, preparation.universe, preparation.trading_from, preparation.end, "1000000", true);
    const id = await submitPublishedBacktest(repaired, repairedVersion);
    expect(id).not.toBe(missingId);
    await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", { timeout: 60000 });
    await page.reload();
    await page.locator("summary").filter({ hasText: "请求与冻结来源" }).press("Enter");
    await page.getByRole("button", { name: "查看逐日明细" }).press("Enter");
    const dates = page.getByLabel("逐日参与日期");
    await dates.fill("2014-10-21");
    await expect(page.getByRole("row", { name: /000001.SZ.*已确认停牌.*停牌估值 10(?:\.0)? 元.*2014-10-20/ })).toBeVisible();
    await expect(page.getByRole("row", { name: /002001.SZ.*涨跌幅 5%.*ST 风险警示/ })).toBeVisible();
    await dates.focus();
    await dates.fill("2014-10-23");
    await expect(dates).toBeFocused();
    await expect(page.getByRole("row", { name: /002001.SZ.*零成交/ })).toBeVisible();
    const report = (await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/report`)).json()).data;
    const fills = report.fee_statement.fills;
    expect(fills.some((fill: { instrument_id: number; trade_date: string; direction: string }) => fill.instrument_id === 1007561 && fill.trade_date === "2014-10-20" && fill.direction === "buy")).toBe(true);
    expect(fills.some((fill: { instrument_id: number; trade_date: string }) => fill.instrument_id === 1007561 && ["2014-10-21", "2014-10-22"].includes(fill.trade_date))).toBe(false);
    expect(fills.some((fill: { instrument_id: number; trade_date: string; direction: string }) => fill.instrument_id === 1007561 && fill.trade_date >= "2014-10-23" && fill.direction === "sell")).toBe(true);
    expect(fills.some((fill: { instrument_id: number; trade_date: string }) => fill.instrument_id === 1007562 && fill.trade_date === "2014-10-23")).toBe(false);
    await page.getByRole("button", { name: "导出报告", exact: true }).click();
    const downloaded = page.waitForEvent("download");
    await page.getByRole("button", { name: "下载 JSON", exact: true }).press("Enter");
    const path = await (await downloaded).path();
    if (!path) throw new Error("export missing");
    const exported = JSON.parse(await readFile(path, "utf8"));
    expect(exported.request.runId).toBe(id);
    expect(exported.request.participationSummary).toEqual((await request(page, id)).participation_summary);
    expect((await request(page, id)).data_version_id).toBe(repairedVersion);
    expect(await request(page, missingId)).toEqual(missing);
    await page.keyboard.press("Escape");
    await expect(page.getByRole("button", { name: "导出报告", exact: true })).toBeFocused();
    expect((await new AxeBuilder({ page }).analyze()).violations.filter(v => ["critical", "serious"].includes(v.impact ?? ""))).toEqual([]);
    expect(errors).toEqual([]);
});
