import { participationRows, prepareHistory } from "./published-history";
import AxeBuilder from "@axe-core/playwright";
import { readFile } from "node:fs/promises";
import { expect, test, type Page } from "@playwright/test";

const webOrigin = process.env["DITTO_SYSTEM_WEB_ORIGIN"];
const apiOrigin = process.env["DITTO_SYSTEM_API_ORIGIN"];
if (!webOrigin || !apiOrigin) throw new Error("isolated system origins are required");
const preparation = { universe: "etf_decade_fixture", asset_class: "etf", start: "2013-01-01", trading_from: "2014-01-01", end: "2026-11-06" } as const;

const START = "2014-01-01";
const END = "2026-11-06";
const CASH = "1000000";

type Fill = {
	instrument_id: number;
	trade_date: string;
	direction: string;
	quantity: number;
	total_fee: number;
};
type YearlyRow = {
	year: number;
	start_nav: number;
	end_nav: number;
	period_return_pct: number;
	max_drawdown_pct: number;
	trade_count: number;
	total_fees: number;
};
type NavPoint = { trade_date: string; nav: number };

async function submitAwaiting(page: Page, strategy: string, timeout: number) {
	await page.goto(`${webOrigin}/research/strategies/${strategy}`);
	await page.getByRole("button", { name: "提交回测", exact: true }).click();
	const form = page.getByRole("dialog", { name: "提交回测" });
	await form.getByLabel("历史请求用途").selectOption("reconstruction");
	await form.getByLabel("策略版本").selectOption("1");
	await form.getByLabel("开始日期").fill(START);
	await form.getByLabel("结束日期").fill(END);
	await form.getByLabel("初始资金（元）").fill(CASH);
	const submitButton = form.getByRole("button", { name: "提交回测", exact: true });
	await expect(submitButton).toBeEnabled();
	await submitButton.press("Enter");
	const link = form.getByRole("link", { name: "查看本次回测" });
	await expect(link).toBeVisible();
	const id = (await link.getAttribute("href"))?.split("/").at(-1);
	if (!id) throw new Error("missing saved run link");
	await link.click();
	await expect(page.getByTestId("backtest-detail-meta")).toContainText(/completed|failed/, {
		timeout,
	});
	return id;
}

async function request(page: Page, id: string) {
	return (
		(await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/request`)).json())
			.data
	);
}

async function report(page: Page, id: string) {
	return (
		(await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/report`)).json())
			.data
	);
}

