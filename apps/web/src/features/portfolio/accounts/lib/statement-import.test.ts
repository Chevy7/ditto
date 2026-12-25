import { describe, expect, it } from "vitest";
import type { ManualAccountEvent } from "../../api/manual-accounts";
import {
	findDuplicateRows,
	hashStatementContent,
	IMPORT_COLUMNS,
	importIdempotencyKey,
	importRowToEventBody,
	parseStatementCsv,
	toStatementTemplateCsv,
} from "./statement-import";

const HEADER = IMPORT_COLUMNS.join(",");

type StatementCells = Partial<Record<(typeof IMPORT_COLUMNS)[number], string>>;

/** 按列名构造数据行：列数由 IMPORT_COLUMNS 保证，避免手数逗号。 */
function csvRow(cells: StatementCells): string {
	return IMPORT_COLUMNS.map((column) => cells[column] ?? "").join(",");
}

function parseDataRows(csv: string) {
	return parseStatementCsv(`${HEADER}\n${csv}`).rows;
}

function ledgerEvent(overrides: Partial<ManualAccountEvent>): ManualAccountEvent {
	return {
		account_id: "manual-a",
		account_kind: "manual",
		actor: "local-user",
		attachment_refs: [],
		corrects_event_id: null,
		currency: "CNY",
		event_hash: "hash",
		event_id: "event-1",
		event_type: "buy",
		external_reference: null,
		fees: "0.00",
		flow_position: null,
		gross_amount: "1000.00",
		idempotency_key: "k-1",
		instrument_id: 42,
		net_cash: "-1000.00",
		note: "",
		price: "10.0000",
		quantity: "100",
		recorded_at: "2026-06-10T08:00:00+08:00",
		replacement_event_type: null,
		reverses_event_id: null,
		settlement_date: "2026-06-10",
		source: "manual_entry",
		tax: "0.00",
		trade_date: "2026-06-10",
		...overrides,
	};
}

