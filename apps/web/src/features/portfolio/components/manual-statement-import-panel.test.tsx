import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";
import { server } from "@/mocks/server";
import type { ManualAccountEvent, ManualEventBody } from "../api/manual-accounts";
import { hashStatementContent, IMPORT_COLUMNS } from "../lib/statement-import";
import { ManualStatementImportPanel } from "./manual-statement-import-panel";

const LEDGER_EVENT: ManualAccountEvent = {
	account_id: "manual-a",
	account_kind: "manual",
	actor: "local-user",
	attachment_refs: [],
	corrects_event_id: null,
	currency: "CNY",
	event_hash: "account-event:sha256:event-001",
	event_id: "event-001",
	event_type: "opening_cash",
	external_reference: null,
	fees: "0.00",
	flow_position: null,
	gross_amount: "100000.00",
	idempotency_key: "opening-cash-001",
	instrument_id: null,
	net_cash: "100000.00",
	note: "",
	price: "0.0000",
	quantity: "0",
	recorded_at: "2026-08-01T08:00:00+08:00",
	replacement_event_type: null,
	reverses_event_id: null,
	settlement_date: "2026-08-01",
	source: "manual_entry",
	tax: "0.00",
	trade_date: "2026-08-01",
};

const DEPOSIT_EVENT: ManualAccountEvent = {
	...LEDGER_EVENT,
	event_id: "event-002",
	event_hash: "account-event:sha256:event-002",
	event_type: "deposit",
	gross_amount: "20000.00",
	net_cash: "20000.00",
	trade_date: "2026-06-11",
	settlement_date: "2026-06-11",
	flow_position: "start_of_day",
};

function csvRow(cells: Partial<Record<(typeof IMPORT_COLUMNS)[number], string>>): string {
	return IMPORT_COLUMNS.map((column) => cells[column] ?? "").join(",");
}

const CSV = [
	IMPORT_COLUMNS.join(","),
	csvRow({
		event_type: "buy",
		trade_date: "2026-06-10",
		instrument_id: "42",
		quantity: "100",
		price: "10.00",
		gross_amount: "1000.00",
		fees: "5.00",
	}),
	csvRow({ event_type: "deposit", trade_date: "2026-06-11", gross_amount: "20000.00", flow_position: "start_of_day" }),
	csvRow({ event_type: "dividend", trade_date: "2026-06-12", instrument_id: "77", gross_amount: "500.00" }),
	csvRow({ event_type: "wire_transfer", trade_date: "2026-06-13", gross_amount: "999.00" }),
].join("\r\n");

function receiptResponse(body: ManualEventBody, status: "created" | "replayed") {
	return HttpResponse.json(
		{
			data: {
				account: {
					account_id: "manual-a",
					kind: "manual",
					name: "我的实盘记录",
					opened_at: "2026-08-01T00:00:00+08:00",
					currency: "CNY",
				},
				event: { ...DEPOSIT_EVENT, event_type: body.event_type, idempotency_key: body.idempotency_key },
				status,
			},
		},
		{ status: 201 },
	);
}

async function uploadAndPreview(user: ReturnType<typeof userEvent.setup>) {
	await user.upload(
		screen.getByLabelText("选择对账单 CSV 文件"),
		new File([CSV], "statement.csv", { type: "text/csv" }),
	);
	await user.click(screen.getByRole("button", { name: "解析预览" }));
	await screen.findByText("解析失败：未知事件类型「wire_transfer」");
}

