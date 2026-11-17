import { type APIRequestContext, expect } from "@playwright/test";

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
		evaluated?: boolean;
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
	return rows;
}
