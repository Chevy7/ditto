import {
	expectMissingHistory,
	openHistoricalBacktest,
	prepareHistory,
	submitPublishedBacktest,
} from "./published-history";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const apiOrigin = process.env["DITTO_SYSTEM_API_ORIGIN"];
if (!apiOrigin) throw new Error("isolated system origins are required");
const preparation = { universe: "etf_history_fixture", asset_class: "etf", start: "2020-06-01", trading_from: "2020-08-21", end: "2020-08-26" } as const;

async function saved(page: Page, id: string | undefined, resource: string) {
	const response = await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/${resource}`);
	expect(response.ok()).toBe(true);
	return (await response.json()).data;
}

test("six ETF categories refuse a missing historical declaration, recover and reread exact dated fills", async ({ page }) => {
	const strategy = "etf_history_market_fixture";
	const form = await openHistoricalBacktest(page, strategy, "2020-08-21", "2020-08-26", "1000000");
	await prepareHistory(page, preparation, /missing\/ambiguous ETF rule.*2008006.*2020-08-21.*trading_category/);
	await expectMissingHistory(page, form, strategy);
	expect((await page.request.post(`${apiOrigin}/system-fixture/etf-history/repair`)).ok()).toBe(true);
	const version = await prepareHistory(page, preparation);
	const id = await submitPublishedBacktest(form, version);
	await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", { timeout: 60000 });
	await page.reload();
	await page.locator("summary").filter({ hasText: "请求与冻结来源" }).click();
	await page.getByRole("button", { name: "查看逐日明细" }).press("Enter");
	const dates = page.getByLabel("逐日参与日期");
	await dates.focus();
	await dates.fill("2020-08-21");
	await expect(dates).toBeFocused();
	await expect(page.getByRole("row", { name: /159915.SZ.*股票 ETF.*涨跌幅 10%.*100 份.*0.001 元.*T\+1/ })).toBeVisible();
	await dates.fill("2020-08-24");
	await expect(page.getByRole("row", { name: /159915.SZ.*涨跌幅 20%/ })).toBeVisible();
	for (const category of ["债券 ETF", "黄金 ETF", "跨境 ETF", "货币 ETF", "商品期货 ETF"]) {
		await expect(page.getByRole("row", { name: new RegExp(`${category}.*T\\+0`) })).toBeVisible();
	}
	const request = await saved(page, id, "request");
	expect(request.data_version_id).toBe(version);
	expect(request.members).toHaveLength(6);
	expect(request.start_date).toBe("2020-08-21");
	expect(request.end_date).toBe("2020-08-26");
	expect(request.sources.some((s: { dataset: string; source: string; verified: boolean }) => s.dataset === "etf_reference" && s.source === "config" && s.verified)).toBe(true);
	const report = await saved(page, id, "report");
	const fills = report.fee_statement.fills;
	for (let iid = 2008001; iid <= 2008006; iid++) {
		expect(fills.some((f: { instrument_id: number; quantity: number }) => f.instrument_id === iid && f.quantity > 0)).toBe(true);
	}
	expect(fills.every((f: { stamp_duty: number; transfer_fee: number }) => f.stamp_duty === 0 && f.transfer_fee === 0)).toBe(true);
	const accessibility = await new AxeBuilder({ page }).analyze();
	expect(accessibility.violations.filter((v) => ["critical", "serious"].includes(v.impact ?? ""))).toEqual([]);
});

test("ETF historical order ceilings and exchange close sessions reach saved rejection evidence", async ({ page }) => {
	expect((await page.request.post(`${apiOrigin}/system-fixture/etf-history/repair`)).ok()).toBe(true);
	const version = await prepareHistory(page, preparation);
	const marketForm = await openHistoricalBacktest(page, "etf_history_market_fixture", preparation.trading_from, preparation.end, "10000000000");
	const huge = await submitPublishedBacktest(marketForm, version);
	await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", { timeout: 60000 });
	const rejected = await saved(page, huge, "audit");
	for (let iid = 2008001; iid <= 2008006; iid++) {
		expect(rejected.some((r: { instrument_id: number; payload: { reason?: string } }) => r.instrument_id === iid && r.payload.reason === "order_quantity_exceeds_dated_maximum")).toBe(true);
	}
	const closeForm = await openHistoricalBacktest(page, "etf_history_market_on_close_fixture", preparation.trading_from, preparation.end, "1000000");
	const close = await submitPublishedBacktest(closeForm, version);
	await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", { timeout: 60000 });
	await page.reload();
	const audit = await saved(page, close, "audit");
	for (const iid of [2008002, 2008003, 2008004, 2008005]) {
		expect(audit.some((r: { instrument_id: number; payload: { reason?: string } }) => r.instrument_id === iid && r.payload.reason === "unsupported_order_type")).toBe(true);
	}
	const report = await saved(page, close, "report");
	for (const iid of [2008001, 2008006]) {
		expect(report.fee_statement.fills.some((f: { instrument_id: number }) => f.instrument_id === iid)).toBe(true);
	}
	await page.getByRole("tab", { name: "审计证据" }).click();
	const reason = page.locator("details").filter({ hasText: "unsupported_order_type" }).first();
	await reason.locator("summary").focus();
	await page.keyboard.press("Enter");
	await expect(reason.locator("pre")).toBeVisible();
});
