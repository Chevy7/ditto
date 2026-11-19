import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it } from "vitest";
import { server } from "@/mocks/server";
import { AccountReviewWorkspace } from "./account-review-workspace";

const REVIEW_ID = `account-review:sha256:${"1".repeat(64)}`;
const OTHER_REVIEW_ID = `account-review:sha256:${"2".repeat(64)}`;

const storedReview = {
	review_id: REVIEW_ID,
	account_kind: "paper",
	account_id: "cmp-live-paper-main",
	start_date: "2026-03-02",
	end_date: "2026-03-04",
	created_at: "2026-11-12T06:00:00Z",
	session_id: "cmp-live-paper-main-session",
	evidence_ids: ["paper-history:sha256:abc", `research-judgment:sha256:${"3".repeat(64)}`],
	judgment: "区间两连阳来自 600519 提价",
	deviation: "510300 缺价日暴露了缺口",
	improvement: "次日先核对快照覆盖",
	schema_version: 1,
};

const summaryEntry = {
	review_id: OTHER_REVIEW_ID,
	account_kind: "manual",
	account_id: "cmp-live-manual",
	start_date: "2026-03-02",
	end_date: "2026-03-04",
	created_at: "2026-11-11T06:00:00Z",
	session_id: null,
	evidence_count: 1,
	judgment: "实盘记录与模拟一致",
};

function wrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => server.resetHandlers());

describe("AccountReviewWorkspace（票 778）", () => {
	it("saves a prefilled post-period review and offers the reopen deep link", async () => {
		const user = userEvent.setup();
		const posted: unknown[] = [];
		server.use(
			http.get("/api/v1/portfolio/reviews", () => HttpResponse.json({ data: [] })),
			http.post("/api/v1/portfolio/reviews", async ({ request }) => {
				posted.push(await request.json());
				return HttpResponse.json({ data: storedReview }, { status: 201 });
			}),
		);
		render(
			<AccountReviewWorkspace
				prefill={{
					accountKind: "paper",
					accountId: "cmp-live-paper-main",
					sessionId: "cmp-live-paper-main-session",
					startDate: "2026-03-02",
					endDate: "2026-03-04",
					evidence: "paper-history:sha256:abc",
				}}
			/>,
			{ wrapper: wrapper() },
		);
		// 预填身份保留：账户/期间/证据来自入口链接，不要求重填。
		expect(screen.getByTestId("review-account-kind")).toHaveValue("paper");
		expect(screen.getByTestId("review-account-id")).toHaveValue("cmp-live-paper-main");
		expect(screen.getByTestId("review-start-date")).toHaveValue("2026-03-02");
		expect(screen.getByTestId("review-end-date")).toHaveValue("2026-03-04");
		expect(screen.getByTestId("review-evidence")).toHaveValue("paper-history:sha256:abc");
		await user.type(screen.getByTestId("review-judgment"), "区间两连阳来自 600519 提价");
		await user.type(screen.getByTestId("review-deviation"), "510300 缺价日暴露了缺口");
		await user.type(screen.getByTestId("review-improvement"), "次日先核对快照覆盖");
		await user.click(screen.getByTestId("review-save"));
		await screen.findByTitle(REVIEW_ID);
		const savedBody = posted[0] as Record<string, unknown>;
		expect(savedBody["account_kind"]).toBe("paper");
		expect(savedBody["session_id"]).toBe("cmp-live-paper-main-session");
		expect(savedBody["evidence_ids"]).toEqual(["paper-history:sha256:abc"]);
		expect(screen.getByRole("link", { name: "重开本复盘" })).toHaveAttribute(
			"href",
			`/portfolio/reviews?id=${encodeURIComponent(REVIEW_ID)}`,
		);
	});

	it("reopens one saved review with its original window, evidence and follow-up entries", async () => {
		server.use(
			http.get("/api/v1/portfolio/reviews", () =>
				HttpResponse.json({ data: [summaryEntry, { ...summaryEntry, ...storedReviewForList() }] }),
			),
			http.get("/api/v1/portfolio/reviews/:id", ({ params }) => {
				expect(decodeURIComponent(String(params["id"]))).toBe(REVIEW_ID);
				return HttpResponse.json({ data: storedReview });
			}),
		);
		render(<AccountReviewWorkspace prefill={{ id: REVIEW_ID }} />, { wrapper: wrapper() });
		const reopened = await screen.findByTestId("account-review-reopened");
		expect(reopened).toHaveTextContent("2026-03-02 ~ 2026-03-04");
		expect(reopened).toHaveTextContent("cmp-live-paper-main-session");
		expect(reopened).toHaveTextContent("区间两连阳来自 600519 提价");
		expect(reopened).toHaveTextContent("510300 缺价日暴露了缺口");
		expect(reopened).toHaveTextContent("次日先核对快照覆盖");
		const evidence = screen.getByTestId("review-evidence-list");
		expect(evidence).toHaveTextContent("paper-history:sha256:abc");
		// 后续入口：研究验证带复盘回程；计划复用 #743 入口并携带判断来源+回程。
		expect(screen.getByTestId("review-enter-research")).toHaveAttribute(
			"href",
			`/research/backtests?fromReview=${encodeURIComponent(REVIEW_ID)}`,
		);
		expect(screen.getByTestId("review-create-plan")).toHaveAttribute(
			"href",
			`/markets/watchlist?fromReview=${encodeURIComponent(REVIEW_ID)}&judgment=${encodeURIComponent(
				`research-judgment:sha256:${"3".repeat(64)}`,
			)}`,
		);
		// 重开列表保留历史条目：旧复盘不被当前数据覆盖。
		const entries = screen.getAllByTestId("account-review-entry");
		expect(entries).toHaveLength(2);
	});

	it("surfaces an honest read failure for an unknown review identity", async () => {
		server.use(
			http.get("/api/v1/portfolio/reviews", () => HttpResponse.json({ data: [] })),
			http.get("/api/v1/portfolio/reviews/:id", () =>
				HttpResponse.json(
					{ success: false, error: "NotFoundError", status_code: 404, detail: "not found" },
					{ status: 404 },
				),
			),
		);
		render(<AccountReviewWorkspace prefill={{ id: REVIEW_ID }} />, { wrapper: wrapper() });
		expect(await screen.findByRole("alert")).toHaveTextContent(/复盘读取失败/);
		expect(screen.getByRole("button", { name: "重试" })).toBeVisible();
	});
});

function storedReviewForList() {
	return {
		review_id: REVIEW_ID,
		account_kind: storedReview.account_kind,
		account_id: storedReview.account_id,
		start_date: storedReview.start_date,
		end_date: storedReview.end_date,
		created_at: storedReview.created_at,
		session_id: storedReview.session_id,
		evidence_count: storedReview.evidence_ids.length,
		judgment: storedReview.judgment,
	};
}
