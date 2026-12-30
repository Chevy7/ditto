import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AccountComparisonEntry, comparisonFocusHref } from "./account-comparison-entry";

describe("AccountComparisonEntry（票 777）", () => {
	it("builds manual/paper/model focus hrefs with the current identity", () => {
		expect(comparisonFocusHref("manual", { accountId: "manual-1" })).toBe(
			"/portfolio/accounts?tab=model&mode=comparison&comparisonFocus=manual%3Amanual-1",
		);
		expect(comparisonFocusHref("paper", { accountId: "paper-1", sessionId: "paper-s-1" })).toBe(
			"/portfolio/accounts?tab=model&mode=comparison&comparisonFocus=paper%3Apaper-1&paperSession=paper-s-1",
		);
		expect(comparisonFocusHref("model", { strategyId: "strategy-1" })).toBe(
			"/portfolio/accounts?tab=model&mode=comparison&comparisonFocus=model%3Astrategy-1",
		);
	});

	it("renders a read-only link labelled with the current leg", () => {
		render(<AccountComparisonEntry kind="paper" identity={{ accountId: "paper-1", sessionId: "paper-s-1" }} />);
		const link = screen.getByTestId("account-comparison-entry-paper");
		expect(link).toHaveAttribute(
			"href",
			"/portfolio/accounts?tab=model&mode=comparison&comparisonFocus=paper%3Apaper-1&paperSession=paper-s-1",
		);
		expect(link).toHaveTextContent("进入三账户比较");
		expect(link).toHaveTextContent("模拟账户");
		expect(link).toHaveTextContent("需历史数据版本");
		expect(link.tagName).toBe("A");
	});
});
