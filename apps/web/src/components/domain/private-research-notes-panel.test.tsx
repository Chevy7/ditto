import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/mocks/server";
import { HistoricalIndependentBanner } from "./historical-independent-banner";
import { PrivateResearchNotesPanel } from "./private-research-notes-panel";

function renderWithQuery(ui: React.ReactElement) {
	const qc = new QueryClient({
		defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
	});
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("HistoricalIndependentBanner & PrivateResearchNotesPanel", () => {
	it("shows historical independent-window read-only banner only in historical mode", () => {
		const { rerender } = render(<HistoricalIndependentBanner isHistorical={false} asOfDate={null} />);
		expect(screen.queryByTestId("historical-independent-banner")).not.toBeInTheDocument();

		rerender(<HistoricalIndependentBanner isHistorical asOfDate="2026-09-18" />);
		expect(screen.getByTestId("historical-independent-banner")).toHaveTextContent("独立时段 · 账本与计划只读");
		expect(screen.getByTestId("historical-independent-banner")).toHaveTextContent("2026-09-18");
	});

	it("allows creating, editing, and deleting snapshot-bound private research notes even in historical mode", async () => {
		const user = userEvent.setup();
		const store = [
			{
				note_id: "pn-seed",
				snapshot_as_of_date: "2026-09-18",
				subject_type: "backtest_run",
				subject_id: "bt-001",
				content: "初始历史手记",
				updated_at: "2026-09-18T10:00:00Z",
			},
		];

		server.use(
			http.get("/api/v1/research/private-notes", () => HttpResponse.json({ data: { notes: [...store] } })),
			http.post("/api/v1/research/private-notes", async ({ request }) => {
				const body = (await request.json()) as {
					snapshot_as_of_date: string;
					subject_type: string;
					subject_id: string;
					content: string;
				};
				const created = {
					note_id: `pn-${store.length + 1}`,
					...body,
					updated_at: "2026-09-18T10:05:00Z",
				};
				store.unshift(created);
				return HttpResponse.json({ data: created }, { status: 201 });
			}),
			http.put("/api/v1/research/private-notes/:noteId", async ({ params, request }) => {
				const body = (await request.json()) as { content: string };
				const target = store.find((n) => n.note_id === params["noteId"]);
				if (target) target.content = body.content;
				return HttpResponse.json({ data: target });
			}),
			http.delete("/api/v1/research/private-notes/:noteId", ({ params }) => {
				const idx = store.findIndex((n) => n.note_id === params["noteId"]);
				if (idx >= 0) store.splice(idx, 1);
				return HttpResponse.json({ data: { resource_id: String(params["noteId"]), deleted: idx >= 0 } });
			}),
		);

		renderWithQuery(
			<PrivateResearchNotesPanel
				snapshotAsOfDate="2026-09-18"
				subjectType="backtest_run"
				subjectId="bt-001"
				isHistoricalMode
			/>,
		);

		expect(await screen.findByText("初始历史手记")).toBeInTheDocument();
		expect(screen.getByTestId("private-notes-snapshot-badge")).toHaveTextContent("2026-09-18");
		expect(screen.getByTestId("private-notes-panel")).toHaveTextContent("历史快照下允许记录私人手记");

		await user.type(screen.getByTestId("private-note-input"), "补充 2026-09-18 滑点观察");
		await user.click(screen.getByTestId("private-note-save"));

		expect(await screen.findByText("补充 2026-09-18 滑点观察")).toBeInTheDocument();

		// Exercise inline edit -> update & cancel paths
		const editButtons = screen.getAllByRole("button", { name: "编辑" });
		await user.click(editButtons[0]!);
		const editInput = screen.getByLabelText("编辑私人手记");
		await user.clear(editInput);
		await user.type(editInput, "修订后的历史观察");
		await user.click(screen.getByRole("button", { name: "更新" }));
		expect(await screen.findByText("修订后的历史观察")).toBeInTheDocument();

		await user.click(screen.getAllByRole("button", { name: "编辑" })[0]!);
		await user.click(screen.getByRole("button", { name: "取消" }));
		expect(screen.queryByLabelText("编辑私人手记")).not.toBeInTheDocument();

		await user.click(screen.getByTestId("private-note-delete-pn-seed"));
		await waitFor(() => {
			expect(screen.queryByText("初始历史手记")).not.toBeInTheDocument();
		});
	});
});