describe("parseStatementCsv（RFC 4180 词法）", () => {
	it("parses quoted cells containing commas, escaped quotes, CRLF endings, and embedded newlines", () => {
		const first = csvRow({
			event_type: "buy",
			trade_date: "2026-06-10",
			settlement_date: "2026-06-10",
			instrument_id: "42",
			quantity: "100",
			price: "10.00",
			gross_amount: "1000.00",
			fees: "5.00",
			external_reference: "REF-1",
			note: '"含逗号，备注"',
			attachment_refs: "a.pdf;b.pdf",
		});
		// 引号内换行：单元格值含真实 CRLF，且必须由 CSV 引号包裹。
		const second = csvRow({
			event_type: "sell",
			trade_date: "2026-06-11",
			settlement_date: "2026-06-12",
			instrument_id: "42",
			quantity: "50",
			price: "11.00",
			gross_amount: "550.00",
			tax: "10",
			note: '"跨行\r\n备注，含 ""转义"""',
		});
		const rows = parseDataRows([first, second].join("\r\n"));
		expect(rows).toHaveLength(2);
		const parsedFirst = rows[0];
		const parsedSecond = rows[1];
		if (parsedFirst?.kind !== "valid" || parsedSecond?.kind !== "valid") {
			throw new Error(`expected valid rows, got ${JSON.stringify(rows)}`);
		}
		expect(parsedFirst.note).toBe("含逗号，备注");
		expect(parsedFirst.attachmentRefs).toEqual(["a.pdf", "b.pdf"]);
		expect(parsedFirst.externalReference).toBe("REF-1");
		expect(parsedSecond.note).toBe('跨行\n备注，含 "转义"');
		expect(parsedSecond.settlementDate).toBe("2026-06-12");
		// 引号内换行计入行号：第二条数据从文件第 3 行开始，跨行备注不改变起始行号。
		expect(parsedSecond.lineNumber).toBe(3);
	});

	it("marks an unterminated quote explicitly and reports truncation instead of dropping rows silently", () => {
		const csv = `${csvRow({ event_type: "buy", trade_date: "2026-06-10", note: '"未闭合' })}`;
		const result = parseStatementCsv(`${HEADER}\n${csv}`);
		// 未闭合引号行没有完整记录可产出：以显式错误行交代，不静默吞掉。
		expect(result).toEqual({
			rows: [
				{
					kind: "error",
					rowIndex: 0,
					lineNumber: 2,
					message: "字段引号未闭合：该行起的剩余内容无法解析，请修复后重新预览",
				},
			],
			truncated: true,
		});
	});

	it("reports per-row errors: unknown type, invalid dates, non-numeric amounts, column count mismatch", () => {
		const shortRow = IMPORT_COLUMNS.slice(0, 12)
			.map((column) => (column === "event_type" ? "buy" : column === "trade_date" ? "2026-06-10" : ""))
			.join(",");
		const csv = [
			csvRow({ event_type: "wire_transfer", trade_date: "2026-06-13", gross_amount: "999.00" }),
			csvRow({ event_type: "buy", trade_date: "2026-13-01", instrument_id: "42", gross_amount: "1000.00" }),
			csvRow({ event_type: "deposit", trade_date: "2026-6-2", gross_amount: "100.00" }),
			csvRow({
				event_type: "buy",
				trade_date: "2026-06-10",
				instrument_id: "42",
				quantity: "abc",
				price: "10.00",
				gross_amount: "1000.00",
			}),
			shortRow,
		].join("\n");
		const rows = parseDataRows(csv);
		expect(rows.map((row) => row.kind)).toEqual(["error", "error", "error", "error", "error"]);
		const messages = rows.map((row) => (row.kind === "error" ? row.message : ""));
		expect(messages[0]).toContain("未知事件类型「wire_transfer」");
		expect(messages[1]).toContain("交易日期「2026-13-01」无效");
		expect(messages[2]).toContain("交易日期「2026-6-2」无效");
		expect(messages[3]).toContain("数量「abc」不是有效数字");
		expect(messages[4]).toContain("列数 12，应为 13");
		// 行号定位：数据行从表头（第 1 行）之后开始。
		expect(rows.map((row) => (row.kind === "error" ? row.lineNumber : 0))).toEqual([2, 3, 4, 5, 6]);
	});

	it("mirrors ledger business rules: missing instrument, non-positive amounts, negative values, flow_position scope", () => {
		const csv = [
			csvRow({ event_type: "buy", trade_date: "2026-06-10", quantity: "100", price: "10.00", gross_amount: "1000.00" }),
			csvRow({ event_type: "deposit", trade_date: "2026-06-10", gross_amount: "0" }),
			csvRow({ event_type: "sell", trade_date: "2026-06-10", instrument_id: "42", quantity: "0", price: "10.00" }),
			csvRow({
				event_type: "buy",
				trade_date: "2026-06-10",
				instrument_id: "42",
				quantity: "100",
				price: "-1.00",
				gross_amount: "1000.00",
			}),
			csvRow({
				event_type: "interest",
				trade_date: "2026-06-10",
				gross_amount: "100.00",
				flow_position: "start_of_day",
			}),
			csvRow({ event_type: "dividend", trade_date: "2026-06-10", instrument_id: "77", gross_amount: "500.00" }),
		].join("\n");
		const rows = parseDataRows(csv);
		expect(rows[0]?.kind).toBe("error");
		if (rows[0]?.kind === "error") expect(rows[0].message).toContain("buy 必须填写 instrument_id");
		expect(rows[1]?.kind).toBe("error");
		if (rows[1]?.kind === "error") expect(rows[1].message).toContain("deposit 总额必须为正");
		expect(rows[2]?.kind).toBe("error");
		if (rows[2]?.kind === "error") expect(rows[2].message).toContain("sell 数量必须为正");
		expect(rows[3]?.kind).toBe("error");
		if (rows[3]?.kind === "error") expect(rows[3].message).toContain("价格不能为负");
		expect(rows[4]?.kind).toBe("error");
		if (rows[4]?.kind === "error") expect(rows[4].message).toContain("flow_position 仅适用于");
		// 合法的 dividend（现金入账 + instrument）通过。
		expect(rows[5]?.kind).toBe("valid");
	});

	it("applies defaults: settlement falls back to trade date and empty numerics become 0", () => {
		const rows = parseDataRows(csvRow({ event_type: "deposit", trade_date: "2026-06-11", gross_amount: "20000.00" }));
		const row = rows[0];
		if (row?.kind !== "valid") throw new Error(`expected valid row, got ${JSON.stringify(row)}`);
		expect(row.settlementDate).toBe("2026-06-11");
		expect(row.quantity).toBe("0");
		expect(row.price).toBe("0");
		expect(row.fees).toBe("0");
		expect(row.tax).toBe("0");
		expect(row.flowPosition).toBeNull();
		expect(row.externalReference).toBeNull();
	});

	it("rejects a non-canonical header (missing, unknown, or duplicated columns) with a fix hint", () => {
		const missing = parseStatementCsv(
			`${HEADER.replace(",gross_amount", "")}\n${csvRow({ event_type: "deposit", trade_date: "2026-06-10", gross_amount: "1" })}`,
		);
		expect(missing.rows[0]?.kind).toBe("error");
		if (missing.rows[0]?.kind === "error") {
			expect(missing.rows[0].message).toContain("缺少列：gross_amount");
			expect(missing.rows[0].message).toContain("请下载模板");
		}
		const unknown = parseStatementCsv(`${HEADER},extra_col\n`);
		expect(unknown.rows[0]?.kind).toBe("error");
		if (unknown.rows[0]?.kind === "error") expect(unknown.rows[0].message).toContain("未知列：extra_col");
		const duplicated = parseStatementCsv(`${HEADER.replace("note", "gross_amount")}\n`);
		expect(duplicated.rows[0]?.kind).toBe("error");
		const empty = parseStatementCsv("");
		expect(empty.rows[0]?.kind).toBe("error");
		if (empty.rows[0]?.kind === "error") expect(empty.rows[0].message).toContain("文件为空");
	});

	it("accepts a reordered header as long as the column set matches exactly, and skips blank lines", () => {
		const reordered = [...IMPORT_COLUMNS].reverse().join(",");
		const depositCells: StatementCells = {
			event_type: "deposit",
			trade_date: "2026-06-11",
			gross_amount: "20000.00",
			fees: "0",
			tax: "0",
		};
		const depositRow = [...IMPORT_COLUMNS]
			.reverse()
			.map((column) => depositCells[column] ?? "")
			.join(",");
		const rows = parseStatementCsv(`${reordered}\r\n\r\n${depositRow}\r\n`).rows;
		expect(rows).toHaveLength(1);
		const row = rows[0];
		if (row?.kind !== "valid") throw new Error("expected valid row under reordered header");
		expect(row.eventType).toBe("deposit");
		expect(row.grossAmount).toBe("20000.00");
		expect(row.tradeDate).toBe("2026-06-11");
	});

	it("strips a UTF-8 BOM before matching the header", () => {
		const result = parseStatementCsv(
			`\ufeff${HEADER}\n${csvRow({ event_type: "deposit", trade_date: "2026-06-11", gross_amount: "20000.00" })}`,
		);
		expect(result.rows[0]?.kind).toBe("valid");
	});
});

