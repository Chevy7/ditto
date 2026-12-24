import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { HistoricalIndependentBanner } from "@/components/domain/historical-independent-banner";
import { server } from "@/test/setup-msw";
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

		// Two-step inline delete confirmation (V-07): single click shows confirm/cancel without deleting
		await user.click(screen.getByTestId("private-note-delete-pn-seed"));
		expect(screen.getByText("初始历史手记")).toBeInTheDocument();
		expect(screen.getByTestId("private-note-delete-confirm-pn-seed")).toHaveTextContent("确认删除");
		await user.click(screen.getByRole("button", { name: "取消" }));
		expect(screen.queryByTestId("private-note-delete-confirm-pn-seed")).not.toBeInTheDocument();

		await user.click(screen.getByTestId("private-note-delete-pn-seed"));
		await user.click(screen.getByTestId("private-note-delete-confirm-pn-seed"));
		await waitFor(() => {
			expect(screen.queryByText("初始历史手记")).not.toBeInTheDocument();
		});
	});

	it("renders role=alert with retry on query error (never empty state) and surfaces update/delete mutation errors (V-07)", async () => {
		const user = userEvent.setup();
		let failList = true;
		server.use(
			http.get("/api/v1/research/private-notes", () => {
				if (failList) {
					failList = false;
					return HttpResponse.json({ detail: "sqlite locked" }, { status: 500 });
				}
				return HttpResponse.json({
					data: {
						notes: [
							{
								note_id: "pn-err",
								snapshot_as_of_date: "2026-09-18",
								subject_type: "backtest_run",
								subject_id: "bt-001",
								content: "故障恢复后的手记",
								updated_at: "2026-09-18T10:00:00Z",
							},
						],
					},
				});
			}),
			http.put("/api/v1/research/private-notes/:noteId", () =>
				HttpResponse.json({ detail: "update failed" }, { status: 500 }),
			),
			http.delete("/api/v1/research/private-notes/:noteId", () =>
				HttpResponse.json({ detail: "delete failed" }, { status: 500 }),
			),
		);

		renderWithQuery(
			<PrivateResearchNotesPanel
				snapshotAsOfDate="2026-09-18"
				subjectType="backtest_run"
				subjectId="bt-001"
				isHistoricalMode
			/>,
		);

		const alert = await screen.findByRole("alert");
		expect(alert).toHaveTextContent("读取私人手记失败");
		expect(screen.queryByText(/暂无私人手记/)).not.toBeInTheDocument();

		await user.click(screen.getByRole("button", { name: "重试" }));
		expect(await screen.findByText("故障恢复后的手记")).toBeInTheDocument();

		// Update failure surfaces role="alert"
		await user.click(screen.getByRole("button", { name: "编辑" }));
		await user.type(screen.getByLabelText("编辑私人手记"), " 修改");
		await user.click(screen.getByRole("button", { name: "更新" }));
		expect(await screen.findByRole("alert")).toHaveTextContent("更新手记失败");
		await user.click(screen.getByRole("button", { name: "取消" }));

		// Delete failure after 2-step confirmation surfaces role="alert"
		await user.click(screen.getByTestId("private-note-delete-pn-err"));
		await user.click(screen.getByTestId("private-note-delete-confirm-pn-err"));
		expect(await screen.findByRole("alert")).toHaveTextContent("删除手记失败");
	});
});
