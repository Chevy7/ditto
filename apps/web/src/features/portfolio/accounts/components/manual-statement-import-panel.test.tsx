import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import type { PreviewStatementImportRequest } from "../../api/manual-accounts";
import { IMPORT_COLUMNS } from "../lib/statement-import";
import { ManualStatementImportPanel } from "./manual-statement-import-panel";

afterEach(() => {
	server.resetHandlers();
	vi.restoreAllMocks();
});

function csvRow(cells: Partial<Record<(typeof IMPORT_COLUMNS)[number], string>>): string {
	return IMPORT_COLUMNS.map((column) => cells[column] ?? "").join(",");
}

describe("ManualStatementImportPanel (Stage N4D Pluggable Tonghuashun & Ditto CSV Preview + Import)", () => {
	it("uploads a binary GBK Tonghuashun statement as base64, previews merged rows/categories/duplicate fingerprints/warnings, and commits via importManualStatement", async () => {
		const user = userEvent.setup();
		const onImported = vi.fn();
		const previewPayloads: PreviewStatementImportRequest[] = [];
		const importPayloads: PreviewStatementImportRequest[] = [];

		server.use(
			http.post("/api/v1/portfolio/accounts/manual-a/statement-imports/preview", async ({ request }) => {
				const body = (await request.json()) as PreviewStatementImportRequest;
				previewPayloads.push(body);
				return HttpResponse.json({
					data: {
						account_id: "manual-a",
						parser_format_used: "tonghuashun",
						detected_encoding: "gb18030",
						delimiter: "\t",
						total_rows: 3,
						merged_order_groups: body.merge_same_order ? 1 : 0,
						new_count: 1,
						duplicate_count: 1,
						conflict_count: 0,
						failed_count: 0,
						ledger_hash: "revision-1",
						can_commit: true,
						before_cash_available: "80885.00",
						after_cash_available: "75575.00",
						cash_delta: "-5310.00",
						warnings: ["检测到 1 笔重复业务指纹将自动幂等跳过"],
						errors: [],
						items: [
							{
								row_numbers: [2, 3],
								event_type: "buy",
								trade_date: "2026-10-14",
								executed_at: "09:35:00",
								instrument_id: 1000001,
								raw_symbol: "600519",
								raw_security_name: "贵州茅台",
								raw_operation: "证券买入",
								quantity: "500",
								price: "10.6000",
								gross_amount: "5300.00",
								fees: "10.05",
								tax: "0.00",
								order_id: "HT8801",
								merged_fill_count: 2,
								business_fingerprint: "ths:buy:600519:HT8801:500",
								idempotency_key: "stmt:ths:buy:600519:HT8801:500",
								status: "new",
								warnings: [],
							},
							{
								row_numbers: [4],
								event_type: "dividend",
								trade_date: "2026-10-15",
								executed_at: null,
								instrument_id: 1000001,
								raw_symbol: "600519",
								raw_security_name: "贵州茅台",
								raw_operation: "股息入账",
								quantity: "0",
								price: "0.0000",
								gross_amount: "150.00",
								fees: "0.00",
								tax: "0.00",
								order_id: null,
								merged_fill_count: 1,
								business_fingerprint: "ths:dividend:600519:2026-10-15:150",
								idempotency_key: "stmt:ths:dividend:600519:2026-10-15:150",
								status: "duplicate",
								warnings: ["与账本已有指纹一致"],
							},
						],
					},
				});
			}),
			http.post("/api/v1/portfolio/accounts/manual-a/import-csv", async ({ request }) => {
				const body = (await request.json()) as PreviewStatementImportRequest;
				importPayloads.push(body);
				return HttpResponse.json(
					{
						data: {
							account_id: "manual-a",
							imported_count: 1,
							replayed_count: 1,
							failed_count: 0,
							errors: [],
							event_ids: ["evt-ths-1"],
							parser_format_used: "tonghuashun",
							detected_encoding: "gb18030",
							merged_order_groups: 1,
							warnings: [],
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualStatementImportPanel accountId="manual-a" events={[]} onImported={onImported} />);

		// Select Tonghuashun format & keep merge_same_order checked (default true)
		const formatSelect = screen.getByTestId("statement-parser-format");
		await user.selectOptions(formatSelect, "tonghuashun");
		expect(screen.getByTestId("statement-merge-same-order")).toBeChecked();

		// Upload raw non-UTF-8 GBK bytes (must be transmitted as exact base64, never mangled by UTF-8 text())
		const rawGbkBytes = new Uint8Array([0xb3, 0xc9, 0xbd, 0xbb, 0xc8, 0xd5, 0xc6, 0xda]); // "成交日期" in GBK
		const file = new File([rawGbkBytes], "ths-export.xls", { type: "text/tab-separated-values" });
		await user.upload(screen.getByLabelText("选择对账单 CSV 文件"), file);
		await user.click(screen.getByRole("button", { name: "解析预览" }));

		// Verify preview request carried exact base64 of GBK bytes & Tonghuashun params
		const previewBox = await screen.findByTestId("statement-import-preview");
		expect(previewPayloads).toHaveLength(1);
		expect(previewPayloads[0]?.parser_format).toBe("tonghuashun");
		expect(previewPayloads[0]?.merge_same_order).toBe(true);
		expect(previewPayloads[0]?.content_base64).toBe("s8m9u8jVxto=");
		expect(previewPayloads[0]?.csv_text).toBeNull();

		// Verify parsed metadata, business categories, merged order badge, duplicate fingerprint, warnings & cash delta
		expect(previewBox).toHaveTextContent("同花顺交割单");
		expect(previewBox).toHaveTextContent("gb18030");
		expect(previewBox).toHaveTextContent("合并同委托 1 组");
		expect(previewBox).toHaveTextContent("证券买入");
		expect(previewBox).toHaveTextContent("合并 2 笔");
		expect(previewBox).toHaveTextContent("600519");
		expect(previewBox).toHaveTextContent("贵州茅台");
		expect(previewBox).toHaveTextContent("股息入账");
		expect(previewBox).toHaveTextContent("重复指纹");
		expect(previewBox).toHaveTextContent("ths:buy:600519:HT8801:500");
		expect(previewBox).toHaveTextContent("80,885.00");
		expect(previewBox).toHaveTextContent("75,575.00");
		expect(screen.getByTestId("statement-import-warnings")).toHaveTextContent("检测到 1 笔重复业务指纹将自动幂等跳过");

		// Confirm import via one-click button
		await user.click(screen.getByTestId("statement-confirm-import-btn"));

		await screen.findByText(/导入完成：新入账 1 条、重放 1 条/);
		expect(importPayloads).toHaveLength(1);
		expect(importPayloads[0]).toMatchObject({
			content_base64: "s8m9u8jVxto=",
			parser_format: "tonghuashun",
			merge_same_order: true,
		});
		expect(onImported).toHaveBeenCalledTimes(1);
	});

	it("supports Ditto standard CSV paste with merge toggle disabled, blocks commit when can_commit is false, and resets cleanly", async () => {
		const user = userEvent.setup();
		const previewPayloads: PreviewStatementImportRequest[] = [];

		server.use(
			http.post("/api/v1/portfolio/accounts/manual-a/statement-imports/preview", async ({ request }) => {
				const body = (await request.json()) as PreviewStatementImportRequest;
				previewPayloads.push(body);
				return HttpResponse.json({
					data: {
						account_id: "manual-a",
						parser_format_used: "ditto_csv",
						detected_encoding: "utf-8",
						delimiter: ",",
						total_rows: 2,
						merged_order_groups: 0,
						new_count: 1,
						duplicate_count: 0,
						conflict_count: 1,
						failed_count: 1,
						ledger_hash: "revision-1",
						can_commit: false,
						before_cash_available: "80885.00",
						after_cash_available: "80885.00",
						cash_delta: "0.00",
						warnings: ["存在业务指纹冲突，请先核对后再入账"],
						errors: [{ row_number: 3, reason: "未知事件类型 wire_transfer" }],
						items: [
							{
								row_numbers: [2],
								event_type: "deposit",
								trade_date: "2026-06-11",
								executed_at: null,
								instrument_id: null,
								raw_symbol: null,
								raw_security_name: null,
								raw_operation: "deposit",
								quantity: "0",
								price: "0.0000",
								gross_amount: "20000.00",
								fees: "0.00",
								tax: "0.00",
								order_id: null,
								merged_fill_count: 1,
								business_fingerprint: "ditto:deposit:2026-06-11:20000",
								idempotency_key: "stmt:ditto:deposit:2026-06-11:20000",
								status: "conflict",
								warnings: ["同指纹金额不一致"],
							},
						],
					},
				});
			}),
		);

		render(<ManualStatementImportPanel accountId="manual-a" events={[]} onImported={vi.fn()} />);

		await user.selectOptions(screen.getByTestId("statement-parser-format"), "ditto_csv");
		await user.click(screen.getByTestId("statement-merge-same-order"));
		expect(screen.getByTestId("statement-merge-same-order")).not.toBeChecked();

		const pasteTarget = screen.getByLabelText("或粘贴 CSV 内容");
		await user.type(
			pasteTarget,
			[
				IMPORT_COLUMNS.join(","),
				csvRow({ event_type: "deposit", trade_date: "2026-06-11", gross_amount: "20000.00" }),
			].join("\n"),
		);
		await user.click(screen.getByRole("button", { name: "解析预览" }));

		await screen.findByTestId("statement-import-preview");
		expect(previewPayloads[0]?.parser_format).toBe("ditto_csv");
		expect(previewPayloads[0]?.merge_same_order).toBe(false);
		expect(previewPayloads[0]?.csv_text).toContain("deposit");
		expect(screen.getByTestId("statement-import-errors")).toHaveTextContent("未知事件类型 wire_transfer");
		expect(screen.getByText("冲突需核对")).toBeInTheDocument();
		expect(screen.getByTestId("statement-confirm-import-btn")).toBeDisabled();

		await user.click(screen.getByRole("button", { name: "重新选择文件" }));
		await waitFor(() => expect(screen.getByLabelText("或粘贴 CSV 内容")).toHaveValue(""));
		expect(screen.getByRole("button", { name: "解析预览" })).toBeDisabled();
	});

	it("surfaces preview and confirm API errors cleanly", async () => {
		const user = userEvent.setup();
		server.use(
			http.post("/api/v1/portfolio/accounts/manual-a/statement-imports/preview", () =>
				HttpResponse.json({ detail: "unsupported broker layout" }, { status: 422 }),
			),
		);

		render(<ManualStatementImportPanel accountId="manual-a" events={[]} onImported={vi.fn()} />);

		await user.type(screen.getByLabelText("或粘贴 CSV 内容"), "bad,header\n1,2");
		await user.click(screen.getByRole("button", { name: "解析预览" }));
		expect(await screen.findByRole("alert")).toHaveTextContent(/unsupported broker layout|422|失败/);

		// Now let preview succeed with 0 new rows (all duplicates) and fail confirm import
		server.use(
			http.post("/api/v1/portfolio/accounts/manual-a/statement-imports/preview", () =>
				HttpResponse.json({
					data: {
						account_id: "manual-a",
						parser_format_used: "ditto_csv",
						detected_encoding: "utf-8",
						delimiter: ",",
						total_rows: 1,
						merged_order_groups: 0,
						new_count: 0,
						duplicate_count: 1,
						conflict_count: 0,
						failed_count: 0,
						ledger_hash: "revision-1",
						can_commit: true,
						before_cash_available: "80885.00",
						after_cash_available: "80885.00",
						cash_delta: "0.00",
						warnings: [],
						errors: [],
						items: [
							{
								row_numbers: [2],
								event_type: "deposit",
								trade_date: "2026-06-11",
								executed_at: null,
								instrument_id: null,
								raw_symbol: null,
								raw_security_name: null,
								raw_operation: "deposit",
								quantity: "0",
								price: "0.0000",
								gross_amount: "1000.00",
								fees: "0.00",
								tax: "0.00",
								order_id: null,
								merged_fill_count: 1,
								business_fingerprint: "ditto:deposit:dup",
								idempotency_key: "stmt:ditto:deposit:dup",
								status: "duplicate",
								warnings: [],
							},
						],
					},
				}),
			),
			http.post("/api/v1/portfolio/accounts/manual-a/import-csv", () =>
				HttpResponse.json({ detail: "ledger write failed" }, { status: 500 }),
			),
		);

		await user.click(screen.getByRole("button", { name: "解析预览" }));
		const confirmBtn = await screen.findByTestId("statement-confirm-import-btn");
		expect(confirmBtn).toHaveTextContent("确认入账（1 条幂等核对）");
		await user.click(confirmBtn);
		expect(await screen.findByRole("alert")).toHaveTextContent(/ledger write failed|500|失败/);
	});
});
