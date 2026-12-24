import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { fetchNextDayPlan, listNextDayPlans, recordNextDayPlan } from "./next-day-plans";

describe("next-day-plans API client", () => {
	it("records a Next-Day Plan with full §1.4 screener provenance and 1R fields", async () => {
		let capturedBody: Record<string, unknown> | null = null;
		server.use(
			http.post("/api/v1/markets/next-day-plans", async ({ request }) => {
				capturedBody = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json(
					{
						data: {
							plan_id: "next-day-plan:sha256:abc123",
							observation_date: "2026-10-15",
							candidate_notes: [{ instrument_id: 1000001, reason: "缩量回踩支撑" }],
							next_day_plan: "突破 1525 入场，跌破 1490 止损",
							created_at: "2026-10-15T15:30:00Z",
							source_judgment_id: "judgment-1",
							source_review_id: "review-1",
							account_id: "manual-a",
							structured_condition: "mom_20d > 0.1",
						},
					},
					{ status: 201 },
				);
			}),
		);

		const plan = await recordNextDayPlan({
			observationDate: "2026-10-15",
			candidateNotes: [{ instrumentId: 1000001, reason: "缩量回踩支撑" }],
			nextDayPlan: "突破 1525 入场，跌破 1490 止损",
			sourceJudgmentId: "judgment-1",
			sourceReviewId: "review-1",
			accountId: "manual-a",
			screenerSources: [
				{
					screenerId: "scr-1",
					screenerName: "趋势动量",
					observationDate: "2026-10-15",
					comparisonDate: "2026-10-14",
					changeKind: "added",
					hitValue: 0.18,
					threshold: 0.1,
				},
				{
					screenerId: "scr-2",
					screenerName: "低估精选",
					observationDate: "2026-10-15",
					comparisonDate: null,
					hitValue: null,
					threshold: null,
				},
			],
			structuredCondition: "mom_20d > 0.1",
			plannedEntry: 1525,
			plannedStop: 1490,
			plannedTarget: 1620,
			risk1r: 3500,
			tags: ["PA_回踩确认", "ICT_FVG"],
			signalId: "sig-1",
		});

		expect(plan.planId).toBe("next-day-plan:sha256:abc123");
		expect(plan.accountId).toBe("manual-a");
		expect(plan.structuredCondition).toBe("mom_20d > 0.1");
		expect(capturedBody).toMatchObject({
			account_id: "manual-a",
			source_judgment_id: "judgment-1",
			source_review_id: "review-1",
			structured_condition: "mom_20d > 0.1",
			planned_entry: 1525,
			planned_stop: 1490,
			planned_target: 1620,
			risk_1r: 3500,
			tags: ["PA_回踩确认", "ICT_FVG"],
			signal_id: "sig-1",
			screener_sources: [
				{
					screener_id: "scr-1",
					screener_name: "趋势动量",
					observation_date: "2026-10-15",
					comparison_date: "2026-10-14",
					change_kind: "added",
					hit_value: 0.18,
					threshold: 0.1,
				},
				{
					screener_id: "scr-2",
					screener_name: "低估精选",
					observation_date: "2026-10-15",
					change_kind: "matched",
				},
			],
		});
	});

	it("rejects invalid plan_id prefix on recordNextDayPlan", async () => {
		server.use(
			http.post("/api/v1/markets/next-day-plans", () =>
				HttpResponse.json(
					{
						data: {
							plan_id: "bad-id",
							observation_date: "2026-10-15",
							candidate_notes: [],
							next_day_plan: "测试",
							created_at: "2026-10-15T15:30:00Z",
						},
					},
					{ status: 201 },
				),
			),
		);

		await expect(
			recordNextDayPlan({
				observationDate: "2026-10-15",
				candidateNotes: [],
				nextDayPlan: "测试",
			}),
		).rejects.toThrow("次日计划响应身份无效");
	});

	it("lists plans with and without observationDate and validates fetchNextDayPlan identity", async () => {
		const seenDates: Array<string | null> = [];
		server.use(
			http.get("/api/v1/markets/next-day-plans", ({ request }) => {
				seenDates.push(new URL(request.url).searchParams.get("observation_date"));
				return HttpResponse.json({
					data: [
						{
							plan_id: "next-day-plan:sha256:111",
							observation_date: "2026-10-15",
							created_at: "2026-10-15T15:30:00Z",
							candidate_count: 1,
							next_day_plan: "计划A",
							source_judgment_id: null,
							source_review_id: null,
						},
					],
				});
			}),
			http.get("/api/v1/markets/next-day-plans/:planId", ({ params }) =>
				HttpResponse.json({
					data: {
						plan_id:
							params["planId"] === "next-day-plan:sha256:mismatch" ? "next-day-plan:sha256:other" : params["planId"],
						observation_date: "2026-10-15",
						candidate_notes: [{ instrument_id: 1, reason: "测试" }],
						next_day_plan: "计划详情",
						created_at: "2026-10-15T15:30:00Z",
						source_judgment_id: null,
						source_review_id: null,
						account_id: null,
						structured_condition: null,
					},
				}),
			),
		);

		const all = await listNextDayPlans();
		const filtered = await listNextDayPlans("2026-10-15");
		expect(all).toHaveLength(1);
		expect(filtered).toHaveLength(1);
		expect(seenDates).toEqual([null, "2026-10-15"]);

		const detail = await fetchNextDayPlan("next-day-plan:sha256:111");
		expect(detail.planId).toBe("next-day-plan:sha256:111");

		await expect(fetchNextDayPlan("next-day-plan:sha256:mismatch")).rejects.toThrow("次日计划响应身份不匹配");
	});
});
