import { beforeEach, describe, expect, it } from "vitest";
import {
	extractTokenBeforeCursor,
	matchDslCompletions,
	parseDslErrorLocation,
	tokenizeDslExpression,
} from "./dsl-syntax";
import {
	loadScratchpadHistory,
	MAX_SCRATCHPAD_ENTRIES,
	pushScratchpadEntry,
	readStrategyBlock2Draft,
	saveStrategyBlock2Draft,
} from "./scratchpad-storage";

describe("factor-lab DSL helpers & scratchpad history", () => {
	beforeEach(() => {
		window.localStorage.clear();
	});

	it("highlights the ext. external-signal prefix as a field like the built-in namespaces", () => {
		const tokens = tokenizeDslExpression("cs_zscore(ext.lgbm_alpha_v1) + eq.close");
		expect(tokens.find((t) => t.text === "ext.lgbm_alpha_v1")?.kind).toBe("field");
		expect(tokens.find((t) => t.text === "cs_zscore")?.kind).toBe("operator");
	});

	it("parses line/column and character-offset syntax errors", () => {
		expect(
			parseDslErrorLocation(new Error("Syntax error at line 2, col 7: unexpected )"), "a = 1;\nts_mean(eq.close))"),
		).toEqual({
			line: 2,
			column: 7,
			message: "Syntax error at line 2, col 7: unexpected )",
			lineText: "ts_mean(eq.close))",
		});

		expect(parseDslErrorLocation(new Error("Invalid token at position 9"), "a = 1;\nfoo_bar")).toEqual({
			line: 2,
			column: 3,
			message: "Invalid token at position 9",
			lineText: "foo_bar",
		});
	});

	it("extracts namespaced tokens and matches field/operator completions", () => {
		const source = "ret = ts_sl";
		expect(extractTokenBeforeCursor(source, source.length)).toEqual({ token: "ts_sl", start: 6 });
		const dict = {
			fields: [
				{
					name: "eq.close",
					namespace: "eq",
					label: "收盘价",
					unit: "CNY",
					dataset: "equity_daily",
					wave: "W1",
					pitRule: "POST_CLOSE",
				},
				{
					name: "fin.roe_ttm",
					namespace: "fin",
					label: "ROE TTM",
					unit: "%",
					dataset: "equity_financial_ttm",
					wave: "W1",
					pitRule: "available_date<=trade_date",
				},
			],
			operators: [
				{
					name: "ts_slope",
					category: "ts",
					signature: "ts_slope(x, w)",
					description: "滚动斜率",
					minArgs: 2,
					maxArgs: 2,
				},
			],
		};
		expect(matchDslCompletions(dict, "ts_sl")[0]?.insertText).toBe("ts_slope()");
		expect(matchDslCompletions(dict, "fin.")[0]?.insertText).toBe("fin.roe_ttm");
		expect(matchDslCompletions(dict, "a")).toEqual([]);
	});

	it("persists up to 20 scratchpad runs and Strategy Block 2 draft", () => {
		for (let i = 0; i < 25; i += 1) {
			pushScratchpadEntry({
				id: `run-${i}`,
				timestamp: `2024-11-15T10:${String(i).padStart(2, "0")}:00Z`,
				expression: `ts_mean(eq.close, ${i + 5})`,
				assetClass: "stock",
				holdingPeriod: 5,
				meanRankIc: 0.03,
				icIr: 0.5,
				longOnlyNetExcessAnnual: 0.08,
				avgTopTurnover: 0.2,
				elapsedMs: 320,
			});
		}
		const loaded = loadScratchpadHistory();
		expect(loaded).toHaveLength(MAX_SCRATCHPAD_ENTRIES);
		expect(loaded[0]?.id).toBe("run-24");

		saveStrategyBlock2Draft({
			combineMethod: "icir_weighted",
			assetClass: "stock",
			factors: [{ name: "mom", expression: "eq.close", weight: 1 }],
			holdingPeriod: 5,
			compositeExpression: "eq.close",
		});
		expect(readStrategyBlock2Draft()?.combineMethod).toBe("icir_weighted");
	});
});
