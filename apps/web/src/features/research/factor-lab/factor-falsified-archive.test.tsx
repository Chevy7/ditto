import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { FactorFalsifiedArchiveDrawer } from "./factor-falsified-archive";

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({
		defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
	});
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

afterEach(() => {
	server.resetHandlers();
});

describe("FactorFalsifiedArchiveDrawer error states & two-step delete confirmation (V-07)", () => {
	it("shows role=alert with retry on query error (never empty state), surfaces create/delete errors, and requires two-step confirm before deleting", async () => {
		const user = userEvent.setup();
		let failList = true;
		let deleteCalls = 0;
		const store = [
			{
				hypothesis_id: "fh-v07-1",
				formula: "cs_rank(eq.close)",
				universe_scope: "csi800",
				evidence_summary: "样本外 Q4/Q5 持续倒挂",
				archived_date: "2026-09-18",
			},
		];

		server.use(
			http.get("/api/v1/research/falsified-hypotheses", () => {
				if (failList) {
					failList = false;
					return HttpResponse.json({ detail: "archive read error" }, { status: 500 });
				}
				return HttpResponse.json({ data: { hypotheses: [...store] } });
			}),
			http.post("/api/v1/research/falsified-hypotheses", () =>
				HttpResponse.json({ detail: "archive create error" }, { status: 500 }),
			),
			http.delete("/api/v1/research/falsified-hypotheses/:id", ({ params }) => {
				deleteCalls += 1;
				const idx = store.findIndex((h) => h.hypothesis_id === params["id"]);
				if (idx >= 0) store.splice(idx, 1);
				return HttpResponse.json({ data: { resource_id: String(params["id"]), deleted: true } });
			}),
		);

		renderWithQuery(
			<FactorFalsifiedArchiveDrawer
				open
				onOpenChange={() => {}}
				currentFormula="cs_rank(eq.close)"
				currentUniverse="csi800"
			/>,
		);

		// Query error must NOT disguise as empty state
		const alert = await screen.findByRole("alert");
		expect(alert).toHaveTextContent("读取证伪库失败");
		expect(screen.queryByText(/暂无已证伪假设记录/)).not.toBeInTheDocument();

		// Retry recovers
		await user.click(screen.getByRole("button", { name: "重试" }));
		expect(await screen.findByText("样本外 Q4/Q5 持续倒挂")).toBeInTheDocument();

		// Create error surfaces role="alert"
		await user.type(screen.getByTestId("falsified-evidence-input"), "归档失败测试");
		await user.click(screen.getByTestId("falsified-archive-submit"));
		expect(await screen.findByRole("alert")).toHaveTextContent("归档失败");

		// Single click on 删除 must NOT delete; reveals 确认删除 / 取消
		await user.click(screen.getByTestId("falsified-delete-fh-v07-1"));
		expect(deleteCalls).toBe(0);
		expect(screen.getByTestId("falsified-delete-confirm-fh-v07-1")).toHaveTextContent("确认删除");

		await user.click(screen.getByRole("button", { name: "取消" }));
		expect(screen.queryByTestId("falsified-delete-confirm-fh-v07-1")).not.toBeInTheDocument();
		expect(deleteCalls).toBe(0);

		await user.click(screen.getByTestId("falsified-delete-fh-v07-1"));
		await user.click(screen.getByTestId("falsified-delete-confirm-fh-v07-1"));
		await waitFor(() => {
			expect(deleteCalls).toBe(1);
			expect(screen.queryByText("样本外 Q4/Q5 持续倒挂")).not.toBeInTheDocument();
		});
	});
});