async function nav(page: Page, id: string) {
	return (
		(await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/nav`)).json()).data
	) as NavPoint[];
}

test("decade ETF rotation: failed freeze, repair, yearly table, lifecycle exits", async ({ page }) => {
	test.setTimeout(900_000);
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));

	// 缺证冻结：首请求保留失败与冻结身份。
	const originalId = await submitAwaiting(page, "etf_decade_rotation_fixture", 60_000);
	await expect(page.getByTestId("backtest-detail-meta")).toContainText("failed");
	const original = await request(page, originalId);
	expect(original.input_status).toBe("unrecorded");
	expect(original.reason).toContain("prepare data first");
	expect(original.members).toEqual([]);
	await page.reload();
	await prepareHistory(page, preparation, /missing retained fund_adj/);
	await expect(page.getByText(/no completed canonical data; prepare data first/).first()).toBeVisible();

	// 补证后沿原配置新建运行：新身份、父运行可追溯。
	expect((await page.request.post(`${apiOrigin}/system-fixture/decade/repair`)).ok()).toBe(true);
	await prepareHistory(page, preparation);
	await page.getByRole("button", { name: "补证后沿原配置新建运行" }).focus();
	await page.keyboard.press("Enter");
	const next = page.getByRole("link", { name: "打开补证后的新运行" });
	await expect(next).toBeVisible();
	const runId = (await next.getAttribute("href"))?.split("/").at(-1);
	if (!runId) throw new Error("missing repaired run link");
	expect(runId).not.toBe(originalId);
	await next.click();
	await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", {
		timeout: 600_000,
	});
	const repaired = await report(page, runId);
	const newRun = (
		await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${runId}`)).json()
	).data;
	expect(newRun.parent_run_id).toBe(originalId);
	expect((await request(page, originalId)).input_status).toBe("unrecorded");

	// 生命周期参与：晚上市、退市与零成交会话如实入账。
	const saved = await request(page, runId);
	expect(saved.members).toHaveLength(12);
	const participation = await participationRows(page.request, apiOrigin, runId, saved.participation_summary);
	const statusOf = (iid: number, day: string) =>
		participation.find((row) => row.instrument_id === iid && row.trade_date === day)?.status;
	// 稀疏十年日历：开市会话为每月锚点 + 事件日。
	expect(statusOf(2_008_800, "2020-11-09")).toBe("not_listed");
	expect(statusOf(2_008_800, "2020-11-16")).toBe("warmup");
	// 预热按会话数计：晚上市成员在上市后约 60 个会话（约 15 个日历月）后进入。
	expect(statusOf(2_008_800, "2022-06-01")).toBe("eligible");
	expect(statusOf(2_009_941, "2022-07-06")).toBe("zero_volume");
	const exited = participation.filter(
		(row) => row.instrument_id === 2_009_917 && row.status === "delisted",
	);
	const firstExit = exited[0];
	if (!firstExit) throw new Error("missing delisted participation rows");
	// 退出事实日 2015-08-27 后的第一个开市会话是 2015-09-01。
	expect(firstExit.trade_date).toBe("2015-09-01");
	expect(firstExit.execution_rule).toContain("已终止上市 2015-08-27");

	// 页面旅程：请求与冻结来源面板 + 逐日参与行（退市退出说明可见）。
	await page.reload();
	await page.locator("summary").filter({ hasText: "请求与冻结来源" }).focus();
	await page.keyboard.press("Enter");
	await expect(page.getByText(/输入预检通过/)).toBeVisible();
	await page.getByRole("button", { name: "查看逐日明细" }).press("Enter");
	const dates = page.getByLabel("逐日参与日期");
	await dates.fill("2015-09-01");
	await expect(
		page.getByRole("row", { name: /159917\.SZ.*已退出上市.*已终止上市 2015-08-27/ }),
	).toBeVisible();

	// 年度表现表 + 同值导出：2014..2026 共 13 行。
	const yearly = repaired.yearly_performance as YearlyRow[];
	expect(yearly.map((row) => row.year)).toEqual(
		Array.from({ length: 13 }, (_, index) => 2014 + index),
	);
	const fills = repaired.fee_statement.fills as Fill[];
	const feesByYear = new Map<number, number>();
	const tradesByYear = new Map<number, number>();
	for (const fill of fills) {
		const year = Number(fill.trade_date.slice(0, 4));
		feesByYear.set(year, (feesByYear.get(year) ?? 0) + fill.total_fee);
		tradesByYear.set(year, (tradesByYear.get(year) ?? 0) + 1);
	}
	for (const row of yearly) {
		expect(row.trade_count).toBe(tradesByYear.get(row.year) ?? 0);
		// 服务端按年合计 total_fee（保留两位）：对账同源逐笔账单之和。
		expect(row.total_fees).toBeCloseTo(feesByYear.get(row.year) ?? 0, 2);
	}
	const row2022 = yearly.find((row) => row.year === 2022);
	if (!row2022) throw new Error("missing 2022 yearly row");
	await page.getByRole("tab", { name: "收益报告" }).click();
	const yearlyTable = page.getByRole("table", { name: "年度表现" });
	await expect(yearlyTable).toBeVisible();
	await expect(yearlyTable.locator("tbody tr")).toHaveCount(13);
	await expect(yearlyTable.getByRole("row", { name: /2022/ })).toContainText(
		String(row2022.trade_count),
	);
	const yearlyDownload = page.waitForEvent("download");
	await page.getByRole("button", { name: "导出年度 CSV" }).focus();
	await page.keyboard.press("Enter");
	const yearlyPath = await (await yearlyDownload).path();
	if (!yearlyPath) throw new Error("yearly csv missing");
	const yearlyCsv = await readFile(yearlyPath, "utf8");
	const yearlyLines = yearlyCsv.trimEnd().split(/\r?\n/);
	expect(yearlyLines[0]).toBe(`# run_id=${runId}`);
	expect(yearlyLines[2]).toBe(
		"year,start_nav,end_nav,period_return_pct,max_drawdown_pct,trade_count,total_fees_cny",
	);
	expect(yearlyLines).toHaveLength(3 + 13);
	const csv2022 = yearlyLines.find((line) => line.startsWith("2022,"));
	if (!csv2022) throw new Error("missing 2022 csv row");
	expect(csv2022).toContain(`,${row2022.trade_count},`);

	// 成交 CSV 与页面同一读取结果；退市成员退出前买入、退出日后无卖出。
	await page.getByRole("tab", { name: "成交" }).click();
	const tradesDownload = page.waitForEvent("download");
	await page.getByRole("button", { name: "导出成交 CSV" }).focus();
	await page.keyboard.press("Enter");
	const tradesPath = await (await tradesDownload).path();
	if (!tradesPath) throw new Error("trades csv missing");
	const tradesCsv = await readFile(tradesPath, "utf8");
	const tradesLines = tradesCsv.trimEnd().split(/\r?\n/);
	expect(tradesLines[0]).toBe(`# run_id=${runId}`);
	expect(tradesLines.length).toBeGreaterThan(3);
	const terminatedFills = fills.filter((fill) => fill.instrument_id === 2_009_917);
	expect(terminatedFills.some((fill) => fill.direction === "buy" && fill.trade_date < "2015-08-27")).toBe(
		true,
	);
	expect(
		terminatedFills.some((fill) => fill.trade_date >= "2015-08-27"),
	).toBe(false);
	expect(
		fills.some(
			(fill) => fill.instrument_id === 2_009_941 && fill.trade_date === "2022-07-06",
		),
	).toBe(false);

	// 折算与分红事实随报告可追溯。
	expect(repaired.dividend_statement.conversions).toEqual([
		expect.objectContaining({ instrument_id: 2_009_941, ratio: 4.0, effective_date: "2022-07-05" }),
	]);
	expect(
		repaired.dividend_statement.events.some(
			(event: { instrument_id: number; ex_date: string }) =>
				event.instrument_id === 2_009_901 && event.ex_date === "2015-06-09",
		),
	).toBe(true);

	const accessibility = await new AxeBuilder({ page }).analyze();
	expect(accessibility.violations.filter((v) => ["critical", "serious"].includes(v.impact ?? ""))).toEqual([]);
	expect(errors).toEqual([]);
});

