/** One lexicon for the factor DSL, shared by the light highlighter and the CodeMirror editor. */
const FIELD_NAMESPACES = "eq|fin|etf|macro|ext";
const OPERATOR_PREFIXES = "ts|cs|group";

/** Regex source of one token: a namespaced field, a prefixed operator, a number, or punctuation. */
export const DSL_TOKEN_SOURCE = `\\b(?:${FIELD_NAMESPACES})\\.[A-Za-z_][A-Za-z0-9_]*|\\b(?:${OPERATOR_PREFIXES})_[A-Za-z0-9_]+|\\b\\d+(?:\\.\\d+)?\\b|[=;,()+\\-*/^]`;

export type DslTokenKind = "comment" | "field" | "operator" | "number" | "punct";

const FIELD = new RegExp(`^(?:${FIELD_NAMESPACES})\\.`, "u");
const OPERATOR = new RegExp(`^(?:${OPERATOR_PREFIXES})_`, "u");

export function dslTokenKind(token: string): DslTokenKind {
	if (token.startsWith("#")) return "comment";
	if (FIELD.test(token)) return "field";
	if (OPERATOR.test(token)) return "operator";
	if (/^\d/u.test(token)) return "number";
	return "punct";
}
