import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";
import type { StrategyVersion } from "@/types/strategy";
import { StrategyReviewGovernanceActions } from ".";

function wrapper({ children }: { readonly children: ReactNode }) {
	return (
		<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
			{children}
		</QueryClientProvider>
	);
}

function version(specHash: string = "a".repeat(64)): StrategyVersion {
	return {
		strategyId: "s",
		version: 2,
		parentVersion: 1,
		specHash,
		state: "review",
		lifecycleState: "review",
		reviewOutcome: "pending",
		createdAt: "2026-01-01T00:00:00Z",
		experimentId: null,
	};
}

function renderActions(specHash: string = "a".repeat(64)) {
	render(
		<StrategyReviewGovernanceActions
			strategyId="s"
			version={version(specHash)}
			expectedPointerRevision={null}
			currentActiveVersion={null}
		/>,
		{ wrapper },
	);
}

describe("Strategy review governance workflow", () => {
	it("enables approval when the strategy version carries a valid canonical spec hash", () => {
		renderActions();

		expect(screen.getByRole("button", { name: "批准" })).toBeEnabled();
		expect(screen.queryByRole("alert")).not.toBeInTheDocument();
	});

	it("rejects an invalid spec hash before exposing approval", () => {
		renderActions("not-a-content-hash");

		expect(screen.getByRole("alert")).toHaveTextContent("SPEC_HASH_INVALID: 当前策略版本规范哈希无效");
		expect(screen.getByRole("button", { name: "批准" })).toBeDisabled();
	});

	it("fails closed when the strategy version has no spec hash", () => {
		renderActions("");

		expect(screen.getByRole("button", { name: "批准" })).toBeDisabled();
		expect(screen.getByRole("alert")).toHaveTextContent("SPEC_HASH_MISSING: 当前策略版本缺少规范哈希");
	});
});
