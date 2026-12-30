import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useBlindReplayCanvasStore } from "@/features/shell";
import type { BlindReplaySessionDetailResponse } from "../../api/blind-replay";
import * as blindReplayApi from "../../api/blind-replay";
import { BlindReplayWorkspace } from "./blind-replay-workspace";

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

function makeDetail(overrides: Partial<BlindReplaySessionDetailResponse> = {}): BlindReplaySessionDetailResponse {
	return {
		session_id: "replay-1",
		account_id: "manual-a",
		trade_ref: "TRD-001",
		instrument_id: 100001,
		entry_bar_index: 2,
		judgment_caliber: null,
		step_drafts: {},
		created_at: "2026-09-18T10:00:00Z",
		updated_at: "2026-09-18T10:00:00Z",
		step_view: {
			attempt_number: 1,
			current_step: 2,
			total_bars: 6,
			replay_seen_watermark: 2,
			is_locked: false,
			locked_decision: null,
			preview_caliber: "first_observation",
			visible_bars: [
				{
					bar_index: 0,
					timestamp: "2026-09-18T09:35:00+08:00",
					open: 10,
					high: 10.2,
					low: 9.9,
					close: 10.1,
					volume: 100,
				},
				{
					bar_index: 1,
					timestamp: "2026-09-18T09:40:00+08:00",
					open: 10.1,
					high: 10.3,
					low: 10.0,
					close: 10.2,
					volume: 120,
				},
				{
					bar_index: 2,
					timestamp: "2026-09-18T09:45:00+08:00",
					open: 10.2,
					high: 10.4,
					low: 10.1,
					close: 10.3,
					volume: 110,
				},
			],
			revealed_outcome: null,
		},
		...overrides,
	};
}

