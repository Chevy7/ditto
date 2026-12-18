import { describe, expect, it } from "vitest";
import { ApiError } from "@/api/errors";
import { apiErrorDetail, describeApiError } from "./api-error-text";

const failure = (status: number, errorCode?: string) =>
	new ApiError({ status, message: "run not found", payload: null, errorCode });

describe("api error text", () => {
	it("prefers the API's detail over its message", () => {
		const withDetail = new ApiError({ status: 422, message: "invalid", detail: "数量必须为正", payload: null });
		expect(apiErrorDetail(withDetail)).toBe("数量必须为正");
		expect(apiErrorDetail(failure(404))).toBe("run not found");
		expect(apiErrorDetail(new TypeError("fetch failed"))).toBe("fetch failed");
		expect(apiErrorDetail("boom")).toBe("boom");
	});

	it("leads with the reader's language and keeps the status and code as detail", () => {
		expect(describeApiError(failure(404, "BACKTEST_RUN_NOT_FOUND"))).toBe(
			"读取失败（HTTP 404 · BACKTEST_RUN_NOT_FOUND）：run not found",
		);
		expect(describeApiError(failure(500))).toBe("读取失败（HTTP 500）：run not found");
		expect(describeApiError(new Error("offline"))).toBe("读取失败：offline");
	});
});
