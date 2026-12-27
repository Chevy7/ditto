import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import {
	convertScreenerToStrategyDraft,
	fetchScreenerDailyChanges,
	listWatchedScreeners,
	runScreener,
	screenerKeys,
	upsertWatchedScreener,
} from "./screener";

const SAMPLE_SPEC = {
	screener_id: "mom-smallcap",
	name: "动量排雷",
	description: "Block 1+2 动量筛选",
	universe: {
		asset_class: "stock" as const,
		exclude_st: true,
		exclude_suspended: true,
		min_listing_days: 60,
		exclude_one_word_limit: true,
		allowed_boards: ["MAIN", "CHINEXT"],
		min_adv_20d: 10_000_000,
		exclude_recent_unlock_30d: true,
		exclude_recent_holder_reduce_30d: false,
		exclude_recent_earnings_loss_30d: false,
	},
	alpha: {
		factors: [{ name: "mom_20", expression: "ts_pct_change(close, 20)", weight: 1, direction: "desc" as const }],
		composite_expression: "ts_pct_change(close, 20)",
		combine_method: "equal_weight" as const,
		holding_period: 5,
		winsorize_mad: 3,
		standardize: "zscore" as const,
		neutralize_industry: false,
		neutralize_size: false,
		top_k: 20,
	},
	filter_rules: [{ column: "score", operator: "gte" as const, threshold: 0.5, label: "动量≥0.5" }],
};

describe("screener-v2 API adapter", () => {
	it("calls run, changes (with and without screenerIds), to-strategy-draft, and watched endpoints", async () => {
		const seenUrls: string[] = [];
		server.use(
			http.post("/api/v1/markets/screener/run", ({ request }) => {
				seenUrls.push(new URL(request.url).pathname);
				return HttpResponse.json({
					data: {
						run_id: "r1",
						screener_id: "mom-smallcap",
						screener_name: "动量排雷",
						spec_hash: "h1",
						trade_date: "2026-12-12",
						as_of_phase: "POST_CLOSE",
						candidates: [],
						created_at: "2026-12-12T16:00:00Z",
					},
				});
			}),
			http.get("/api/v1/markets/screener/changes", ({ request }) => {
				const url = new URL(request.url);
				seenUrls.push(`${url.pathname}${url.search}`);
				return HttpResponse.json({
					data: {
						observation_date: "2026-12-12",
						status: "no_changes",
						items: [],
						comparable_screener_count: 1,
						watched_screener_count: 1,
					},
				});
			}),
			http.post("/api/v1/markets/screener/to-strategy-draft", ({ request }) => {
				seenUrls.push(new URL(request.url).pathname);
				return HttpResponse.json(
					{
						data: {
							strategy_id: "strat-mom",
							version: 1,
							name: "动量排雷 策略草稿",
							description: "",
							universe: SAMPLE_SPEC.universe,
							alpha: SAMPLE_SPEC.alpha,
							regime: {
								macro_regime_filter: "none",
								breadth_min_ratio: null,
								trailing_stop_rate: null,
								april_small_cap_empty: false,
								benchmark_ma_window: null,
							},
							allocation: {
								allocation_method: "equal_weight",
								rebalance_freq: "weekly",
								rebalance_interval_days: null,
								cash_target: 0,
								max_single_weight: 0.25,
								min_weight: 0,
								enter_rank: 20,
								exit_rank: 30,
							},
							execution: {
								price_mode: "next_open",
								commission_rate: 0.0003,
								stamp_duty_rate: 0.0005,
								transfer_fee_rate: 0.00001,
								base_slippage_bps: 2,
								impact_model: "square_root",
								impact_y: 0.25,
								max_adv_participation: 0.05,
							},
							state: "draft",
							parent_version: null,
							parent_spec_hash: null,
							auto_follow_paper: false,
							paper_price_mode: "next_open",
							source_screener_id: "mom-smallcap",
							spec_hash: "h2",
							created_at: "2026-12-12T16:00:00Z",
							updated_at: "2026-12-12T16:00:00Z",
						},
					},
					{ status: 201 },
				);
			}),
			http.get("/api/v1/markets/screener/watched", ({ request }) => {
				const url = new URL(request.url);
				seenUrls.push(`${url.pathname}${url.search}`);
				return HttpResponse.json({ data: { screeners: [] } });
			}),
			http.post("/api/v1/markets/screener/watched", ({ request }) => {
				seenUrls.push(new URL(request.url).pathname);
				return HttpResponse.json(
					{
						data: {
							...SAMPLE_SPEC,
							spec_hash: "h1",
						},
					},
					{ status: 201 },
				);
			}),
		);

		const run = await runScreener({
			spec: SAMPLE_SPEC,
			as_of_date: "2026-12-12",
			phase: "POST_CLOSE",
			save_run: true,
		});
		expect(run.run_id).toBe("r1");

		await fetchScreenerDailyChanges("2026-12-12");
		await fetchScreenerDailyChanges("2026-12-12", ["mom-smallcap"], "PRE_OPEN");
		const draft = await convertScreenerToStrategyDraft({ spec: SAMPLE_SPEC, strategy_id: "strat-mom" });
		expect(draft.strategy_id).toBe("strat-mom");

		expect(await listWatchedScreeners(false)).toEqual([]);
		expect(await listWatchedScreeners()).toEqual([]);
		const saved = await upsertWatchedScreener({ spec: SAMPLE_SPEC, enabled: true });
		expect(saved.screener_id).toBe("mom-smallcap");

		expect(seenUrls).toEqual([
			"/api/v1/markets/screener/run",
			"/api/v1/markets/screener/changes?observation_date=2026-12-12",
			"/api/v1/markets/screener/changes?observation_date=2026-12-12&phase=PRE_OPEN&screener_id=mom-smallcap",
			"/api/v1/markets/screener/to-strategy-draft",
			"/api/v1/markets/screener/watched?enabled_only=false",
			"/api/v1/markets/screener/watched?enabled_only=true",
			"/api/v1/markets/screener/watched",
		]);

		expect(screenerKeys.watched(true)).toEqual(["screener-v2", "watched", true]);
		expect(screenerKeys.changes("2026-12-12", ["a"])).toEqual(["screener-v2", "changes", "2026-12-12", "a"]);
		expect(screenerKeys.changes("2026-12-12")).toEqual(["screener-v2", "changes", "2026-12-12"]);
	});
});
