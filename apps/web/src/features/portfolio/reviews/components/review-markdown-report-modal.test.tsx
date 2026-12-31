import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import type { ReviewMarkdownExportResponse } from "../../api/review-cockpit";
import { ReviewMarkdownReportModal } from "./review-markdown-report-modal";

const endpoint = "/api/v1/portfolio/reviews/report-markdown";
const scope = {
	accountId: "manual-a",
	startDate: "2026-10-01",
	endDate: "2026-10-15",
	paperAccountId: "paper-a",
	strategyId: "strategy-a",
	benchmarkIndexCode: "000300.SH",
};
const report: ReviewMarkdownExportResponse = {
	account_id: "manual-a",
	start_date: "2026-10-01",
	end_date: "2026-10-15",
	filename: "original.md",
	markdown: "原报告正文",
	sections_included: ["metadata"],
	cash_reconciled: true,
	opening_valuation_complete: true,
	ending_valuation_complete: true,
	daily_valuation_complete: true,
	missing_quote_instruments: [],
};

function renderReport() {
	const client = new QueryClient();
	render(
		<QueryClientProvider client={client}>
			<ReviewMarkdownReportModal {...scope} onClose={vi.fn()} />
		</QueryClientProvider>,
	);
	return client;
}

function expectReportBlocked() {
	expect(screen.queryByText(report.filename)).toBeNull();
	expect(screen.queryByText(report.markdown)).toBeNull();
	expect(screen.queryByText("周期元数据")).toBeNull();
	expect(screen.getByRole("button", { name: "复制 Markdown" })).toBeDisabled();
	expect(screen.getByRole("button", { name: "下载 .md 文件" })).toBeDisabled();
}

describe("Markdown 复盘报告预览", () => {
	afterEach(() => {
		vi.restoreAllMocks();
	});

	it.each([{ account_id: "manual-b" }, { start_date: "2026-10-02" }, { end_date: "2026-10-14" }])(
		"拒绝错户或错期报告 %j，允许沿用原条件重试",
		async (mismatch) => {
			const urls: string[] = [];
			server.use(
				http.get(endpoint, ({ request }) => {
					urls.push(request.url);
					return HttpResponse.json({ data: urls.length === 1 ? { ...report, ...mismatch } : report });
				}),
			);
			renderReport();
			expect(await screen.findByRole("alert")).toHaveTextContent(/账户或区间不符/);
			expectReportBlocked();
			fireEvent.click(screen.getByRole("button", { name: /重试/ }));
			await screen.findByText(report.markdown);
			expect(urls).toHaveLength(2);
			expect(urls[1]).toBe(urls[0]);
			expect(screen.getByRole("button", { name: "下载 .md 文件" })).toBeEnabled();
		},
	);

	it("报告刷新失败后撤下缓存正文、文件名和操作，重试只展示新报告", async () => {
		server.use(http.get(endpoint, () => HttpResponse.json({ data: report })));
		const client = renderReport();
		await screen.findByText(report.markdown);
		server.use(http.get(endpoint, () => new HttpResponse(null, { status: 500 })));
		await act(() => client.invalidateQueries());
		await screen.findByRole("alert");
		expectReportBlocked();
		server.use(http.get(endpoint, () => HttpResponse.json({ data: { ...report, markdown: "重试新正文" } })));
		fireEvent.click(screen.getByRole("button", { name: /重试/ }));
		await screen.findByText("重试新正文");
		expect(screen.getByRole("button", { name: "复制 Markdown" })).toBeEnabled();
	});

	it("旧版复制回执晚于报告刷新时，不将新版标记为已复制", async () => {
		const user = userEvent.setup();
		let finishCopy: () => void = () => {};
		const pending = new Promise<void>((resolve) => {
			finishCopy = resolve;
		});
		const writeText = vi.spyOn(navigator.clipboard, "writeText").mockReturnValueOnce(pending);
		server.use(http.get(endpoint, () => HttpResponse.json({ data: report })));
		const client = renderReport();
		await screen.findByText(report.markdown);
		await user.click(screen.getByRole("button", { name: "复制 Markdown" }));
		expect(writeText).toHaveBeenCalledWith(report.markdown);
		server.use(http.get(endpoint, () => HttpResponse.json({ data: { ...report, markdown: "新版正文" } })));
		await act(() => client.invalidateQueries());
		await screen.findByText("新版正文");
		await act(async () => finishCopy());
		expect(screen.queryByText("已复制到剪贴板")).toBeNull();
		writeText.mockRejectedValueOnce(new Error("denied"));
		await user.click(screen.getByRole("button", { name: "复制 Markdown" }));
		await user.click(await screen.findByRole("button", { name: /复制失败，重试复制/ }));
		expect(await navigator.clipboard.readText()).toBe("新版正文");
		await screen.findByText("已复制到剪贴板");
	});
});
