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
const webOrigin = process.env["DITTO_SYSTEM_WEB_ORIGIN"];
if (!webOrigin || !apiOrigin) throw new Error("isolated system origins are required");
const preparation = { universe: "etf_share_conversions_fixture", asset_class: "etf", start: "2022-05-16", trading_from: "2022-07-01", end: "2022-07-08" } as const;
const CONVERSION_ID = "2008941:2022-07-05";

async function saved(page: Page, id: string | undefined, resource: string) {
	const response = await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/${resource}`);
	expect(response.ok()).toBe(true);
	return (await response.json()).data;
}

type Fill = {
	trade_date: string;
	instrument_id: number;
	direction: "buy" | "sell";
	quantity: number;
	price: number;
	total_fee: number;
};
type Entry = { event_id: string; day: string; kind: string; amount: number; quantity: number };

test("declared split rescales holdings, halts without fills and resumes at the new price", async ({
	page,
}) => {
	test.setTimeout(120000);
	const strategy = "etf_share_conversions_fixture";
	const form = await openHistoricalBacktest(page, strategy, "2022-07-01", "2022-07-08", "1950000");
	await prepareHistory(page, preparation, /corporate action requires cash\/share accounting.*2008941.*2022-07-05/);
	await expectMissingHistory(page, form, strategy);
	await page.screenshot({ path: test.info().outputPath("conversion-refused.png"), fullPage: true });
	expect((await page.request.post(`${apiOrigin}/system-fixture/share-conversions/repair`)).ok()).toBe(true);
	const version = await prepareHistory(page, preparation);
	const id = await submitPublishedBacktest(form, version);
	await expect(page.getByTestId("backtest-detail-meta")).toContainText("completed", {
		timeout: 60000,
	});
	// Recharts measures its container then animates the line in (~1.5s);
	// under load both lag the status flip, so settle before the evidence shot.
	await page.waitForTimeout(3000);
	await page.screenshot({ path: test.info().outputPath("conversion-completed.png"), fullPage: true });

	const request = await saved(page, id, "request");
	expect(request.data_version_id).toBe(version);
	expect(
		request.sources.some(
			(s: { dataset: string; source: string; verified: boolean }) =>
				s.dataset === "etf_share_conversions" && s.source === "config" && s.verified,
		),
	).toBe(true);
	const report = await saved(page, id, "report");
	const statement = report.dividend_statement;
	expect(statement.conversions).toHaveLength(1);
	expect(statement.conversions[0]).toMatchObject({
		event_id: CONVERSION_ID,
		instrument_id: 2008941,
		source_ticker: "159941.SZ",
		announcement_date: "2022-06-29",
		effective_date: "2022-07-05",
		ratio: 4,
	});
	expect(statement.entries.filter((e: Entry) => e.kind === "share_conversion")).toHaveLength(1);

	// 3. Hand-recompute shares, cost and NAV from the actual fills and entries.
	const fills: Fill[] = report.fee_statement.fills;
	const etf = 2008941;
	const buy = fills.find((fill) => fill.instrument_id === etf && fill.direction === "buy");
	if (!buy) throw new Error("expected a pre-split purchase fill");
	expect(buy).toMatchObject({ trade_date: "2022-07-01", price: 2.384 });
	const entry = statement.entries.find(
		(e: Entry) => e.kind === "share_conversion" && e.event_id === CONVERSION_ID,
	);
	expect(entry.day).toBe("2022-07-05");
	expect(entry.quantity).toBe(buy.quantity * 3);
	let cash = 1_950_000;
	const positions = new Map<number, number>();
	// Cost moves with each fill at its own price. A conversion adds shares at
	// zero cost, so it re-spreads the existing cost over four times the shares.
	const costs = new Map<number, number>();
	const conversionEntry = statement.entries.find(
		(e: Entry) => e.kind === "share_conversion",
	);
	for (const day of statement.balances) {
		// Conversions settle before the session's fills.
		if (conversionEntry && conversionEntry.day === day.trade_date) {
			const converted = statement.conversions[0].instrument_id;
			positions.set(converted, (positions.get(converted) ?? 0) + conversionEntry.quantity);
		}
		for (const fill of fills.filter((f) => f.trade_date === day.trade_date)) {
			const signed = fill.direction === "buy" ? fill.quantity : -fill.quantity;
			const held = positions.get(fill.instrument_id) ?? 0;
			const cost = costs.get(fill.instrument_id) ?? 0;
			costs.set(
				fill.instrument_id,
				fill.direction === "buy"
					? cost + fill.quantity * fill.price
					: cost * (1 - fill.quantity / held),
			);
			positions.set(fill.instrument_id, held + signed);
			cash -= signed * fill.price + fill.total_fee;
		}
		expect(day.cash).toBeCloseTo(cash, 5);
		expect(day.nav).toBeCloseTo(day.cash + day.receivable + day.market_value - day.tax_payable, 5);
		for (const position of day.positions) {
			const quantity = positions.get(position.instrument_id) ?? 0;
			const cost = costs.get(position.instrument_id) ?? 0;
			expect(position.quantity).toBe(quantity);
			expect(position.available_quantity).toBeLessThanOrEqual(position.quantity);
			expect(position.total_cost).toBeCloseTo(cost, 5);
			if (quantity > 0) expect(position.average_cost).toBeCloseTo(cost / quantity, 6);
		}
	}
	const splitDay = statement.balances.find(
		(row: { trade_date: string }) => row.trade_date === "2022-07-05",
	);
	if (!splitDay) throw new Error("expected a split-day balance row");
	const splitPosition = splitDay.positions.find(
		(p: { instrument_id: number }) => p.instrument_id === etf,
	);
	if (!splitPosition) throw new Error("expected a split-day position");
	// Same-session fills aside, the split multiplies holdings by exactly four.
	const splitFills = fills.filter((f) => f.trade_date === "2022-07-05" && f.instrument_id === etf);
	const netOnSplit = splitFills.reduce(
		(sum, f) => sum + (f.direction === "buy" ? f.quantity : -f.quantity),
		0,
	);
	expect(splitPosition.quantity).toBe(buy.quantity * 4 + netOnSplit);
	// Engine 0.2.0 and later size at the exchange's converted reference 0.596, so the
	// split session tops up two lots at the 0.6 close and the average cost
	// moves with that fill; 0.1.0 sized at the close and sold instead.
	expect(report.engine_version).toBe("0.3.0");
	expect(splitFills.map((f) => [f.direction, f.quantity, f.price])).toEqual([["buy", 200, 0.6]]);
	expect(splitPosition.market_value).toBeCloseTo(splitPosition.quantity * 0.6, 5);

	// 4. The zero-volume session rejects without fills and resumes at 0.61.
	const audit = await saved(page, id, "audit");
	expect(
		audit.some(
			(r: { trade_date: string; instrument_id: number; payload: { reason?: string } }) =>
				r.trade_date === "2022-07-06" &&
				r.instrument_id === etf &&
				r.payload.reason === "zero_volume",
		),
	).toBe(true);
	expect(
		fills.some((f) => f.instrument_id === etf && f.trade_date === "2022-07-06"),
	).toBe(false);
	const resumed = fills.filter(
		(f) => f.instrument_id === etf && f.trade_date >= "2022-07-07",
	);
	expect(resumed.length).toBeGreaterThan(0);
	for (const fill of resumed) expect(fill.price).toBe(0.61);

	// 5. Resubmitting the identical request never converts twice.
	const trigger = await page.request.post(`${apiOrigin}/api/v1/backtests/runs`, {
		data: {
			strategy_id: "etf_share_conversions_fixture",
			strategy_version: 1,
			start_date: "2022-07-01",
			end_date: "2022-07-08",
			initial_cash: 1_950_000,
			data_version_id: version,
			historical_reconstruction: true,
		},
	});
	expect(trigger.ok()).toBe(true);
	const repeatId = (await trigger.json()).data.run_id;
	for (let i = 0; i < 40; i += 1) {
		const status = (
			await (await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${repeatId}`)).json()
		).data.status;
		if (status === "completed" || status === "failed") break;
		await page.waitForTimeout(2000);
	}
	const repeat = await saved(page, repeatId, "report");
	const repeatEntry = repeat.dividend_statement.entries.find(
		(e: Entry) => e.kind === "share_conversion",
	);
	expect(repeatEntry.quantity).toBe(entry.quantity);
	const repeatSplit = repeat.dividend_statement.balances.find(
		(row: { trade_date: string }) => row.trade_date === "2022-07-05",
	);
	if (!repeatSplit) throw new Error("expected a repeat split-day balance row");
	const repeatPosition = repeatSplit.positions.find(
		(p: { instrument_id: number }) => p.instrument_id === etf,
	);
	if (!repeatPosition) throw new Error("expected a repeat split-day position");
	expect(repeatPosition.quantity).toBe(splitPosition.quantity);

	// 6. Reopen the saved ledger, verify keyboard access and export.
	await page.goto(`${webOrigin}/research/backtests/${id}`);
	await page.getByRole("tab", { name: "成交", exact: true }).click();
	const disclosure = page.locator("summary").filter({ hasText: "分红与送转账本" });
	await disclosure.focus();
	await page.keyboard.press("Enter");
	await expect(disclosure).toBeFocused();
	await expect(page.getByRole("table", { name: "分红每日对账" })).toBeVisible();
	await expect(
		page.getByText(/159941\.SZ · 份额折算 1 折 4 · 生效 2022-07-05/),
	).toBeVisible();
	await expect(page.getByText(/份额折算（数量重标定）/).first()).toBeVisible();
	await page.screenshot({ path: test.info().outputPath("conversion-ledger.png"), fullPage: true });
	await page.getByRole("button", { name: "导出报告", exact: true }).click();
	const download = page.waitForEvent("download");
	await page.getByRole("button", { name: "下载 JSON", exact: true }).press("Enter");
	const path = await (await download).path();
	if (!path) throw new Error("missing exported report");
	const exported = JSON.parse(await readFile(path, "utf8"));
	expect(exported.report.dividendStatement.conversions[0].eventId).toBe(CONVERSION_ID);
	expect(
		(await (
			await page.request.get(`${apiOrigin}/api/v1/backtests/runs/${id}/report`)
		).json()).data,
	).toEqual(report);
	const accessibility = await new AxeBuilder({ page }).analyze();
	expect(
		accessibility.violations.filter((v) => ["critical", "serious"].includes(v.impact ?? "")),
	).toEqual([]);
});