describe("ManualStatementImportPanel", () => {
	it("previews per-row validation and duplicate marks, then posts only included rows with derived keys", async () => {
		const user = userEvent.setup();
		const onImported = vi.fn();
		const posted: ManualEventBody[] = [];
		server.use(
			http.post("/api/v1/manual/accounts/manual-a/events", async ({ request }) => {
				const body = (await request.json()) as ManualEventBody;
				posted.push(body);
				return receiptResponse(body, "created");
			}),
		);

		render(<ManualStatementImportPanel accountId="manual-a" events={[DEPOSIT_EVENT]} onImported={onImported} />);

		await uploadAndPreview(user);
		// 预览：3 行可入账（1 行与账本 deposit 撞为疑似重复）、1 行解析错误且无勾选框。
		expect(screen.getByText(/共 4 行：3 行可入账（其中 1 行疑似重复）、1 行解析错误/)).toBeInTheDocument();
		expect(screen.getByText("解析失败：未知事件类型「wire_transfer」")).toBeInTheDocument();
		expect(screen.getByText("疑似重复（与账本已有事件一致）")).toBeInTheDocument();
		expect(screen.queryByLabelText("排除第 5 行")).toBeNull();
		expect(screen.getByRole("button", { name: "确认入账（3 行）" })).toBeEnabled();

		// 排除 dividend 行（文件第 4 行）后确认：只提交 buy 与 deposit。
		await user.click(screen.getByLabelText("排除第 4 行"));
		expect(screen.getByRole("button", { name: "确认入账（2 行）" })).toBeEnabled();
		await user.click(screen.getByRole("button", { name: "确认入账（2 行）" }));

		await screen.findByText(/导入完成：新入账 2 行、重放 0 行。/);
		const fileHash = await hashStatementContent(CSV);
		expect(posted.map((body) => body.idempotency_key)).toEqual([`import:${fileHash}:0`, `import:${fileHash}:1`]);
		expect(posted[0]).toMatchObject({ event_type: "buy", instrument_id: 42, fees: "5.00" });
		expect(posted[1]).toMatchObject({ event_type: "deposit", flow_position: "start_of_day" });
		expect(onImported).toHaveBeenCalledTimes(1);
	});

	it("replays the same file without duplicating: identical derived keys hit the server again as replays", async () => {
		const user = userEvent.setup();
		const posted: ManualEventBody[] = [];
		const seenKeys = new Set<string>();
		server.use(
			http.post("/api/v1/manual/accounts/manual-a/events", async ({ request }) => {
				const body = (await request.json()) as ManualEventBody;
				posted.push(body);
				// 同一幂等键第二次到达=服务端精确重放（同一文件再次确认）。
				const status = seenKeys.has(body.idempotency_key) ? "replayed" : "created";
				seenKeys.add(body.idempotency_key);
				return receiptResponse(body, status);
			}),
		);

		render(<ManualStatementImportPanel accountId="manual-a" events={[]} onImported={vi.fn()} />);

		await uploadAndPreview(user);
		await user.click(screen.getByRole("button", { name: "确认入账（3 行）" }));
		await screen.findByText(/导入完成：新入账 3 行、重放 0 行。/);

		// 不换文件直接再次确认：键不变，服务端全部重放，零双记。
		await user.click(screen.getByRole("button", { name: "确认入账（3 行）" }));
		await screen.findByText(/导入完成：新入账 0 行、重放 3 行。/);
		const fileHash = await hashStatementContent(CSV);
		expect(posted).toHaveLength(6);
		expect(new Set(posted.map((body) => body.idempotency_key))).toEqual(
			new Set([`import:${fileHash}:0`, `import:${fileHash}:1`, `import:${fileHash}:2`]),
		);
	});

	it("reports per-row posting failures without swallowing the remaining rows", async () => {
		const user = userEvent.setup();
		const posted: ManualEventBody[] = [];
		server.use(
			http.post("/api/v1/manual/accounts/manual-a/events", async ({ request }) => {
				const body = (await request.json()) as ManualEventBody;
				posted.push(body);
				if (body.event_type === "deposit") {
					return HttpResponse.json(
						{ error: "Unprocessable Entity", detail: "deposit rejected by ledger" },
						{ status: 422 },
					);
				}
				return receiptResponse(body, "created");
			}),
		);

		render(<ManualStatementImportPanel accountId="manual-a" events={[]} onImported={vi.fn()} />);

		await uploadAndPreview(user);
		await user.click(screen.getByRole("button", { name: "确认入账（3 行）" }));

		await screen.findByText(/导入完成：新入账 2 行、重放 0 行、失败 1 行。/);
		expect(screen.getByText(/第 3 行（资金存入）：/)).toBeInTheDocument();
		expect(posted).toHaveLength(3);
	});

	it("previews pasted content and marks an intra-file repeat, with reset back to input", async () => {
		const user = userEvent.setup();
		render(<ManualStatementImportPanel accountId="manual-a" events={[]} onImported={vi.fn()} />);

		const pasteTarget = screen.getByLabelText("或粘贴 CSV 内容");
		await user.clear(pasteTarget);
		await user.type(
			pasteTarget,
			[
				IMPORT_COLUMNS.join(","),
				csvRow({ event_type: "deposit", trade_date: "2026-06-11", gross_amount: "20000.00" }),
				csvRow({ event_type: "deposit", trade_date: "2026-06-11", gross_amount: "20000.00" }),
			].join("\n"),
		);
		await user.click(screen.getByRole("button", { name: "解析预览" }));
		await screen.findByText("共 2 行：2 行可入账（其中 1 行疑似重复）、0 行解析错误（来源：粘贴内容）");
		expect(screen.getByText("疑似重复（与文件内更早一行一致）")).toBeInTheDocument();

		await user.click(screen.getByRole("button", { name: "重新选择文件" }));
		await waitFor(() => expect(screen.getByLabelText("或粘贴 CSV 内容")).toHaveValue(""));
		expect(screen.getByRole("button", { name: "解析预览" })).toBeDisabled();
	});
});
