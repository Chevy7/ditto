import { afterEach, describe, expect, it, vi } from "vitest";
import { capturedRequest } from "@/test/request";
import { LEG_ABSENT_REASON } from "../account-models";
import { fetchHistoryComparison, fetchStrategyOptions, type HistoryComparisonIdentity } from "../portfolio-comparison";

const identity: HistoryComparisonIdentity = {
	strategy_id: "strategy-compare",
	paper_account_id: "paper-1",
	paper_session_id: "paper-session-1",
	manual_account_id: "manual-1",
	start_date: "2026-03-02",
	end_date: "2026-03-04",
	model_initial_capital: 100,
	as_of_date: "2026-03-04",
	phase: "POST_CLOSE",
	data_version_ids: ["snapshot:stock_daily:1"],
};

function runPayload() {
	return {
		start_date: "2026-03-02",
		end_date: "2026-03-04",
		point_count: 3,
		points: [
			{
				on_date: "2026-03-02",
				growth: { model: "1", paper: "1", manual: "1" },
				assets: { model: "100.00", paper: "100.00", manual: "100.00" },
			},
			{
				on_date: "2026-03-03",
				growth: { model: "1.1", paper: "1.09", manual: "1.08" },
				assets: { model: "110.00", paper: "109.00", manual: "108.00" },
			},
			{
				on_date: "2026-03-04",
				growth: { model: "1.21", paper: "1.105", manual: "1.168" },
				assets: { model: "121.00", paper: "110.50", manual: "116.80" },
			},
		],
		window_returns: { model: "0.21", paper: "0.105", manual: "0.168" },
	};
}

function legPayload() {
	return [
		{
			kind: "model",
			result_id: "model-history:sha256:leg-1",
			currency: "CNY",
			empty_reason: null,
			point_count: 3,
			valued_point_count: 3,
			gap_count: 0,
			segment_count: 1,
			first_valued_date: "2026-03-02",
			last_valued_date: "2026-03-04",
			ledger_revision: null,
			target_count: 2,
		},
		{
			kind: "paper",
			result_id: "paper-history:sha256:leg-2",
			currency: "CNY",
			empty_reason: null,
			point_count: 3,
			valued_point_count: 3,
			gap_count: 0,
			segment_count: 1,
			first_valued_date: "2026-03-02",
			last_valued_date: "2026-03-04",
			ledger_revision: { event_count: 3, ledger_hash: "account-ledger:sha256:abc" },
			target_count: null,
		},
		{
			kind: "manual",
			result_id: "manual-history:sha256:leg-3",
			currency: "CNY",
			empty_reason: null,
			point_count: 3,
			valued_point_count: 3,
			gap_count: 0,
			segment_count: 1,
			first_valued_date: "2026-03-02",
			last_valued_date: "2026-03-04",
			ledger_revision: { event_count: 2, ledger_hash: "account-ledger:sha256:def" },
			target_count: null,
		},
	];
}

function comparisonPayload(overrides?: Record<string, unknown>) {
	return {
		result_id: "history-comparison:sha256:result-1",
		strategy_id: identity.strategy_id,
		paper_account_id: identity.paper_account_id,
		paper_session_id: identity.paper_session_id,
		manual_account_id: identity.manual_account_id,
		model_initial_capital: "100.00",
		currency: "CNY",
		method: "twr-linked-v1",
		valuation_policy_version: "account-valuation-published-v2",
		data_version_ids: ["snapshot:stock_daily:1"],
		data_limitations: [],
		comparison_policy_version: "common-window-twr-v1",
		status: "comparable",
		empty_reason: null,
		start_date: identity.start_date,
		end_date: identity.end_date,
		knowledge_cutoff: "2026-03-04T08:00:00Z",
		publication_cutoff: "2026-03-04T08:00:00Z",
		runs: [runPayload()],
		legs: legPayload(),
		benchmark: null,
		...overrides,
	};
}

