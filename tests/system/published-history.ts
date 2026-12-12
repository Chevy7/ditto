import { type APIRequestContext, expect, type Locator, type Page } from "@playwright/test";

/** Read small fixture ledgers through the same bounded, identity-bound API as the UI. */
export async function participationRows(
	request: APIRequestContext,
	apiOrigin: string,
	runId: string,
	summary: { identity: string; rows: number },
) {
	const rows: {
		instrument_id: number;
		trade_date: string;
		status: string;
		evaluated: boolean;
		symbol: string;
		execution_rule: string | null;
	}[] = [];
	for (let offset = 0; offset < summary.rows; offset += 100) {
		const response = await request.get(
			`${apiOrigin}/api/v1/backtests/runs/${runId}/participation`,
			{
				params: { identity: summary.identity, offset, limit: 100 },
			},
		);
		expect(response.ok()).toBe(true);
		const page = (await response.json()).data;
		expect(page.identity).toBe(summary.identity);
		expect(page.items.length).toBeLessThanOrEqual(100);
		rows.push(...page.items);
	}
	expect(rows).toHaveLength(summary.rows);
	return rows;
}

export interface HistoricalWindow {
	universe: string;
	asset_class: "stock" | "etf";
	start: string;
	trading_from: string;
	end: string;
}

export function prepareHistory(page: Page, window: HistoricalWindow): Promise<string>;
export function prepareHistory(page: Page, window: HistoricalWindow, error: RegExp): Promise<void>;
export async function prepareHistory(page: Page, window: HistoricalWindow, error?: RegExp): Promise<string | void> {
	const origin = process.env["DITTO_SYSTEM_API_ORIGIN"];
	const result = await page.request.post(`${origin}/system-fixture/history/prepare`, {
		data: { ...window, benchmark: { "000300.SH": 3000001 }, include_fundamentals: window.asset_class === "stock" },
		timeout: 120000,
	});
	const body = await result.text();
	if (error) {
		expect(result.status(), body).toBe(422);
		expect(body).toMatch(error);
	} else {
		expect(result.ok(), body).toBe(true);
		const id: string = JSON.parse(body).data_version_id;
		expect(id).toMatch(/^(?:[a-f0-9]{64}|lake-v2:[a-z0-9_]+:gen-[0-9]+)$/);
		return id;
	}
}

export async function openHistoricalBacktest(
	page: Page,
	strategy: string,
	start: string,
	end: string,
	cash: string,
	again = false,
) {
	await page.goto(`/research/strategies/${strategy}`);
	await page.getByRole("button", { name: "提交回测", exact: true }).click();
	const form = page.getByRole("dialog", { name: "提交回测" });
	if (again) await form.getByRole("button", { name: "开始另一回测" }).click();
	await form.getByLabel("历史请求用途").selectOption("reconstruction");
	await form.getByLabel("策略版本").selectOption("1");
	await form.getByLabel("开始日期").fill(start);
	await form.getByLabel("结束日期").fill(end);
	await form.getByLabel("初始资金（元）").fill(cash);
	return form;
}

export async function expectMissingHistory(page: Page, form: Locator, strategy: string) {
	await expect(form.getByRole("alert")).toContainText("no completed canonical data; prepare data first");
	await expect(form.getByRole("button", { name: "提交回测", exact: true })).toBeDisabled();
	await expect(form.getByRole("link", { name: "查看本次回测" })).toHaveCount(0);
	const runs = await page.request.get(`${process.env["DITTO_SYSTEM_API_ORIGIN"]}/api/v1/backtests/runs`, {
		params: { strategy_id: strategy },
	});
	expect(runs.ok()).toBe(true);
	expect((await runs.json()).data).toHaveLength(0);
}

export async function submitPublishedBacktest(form: Locator, dataVersionId: string) {
	await form.getByLabel("规范数据版本（选填）").fill(dataVersionId);
	const submit = form.getByRole("button", { name: "提交回测", exact: true });
	await expect(submit).toBeEnabled();
	await submit.press("Enter");
	const link = form.getByRole("link", { name: "查看本次回测" });
	await expect(link).toBeVisible();
	const runId = (await link.getAttribute("href"))?.split("/").at(-1);
	if (!runId) throw new Error("missing persisted run");
	await link.click();
	return runId;
}