describe("findDuplicateRows（重复检测）", () => {
	it("marks a row that matches an existing ledger event on type, date, amount, and instrument", () => {
		const rows = parseDataRows(
			csvRow({
				event_type: "buy",
				trade_date: "2026-06-10",
				instrument_id: "42",
				quantity: "100",
				price: "10.00",
				gross_amount: "1000.00",
			}),
		);
		const duplicates = findDuplicateRows(rows, [ledgerEvent({})]);
		expect(duplicates.get(0)).toBe("ledger");
	});

	it("does not mark rows differing in any single identity axis", () => {
		const rows = parseDataRows(
			[
				csvRow({
					event_type: "buy",
					trade_date: "2026-06-11",
					instrument_id: "42",
					quantity: "100",
					price: "10.00",
					gross_amount: "1000.00",
				}),
				csvRow({
					event_type: "buy",
					trade_date: "2026-06-10",
					instrument_id: "43",
					quantity: "100",
					price: "10.00",
					gross_amount: "1000.00",
				}),
				csvRow({
					event_type: "buy",
					trade_date: "2026-06-10",
					instrument_id: "42",
					quantity: "100",
					price: "10.00",
					gross_amount: "1001.00",
				}),
				csvRow({
					event_type: "sell",
					trade_date: "2026-06-10",
					instrument_id: "42",
					quantity: "100",
					price: "10.00",
					gross_amount: "1000.00",
				}),
			].join("\n"),
		);
		const duplicates = findDuplicateRows(rows, [ledgerEvent({})]);
		expect(duplicates.size).toBe(0);
	});

	it("treats null and numeric instrument ids as distinct identities and matches null to null", () => {
		const cashEvent = ledgerEvent({
			event_type: "deposit",
			gross_amount: "20000.00",
			instrument_id: null,
			trade_date: "2026-06-11",
		});
		const rows = parseDataRows(
			[
				csvRow({ event_type: "deposit", trade_date: "2026-06-11", gross_amount: "20000.00" }),
				csvRow({ event_type: "interest", trade_date: "2026-06-11", gross_amount: "20000.00" }),
			].join("\n"),
		);
		const duplicates = findDuplicateRows(rows, [cashEvent]);
		expect(duplicates.get(0)).toBe("ledger");
		expect(duplicates.has(1)).toBe(false);
	});

	it("marks an intra-file repeat against an earlier row, and ledger matches take precedence", () => {
		const rows = parseDataRows(
			[
				csvRow({ event_type: "deposit", trade_date: "2026-06-11", gross_amount: "20000.00" }),
				csvRow({ event_type: "deposit", trade_date: "2026-06-11", gross_amount: "20000.00" }),
				csvRow({ event_type: "deposit", trade_date: "2026-06-11", gross_amount: "20000.00" }),
			].join("\n"),
		);
		const duplicates = findDuplicateRows(rows, []);
		expect(duplicates.get(0)).toBeUndefined();
		expect(duplicates.get(1)).toBe("file");
		const withLedger = findDuplicateRows(rows, [
			ledgerEvent({ event_type: "deposit", gross_amount: "20000.00", instrument_id: null, trade_date: "2026-06-11" }),
		]);
		expect(withLedger.get(0)).toBe("ledger");
		expect(withLedger.get(1)).toBe("ledger");
	});
});

