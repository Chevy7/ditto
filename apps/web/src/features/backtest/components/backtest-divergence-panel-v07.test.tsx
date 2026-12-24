import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import { BacktestDivergencePanel } from "./backtest-divergence-panel";

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({
		defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
	});
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

afterEach(() => {
	server.resetHandlers();
});

describe("BacktestDivergencePanel error states & two-step delete confirmation (V-07)", () => {
	it("shows role=alert with retry on query errors, surfaces mutation errors, and requires two-step confirm before deleting saved evidence", async () => {
		const user = userEvent.setup();
		let failEvidences = true;
		let deleteCalls = 0;
		const evidences = [
			{
				evidence_id: "ev-v07-1",
				baseline_run_id: "bt-base",
				variant_run_id: "bt-var",
				active_tab: "compare",
				cursor_date: "2026-09-10",
				zoom_start: "2026-09-01",
				zoom_end: "2026-09-18",
				snapshot_readings: {},
				user_judgment: "滑点造成首分歧日回撤差",
				created_at: "2026-09-18T10:00:00Z",
			},
		];

		server.use(
			http.get("/api/v1/research/comparison-evidences", () => {
				if (failEvidences) {
					failEvidences = false;
					return HttpResponse.json({ detail: "evidence list failed" }, { status: 500 });
				}
				return HttpResponse.json({ data: { evidences: [...evidences] } });
			}),
			http.post("/api/v1/research/comparison-evidences", () =>
				HttpResponse.json({ detail: "evidence save failed" }, { status: 500 }),
			),
			http.delete("/api/v1/research/comparison-evidences/:id", ({ params }) => {
				deleteCalls += 1;
				const idx = evidences.findIndex((e) => e.evidence_id === params["id"]);
				if (idx >= 0) evidences.splice(idx, 1);
				return HttpResponse.json({ data: { resource_id: String(params["id"]), deleted: true } });
			}),
		);

		renderWithQuery(
			<BacktestDivergencePanel
				baselineRunId="bt-base"
				variantRunId="bt-var"
				activeSubTab="compare"
				cursorDate="2026-09-10"
				zoomStart="2026-09-01"
				zoomEnd="2026-09-18"
				onJumpToDate={vi.fn()}
				onApplyEvidence={vi.fn()}
			/>,
		);

		// Query error for evidences surfaces role="alert" with retry
		const alert = await screen.findByTestId("evidence-query-error");
		expect(alert).toHaveAttribute("role", "alert");
		await user.click(screen.getByTestId("evidence-query-retry"));
		expect(await screen.findByText("滑点造成首分歧日回撤差")).toBeInTheDocument();

		// Save error surfaces role="alert"
		await user.type(screen.getByTestId("evidence-judgment-input"), "测试保存失败");
		await user.click(screen.getByTestId("evidence-save-btn"));
		expect(await screen.findByTestId("evidence-mutation-error")).toHaveAttribute("role", "alert");

		// Single click on 删除 must NOT delete; reveals 确认删除 / 取消
		await user.click(screen.getByTestId("evidence-delete-ev-v07-1"));
		expect(deleteCalls).toBe(0);
		expect(screen.getByTestId("evidence-delete-confirm-ev-v07-1")).toHaveTextContent("确认删除");

		await user.click(screen.getByRole("button", { name: "取消" }));
		expect(screen.queryByTestId("evidence-delete-confirm-ev-v07-1")).not.toBeInTheDocument();

		await user.click(screen.getByTestId("evidence-delete-ev-v07-1"));
		await user.click(screen.getByTestId("evidence-delete-confirm-ev-v07-1"));
		await waitFor(() => {
			expect(deleteCalls).toBe(1);
			expect(screen.queryByText("滑点造成首分歧日回撤差")).not.toBeInTheDocument();
		});
	});
});