describe("BlindReplayWorkspace regression guards (#17-UI)", () => {
	beforeEach(() => {
		vi.restoreAllMocks();
		useBlindReplayCanvasStore.getState().reset();
	});

	it.each(["2026-09-17", "2026-09-19"])("拒绝只有预热或截止日以后行情的回执 %s", async (timestamp) => {
		const detail = makeDetail();
		vi.spyOn(blindReplayApi, "createBlindReplaySession").mockResolvedValue({
			...detail,
			step_view: {
				...detail.step_view,
				visible_bars: detail.step_view.visible_bars.map((bar) => ({ ...bar, timestamp })),
			},
		});
		renderWithQuery(
			<BlindReplayWorkspace
				accountId="manual-a"
				tradeRef="TRD-001"
				instrumentId={100001}
				entryDate="2026-09-18"
				paused={false}
				cutoff="2026-09-18"
				onExit={() => {}}
			/>,
		);
		expect(await screen.findByRole("alert")).toHaveTextContent(/未核实/);
		expect(screen.queryByTestId("blind-replay-visible-bars")).toBeNull();
		expect(screen.queryByTestId("blind-replay-lock-btn")).toBeNull();
	});
	it.each([false, true])(
		"only reveals outcomes through the review cutoff and clears drafts on retry (late %s)",
		async (late) => {
			const user = userEvent.setup();
			const initial = makeDetail();
			const locked = makeDetail({
				judgment_caliber: "first_observation",
				step_drafts: { "2": { action: "trim_half", note: "第一轮减仓草稿" } },
				step_view: {
					...initial.step_view,
					is_locked: true,
					locked_decision: {
						action: "trim_half",
						decision_step: 2,
						locked_at: "2026-09-18T10:05:00Z",
						rationale: "第一轮减仓草稿",
					},
					revealed_outcome: {
						decision_step: 2,
						decision_price: 10.3,
						final_price: 10.8,
						max_adverse_price: 10.1,
						max_favorable_price: 10.9,
						subsequent_return_rate: 0.0485,
						action_return_rate: 0.0242,
						future_bars: late ? initial.step_view.visible_bars.map((bar) => ({ ...bar, timestamp: "2026-09-19" })) : [],
					},
				},
			});
			const retried = makeDetail({
				step_drafts: {},
				step_view: {
					...initial.step_view,
					attempt_number: 2,
					preview_caliber: "retry_practice",
					is_locked: false,
					locked_decision: null,
					revealed_outcome: null,
				},
			});

			vi.spyOn(blindReplayApi, "createBlindReplaySession").mockResolvedValue(initial);
			vi.spyOn(blindReplayApi, "lockBlindReplaySession").mockResolvedValue(locked);
			vi.spyOn(blindReplayApi, "retryBlindReplaySession").mockResolvedValue(retried);

			renderWithQuery(
				<BlindReplayWorkspace
					accountId="manual-a"
					tradeRef="TRD-001"
					instrumentId={100001}
					entryDate="2026-09-18"
					paused={false}
					cutoff="2026-09-18"
					onExit={() => {}}
				/>,
			);

			await screen.findByTestId("blind-replay-lock-btn");

			// Attempt #1: select trim_half and enter a draft note
			await user.click(screen.getByTestId("blind-replay-action-trim_half"));
			await user.type(screen.getByTestId("blind-replay-draft-note"), "第一轮减仓草稿");
			expect(screen.getByTestId("blind-replay-draft-note")).toHaveValue("第一轮减仓草稿");

			// Lock and then Retry
			await user.click(screen.getByTestId("blind-replay-lock-btn"));
			if (late) {
				expect(await screen.findByRole("alert")).toHaveTextContent(/未核实/);
				expect(screen.queryByTestId("blind-replay-outcome-panel")).toBeNull();
				return;
			}
			await screen.findByTestId("blind-replay-retry-btn");
			await user.click(screen.getByTestId("blind-replay-retry-btn"));

			// Attempt #2 must start clean: default action "hold" and empty draft note
			await screen.findByTestId("blind-replay-lock-btn");
			expect(screen.getByTestId("blind-replay-draft-note")).toHaveValue("");
			expect(screen.getByTestId("blind-replay-lock-btn")).toHaveTextContent("锁定「继续持有」并揭晓后续");
		},
	);

	it("disables Lock Decision button while stepMutation is in flight", async () => {
		const user = userEvent.setup();
		const initial = makeDetail();
		let resolveStep!: (value: BlindReplaySessionDetailResponse) => void;
		const pendingStep = new Promise<BlindReplaySessionDetailResponse>((resolve) => {
			resolveStep = resolve;
		});

		vi.spyOn(blindReplayApi, "createBlindReplaySession").mockResolvedValue(initial);
		const stepSpy = vi.spyOn(blindReplayApi, "stepBlindReplaySession").mockReturnValue(pendingStep);

		renderWithQuery(
			<BlindReplayWorkspace
				accountId="manual-a"
				tradeRef="TRD-001"
				instrumentId={100001}
				entryDate="2026-09-18"
				paused={false}
				cutoff="2026-09-18"
				onExit={() => {}}
			/>,
		);

		const lockBtn = await screen.findByTestId("blind-replay-lock-btn");
		expect(lockBtn).toBeEnabled();

		await user.click(screen.getByTestId("blind-replay-step-next"));

		await waitFor(() => {
			expect(screen.getByTestId("blind-replay-lock-btn")).toBeDisabled();
		});
		// N3-7: outgoing step's draft must bind to draft_step_index (current_step=2), not requested_step=3
		expect(stepSpy).toHaveBeenCalledWith(
			"replay-1",
			expect.objectContaining({
				requested_step: 3,
				draft_step_index: 2,
			}),
		);

		resolveStep(
			makeDetail({
				step_view: {
					...initial.step_view,
					current_step: 3,
					replay_seen_watermark: 3,
				},
			}),
		);

		await waitFor(() => {
			expect(screen.getByTestId("blind-replay-lock-btn")).toBeEnabled();
		});
	});
});
