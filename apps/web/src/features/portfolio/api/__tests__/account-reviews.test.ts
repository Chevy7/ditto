import { afterEach, describe, expect, it, vi } from "vitest";
import { capturedRequest, requestJson, requestPath } from "@/test/request";
import { fetchAccountReview, listAccountReviews, recordAccountReview } from "../account-reviews";

const REVIEW_ID = `account-review:sha256:${"a".repeat(64)}`;

function jsonResponse(value: unknown, status = 200): Response {
	return new Response(JSON.stringify(value), {
		status,
		headers: { "content-type": "application/json" },
	});
}

function reviewPayload(overrides: Record<string, unknown> = {}) {
	return {
		review_id: REVIEW_ID,
		account_kind: "paper",
		account_id: "cmp-live-paper-main",
		start_date: "2026-03-02",
		end_date: "2026-03-04",
		created_at: "2026-11-12T06:00:00+00:00",
		session_id: "cmp-live-paper-main-session",
		evidence_ids: ["paper-history:sha256:abc"],
		judgment: "判断",
		deviation: "偏差",
		improvement: "改进",
		schema_version: 1,
		...overrides,
	};
}

afterEach(() => vi.unstubAllGlobals());

describe("account review api client（票 778）", () => {
	it("records a review and validates the returned identity", async () => {
		const fetchMock = vi.fn<typeof fetch>(async () => jsonResponse({ data: reviewPayload() }, 201));
		vi.stubGlobal("fetch", fetchMock);

		const saved = await recordAccountReview({
			accountKind: "paper",
			accountId: "cmp-live-paper-main",
			startDate: "2026-03-02",
			endDate: "2026-03-04",
			judgment: "判断",
			deviation: "偏差",
			improvement: "改进",
			evidenceIds: ["paper-history:sha256:abc"],
			sessionId: "cmp-live-paper-main-session",
		});
		expect(saved).toEqual({
			reviewId: REVIEW_ID,
			accountKind: "paper",
			accountId: "cmp-live-paper-main",
			startDate: "2026-03-02",
			endDate: "2026-03-04",
			createdAt: "2026-11-12T06:00:00+00:00",
			sessionId: "cmp-live-paper-main-session",
			evidenceIds: ["paper-history:sha256:abc"],
			judgment: "判断",
			deviation: "偏差",
			improvement: "改进",
		});
		const body = (await requestJson(capturedRequest(fetchMock.mock.calls))) as Record<string, unknown>;
		expect(body["account_kind"]).toBe("paper");
		expect(body["session_id"]).toBe("cmp-live-paper-main-session");
		expect(body["evidence_ids"]).toEqual(["paper-history:sha256:abc"]);
	});

	it("omits session_id when unspecified and normalizes null in summaries", async () => {
		const fetchMock = vi.fn<typeof fetch>(async (input: RequestInfo | URL) => {
			const url = new URL(input instanceof Request ? input.url : String(input));
			if (url.pathname === "/api/v1/portfolio/reviews" && url.search === "") {
				return jsonResponse(
					{
						data: reviewPayload({ session_id: null }),
					},
					201,
				);
			}
			return jsonResponse({
				data: [
					{
						review_id: REVIEW_ID,
						account_kind: "manual",
						account_id: "cmp-live-manual",
						start_date: "2026-03-02",
						end_date: "2026-03-04",
						created_at: "t",
						session_id: null,
						evidence_count: 2,
						judgment: "j",
					},
				],
			});
		});
		vi.stubGlobal("fetch", fetchMock);

		const withoutSession = await recordAccountReview({
			accountKind: "manual",
			accountId: "cmp-live-manual",
			startDate: "2026-03-02",
			endDate: "2026-03-04",
			judgment: "j",
			deviation: "d",
			improvement: "i",
			evidenceIds: ["a", "b"],
		});
		expect(withoutSession.sessionId).toBeNull();
		const body = (await requestJson(capturedRequest(fetchMock.mock.calls))) as Record<string, unknown>;
		expect("session_id" in body).toBe(false);

		const listed = await listAccountReviews();
		expect(listed[0]?.sessionId).toBeNull();
		expect(listed[0]?.evidenceCount).toBe(2);
		expect(requestPath(capturedRequest(fetchMock.mock.calls, 1))).toBe("/api/v1/portfolio/reviews?limit=20");
	});

	it("fetches one review and rejects a mismatched identity", async () => {
		const fetchMock = vi.fn(async () =>
			jsonResponse({
				data: reviewPayload({ review_id: `account-review:sha256:${"b".repeat(64)}` }),
			}),
		);
		vi.stubGlobal("fetch", fetchMock);

		await expect(fetchAccountReview(REVIEW_ID)).rejects.toThrow("账户期间复盘响应身份不匹配");
	});

	it("rejects a record response without a content-addressed identity", async () => {
		const fetchMock = vi.fn(async () => jsonResponse({ data: reviewPayload({ review_id: "not-a-review" }) }, 201));
		vi.stubGlobal("fetch", fetchMock);

		await expect(
			recordAccountReview({
				accountKind: "manual",
				accountId: "a",
				startDate: "2026-03-02",
				endDate: "2026-03-04",
				judgment: "j",
				deviation: "d",
				improvement: "i",
				evidenceIds: ["a"],
			}),
		).rejects.toThrow("账户期间复盘响应身份无效");
	});
});
