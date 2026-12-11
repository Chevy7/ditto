import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/mocks/server";
import { fetchH10Rates, fetchMacroEvidence, fetchMarketContext } from "./market-evidence";

describe("market context API", () => {
	it("encodes exact snapshot identities as repeated query parameters", async () => {
		let requestedUrl = "";
		server.use(
			http.get("/api/v1/market/context", ({ request }) => {
				requestedUrl = request.url;
				return HttpResponse.json({
					data: {
						as_of: "2026-08-31T09:00:00Z",
						data_conflicts: [],
						drivers: [],
						evidence_refs: [],
						feature_set_id: "market-regime:sha256:abc",
						feature_version: "market-regime.v1",
						impacts: [],
						knowledge_cutoff: "2026-08-31T08:00:00Z",
						metrics: [],
						missing_inputs: ["benchmark_return_20d"],
						publication_cutoff: "2026-08-31T07:30:00Z",
						regime_label: null,
						regime_score: null,
						source_snapshot_ids: ["snapshot-stock", "snapshot-macro"],
						source_snapshot_set_id: "snapshot-set:sha256:test",
						status: "blocked",
						uncertainties: ["market_context_source_unavailable"],
					},
				});
			}),
		);

		const result = await fetchMarketContext({
			asOf: "2026-08-31T09:00:00Z",
			knowledgeCutoff: "2026-08-31T08:00:00Z",
			publicationCutoff: "2026-08-31T07:30:00Z",
			sourceSnapshotIds: ["snapshot-stock", "snapshot-macro"],
		});

		const params = new URL(requestedUrl).searchParams;
		expect(params.getAll("source_snapshot_id")).toEqual(["snapshot-stock", "snapshot-macro"]);
		expect(params.get("as_of")).toBe("2026-08-31T09:00:00Z");
		expect(result.status).toBe("blocked");
	});

	it("omits source_snapshot_id params so the server resolves observed snapshots", async () => {
		let requestedUrl = "";
		server.use(
			http.get("/api/v1/market/context", ({ request }) => {
				requestedUrl = request.url;
				return HttpResponse.json({
					data: {
						as_of: "2026-08-31T09:00:00Z",
						data_conflicts: [],
						drivers: [],
						evidence_refs: [],
						feature_set_id: "market-regime:sha256:abc",
						feature_version: "market-regime.v1",
						impacts: [],
						knowledge_cutoff: "2026-08-31T08:00:00Z",
						metrics: [],
						missing_inputs: [],
						publication_cutoff: "2026-08-31T07:30:00Z",
						regime_label: "risk_on",
						regime_score: 0.2,
						source_snapshot_ids: [],
						source_snapshot_set_id: "snapshot-set:sha256:observed",
						status: "ready",
						uncertainties: [],
					},
				});
			}),
		);

		const result = await fetchMarketContext({
			asOf: "2026-08-31T09:00:00Z",
			knowledgeCutoff: "2026-08-31T08:00:00Z",
			publicationCutoff: "2026-08-31T07:30:00Z",
			sourceSnapshotIds: [],
		});

		const params = new URL(requestedUrl).searchParams;
		expect(params.getAll("source_snapshot_id")).toEqual([]);
		expect(result.status).toBe("ready");
	});

	it("still rejects duplicate snapshot identities before network I/O", () => {
		expect(() =>
			fetchMarketContext({
				asOf: "2026-08-31T09:00:00Z",
				knowledgeCutoff: "2026-08-31T08:00:00Z",
				publicationCutoff: "2026-08-31T07:30:00Z",
				sourceSnapshotIds: ["snapshot-stock", "snapshot-stock"],
			}),
		).toThrow("unique exact source snapshot");
	});

	it("forwards paired QueryClock as_of_date + phase and rejects unpaired params", async () => {
		expect(() =>
			fetchMarketContext({
				asOf: "2026-08-31T09:00:00Z",
				knowledgeCutoff: "2026-08-31T08:00:00Z",
				publicationCutoff: "2026-08-31T07:30:00Z",
				sourceSnapshotIds: [],
				asOfDate: "2026-08-31",
			}),
		).toThrow("paired asOfDate and phase");

		let requestedUrl = "";
		server.use(
			http.get("/api/v1/market/context", ({ request }) => {
				requestedUrl = request.url;
				return HttpResponse.json({
					data: {
						as_of: "2026-08-31T09:00:00Z",
						data_conflicts: [],
						drivers: [],
						evidence_refs: [],
						feature_set_id: "market-regime:sha256:abc",
						feature_version: "market-regime.v1",
						impacts: [],
						knowledge_cutoff: "2026-08-31T08:00:00Z",
						metrics: [],
						missing_inputs: [],
						publication_cutoff: "2026-08-31T07:30:00Z",
						regime_label: "balanced",
						regime_score: 0.0,
						source_snapshot_ids: [],
						source_snapshot_set_id: "snapshot-set:sha256:observed",
						status: "ready",
						uncertainties: [],
					},
				});
			}),
		);
		await fetchMarketContext({
			asOf: "2026-08-31T09:00:00Z",
			knowledgeCutoff: "2026-08-31T08:00:00Z",
			publicationCutoff: "2026-08-31T07:30:00Z",
			sourceSnapshotIds: [],
			asOfDate: "2026-08-31",
			phase: "PRE_OPEN",
		});
		const params = new URL(requestedUrl).searchParams;
		expect(params.get("as_of_date")).toBe("2026-08-31");
		expect(params.get("phase")).toBe("PRE_OPEN");
	});

	it("validates and fetches macro evidence and H10 FX rates", async () => {
		expect(() =>
			fetchMacroEvidence({ allowExperimentalData: false, startDate: "2026-08-01", endDate: "2026-08-31" }),
		).toThrow("experimental macro data must be explicitly enabled");
		expect(() =>
			fetchMacroEvidence({ allowExperimentalData: true, startDate: "2026-08-31", endDate: "2026-08-01" }),
		).toThrow("宏观查询日期范围无效");

		server.use(
			http.get("/api/v1/macro/indicators/metadata", () =>
				HttpResponse.json({
					data: [{ code: "FX_USDCNY_H10", name: "USD/CNY", frequency: "daily", source: "fred" }],
				}),
			),
			http.post("/api/v1/macro/indicators", () =>
				HttpResponse.json({
					data: [
						{ code: "FX_USDCNY_H10", date: "2026-08-30", value: 7.12 },
						{ code: "FX_JPYUSD_H10", date: "2026-08-30", value: 145.1 },
						{ code: "FX_USDCNY_H10", date: "2026-08-31", value: 7.15 },
					],
				}),
			),
		);

		const metadata = await fetchMacroEvidence({
			allowExperimentalData: true,
			startDate: "2026-08-01",
			endDate: "2026-08-31",
		});
		expect(metadata).toHaveLength(1);

		const rates = await fetchH10Rates("2026-08-01", "2026-08-31");
		expect(rates.map((row) => row.date)).toEqual(["2026-08-31", "2026-08-30"]);
		expect(rates[0]?.values[0]).toBe(7.15);
		expect(rates[1]?.values[1]).toBe(145.1);
	});
});
