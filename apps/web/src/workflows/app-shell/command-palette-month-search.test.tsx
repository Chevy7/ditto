import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import { CommandPaletteWorkflow } from "./command-palette-workflow";

const mockNavigate = vi.fn();

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useNavigate: () => mockNavigate,
	};
});

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("CommandPaletteWorkflow month search for study drafts (US 22)", () => {
	beforeEach(() => {
		mockNavigate.mockReset();
		server.use(
			http.get("/api/v1/research/study-drafts", () =>
				HttpResponse.json({
					data: {
						drafts: [
							{
								study_id: "study-small-cap-3of3",
								preset_key: "small-cap-quality-rev",
								formula: "cs_rank(fin.roe_ttm)",
								universe_scope: "csi800",
								date_start: "2024-01-01",
								date_end: "2026-09-30",
								cost_bps: 15,
								question_type: "crash_breadth",
								regime_highlight: "急跌",
								validation_scope: "all_target_regime",
								ablated_months: [],
								observation_months: ["2026-03", "2026-06", "2026-09"],
								active_month: "2026-09",
								trial_max_weight: null,
								checked_at: null,
								origin_snapshot: {},
								updated_at: "2026-09-30T15:30:00Z",
								scope_evaluation: null,
							},
						],
					},
				}),
			),
		);
	});

	it.each([
		["custom", "自定义研究"],
		["concentration", "收益是否依赖少数月份？"],
		["holding_inversion", "持有期分组是否倒挂？"],
	])("shows the saved question for %s without assuming a crash month", async (question, label) => {
		server.use(
			http.get("/api/v1/research/study-drafts", () =>
				HttpResponse.json({
					data: {
						drafts: [
							{
								study_id: "other",
								preset_key: "custom-factor",
								universe_scope: "csi800",
								question_type: question,
								active_month: "2026-09",
								observation_months: ["2026-09"],
								updated_at: "2026-09-30T15:30:00Z",
							},
						],
					},
				}),
			),
		);
		renderWithQuery(
			<CommandPaletteWorkflow open onOpenChange={vi.fn()} onOpenClockPopover={vi.fn()} onActionFeedback={vi.fn()} />,
		);
		await userEvent.type(await screen.findByTestId("command-palette-input"), "2026-09");
		expect(await screen.findByTestId("command-item-study-other-2026-09")).toHaveTextContent(label);
	});
	it("matches full YYYY-MM (2026-09) and navigates directly to Factor Lab at that observation month", async () => {
		const user = userEvent.setup();
		renderWithQuery(
			<CommandPaletteWorkflow open onOpenChange={vi.fn()} onOpenClockPopover={vi.fn()} onActionFeedback={vi.fn()} />,
		);

		const input = await screen.findByTestId("command-palette-input");
		await user.type(input, "2026-09");

		const item = await screen.findByTestId("command-item-study-study-small-cap-3of3-2026-09");
		expect(item).toHaveTextContent("小市值质量反转");
		expect(item).toHaveTextContent("中证 800");
		expect(item).toHaveTextContent("急跌");
		expect(item).not.toHaveTextContent("study-small-cap-3of3");
		expect(item).toHaveTextContent("2026-09");

		await user.click(item);
		await waitFor(() => {
			expect(mockNavigate).toHaveBeenCalledWith({
				to: "/research/factors",
				search: { month: "2026-09", studyId: "study-small-cap-3of3" },
			});
		});
	});

	it("matches shorthand YY-MM (26-03) and jumps straight to 2026-03", async () => {
		const user = userEvent.setup();
		renderWithQuery(
			<CommandPaletteWorkflow open onOpenChange={vi.fn()} onOpenClockPopover={vi.fn()} onActionFeedback={vi.fn()} />,
		);

		const input = await screen.findByTestId("command-palette-input");
		await user.type(input, "26-03");

		const item = await screen.findByTestId("command-item-study-study-small-cap-3of3-2026-03");
		await user.click(item);
		await waitFor(() => {
			expect(mockNavigate).toHaveBeenCalledWith({
				to: "/research/factors",
				search: { month: "2026-03", studyId: "study-small-cap-3of3" },
			});
		});
	});
});
