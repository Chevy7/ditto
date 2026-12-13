import type {
	AssetClassParam,
	FactorOperatorDoc,
	FactorSchemaDictionary,
	FactorSchemaField,
	StrategyBlock2Draft,
} from "../api/factor-lab";

export const SCRATCHPAD_STORAGE_KEY = "ditto.factor-lab-scratchpad.v1";
export const STRATEGY_BLOCK2_DRAFT_STORAGE_KEY = "ditto.strategy-block2-draft.v1";
export const MAX_SCRATCHPAD_ENTRIES = 20;

export interface ScratchpadEntry {
	readonly id: string;
	readonly timestamp: string;
	readonly expression: string;
	readonly assetClass: AssetClassParam;
	readonly holdingPeriod: number;
	readonly meanRankIc: number;
	readonly icIr: number;
	readonly longOnlyNetExcessAnnual: number;
	readonly avgTopTurnover: number;
	readonly elapsedMs: number;
}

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

/**
 * 从后端 DSL 编译错误文本提取精确行/列（兼容 "line 2, col 8" / "at 2:8" / "position 15"）。
 */
export function parseDslErrorLocation(error: unknown, source: string): DslErrorLocation | null {
	const raw = error instanceof Error ? error.message : typeof error === "string" ? error : "";
	if (!raw) return null;
	const lines = source.split("\n");
	const lineColMatch = /(?:line\s+(\d+)\s*,?\s*(?:col(?:umn)?|char)\s+(\d+)|L(\d+):C(\d+)|at\s+(\d+):(\d+))/iu.exec(
		raw,
	);
	if (lineColMatch) {
		const line = Number(lineColMatch[1] ?? lineColMatch[3] ?? lineColMatch[5] ?? 1);
		const column = Number(lineColMatch[2] ?? lineColMatch[4] ?? lineColMatch[6] ?? 1);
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

export function loadScratchpadHistory(): readonly ScratchpadEntry[] {
	if (typeof window === "undefined") return [];
	try {
		const raw = window.localStorage.getItem(SCRATCHPAD_STORAGE_KEY);
		if (!raw) return [];
		const parsed = JSON.parse(raw) as unknown;
		if (!Array.isArray(parsed)) return [];
		return parsed
			.filter(
				(item): item is ScratchpadEntry =>
					typeof item === "object" &&
					item !== null &&
					typeof (item as Record<string, unknown>)["id"] === "string" &&
					typeof (item as Record<string, unknown>)["expression"] === "string",
			)
			.slice(0, MAX_SCRATCHPAD_ENTRIES);
	} catch {
		return [];
	}
}

export function pushScratchpadEntry(entry: ScratchpadEntry): readonly ScratchpadEntry[] {
	const existing = loadScratchpadHistory();
	const next = [entry, ...existing.filter((item) => item.id !== entry.id)].slice(0, MAX_SCRATCHPAD_ENTRIES);
	if (typeof window !== "undefined") {
		try {
			window.localStorage.setItem(SCRATCHPAD_STORAGE_KEY, JSON.stringify(next));
		} catch {
			// Ignore storage quota errors.
		}
	}
	return next;
}

export function saveStrategyBlock2Draft(draft: StrategyBlock2Draft): void {
	if (typeof window === "undefined") return;
	try {
		window.localStorage.setItem(STRATEGY_BLOCK2_DRAFT_STORAGE_KEY, JSON.stringify(draft));
	} catch {
		// Ignore storage quota errors.
	}
}

export function readStrategyBlock2Draft(): StrategyBlock2Draft | null {
	if (typeof window === "undefined") return null;
	try {
		const raw = window.localStorage.getItem(STRATEGY_BLOCK2_DRAFT_STORAGE_KEY);
		if (!raw) return null;
		const parsed = JSON.parse(raw) as unknown;
		if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
		return parsed as StrategyBlock2Draft;
	} catch {
		return null;
	}
}
