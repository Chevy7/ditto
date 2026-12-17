import type { FactorOperatorDoc, FactorSchemaDictionary, FactorSchemaField } from "../api/factor-lab";

export interface DslErrorLocation {
	readonly line: number;
	readonly column: number;
	readonly message: string;
	readonly lineText: string;
}

export interface DslCompletionItem {
	readonly kind: "field" | "operator";
	readonly insertText: string;
	readonly label: string;
	readonly detail: string;
	readonly meta: string;
}

export type DslHighlightKind = "plain" | "field" | "operator" | "number" | "keyword";

export interface DslHighlightToken {
	readonly start: number;
	readonly text: string;
	readonly kind: DslHighlightKind;
}

const DSL_TOKEN_PATTERN =
	/\b(?:eq|fin|etf|macro|ext)\.[A-Za-z_][A-Za-z0-9_]*|\b(?:ts|cs|group)_[A-Za-z0-9_]+|\b\d+(?:\.\d+)?\b|[=;,()+\-*/^]/gu;

/**
 * 轻量化 Polars DSL 词法高亮切分器（零外部依赖）：
 * 区分跨表字段（eq./fin./etf./macro./ext.）、时序/截面算子（ts_/cs_/group_）、数值常量与符号。
 */
export function tokenizeDslExpression(source: string): readonly DslHighlightToken[] {
	if (!source) return [];
	const tokens: DslHighlightToken[] = [];
	let lastIndex = 0;
	for (const match of source.matchAll(DSL_TOKEN_PATTERN)) {
		const idx = match.index ?? 0;
		const text = match[0];
		if (idx > lastIndex) {
			tokens.push({ start: lastIndex, text: source.slice(lastIndex, idx), kind: "plain" });
		}
		let kind: DslHighlightKind = "plain";
		if (/^(?:eq|fin|etf|macro|ext)\./u.test(text)) {
			kind = "field";
		} else if (/^(?:ts|cs|group)_/u.test(text)) {
			kind = "operator";
		} else if (/^\d/u.test(text)) {
			kind = "number";
		} else {
			kind = "keyword";
		}
		tokens.push({ start: idx, text, kind });
		lastIndex = idx + text.length;
	}
	if (lastIndex < source.length) {
		tokens.push({ start: lastIndex, text: source.slice(lastIndex), kind: "plain" });
	}
	return tokens;
}

/**
 * 从后端 DSL 编译错误文本提取精确行/列：
 * 兼容后端 `format_compile_error` 的 `--> expression:2:8`，以及 "line 2, col 8" / "at 2:8" / "position 15"。
 */
export function parseDslErrorLocation(error: unknown, source: string): DslErrorLocation | null {
	const raw = error instanceof Error ? error.message : typeof error === "string" ? error : "";
	if (!raw) return null;
	const lines = source.split("\n");
	const lineColMatch =
		/(?:expression:(\d+):(\d+)|line\s+(\d+)\s*,?\s*(?:col(?:umn)?|char)\s+(\d+)|L(\d+):C(\d+)|at\s+(\d+):(\d+))/iu.exec(
			raw,
		);
	if (lineColMatch) {
		const line = Number(lineColMatch[1] ?? lineColMatch[3] ?? lineColMatch[5] ?? lineColMatch[7] ?? 1);
		const column = Number(lineColMatch[2] ?? lineColMatch[4] ?? lineColMatch[6] ?? lineColMatch[8] ?? 1);
		return {
			line: Math.max(1, line),
			column: Math.max(1, column),
			message: raw,
			lineText: lines[Math.max(0, line - 1)] ?? "",
		};
	}
	const posMatch = /(?:position|offset|index)\s+(\d+)/iu.exec(raw);
	if (posMatch?.[1]) {
		const offset = Math.max(0, Math.min(source.length, Number(posMatch[1])));
		let remaining = offset;
		let line = 1;
		for (const current of lines) {
			if (remaining <= current.length) {
				return { line, column: remaining + 1, message: raw, lineText: current };
			}
			remaining -= current.length + 1;
			line += 1;
		}
	}
	return { line: 1, column: 1, message: raw, lineText: lines[0] ?? "" };
}

/** 提取光标前的当前标识符词元（允许命名空间点号如 `eq.cl` 或算子前缀 `ts_sl`）。 */
export function extractTokenBeforeCursor(
	source: string,
	cursor: number,
): { readonly token: string; readonly start: number } {
	const clamped = Math.max(0, Math.min(source.length, cursor));
	let start = clamped;
	while (start > 0 && /[A-Za-z0-9_.]/.test(source[start - 1] ?? "")) {
		start -= 1;
	}
	return { token: source.slice(start, clamped), start };
}

export function matchDslCompletions(
	dictionary: FactorSchemaDictionary | undefined,
	token: string,
	limit = 8,
): readonly DslCompletionItem[] {
	const query = token.trim().toLowerCase();
	if (!dictionary || query.length < 2) return [];
	const items: DslCompletionItem[] = [];
	for (const field of dictionary.fields) {
		if (field.name.toLowerCase().includes(query) || field.label.toLowerCase().includes(query)) {
			items.push(fieldToCompletion(field));
		}
	}
	for (const op of dictionary.operators) {
		if (op.name.toLowerCase().includes(query) || op.signature.toLowerCase().includes(query)) {
			items.push(operatorToCompletion(op));
		}
	}
	return items.slice(0, limit);
}

function fieldToCompletion(field: FactorSchemaField): DslCompletionItem {
	return {
		kind: "field",
		insertText: field.name,
		label: field.name,
		detail: field.label,
		meta: `${field.unit || "数值"} · ${field.dataset}`,
	};
}

function operatorToCompletion(op: FactorOperatorDoc): DslCompletionItem {
	return {
		kind: "operator",
		insertText: `${op.name}()`,
		label: op.signature,
		detail: op.description,
		meta: op.category,
	};
}