function benchmarkPayload() {
	return {
		symbol: "510300",
		type: "price",
		currency: "CNY",
		empty_reason: null,
		runs: [
			{
				start_date: "2026-03-02",
				end_date: "2026-03-04",
				window_return: "0.1",
				points: [
					{ on_date: "2026-03-02", growth: "1" },
					{ on_date: "2026-03-03", growth: "1.05" },
					{ on_date: "2026-03-04", growth: null },
				],
			},
		],
	};
}

function stubFetch(payload: unknown) {
	return vi.fn<typeof fetch>(
		async () =>
			new Response(JSON.stringify({ data: payload }), {
				status: 200,
				headers: { "Content-Type": "application/json" },
			}),
	);
}

afterEach(() => {
	vi.unstubAllGlobals();
});

describe("history comparison API", () => {
	it("sends the shared identity and parses runs and legs", async () => {
		const fetchMock = stubFetch(comparisonPayload());
		vi.stubGlobal("fetch", fetchMock);

		const comparison = await fetchHistoryComparison(identity);

		const request = capturedRequest(fetchMock.mock.calls);
		const url = new URL(request.url);
		expect(url.pathname).toBe("/api/v1/portfolio/history-comparison");
		expect(url.searchParams.get("strategy_id")).toBe("strategy-compare");
		expect(url.searchParams.get("paper_account_id")).toBe("paper-1");
		expect(url.searchParams.get("paper_session_id")).toBe("paper-session-1");
		expect(url.searchParams.get("manual_account_id")).toBe("manual-1");
		expect(url.searchParams.get("model_initial_capital")).toBe("100");
		expect(request.method).toBe("GET");

		expect(comparison.result_id).toBe("history-comparison:sha256:result-1");
		expect(comparison.status).toBe("comparable");
		expect(comparison.runs).toHaveLength(1);
		expect(comparison.runs[0]?.points[2]?.growth.model).toBe("1.21");
		expect(comparison.runs[0]?.window_returns.paper).toBe("0.105");
		const paperLeg = comparison.legs.find((leg) => leg.kind === "paper");
		expect(paperLeg?.ledger_revision?.event_count).toBe(3);
		const modelLeg = comparison.legs.find((leg) => leg.kind === "model");
		expect(modelLeg?.target_count).toBe(2);
	});

	it("parses single-point runs with null window returns", async () => {
		const singleRun = {
			start_date: "2026-03-02",
			end_date: "2026-03-02",
			point_count: 1,
			points: [
				{
					on_date: "2026-03-02",
					growth: { model: "1", paper: "1", manual: "1" },
					assets: { model: "100.00", paper: "100.00", manual: "100.00" },
				},
			],
			window_returns: { model: null, paper: null, manual: null },
		};
		vi.stubGlobal("fetch", stubFetch(comparisonPayload({ status: "single_common_point", runs: [singleRun] })));
		const comparison = await fetchHistoryComparison(identity);
		expect(comparison.status).toBe("single_common_point");
		expect(comparison.runs[0]?.window_returns.model).toBeNull();
		expect(comparison.runs[0]?.points[0]?.assets.manual).toBe("100.00");
	});

	it("parses an explicit incomparable outcome", async () => {
		vi.stubGlobal(
			"fetch",
			stubFetch(comparisonPayload({ status: "incomparable", empty_reason: "no_common_valuation_dates", runs: [] })),
		);
		const comparison = await fetchHistoryComparison(identity);
		expect(comparison.status).toBe("incomparable");
		expect(comparison.empty_reason).toBe("no_common_valuation_dates");
		expect(comparison.runs).toHaveLength(0);
	});

	it("sends pinned ledger revisions and unpinned defaults cleanly", async () => {
		const fetchMock = stubFetch(comparisonPayload());
		vi.stubGlobal("fetch", fetchMock);

		await fetchHistoryComparison({
			...identity,
			paper_ledger_event_count: 3,
			paper_ledger_hash: "account-ledger:sha256:abc",
			manual_ledger_event_count: 2,
			manual_ledger_hash: "account-ledger:sha256:def",
		});

		const url = new URL(capturedRequest(fetchMock.mock.calls).url);
		expect(url.searchParams.get("paper_ledger_event_count")).toBe("3");
		expect(url.searchParams.get("paper_ledger_hash")).toBe("account-ledger:sha256:abc");
		expect(url.searchParams.get("manual_ledger_event_count")).toBe("2");
		expect(url.searchParams.get("manual_ledger_hash")).toBe("account-ledger:sha256:def");
	});

	it("sends a declared benchmark and normalizes missing benchmark to null", async () => {
		const fetchMock = stubFetch(comparisonPayload({ benchmark: benchmarkPayload() }));
		vi.stubGlobal("fetch", fetchMock);

		const comparison = await fetchHistoryComparison({
			...identity,
			benchmark_code: "510300",
			benchmark_type: "price",
		});

		const url = new URL(capturedRequest(fetchMock.mock.calls).url);
		expect(url.searchParams.get("benchmark_code")).toBe("510300");
		expect(url.searchParams.get("benchmark_type")).toBe("price");
		expect(comparison.benchmark?.symbol).toBe("510300");
		expect(comparison.benchmark?.runs[0]?.points[2]?.growth).toBeNull();

		vi.stubGlobal("fetch", stubFetch(comparisonPayload({ benchmark: undefined })));
		const unbenchmarked = await fetchHistoryComparison(identity);
		expect(unbenchmarked.benchmark).toBeNull();
	});
});