test("decade ETF trend: signal/equity/holding continuity across conversion, halt and band change", async ({ page }) => {
	test.setTimeout(900_000);
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));

	const runId = await submitAwaiting(page, "etf_decade_trend_fixture", 600_000);
	await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed");
	const repaired = await report(page, runId);

	// 净值逐会话连续：折算、停牌与限幅日不产生空洞、零值或虚构跳变。
	// 会话=月度锚点+事件日：2022 年 7 月为 01/04/05/06/07/11（07-08 周五非本车道会话）。
	const navSeries = await nav(page, runId);
	const byDate = new Map(navSeries.map((point) => [point.trade_date, point.nav]));
	for (const day of ["2022-07-01", "2022-07-04", "2022-07-05", "2022-07-06", "2022-07-07", "2022-07-11"]) {
		const value = byDate.get(day);
		expect(value, `nav on ${day}`).toBeDefined();
		expect(Number.isFinite(value)).toBe(true);
		expect(value).toBeGreaterThan(0);
	}
	// 折算跨日：份额 ×4 与价格 ÷4 相互抵消，权益连续（相邻日净值变化温和）。
	const around = ["2022-07-04", "2022-07-05", "2022-07-06"].map((day) => byDate.get(day));
	const [preSplit, splitDay, postSplit] = around;
	if (
		preSplit === undefined ||
		splitDay === undefined ||
		postSplit === undefined
	) {
		throw new Error("missing nav around the conversion");
	}
	expect(Math.abs(splitDay / preSplit - 1)).toBeLessThan(0.1);
	expect(Math.abs(postSplit / splitDay - 1)).toBeLessThan(0.1);
	// 零成交会话不虚构任何成交；折算事实只记录一次。
	const fills = repaired.fee_statement.fills as Fill[];
	expect(
		fills.some(
			(fill) => fill.instrument_id === 2_009_941 && fill.trade_date === "2022-07-06",
		),
	).toBe(false);
	expect(repaired.dividend_statement.conversions).toHaveLength(1);
	// 折算后仍继续调仓：最终持仓量只验证为正整数份额（换手会打破整手关系）。
	const positions = repaired.final_account_state.positions as { instrument_id: number; quantity: number }[];
	const converted = positions.find((position) => position.instrument_id === 2_009_941);
	if (converted) {
		expect(Number.isInteger(converted.quantity)).toBe(true);
		expect(converted.quantity).toBeGreaterThan(0);
	}

	// 年度表现表在该策略同样可用（收益报告页）。
	await page.getByRole("tab", { name: "收益报告" }).click();
	const yearlyTable = page.getByRole("table", { name: "年度表现" });
	await expect(yearlyTable).toBeVisible();
	await expect(yearlyTable.locator("tbody tr").first()).toContainText("2014");

	const accessibility = await new AxeBuilder({ page }).analyze();
	expect(accessibility.violations.filter((v) => ["critical", "serious"].includes(v.impact ?? ""))).toEqual([]);
	expect(errors).toEqual([]);
});