describe("content identity and idempotency keys", () => {
	it("derives a stable hash for identical content regardless of entry path", async () => {
		const text = `${HEADER}\r\n${csvRow({ event_type: "deposit", trade_date: "2026-06-11", gross_amount: "20000.00" })}\r\n`;
		expect(await hashStatementContent(text)).toBe(await hashStatementContent(text));
		expect(await hashStatementContent(text)).toHaveLength(64);
		expect(await hashStatementContent(`${text}x`)).not.toBe(await hashStatementContent(text));
	});

	it("hashes logical content: line-ending, BOM and trailing-newline re-saves replay, not re-post", async () => {
		const lf = `${HEADER}\n${csvRow({ event_type: "deposit", trade_date: "2026-06-11", gross_amount: "20000.00" })}\n`;
		const crlf = lf.replace(/\n/g, "\r\n");
		const bom = `\uFEFF${lf}`;
		const noTrailing = lf.trimEnd();
		const base = await hashStatementContent(lf);
		expect(await hashStatementContent(crlf)).toBe(base);
		expect(await hashStatementContent(bom)).toBe(base);
		expect(await hashStatementContent(noTrailing)).toBe(base);
	});

	it("derives per-row keys from file hash and row index", () => {
		const hash = "a".repeat(64);
		expect(importIdempotencyKey(hash, 0)).toBe(`import:${hash}:0`);
		expect(importIdempotencyKey(hash, 12)).toBe(`import:${hash}:12`);
	});

	it("reports an unterminated header quote as a quote error, not an empty file", () => {
		const result = parseStatementCsv(`${HEADER},"oops\ndoesn't matter`);
		const row = result.rows[0];
		if (row?.kind !== "error") throw new Error("expected error row");
		expect(row.message).toContain("字段引号未闭合");
		expect(result.truncated).toBe(true);
	});
});

