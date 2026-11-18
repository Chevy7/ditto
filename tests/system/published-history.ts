import { type APIRequestContext, expect, type Page } from "@playwright/test";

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

export async function prepareHistory(page: Page, window: HistoricalWindow, error?: RegExp) {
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
		expect(id).toMatch(/^[a-f0-9]{64}$/);
		return id;
	}
}
