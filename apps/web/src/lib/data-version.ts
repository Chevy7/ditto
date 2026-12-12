/** Canonical pattern accepting legacy 64-hex digests and Lake v2 generation IDs. */
export const DATA_VERSION_ID_HTML_PATTERN = "(?:[a-f0-9]{64}|lake-v2:[a-z0-9_]+:gen-[0-9]+)";

export const DATA_VERSION_ID_PATTERN = /^(?:[a-f0-9]{64}|lake-v2:[a-z0-9_]+:gen-[0-9]+)$/u;

export function isValidDataVersionId(value: string): boolean {
	return DATA_VERSION_ID_PATTERN.test(value);
}
