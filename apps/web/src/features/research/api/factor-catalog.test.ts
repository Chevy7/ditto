import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { fetchFactorCatalog, mapFactorCatalogItem } from "./factor-catalog";

describe("factor-catalog API adapter", () => {
	it("maps complete and missing/malformed factor descriptor payloads fail-closed", () => {
		const full = mapFactorCatalogItem({
			factor_id: "mom_20d",
			resolved_payload: {
				expression: "eq.close / ts_delay(eq.close, 20) - 1",
				lanes: ["stock", "etf", "", 42],
				lookback: { value: 20, unit: "days" },
				pit_requirement: "POST_CLOSE",
				diagnostic_preview: {
					rank_ic: 0.05,
					ic_ir: 0.82,
					sharpe: 1.4,
					turnover: 0.25,
					decay: 5,
					coverage: 0.98,
					universe: "all_a",
					status: "ready",
				},
			},
		} as never);
		expect(full).toEqual({
			factorId: "mom_20d",
			expression: "eq.close / ts_delay(eq.close, 20) - 1",
			lanes: ["stock", "etf"],
			lookback: "20 days",
			pitRequirement: "POST_CLOSE",
			diagnosticPreview: {
				rankIc: 0.05,
				icIr: 0.82,
				sharpe: 1.4,
				turnover: 0.25,
				decay: 5,
				coverage: 0.98,
				universe: "all_a",
				status: "ready",
			},
		});

		const minimal = mapFactorCatalogItem({
			factor_id: "empty_factor",
			resolved_payload: {
				lanes: "not-an-array",
				lookback: { value: Number.NaN, unit: "  " },
				pit_requirement: "   ",
				diagnostic_preview: null,
			},
		} as never);
		expect(minimal).toEqual({
			factorId: "empty_factor",
			expression: null,
			lanes: [],
			lookback: "—",
			pitRequirement: "unspecified",
			diagnosticPreview: null,
		});

		const nonObjLookback = mapFactorCatalogItem({
			factor_id: "f3",
			resolved_payload: { lookback: null },
		} as never);
		expect(nonObjLookback.lookback).toBe("—");
	});

	it("fetches factor catalog through apiClient", async () => {
		server.use(
			http.get("*/api/v1/research/factors", () =>
				HttpResponse.json({
					data: [{ factor_id: "roe_ttm", resolved_payload: { lanes: ["stock"], pit_requirement: "f_ann_date" } }],
				}),
			),
		);
		const items = await fetchFactorCatalog();
		expect(items).toHaveLength(1);
		expect(items[0]?.factorId).toBe("roe_ttm");
	});
});
