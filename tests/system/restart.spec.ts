import { expect, test } from "@playwright/test";
import { expectNoSeriousA11yBothThemes } from "./axe-helper";
import { isEmptyMarketDiagnostic } from "./empty-market";
import { captureBrowserErrors, requiredEnvironment } from "./test-helpers";

const apiOrigin = requiredEnvironment("DITTO_SYSTEM_API_ORIGIN");
const contractHeaders = { "X-Ditto-API-Contract-Version": "v1" } as const;
const LEDGER_CHECK_AS_OF = "2099-12-31";

test("a clean API restart recovers the isolated manual and paper state", async ({
	page,
	request,
}) => {
	const status = await request.get(`${apiOrigin}/api/v1/status`, {
		headers: contractHeaders,
	});
	expect(status.status()).toBe(200);
	await expect(status.json()).resolves.toMatchObject({
		status: "running",
		api_contract_version: "v1",
	});

	const manual = await request.get(
		`${apiOrigin}/api/v1/manual/accounts/system-manual/ledger?as_of=${LEDGER_CHECK_AS_OF}`,
		{ headers: contractHeaders },
	);
	expect(manual.status()).toBe(200);
	await expect(manual.json()).resolves.toMatchObject({
		data: {
			account: { account_id: "system-manual", kind: "manual" },
			events: expect.arrayContaining([
				expect.objectContaining({
					note: "system browser reversal",
					reverses_event_id: expect.stringMatching(/\S/u),
				}),
			]),
		},
	});

	const paper = await request.get(
		`${apiOrigin}/api/v1/paper/sessions/system-paper-session`,
		{
			headers: contractHeaders,
		},
	);
	expect(paper.status()).toBe(200);
	await expect(paper.json()).resolves.toMatchObject({
		data: {
			session: { session_id: "system-paper-session", status: "paused" },
			executions: expect.arrayContaining([
				expect.objectContaining({
					order_id: expect.stringMatching(/\S/u),
					order_status: "filled",
					ledger_event_id: expect.stringMatching(/\S/u),
				}),
			]),
			latest_reconciliation: expect.objectContaining({ balanced: true }),
		},
	});

	const browserErrors = captureBrowserErrors(page, isEmptyMarketDiagnostic);
	const todayResponse = page.waitForResponse((response) =>
		response.url().includes("/api/v1/today/summary"),
	);
	await page.goto("/");
	expect((await todayResponse).status()).toBe(200);
	await expect(page.getByTestId("today-canvas")).toBeVisible();
	await expect(page.getByText("今日工作台")).toBeVisible();
	await expectNoSeriousA11yBothThemes(page);
	expect(browserErrors).toEqual([]);
});