describe("strategy options API", () => {
	it("projects strategy_id and name from /api/v1/strategies", async () => {
		const fetchMock = vi.fn<typeof fetch>(
			async () =>
				new Response(
					JSON.stringify({
						data: {
							strategies: [
								{
									strategy_id: "strategy-compare",
									name: "比较策略",
									version: 1,
									state: "active",
								},
							],
							total: 1,
						},
					}),
					{ status: 200, headers: { "Content-Type": "application/json" } },
				),
		);
		vi.stubGlobal("fetch", fetchMock);

		const options = await fetchStrategyOptions();

		const request = capturedRequest(fetchMock.mock.calls);
		const url = new URL(request.url);
		expect(url.pathname).toBe("/api/v1/strategies");
		expect(options).toEqual([{ strategy_id: "strategy-compare", name: "比较策略" }]);
	});
});

it.each(["model", "paper", "manual"] as const)(
	"preserves versions and limitations with only the %s leg",
	async (kind) => {
		const request: HistoryComparisonIdentity = {
			data_version_ids: identity.data_version_ids,
			start_date: identity.start_date,
			end_date: identity.end_date,
			as_of_date: identity.as_of_date ?? null,
			phase: identity.phase ?? "POST_CLOSE",
			model_initial_capital: identity.model_initial_capital,
			...(kind === "model" ? { strategy_id: identity.strategy_id } : {}),
			...(kind === "paper"
				? { paper_account_id: identity.paper_account_id, paper_session_id: identity.paper_session_id }
				: {}),
			...(kind === "manual" ? { manual_account_id: identity.manual_account_id } : {}),
		};
		vi.stubGlobal(
			"fetch",
			stubFetch(
				comparisonPayload({
					strategy_id: request.strategy_id ?? "",
					paper_account_id: request.paper_account_id ?? "",
					paper_session_id: request.paper_session_id ?? "",
					manual_account_id: request.manual_account_id ?? "",
					runs: [],
					status: "incomparable",
					empty_reason: "no common interval",
					data_limitations: ["historical reconstruction"],
					legs: legPayload().map((leg) =>
						leg.kind === kind ? leg : { ...leg, result_id: "", empty_reason: LEG_ABSENT_REASON, ledger_revision: null },
					),
				}),
			),
		);
		const result = await fetchHistoryComparison(request);
		expect(result.data_version_ids).toEqual(identity.data_version_ids);
		expect(result.data_limitations).toEqual(["historical reconstruction"]);
		expect(result.legs.filter((leg) => leg.empty_reason === LEG_ABSENT_REASON)).toHaveLength(2);
	},
);
