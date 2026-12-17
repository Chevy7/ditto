import { describe, expect, it } from "vitest";
import { ApiError, describeApiError } from "./errors";

const failure = (status: number, errorCode?: string) =>
	new ApiError({ status, message: "run not found", payload: null, errorCode });

describe("describeApiError", () => {
	it("leads with the reader's language and keeps the status and code as detail", () => {
		expect(describeApiError(failure(404, "BACKTEST_RUN_NOT_FOUND"))).toBe(
			"读取失败（HTTP 404 · BACKTEST_RUN_NOT_FOUND）：run not found",
		);
	});

	it("omits the code slot when the API sent none and falls back for unknown values", () => {
		expect(describeApiError(failure(500))).toBe("读取失败（HTTP 500）：run not found");
		expect(describeApiError(new Error("offline"))).toBe("读取失败：offline");
		expect(describeApiError("boom", "回测运行不存在")).toBe("回测运行不存在");
	});
});
