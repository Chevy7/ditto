import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import {
	BLIND_REPLAY_ACTION_LABELS,
	BLIND_REPLAY_CALIBER_LABELS,
	blindReplayKeys,
	createBlindReplaySession,
	listBlindReplaySessions,
	lockBlindReplaySession,
	retryBlindReplaySession,
	stepBlindReplaySession,
} from "./blind-replay";

function makeDetail(overrides?: Record<string, unknown>) {
	return {
		session_id: "br-1",
		account_id: "manual-a",
		trade_ref: "tr-1",
		instrument_id: 42,
		entry_bar_index: 2,
		step_drafts: {},
		judgment_caliber: null,
		step_view: {
			current_step: 2,
			total_bars: 6,
			replay_seen_watermark: 2,
			attempt_number: 1,
			preview_caliber: "first_observation",
			visible_bars: [
				{ bar_index: 0, timestamp: "2026-09-18 09:35", open: 10, high: 10.2, low: 9.9, close: 10.1, volume: 1000 },
				{ bar_index: 1, timestamp: "2026-09-18 09:40", open: 10.1, high: 10.3, low: 10.0, close: 10.2, volume: 1200 },
				{ bar_index: 2, timestamp: "2026-09-18 09:45", open: 10.2, high: 10.4, low: 10.1, close: 10.3, volume: 900 },
			],
			is_locked: false,
			locked_decision: null,
			revealed_outcome: null,
		},
		created_at: "2026-09-18T10:00:00Z",
		updated_at: "2026-09-18T10:00:00Z",
		...overrides,
	};
}

describe("blind-replay API adapter", () => {
	it("exposes honest caliber and decision labels plus stable query keys", () => {
		expect(BLIND_REPLAY_CALIBER_LABELS.first_observation).toBe("首次盲测");
		expect(BLIND_REPLAY_CALIBER_LABELS.rewind_review).toBe("回看");
		expect(BLIND_REPLAY_CALIBER_LABELS.retry_practice).toBe("再次练习");
		expect(BLIND_REPLAY_ACTION_LABELS.hold).toBe("继续持有");
		expect(BLIND_REPLAY_ACTION_LABELS.trim_half).toBe("减仓一半");
		expect(BLIND_REPLAY_ACTION_LABELS.exit_all).toBe("全部退出");
		expect(blindReplayKeys.sessions()).toEqual(["portfolio", "blind-replay", "sessions", "", ""]);
		expect(blindReplayKeys.sessions({ accountId: "manual-a", instrumentId: 42 })).toEqual([
			"portfolio",
			"blind-replay",
			"sessions",
			"manual-a",
			"42",
		]);
	});

	it("calls list, create, step, lock, and retry endpoints with anti-peeking contracts", async () => {
		const controller = new AbortController();
		server.use(
			http.get("/api/v1/portfolio/reviews/blind-replay/sessions", () =>
				HttpResponse.json({
					data: {
						sessions: [
							{
								session_id: "br-1",
								account_id: "manual-a",
								trade_ref: "tr-1",
								instrument_id: 42,
								entry_bar_index: 2,
								replay_seen_watermark: 2,
								attempt_number: 1,
								is_locked: false,
								judgment_caliber: null,
								created_at: "2026-09-18T10:00:00Z",
								updated_at: "2026-09-18T10:00:00Z",
							},
						],
					},
				}),
			),
			http.post("/api/v1/portfolio/reviews/blind-replay/sessions", () =>
				HttpResponse.json({ data: makeDetail() }, { status: 201 }),
			),
			http.post("/api/v1/portfolio/reviews/blind-replay/sessions/:sessionId/step", async ({ request }) => {
				const body = (await request.json()) as { requested_step: number };
				return HttpResponse.json({
					data: makeDetail({
						step_view: {
							...makeDetail().step_view,
							current_step: body.requested_step,
							replay_seen_watermark: Math.max(2, body.requested_step),
							preview_caliber: body.requested_step < 2 ? "rewind_review" : "first_observation",
						},
					}),
				});
			}),
			http.post("/api/v1/portfolio/reviews/blind-replay/sessions/:sessionId/lock", () =>
				HttpResponse.json({
					data: makeDetail({
						judgment_caliber: "first_observation",
						step_view: {
							...makeDetail().step_view,
							is_locked: true,
							locked_decision: {
								decision_step: 2,
								action: "trim_half",
								rationale: "Volume stall",
								locked_at: "2026-09-18T10:05:00Z",
							},
							revealed_outcome: {
								decision_step: 2,
								decision_price: 10.3,
								final_price: 9.8,
								max_favorable_price: 10.35,
								max_adverse_price: 9.75,
								subsequent_return_pct: -4.85,
								action_return_pct: -2.42,
								future_bars: [
									{
										bar_index: 3,
										timestamp: "2026-09-18 09:50",
										open: 10.3,
										high: 10.35,
										low: 9.9,
										close: 9.95,
										volume: 1500,
									},
								],
							},
						},
					}),
				}),
			),
			http.post("/api/v1/portfolio/reviews/blind-replay/sessions/:sessionId/retry", () =>
				HttpResponse.json({
					data: makeDetail({
						judgment_caliber: "retry_practice",
						step_view: {
							...makeDetail().step_view,
							attempt_number: 2,
							preview_caliber: "retry_practice",
							is_locked: false,
						},
					}),
				}),
			),
		);

		expect((await listBlindReplaySessions()).sessions).toHaveLength(1);
		expect(
			(await listBlindReplaySessions({ accountId: "manual-a", instrumentId: 42 }, controller.signal)).sessions[0]
				?.session_id,
		).toBe("br-1");

		const created = await createBlindReplaySession(
			{ account_id: "manual-a", trade_ref: "tr-1", instrument_id: 42, entry_bar_index: 2 },
			controller.signal,
		);
		expect(created.step_view.revealed_outcome).toBeNull();
		await createBlindReplaySession({
			account_id: "manual-a",
			trade_ref: "tr-1",
			instrument_id: 42,
			entry_bar_index: 0,
		});

		const stepped = await stepBlindReplaySession(
			"br-1",
			{ requested_step: 1, draft_action: "hold", draft_note: "watching" },
			controller.signal,
		);
		expect(stepped.step_view.preview_caliber).toBe("rewind_review");
		await stepBlindReplaySession("br-1", { requested_step: 3 });

		const locked = await lockBlindReplaySession(
			"br-1",
			{ decision_step: 2, action: "trim_half", rationale: "Volume stall" },
			controller.signal,
		);
		expect(locked.step_view.is_locked).toBe(true);
		expect(locked.step_view.revealed_outcome?.future_bars).toHaveLength(1);
		await lockBlindReplaySession("br-1", { decision_step: 2, action: "hold", rationale: "" });

		const retried = await retryBlindReplaySession("br-1", controller.signal);
		expect(retried.step_view.preview_caliber).toBe("retry_practice");
		await retryBlindReplaySession("br-1");
	});
});
