import { afterEach, describe, expect, it, vi } from "vitest";
import type { components } from "@/api/generated/schema";
import { capturedRequest, requestJson, requestPath } from "@/test/request";
import {
	fetchPortfolioComparison,
	type PortfolioComparisonIdentity,
	previewPortfolioScenario,
} from "../portfolio-comparison";

type Comparison = components["schemas"]["PortfolioComparisonResponse"];
type Scenario = components["schemas"]["PortfolioScenarioPreviewResponse"];

const identity: PortfolioComparisonIdentity = {
	strategy_id: "strategy-1",
	model_portfolio_id: "model-main",
	paper_account_id: "paper-main",
	manual_account_id: "manual-main",
	paper_session_id: "paper-session-1",
	as_of_date: "2026-08-31",
	phase: "POST_CLOSE",
	data_version_ids: ["snapshot:stock", "snapshot:fund"],
	valuation_snapshot_id: "valuation:abc",
};

afterEach(() => {
	vi.unstubAllGlobals();
});

describe("portfolio comparison API", () => {
	it("sends every exact identity field and repeats source snapshot query parameters", async () => {
		const payload = {
			data_version_ids: identity.data_version_ids,
			strategy_id: identity.strategy_id,
			as_of: identity.as_of_date,
			source_snapshot_ids: identity.data_version_ids.map((version) => `canonical:${version}`),
			valuation_snapshot_id: identity.valuation_snapshot_id,
		} as Comparison;
		const fetchMock = vi.fn<typeof fetch>(
			async () =>
				new Response(JSON.stringify({ data: payload }), {
					status: 200,
					headers: { "Content-Type": "application/json" },
				}),
		);
		vi.stubGlobal("fetch", fetchMock);

		await expect(fetchPortfolioComparison(identity)).resolves.toEqual(payload);

		const request = capturedRequest(fetchMock.mock.calls);
		const requestUrl = new URL(request.url);
		expect(requestUrl.pathname).toBe("/api/v1/portfolio/comparison");
		expect(requestUrl.searchParams.get("model_portfolio_id")).toBe("model-main");
		expect(requestUrl.searchParams.get("paper_session_id")).toBe("paper-session-1");
		expect(requestUrl.searchParams.getAll("data_version_ids")).toEqual(["snapshot:stock", "snapshot:fund"]);
		expect(request.method).toBe("GET");
	});

	it("posts a preview-only scenario body without an apply target or write identifier", async () => {
		const payload = {
			baseline_kind: "paper",
			data_version_ids: identity.data_version_ids,
			data_limitations: [],
			proposed_weights: {},
			applied_constraints: [],
			risk: {
				before: { cash_weight: 0.1, gross_exposure: 0.9, industry_exposure: {}, stressed_return: -0.04 },
				after: { cash_weight: 0.15, gross_exposure: 0.85, industry_exposure: {}, stressed_return: -0.03 },
				as_of: identity.as_of_date,
				constraint_findings: [],
				source_snapshot_ids: identity.data_version_ids.map((version) => `canonical:${version}`),
				turnover: 0.05,
				valuation_snapshot_id: "valuation:abc",
			},
		} as Scenario;
		const fetchMock = vi.fn<typeof fetch>(
			async () =>
				new Response(JSON.stringify({ data: payload }), {
					status: 200,
					headers: { "Content-Type": "application/json" },
				}),
		);
		vi.stubGlobal("fetch", fetchMock);

		await expect(
			previewPortfolioScenario({
				...identity,
				phase: "POST_CLOSE",
				baseline_kind: "paper",
				excluded_instrument_ids: [600519],
				max_position_weight: "0.35",
				cash_reserve_weight: "0.10",
				market_shock: -0.08,
				industry_shocks: { consumer: -0.12 },
			}),
		).resolves.toEqual(payload);

		const request = capturedRequest(fetchMock.mock.calls);
		expect(requestPath(request)).toBe("/api/v1/portfolio/scenarios/preview");
		expect(request.method).toBe("POST");
		const body = (await requestJson(request)) as Record<string, unknown>;
		expect(body).toMatchObject({
			baseline_kind: "paper",
			excluded_instrument_ids: [600519],
			max_position_weight: "0.35",
			cash_reserve_weight: "0.10",
			market_shock: -0.08,
		});
		expect(body).not.toHaveProperty("apply");
		expect(body).not.toHaveProperty("idempotency_key");
		expect(body).not.toHaveProperty("target_weights");
	});
});
