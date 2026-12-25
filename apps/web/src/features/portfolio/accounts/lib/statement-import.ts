import type {
	ManualAccountEvent,
	ManualBusinessEventType,
	ManualEventRequest,
	ManualFlowPosition,
} from "../../api/manual-accounts";

/**
 * 对账单流水导入（票 772）：CSV 一行 = 一条 Manual 事件。
 *
 * 列集与现有事件录入（ManualEventRequest / manual-account-event-composer）一一对应，
 * 不另造第二套流水词汇；模板 CSV 由同一份列定义生成，避免手维护模板字符串。
 * 校验镜像服务端账本规则（quantity/price/gross/fees/tax 非负、按类型必填
 * instrument/正数量/正总额），服务端重建仍是最终裁决。
 */

/** 规范列顺序（表头允许任意顺序，但列集必须完全一致）。 */
export const IMPORT_COLUMNS = [
	"event_type",
	"trade_date",
	"settlement_date",
	"instrument_id",
	"quantity",
	"price",
	"gross_amount",
	"fees",
	"tax",
	"flow_position",
	"external_reference",
	"note",
	"attachment_refs",
] as const;

const IMPORT_COLUMN_SET = new Set<string>(IMPORT_COLUMNS);
const EXECUTED_AT_COLUMN_ALIASES = new Set<string>([
	"executed_at",
	"成交时间",
	"成交时刻",
	"trade_time",
	"execution_time",
	"fill_time",
]);
const TIME_HMS_PATTERN = /^(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/u;

/** 附件引用在单元格内用分号分隔，避免与 CSV 逗号歧义。 */
const ATTACHMENT_REF_SEPARATOR = ";";

const BUSINESS_EVENT_TYPES: readonly ManualBusinessEventType[] = [
	"opening_cash",
	"opening_position",
	"buy",
	"sell",
	"deposit",
	"withdrawal",
	"fee",
	"tax",
	"interest",
	"dividend",
	"transfer_in",
	"transfer_out",
	"split",
	"merge",
	"other_corporate_action",
];
const BUSINESS_EVENT_TYPE_SET = new Set<string>(BUSINESS_EVENT_TYPES);

/** 与账本同口径：这些类型必须有 instrument（票 772 镜像服务端规则）。 */
const REQUIRES_INSTRUMENT_TYPES = new Set<string>([
	"buy",
	"sell",
	"opening_position",
	"transfer_in",
	"transfer_out",
	"split",
	"merge",
	"other_corporate_action",
	"dividend",
]);
/** 数量与价格都必须为正（交易与证券过户）。 */
const POSITIVE_QUANTITY_PRICE_TYPES = new Set<string>([
	"buy",
	"sell",
	"opening_position",
	"transfer_in",
	"transfer_out",
]);
/** 总额必须为正（现金进出类型）。 */
const POSITIVE_GROSS_TYPES = new Set<string>([
	"opening_cash",
	"deposit",
	"withdrawal",
	"fee",
	"tax",
	"interest",
	"dividend",
]);
/** 数量必须为正（公司行动）。 */
const POSITIVE_QUANTITY_TYPES = new Set<string>(["split", "merge", "other_corporate_action"]);
const FLOW_POSITION_VALUES: readonly ManualFlowPosition[] = ["start_of_day", "end_of_day", "intraday"];

const DECIMAL_PATTERN = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/u;
const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/u;

export interface ImportRowError {
	readonly kind: "error";
	/** 数据行序号（0 起，不含表头）：同一文件的行身份，幂等键由此派生。 */
	readonly rowIndex: number;
	/** 文件内行号（1 起，含表头）：给用户看的定位。 */
	readonly lineNumber: number;
	readonly message: string;
}

export interface ImportRowValid {
	readonly kind: "valid";
	readonly rowIndex: number;
	readonly lineNumber: number;
	readonly eventType: ManualBusinessEventType;
	readonly tradeDate: string;
	readonly settlementDate: string;
	readonly instrumentId: number | null;
	readonly quantity: string;
	readonly price: string;
	readonly grossAmount: string;
	readonly fees: string;
	readonly tax: string;
	readonly flowPosition: ManualFlowPosition | null;
	readonly externalReference: string | null;
	readonly note: string;
	readonly attachmentRefs: readonly string[];
	readonly executedAt?: string | null;
}

export type ImportRow = ImportRowError | ImportRowValid;

export interface StatementParseResult {
	readonly rows: readonly ImportRow[];
	/** true 表示存在未闭合引号：该行之后的剩余内容无法恢复，已如实截断。 */
	readonly truncated: boolean;
}

interface CsvRecord {
	readonly cells: readonly string[];
	/** 该记录首字符所在行号（1 起，引号内换行已计入）。 */
	readonly lineNumber: number;
}

interface CsvLexResult {
	readonly records: readonly CsvRecord[];
	readonly unterminatedQuoteLine: number | null;
}

/**
 * RFC 4180 词法：逗号分隔、双引号包裹（"" 转义、引号内可含逗号/换行）、
 * CRLF/CR/LF 行结尾；完全空行跳过。未闭合引号返回起始行号，由上层标错。
 */
function lexStatementCsv(text: string): CsvLexResult {
	const records: CsvRecord[] = [];
	let cells: string[] = [];
	let cell = "";
	let inQuotes = false;
	let sawField = false;
	let line = 1;
	let recordStartLine = 1;
	let index = 0;
	while (index < text.length) {
		const char = text[index] ?? "";
		if (inQuotes) {
			if (char === '"') {
				if (text[index + 1] === '"') {
					cell += '"';
					index += 2;
					continue;
				}
				inQuotes = false;
				index += 1;
				continue;
			}
			if (char === "\r" || char === "\n") {
				line += 1;
				if (char === "\r" && text[index + 1] === "\n") index += 2;
				else index += 1;
				cell += "\n";
				continue;
			}
			cell += char;
			index += 1;
			continue;
		}
		if (char === '"' && cell === "") {
			inQuotes = true;
			sawField = true;
			index += 1;
			continue;
		}
		if (char === ",") {
			cells.push(cell);
			cell = "";
			index += 1;
			continue;
		}
		if (char === "\r" || char === "\n") {
			if (sawField || cell !== "" || cells.length > 0) {
				cells.push(cell);
				records.push({ cells, lineNumber: recordStartLine });
				cells = [];
				cell = "";
				sawField = false;
			}
			if (char === "\r" && text[index + 1] === "\n") index += 2;
			else index += 1;
			line += 1;
			recordStartLine = line;
			continue;
		}
		cell += char;
		sawField = true;
		index += 1;
	}
	if (inQuotes) return { records, unterminatedQuoteLine: recordStartLine };
	if (sawField || cell !== "" || cells.length > 0) {
		cells.push(cell);
		records.push({ cells, lineNumber: recordStartLine });
	}
	return { records, unterminatedQuoteLine: null };
}

function isValidCalendarDate(value: string): boolean {
	if (!DATE_PATTERN.test(value)) return false;
	const year = Number(value.slice(0, 4));
	const month = Number(value.slice(5, 7));
	const day = Number(value.slice(8, 10));
	const utc = new Date(Date.UTC(year, month - 1, day));
	return utc.getUTCFullYear() === year && utc.getUTCMonth() === month - 1 && utc.getUTCDate() === day;
}

/** 数值单元格：空=缺省；必须十进制字面量且可解析（原样透传给服务端 Decimal）。 */
function decimalCell(raw: string, column: string, fallback: string, rowErrors: string[]): string {
	const value = raw.trim();
	if (value === "") return fallback;
	if (!DECIMAL_PATTERN.test(value) || !Number.isFinite(Number(value))) {
		rowErrors.push(`${column}「${value}」不是有效数字`);
		return fallback;
	}
	return value;
}

function validateBusinessRules(row: Omit<ImportRowValid, "kind" | "rowIndex" | "lineNumber">, errors: string[]): void {
	const eventType = row.eventType;
	const requireInstrument = REQUIRES_INSTRUMENT_TYPES.has(eventType);
	if (requireInstrument && row.instrumentId === null) errors.push(`${eventType} 必须填写 instrument_id`);
	if (POSITIVE_QUANTITY_PRICE_TYPES.has(eventType)) {
		if (Number(row.quantity) <= 0) errors.push(`${eventType} 数量必须为正`);
		if (Number(row.price) <= 0) errors.push(`${eventType} 价格必须为正`);
	}
	if (POSITIVE_GROSS_TYPES.has(eventType) && Number(row.grossAmount) <= 0) {
		errors.push(`${eventType} 总额必须为正`);
	}
	if (POSITIVE_QUANTITY_TYPES.has(eventType) && Number(row.quantity) <= 0) {
		errors.push(`${eventType} 数量必须为正`);
	}
	for (const [column, value] of [
		["数量", row.quantity],
		["价格", row.price],
		["总额", row.grossAmount],
		["费用", row.fees],
		["税费", row.tax],
	] as const) {
		if (Number(value) < 0) errors.push(`${column}不能为负`);
	}
}

/**
 * 解析对账单 CSV（票 772）。表头列集必须与 IMPORT_COLUMNS 完全一致（顺序任意），
 * 数据行逐行产出 valid/error；解析错误行明确标错，绝不静默丢弃。
 */
export function parseStatementCsv(rawText: string): StatementParseResult {
	const text = rawText.startsWith("\ufeff") ? rawText.slice(1) : rawText;
	const { records, unterminatedQuoteLine } = lexStatementCsv(text);
	const dataRecords = records.filter((record) => !(record.cells.length === 1 && record.cells[0] === ""));
	if (dataRecords.length === 0 && unterminatedQuoteLine !== null) {
		// 表头即未闭合引号会吞掉整个文件：如实报引号问题，不误报「文件为空」（票 772 correctness）。
		return {
			rows: [
				{
					kind: "error",
					rowIndex: 0,
					lineNumber: unterminatedQuoteLine,
					message: "字段引号未闭合：该行起的剩余内容无法解析，请修复后重新预览",
				},
			],
			truncated: true,
		};
	}
	if (dataRecords.length === 0) {
		return {
			rows: [{ kind: "error", rowIndex: 0, lineNumber: 1, message: "文件为空：请上传或粘贴含表头的 CSV" }],
			truncated: false,
		};
	}
	const header = dataRecords[0]?.cells ?? [];
	const headerCells = header.map((cell) => cell.trim());
	const headerSet = new Set(headerCells);
	const missing = IMPORT_COLUMNS.filter((column) => !headerSet.has(column));
	const executedAtHeaders = headerCells.filter((cell) => EXECUTED_AT_COLUMN_ALIASES.has(cell));
	const extra = [...new Set(headerCells)].filter(
		(cell) => cell !== "" && !IMPORT_COLUMN_SET.has(cell) && !EXECUTED_AT_COLUMN_ALIASES.has(cell),
	);
	const expectedColumnCount = IMPORT_COLUMNS.length + (executedAtHeaders.length === 1 ? 1 : 0);
	if (
		missing.length > 0 ||
		extra.length > 0 ||
		executedAtHeaders.length > 1 ||
		headerCells.length !== expectedColumnCount
	) {
		const detail =
			missing.length > 0
				? `缺少列：${missing.join("、")}`
				: extra.length > 0
					? `未知列：${extra.join("、")}`
					: executedAtHeaders.length > 1
						? `重复成交时间列：${executedAtHeaders.join("、")}`
						: `列数 ${headerCells.length}，应为 ${expectedColumnCount}`;
		return {
			rows: [
				{
					kind: "error",
					rowIndex: 0,
					lineNumber: 1,
					message: `表头不符合模板（${detail}）；请下载模板并保留表头`,
				},
			],
			truncated: false,
		};
	}
	const columnIndex = new Map<string, number>(headerCells.map((column, position) => [column, position] as const));
	const executedAtColName = executedAtHeaders[0] ?? null;
	const cellOf = (cells: readonly string[], column: (typeof IMPORT_COLUMNS)[number]): string =>
		(cells[columnIndex.get(column) ?? -1] ?? "").trim();

	const rows: ImportRow[] = [];
	for (let dataRowIndex = 0; dataRowIndex < dataRecords.length - 1; dataRowIndex += 1) {
		const record = dataRecords[dataRowIndex + 1];
		if (record === undefined) break;
		const rowIndex = dataRowIndex;
		const lineNumber = record.lineNumber;
		if (record.cells.length !== expectedColumnCount) {
			rows.push({
				kind: "error",
				rowIndex,
				lineNumber,
				message: `列数 ${record.cells.length}，应为 ${expectedColumnCount}（与表头一致）`,
			});
			continue;
		}
		const errors: string[] = [];
		const eventTypeText = cellOf(record.cells, "event_type");
		if (!BUSINESS_EVENT_TYPE_SET.has(eventTypeText)) {
			errors.push(`未知事件类型「${eventTypeText}」`);
		}
		const tradeDate = cellOf(record.cells, "trade_date");
		if (!isValidCalendarDate(tradeDate)) {
			errors.push(`交易日期「${tradeDate}」无效（需 YYYY-MM-DD）`);
		}
		const settlementRaw = cellOf(record.cells, "settlement_date");
		let settlementDate = tradeDate;
		if (settlementRaw !== "") {
			if (!isValidCalendarDate(settlementRaw)) errors.push(`结算日期「${settlementRaw}」无效（需 YYYY-MM-DD）`);
			else settlementDate = settlementRaw;
		}
		const instrumentRaw = cellOf(record.cells, "instrument_id");
		let instrumentId: number | null = null;
		if (instrumentRaw !== "") {
			const parsed = Number(instrumentRaw);
			if (!/^\d+$/u.test(instrumentRaw) || !Number.isInteger(parsed) || parsed <= 0) {
				errors.push(`instrument_id「${instrumentRaw}」必须是正整数`);
			} else {
				instrumentId = parsed;
			}
		}
		const quantity = decimalCell(cellOf(record.cells, "quantity"), "数量", "0", errors);
		const price = decimalCell(cellOf(record.cells, "price"), "价格", "0", errors);
		const grossAmount = decimalCell(cellOf(record.cells, "gross_amount"), "总额", "0", errors);
		const fees = decimalCell(cellOf(record.cells, "fees"), "费用", "0", errors);
		const tax = decimalCell(cellOf(record.cells, "tax"), "税费", "0", errors);
		const flowPositionRaw = cellOf(record.cells, "flow_position");
		let flowPosition: ManualFlowPosition | null = null;
		if (flowPositionRaw !== "") {
			if (!FLOW_POSITION_VALUES.includes(flowPositionRaw as ManualFlowPosition)) {
				errors.push(`资金流时点「${flowPositionRaw}」无效（start_of_day/end_of_day/intraday）`);
			} else {
				flowPosition = flowPositionRaw as ManualFlowPosition;
			}
		}
		const externalReference = cellOf(record.cells, "external_reference");
		const note = cellOf(record.cells, "note");
		const attachmentRefs = cellOf(record.cells, "attachment_refs")
			.split(ATTACHMENT_REF_SEPARATOR)
			.map((value) => value.trim())
			.filter(Boolean);
		const executedAtRaw = executedAtColName
			? (record.cells[columnIndex.get(executedAtColName) ?? -1] ?? "").trim()
			: "";
		let executedAt: string | null = null;
		if (executedAtRaw !== "") {
			if (!TIME_HMS_PATTERN.test(executedAtRaw)) {
				errors.push(`成交时间「${executedAtRaw}」无效（需 HH:MM:SS）`);
			} else {
				executedAt = executedAtRaw;
			}
		}

		if (errors.length > 0) {
			rows.push({ kind: "error", rowIndex, lineNumber, message: errors.join("；") });
			continue;
		}
		const eventType = eventTypeText as ManualBusinessEventType;
		if (flowPosition !== null && eventType !== "deposit" && eventType !== "withdrawal") {
			rows.push({
				kind: "error",
				rowIndex,
				lineNumber,
				message: "flow_position 仅适用于 deposit/withdrawal",
			});
			continue;
		}
		const row = {
			eventType,
			tradeDate,
			settlementDate,
			instrumentId,
			quantity,
			price,
			grossAmount,
			fees,
			tax,
			flowPosition,
			externalReference: externalReference === "" ? null : externalReference,
			note,
			attachmentRefs,
			...(executedAt !== null ? { executedAt } : {}),
		};
		validateBusinessRules(row, errors);
		if (errors.length > 0) {
			rows.push({ kind: "error", rowIndex, lineNumber, message: errors.join("；") });
			continue;
		}
		rows.push({ kind: "valid", rowIndex, lineNumber, ...row });
	}
	if (unterminatedQuoteLine !== null) {
		rows.push({
			kind: "error",
			rowIndex: rows.length,
			lineNumber: unterminatedQuoteLine,
			message: "字段引号未闭合：该行起的剩余内容无法解析，请修复后重新预览",
		});
		return { rows, truncated: true };
	}
	return { rows, truncated: false };
}

/** 疑似重复命中来源：账本已有事件或同一文件内更早的相同行。 */
export type DuplicateSource = "ledger" | "file";

/** 重复身份四元组：事件类型 + 交易日 + 总额 + instrument（null 只与 null 相等）。 */
interface DuplicateIdentity {
	readonly eventType: string;
	readonly tradeDate: string;
	readonly grossAmount: string;
	readonly instrumentId: number | null;
}

function sameDuplicateIdentity(left: DuplicateIdentity, right: DuplicateIdentity): boolean {
	return (
		left.eventType === right.eventType &&
		left.tradeDate === right.tradeDate &&
		Number(left.grossAmount) === Number(right.grossAmount) &&
		left.instrumentId === right.instrumentId
	);
}

/**
 * 重复检测（票 772 防重复第一层）：同事件类型 + 同交易日 + 同总额 + 同 instrument
 * 即标记「疑似重复」；仅提示不拦截，用户仍可勾选排除或照常确认（服务端幂等键
 * 精确重放是第二层）。检测范围=现有账本事件 + 同一文件内更早的行。
 */
export function findDuplicateRows(
	rows: readonly ImportRow[],
	ledgerEvents: readonly ManualAccountEvent[],
): ReadonlyMap<number, DuplicateSource> {
	const duplicates = new Map<number, DuplicateSource>();
	const ledgerIdentities: readonly DuplicateIdentity[] = ledgerEvents.map((event) => ({
		eventType: event.event_type,
		tradeDate: event.trade_date,
		grossAmount: event.gross_amount,
		instrumentId: event.instrument_id,
	}));
	const earlierRows: DuplicateIdentity[] = [];
	for (const row of rows) {
		if (row.kind !== "valid") continue;
		const identity: DuplicateIdentity = {
			eventType: row.eventType,
			tradeDate: row.tradeDate,
			grossAmount: row.grossAmount,
			instrumentId: row.instrumentId,
		};
		if (ledgerIdentities.some((candidate) => sameDuplicateIdentity(identity, candidate))) {
			duplicates.set(row.rowIndex, "ledger");
		} else if (earlierRows.some((candidate) => sameDuplicateIdentity(identity, candidate))) {
			duplicates.set(row.rowIndex, "file");
		}
		earlierRows.push(identity);
	}
	return duplicates;
}

/**
 * 内容身份：SHA-256 十六进制。同内容（无论上传还是粘贴）= 同身份 = 同幂等键。
 * 哈希前规范化行尾/首尾空白：同一份对账单被编辑器重存（CRLF↔LF、尾换行、BOM）
 * 仍是同一内容，必须重放而不是换键重记（票 772 correctness）。
 */
export async function hashStatementContent(text: string): Promise<string> {
	const normalized = text
		.replace(/\r\n?/gu, "\n")
		.replace(/^\uFEFF/u, "")
		.replace(/\n+$/u, "");
	const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(normalized));
	return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

/**
 * 导入幂等键（票 772 防重复第二层）：键由文件内容哈希 + 数据行序派生，
 * 同一文件重复确认=服务端精确重放零双记；内容变了哈希即变，不会误重放。
 */
export function importIdempotencyKey(fileHash: string, rowIndex: number): string {
	return `import:${fileHash}:${rowIndex}`;
}

/** 导入行 → 现有 record-event 请求体（与手工录入完全同一载荷形状）。 */
export function importRowToEventBody(row: ImportRowValid, idempotencyKey: string): ManualEventRequest {
	return {
		actor: "local-user",
		attachment_refs: [...row.attachmentRefs],
		event_type: row.eventType,
		external_reference: row.externalReference,
		fees: row.fees,
		gross_amount: row.grossAmount,
		idempotency_key: idempotencyKey,
		instrument_id: row.instrumentId,
		net_cash: null,
		note: row.note,
		price: row.price,
		quantity: row.quantity,
		settlement_date: row.settlementDate,
		tax: row.tax,
		trade_date: row.tradeDate,
		flow_position: row.flowPosition,
		...(row.executedAt ? { executed_at: row.executedAt } : {}),
	};
}

function templateCell(value: string): string {
	if (/[",\r\n]/u.test(value)) return `"${value.replaceAll('"', '""')}"`;
	return value;
}

/** 可下载模板：表头 + 两行示例，由同一份 IMPORT_COLUMNS 生成（无手维护模板副本）。 */
export function toStatementTemplateCsv(): string {
	const exampleRows: readonly (readonly string[])[] = [
		[
			"buy",
			"2026-06-03",
			"2026-06-03",
			"600519",
			"100",
			"1500.00",
			"150000.00",
			"5.00",
			"0",
			"",
			"",
			"示例行：买入，可删改",
			"",
		],
		[
			"deposit",
			"2026-06-05",
			"2026-06-05",
			"",
			"",
			"",
			"20000.00",
			"0",
			"0",
			"start_of_day",
			"DEP-001",
			"示例行：入金，可删改",
			"",
		],
	];
	return [IMPORT_COLUMNS.join(","), ...exampleRows.map((cells) => cells.map(templateCell).join(","))].join("\r\n");
}
