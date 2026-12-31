import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { ScreenerInspectorPane } from "./screener-inspector-pane";
import { ScreenerPage } from "./screener-page";

vi.mock("@tanstack/react-router", () => ({
	useRouter: () => null,
	Link: ({ children, ...rest }: { children?: ReactNode; [key: string]: unknown }) => <a {...rest}>{children}</a>,
}));

function wrapper() {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

describe("local-240 Screener D04 / V07", () => {
	beforeEach(() => {
		useQueryClockStore.getState().reset();
		useQueryClockStore.getState().setLiveBoundary("2026-12-15", "PRE_OPEN");
	});

	it("shows distinct 0-rule empty state separating run-once vs daily watch and surfaces watchedQuery failure", async () => {
		server.use(
			http.get("*/api/v1/markets/screener/watched", () => HttpResponse.json({ detail: "boom" }, { status: 503 })),
			http.get("*/api/v1/markets/screener/changes", () =>
				HttpResponse.json({
					data: {
						status: "no_watched_rules",
						observation_date: "2026-12-15",
						watched_screener_count: 0,
						items: [],
					},
				}),
			),
			http.get("*/api/v1/portfolio/signal-plans", () => HttpResponse.json({ data: { plans: [], ledger_hash: "h" } })),
		);
		render(<ScreenerPage />, { wrapper: wrapper() });
		expect(await screen.findByTestId("screener-no-watched-rules")).toBeInTheDocument();
		expect(screen.getByTestId("screener-run-once-btn")).toHaveTextContent("运行一次（不增加跟踪）");
		expect(screen.getByTestId("screener-add-watch-empty-btn")).toHaveTextContent("加入每日跟踪");
		expect(screen.getByTestId("screener-watched-error")).toHaveTextContent("不视为 0 条");
	});

	it("states observation date, close cutoff, and earliest executable date on B1 inspector first line", () => {
		render(
			<ScreenerInspectorPane
				priceLabel="收盘价"
				mode="changes"
				focusedChange={{
					instrument_id: 1,
					ticker: "688981.SH",
					name: "中芯国际",
					close: 94.8,
					sparkline_10d: [90, 94.8],
					sources: [
						{
							screener_id: "mom",
							screener_name: "动量",
							change_kind: "added",
							current_date: "2026-12-15",
							comparison_date: "2026-12-14",
							rank: 1,
							prev_rank: 14,
							score: 0.9,
							hit_value: 0.9,
							threshold: 0.5,
							metric_label: "mom",
						},
					],
				}}
				focusedCandidate={null}
				plans={undefined}
				manualAccounts={[]}
				k1={10}
				k2={30}
				maxRank={50}
				observationDate="2026-12-15"
				earliestExecutableDate="2026-12-16"
				isHistoricalReadOnly={false}
				onOpenPlanModal={vi.fn()}
				onOpenQuickChart={vi.fn()}
				onOpenChart={vi.fn()}
			/>,
		);
		expect(screen.getByTestId("screener-inspector-temporal-line")).toHaveTextContent(
			"观察日 2026-12-15 · 待收盘截止 · 最早执行 2026-12-16",
		);
	});

	it("shows 已收盘确认 in inspector when observationPhase is POST_CLOSE", () => {
		render(
			<ScreenerInspectorPane
				priceLabel="收盘"
				mode="changes"
				focusedChange={{
					instrument_id: 100001,
					ticker: "600519.SH",
					name: "贵州茅台",
					close: 60,
					sparkline_10d: [58, 60],
					sources: [
						{
							screener_id: "s1",
							screener_name: "动量穿越主池",
							change_kind: "added",
							current_date: "2026-06-05",
							comparison_date: "2026-06-04",
							rank: 4,
							prev_rank: null,
							entry_rank_threshold: 10,
							exit_rank_threshold: 30,
							metric_label: "mom_5d",
							hit_value: 0.96,
							score: 0.96,
							threshold: 0.5,
						},
					],
				}}
				focusedCandidate={null}
				plans={undefined}
				manualAccounts={[]}
				k1={10}
				k2={30}
				maxRank={50}
				observationDate="2026-06-05"
				observationPhase="POST_CLOSE"
				earliestExecutableDate="2026-06-08"
				isHistoricalReadOnly={false}
				onOpenPlanModal={vi.fn()}
				onOpenQuickChart={vi.fn()}
				onOpenChart={vi.fn()}
			/>,
		);
		expect(screen.getByTestId("screener-inspector-temporal-line")).toHaveTextContent(
			"观察日 2026-06-05 · 已收盘确认 · 最早执行 2026-06-08",
		);
		expect(screen.getByText("600519.SH · 已收盘确认")).toBeInTheDocument();
	});
});
