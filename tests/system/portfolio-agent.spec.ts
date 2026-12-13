import { expect, test } from "@playwright/test";

test("exact portfolios survive refresh and preserve immutable business inputs", async ({ page, request }) => {
	const origin = process.env["DITTO_SYSTEM_API_ORIGIN"];
	if (!origin) throw new Error("DITTO_SYSTEM_API_ORIGIN is required");
	const fixture = await (await request.get(`${origin}/system-fixture/portfolio`)).json();
	const identity = fixture.identity;
	const url = new URL(identity.frontend_path, origin);
	url.pathname = "/api/v1/portfolio/comparison";
	url.searchParams.delete("mode");
	const response = await request.get(url.toString());
	expect(response.status()).toBe(200);
	const comparison = (await response.json()).data;
	expect(comparison.model_vs_paper.attribution.fee_amount).toBe("15.51");
	expect(Number(comparison.model_vs_paper.attribution.unfilled_bps)).toBe(3000);
	expect(comparison.model_vs_manual.attribution.user_choice_bps).toBe("2277.48");
	const before = await (await request.get(`${origin}/system-fixture/portfolio`)).json();
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));
	await page.goto(identity.frontend_path);
	for (let attempt = 0; attempt < 2; attempt++) {
		await expect(page.getByRole("heading", { name: "MODEL / PAPER / MANUAL" })).toBeVisible();
		for (const kind of ["model", "paper", "manual"] as const) {
			const column = page.getByTestId(`portfolio-column-${kind}`);
			await expect(column).toContainText(comparison[kind].portfolio_id);
			await expect(column).toContainText(new Intl.NumberFormat("zh-CN", { style: "currency", currency: "CNY", minimumFractionDigits: 2 }).format(Number(comparison[kind].total_value)));
		}
		await expect(page.getByText(`AS OF ${comparison.as_of}`, { exact: true })).toBeVisible();
		await expect(page.getByTitle(identity.valuation_snapshot_id, { exact: true })).toBeVisible();
		await expect(page.getByTitle(identity.data_version_id, { exact: true })).toBeVisible();
		expect(new URL(page.url()).search).toBe(new URL(identity.frontend_path, origin).search);
		if (attempt === 0) await page.reload();
	}
	// Retired /research/agent route and demolished /api/v1/agent/* endpoints return Not Found cleanly.
	await page.goto("/research/agent");
	await expect(page.getByText("Not Found")).toBeVisible();
	const retiredApi = await request.get(`${origin}/api/v1/agent/capabilities`);
	expect(retiredApi.status()).toBe(404);

	const after = await (await request.get(`${origin}/system-fixture/portfolio`)).json();
	expect(after.business_hashes).toEqual(before.business_hashes);
	expect((await (await request.get(url.toString())).json()).data).toEqual(comparison);
	expect(errors).toEqual([]);
});
