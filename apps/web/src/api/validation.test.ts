// @vitest-environment node
import { describe, expect, it } from "vitest";
import {
	arrayValue,
	booleanValue,
	enumValue,
	hashValue,
	integerValue,
	RuntimeValidationError,
	recordValue,
	stringValue,
} from "./validation";

describe("runtime boundary validation", () => {
	it.each([null, [], "payload"])("rejects non-record payload %#", (payload) => {
		expect(() => recordValue(payload, "boundary")).toThrow(RuntimeValidationError);
	});

	it("validates non-empty strings, booleans, enums, and lowercase sha256 hashes", () => {
		expect(stringValue({ id: "abc" }, "id", "boundary")).toBe("abc");
		expect(() => stringValue({ id: "" }, "id", "boundary")).toThrow(/non-empty string/u);
		expect(() => stringValue({ id: 42 }, "id", "boundary")).toThrow(/non-empty string/u);

		expect(booleanValue({ ok: true }, "ok", "boundary")).toBe(true);
		expect(() => booleanValue({ ok: "yes" }, "ok", "boundary")).toThrow(/expected a boolean/u);

		expect(enumValue({ state: "active" }, "state", ["draft", "active"] as const, "boundary")).toBe("active");
		expect(() => enumValue({ state: "unknown" }, "state", ["draft", "active"] as const, "boundary")).toThrow(
			/expected one of draft, active/u,
		);
		expect(() => enumValue({ state: 123 }, "state", ["draft", "active"] as const, "boundary")).toThrow(
			/expected one of draft, active/u,
		);

		const digest = "a".repeat(64);
		expect(hashValue({ sha: digest }, "sha", "boundary")).toBe(digest);
		expect(() => hashValue({ sha: "NOT-A-HASH" }, "sha", "boundary")).toThrow(/SHA-256 hash/u);
	});

	it.each([1.5, Number.MAX_SAFE_INTEGER + 1, -1])("rejects unsafe or below-minimum integer %#", (value) => {
		expect(() => integerValue({ count: value }, "count", "boundary", 0)).toThrow(/integer >= 0/u);
	});

	it("accepts valid integers and arrays", () => {
		expect(recordValue({ count: 7 }, "boundary", "meta")).toEqual({ count: 7 });
		expect(integerValue({ count: 7 }, "count", "boundary")).toBe(7);
		expect(integerValue({ count: 0 }, "count", "boundary", 0)).toBe(0);
		expect(arrayValue({ items: ["a", "b"] }, "items", "boundary")).toEqual(["a", "b"]);
	});

	it("rejects non-array collection fields instead of accepting iterable lookalikes", () => {
		expect(() => arrayValue({ items: { 0: "value" } }, "items", "boundary")).toThrow(/expected an array/u);
	});
});