describe("toStatementTemplateCsv", () => {
	it("emits CRLF rows with the canonical header and example rows parseable by the same parser", () => {
		const template = toStatementTemplateCsv();
		expect(template.split("\r\n")).toHaveLength(3);
		expect(template.split("\r\n")[0]).toBe(HEADER);
		const parsed = parseStatementCsv(template);
		expect(parsed.truncated).toBe(false);
		expect(parsed.rows).toHaveLength(2);
		const buy = parsed.rows[0];
		if (buy?.kind !== "valid") throw new Error("template buy row must be valid");
		expect(buy.eventType).toBe("buy");
		expect(buy.instrumentId).toBe(600519);
		const deposit = parsed.rows[1];
		if (deposit?.kind !== "valid") throw new Error("template deposit row must be valid");
		expect(deposit.flowPosition).toBe("start_of_day");
	});

	it("maps a valid row to the exact record-event body shape with the derived key", () => {
		const rows = parseDataRows(
			csvRow({
				event_type: "buy",
				trade_date: "2026-06-10",
				instrument_id: "42",
				quantity: "100",
				price: "10.00",
				gross_amount: "1000.00",
				fees: "5.00",
				tax: "1.50",
				external_reference: "REF-9",
				note: "备注",
				attachment_refs: "a.pdf;b.pdf",
			}),
		);
		const row = rows[0];
		if (row?.kind !== "valid") throw new Error("expected valid row");
		expect(importRowToEventBody(row, "import:deadbeef:0")).toEqual({
			actor: "local-user",
			attachment_refs: ["a.pdf", "b.pdf"],
			event_type: "buy",
			external_reference: "REF-9",
			fees: "5.00",
			gross_amount: "1000.00",
			idempotency_key: "import:deadbeef:0",
			instrument_id: 42,
			net_cash: null,
			note: "备注",
			price: "10.00",
			quantity: "100",
			settlement_date: "2026-06-10",
			tax: "1.50",
			trade_date: "2026-06-10",
			flow_position: null,
		});
	});

	it("accepts optional executed_at (and Chinese alias 成交时间) and rejects invalid HH:MM:SS values", () => {
		const headerWithTime = `${HEADER},成交时间`;
		const validRow = `${csvRow({
			event_type: "buy",
			trade_date: "2026-06-10",
			instrument_id: "42",
			quantity: "100",
			price: "10.00",
			gross_amount: "1000.00",
		})},09:35:12`;
		const invalidRow = `${csvRow({
			event_type: "buy",
			trade_date: "2026-06-10",
			instrument_id: "42",
			quantity: "100",
			price: "10.00",
			gross_amount: "1000.00",
		})},25:99:00`;

		const parsed = parseStatementCsv(`${headerWithTime}\n${validRow}\n${invalidRow}`);
		expect(parsed.rows).toHaveLength(2);
		const first = parsed.rows[0];
		const second = parsed.rows[1];
		expect(first?.kind).toBe("valid");
		if (first?.kind === "valid") {
			expect(first.executedAt).toBe("09:35:12");
			expect(importRowToEventBody(first, "import:abc:0").executed_at).toBe("09:35:12");
		}
		expect(second?.kind).toBe("error");
		if (second?.kind === "error") {
			expect(second.message).toContain("成交时间");
		}
	});
});
