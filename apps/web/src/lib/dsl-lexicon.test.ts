import { describe, expect, it } from "vitest";
import { DSL_TOKEN_SOURCE, dslTokenKind } from "./dsl-lexicon";

describe("DSL lexicon", () => {
	it("is the pattern both highlighters used to carry", () => {
		expect(DSL_TOKEN_SOURCE).toBe(
			String.raw`\b(?:eq|fin|etf|macro|ext)\.[A-Za-z_][A-Za-z0-9_]*|\b(?:ts|cs|group)_[A-Za-z0-9_]+|\b\d+(?:\.\d+)?\b|[=;,()+\-*/^]`,
		);
		expect("etf.close, ext.pe_ttm 20".match(new RegExp(DSL_TOKEN_SOURCE, "gu"))).toEqual([
			"etf.close",
			",",
			"ext.pe_ttm",
			"20",
		]);
		// The editor additionally paints a comment to the end of the line.
		expect("etf.close # note, 20".match(new RegExp(`#.*|${DSL_TOKEN_SOURCE}`, "g"))).toEqual([
			"etf.close",
			"# note, 20",
		]);
	});

	it("names each kind of token", () => {
		expect(["# note", "fin.roe", "ts_mean", "20", ")"].map(dslTokenKind)).toEqual([
			"comment",
			"field",
			"operator",
			"number",
			"punct",
		]);
	});
});
