import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it } from "vitest";
import { server } from "@/mocks/server";
import { AccountReviewReturnStrip } from "./account-review-return-strip";

const REVIEW_ID = `account-review:sha256:${"6".repeat(64)}`;

const storedReview = {
	review_id: REVIEW_ID,
	account_kind: "manual",
	account_id: "cmp-live-manual",
	start_date: "2026-03-02",
	end_date: "2026-03-04",
	created_at: "2026-11-12T06:00:00Z",
	session_id: null,
	evidence_ids: ["manual-history:sha256:x", "run-abc"],
	judgment: "判断",
	deviation: "偏差",
	improvement: "改进",
	schema_version: 1,
};

function wrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => server.resetHandlers());

describe("AccountReviewReturnStrip（票 778 研究验证回程条）", () => {
	it("shows the original window and evidence with the return link", async () => {
		server.use(
			http.get("/api/v1/portfolio/reviews/:id", () =>
				HttpResponse.json({ data: storedReview }),
			),
		);
		render(<AccountReviewReturnStrip reviewId={REVIEW_ID} />, { wrapper: wrapper() });
		// 等待复盘身份读取完成：期间与证据条出现在回程条上。
		const strip = await screen.findByTestId("review-return-strip");
		await screen.findByText(/manual\/cmp-live-manual/);
		expect(strip).toHaveTextContent("复盘验证入口");
		expect(strip).toHaveTextContent("2026-03-02 ~ 2026-03-04");
		expect(strip).toHaveTextContent("2 条证据");
		expect(strip).toHaveTextContent("manual-history:sha256:x · run-abc");
		expect(screen.getByRole("link", { name: "返回复盘" })).toHaveAttribute(
			"href",
			`/portfolio/reviews?id=${encodeURIComponent(REVIEW_ID)}`,
		);
	});

	it("refuses a malformed review identity instead of fabricating a return target", () => {
		render(<AccountReviewReturnStrip reviewId="not-a-review" />, { wrapper: wrapper() });
		expect(screen.getByTestId("review-return-strip")).toHaveTextContent("来源复盘身份不合法");
		expect(screen.queryByRole("link", { name: "返回复盘" })).toBeNull();
	});
});
