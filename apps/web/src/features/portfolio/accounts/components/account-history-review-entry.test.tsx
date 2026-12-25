import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { ManualAccountHistory } from "../../api/manual-accounts";
import { AccountHistoryResult } from "./account-history-panel";

function historyFixture(): Pick<
	ManualAccountHistory,
	| "data_version_ids"
	| "data_limitations"
	| "result_id"
	| "start_date"
	| "end_date"
	| "method"
	| "valuation_policy_version"
	| "points"
	| "segments"
	| "risk"
> {
	return {
		result_id: "paper-history:sha256:result-1",
		start_date: "2026-03-02",
		end_date: "2026-03-04",
		method: "twr",
		valuation_policy_version: "account-valuation-published-v2",
		data_version_ids: ["version-1"],
		data_limitations: [],
		points: [],
		segments: [],
		risk: {
			risk_policy_version: "account-history-risk-v1",
			point_count: 0,
			valued_point_count: 0,
			gap_day_count: 0,
			gap_day_ratio: "0",
			segment_count: 0,
			window_twr: null,
			window_twr_reason: "no_valued_points",
			segments: [],
		},
	};
}

describe("AccountHistoryResult 复盘入口（票 778）", () => {
	it("offers the post-period review entry prefilled with account, window and result identity", () => {
		render(
			<AccountHistoryResult
				history={historyFixture()}
				reviewContext={{
					accountKind: "paper",
					accountId: "cmp-live-paper-main",
					sessionId: "cmp-live-paper-main-session",
				}}
			/>,
		);
		const entry = screen.getByTestId("account-review-entry-paper");
		expect(entry).toHaveAttribute(
			"href",
			"/portfolio/review?account_kind=paper&account_id=cmp-live-paper-main&session_id=cmp-live-paper-main-session&start_date=2026-03-02&end_date=2026-03-04&evidence=paper-history%3Asha256%3Aresult-1",
		);
		expect(entry).toHaveTextContent("复盘本期间（2026-03-02 ~ 2026-03-04）");
	});

	it("omits the review entry when the caller provides no review context", () => {
		render(<AccountHistoryResult history={historyFixture()} />);
		expect(screen.queryByTestId("account-review-entry-paper")).toBeNull();
		expect(screen.queryByTestId("account-review-entry-manual")).toBeNull();
		expect(screen.queryByTestId("account-review-entry-model")).toBeNull();
	});
});
