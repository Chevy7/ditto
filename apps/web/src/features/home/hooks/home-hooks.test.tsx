import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchMarketContext } from "@/features/markets";
import { homeHandlers } from "@/mocks/handlers/home";
import { liveDailyDecisionV3, portfolioHandlers } from "@/mocks/handlers/portfolio";
import { server } from "@/mocks/server";
import { useDecisionBanner } from "./use-decision-banner";
import { useHomePulse } from "./use-home-pulse";
import { useMarketPulseMetrics } from "./use-market-pulse-metrics";
import { usePendingActions } from "./use-pending-actions";
import { useRecentSignals } from "./use-recent-signals";

const CURRENT_MARKET_CONTEXT_SCOPE = {
	asOf: "2026-08-31T09:00:00Z",
	knowledgeCutoff: "2026-08-31T09:00:00Z",
	publicationCutoff: "2026-08-31T09:00:00Z",
	sourceSnapshotIds: [
		"snapshot-stock",
		"snapshot-index",
		"snapshot-global",
		"snapshot-weights",
		"snapshot-macro",
		"snapshot-fx",
		"snapshot-commodity",
	],
} as const;

function createQueryClient(): QueryClient {
	return new QueryClient({
		defaultOptions: {
			queries: { retry: false, refetchOnWindowFocus: false },
		},
	});
}

function createWrapper(queryClient?: QueryClient) {
	const client = queryClient ?? createQueryClient();
	return function Wrapper({ children }: { children: ReactNode }) {
		return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
	};
}

beforeEach(() => {
	server.use(...homeHandlers, ...portfolioHandlers);
});

describe("useHomePulse", () => {
	it("返回 Home 脉动数据", async () => {
		const { result } = renderHook(() => useHomePulse(), {
			wrapper: createWrapper(),
		});

		await waitFor(() => expect(result.current.isSuccess).toBe(true));

		expect(result.current.data).toBeDefined();
		expect(result.current.data?.session).toBe("continuous");
		expect(result.current.data?.pendingActions).toBe(2);
	});
});

describe("useDecisionBanner", () => {
	it("返回决策横幅数据", async () => {
		const { result } = renderHook(() => useDecisionBanner(), {
			wrapper: createWrapper(),
		});

		await waitFor(() => expect(result.current.isSuccess).toBe(true));

		expect(result.current.data).toBeDefined();
		expect(result.current.data?.marketRegime).toBe("mixed");
		expect(result.current.data?.totalEquity).toBe(25432180);
		expect(result.current.data?.suggestion.length).toBeGreaterThan(0);
	});
});

describe("usePendingActions", () => {
	it("返回待处理事项列表", async () => {
		const { result } = renderHook(() => usePendingActions(), {
			wrapper: createWrapper(),
		});

		await waitFor(() => expect(result.current.isSuccess).toBe(true));

		expect(result.current.data).toBeDefined();
		expect(result.current.data?.actions).toHaveLength(5);
		expect(result.current.data?.actions[0]?.priority).toBe("critical");
	});
});

describe("useRecentSignals", () => {
	it("返回近期信号列表（空）", async () => {
		const { result } = renderHook(() => useRecentSignals(), {
			wrapper: createWrapper(),
		});

		await waitFor(() => expect(result.current.isSuccess).toBe(true));

		expect(result.current.data).toBeDefined();
		expect(result.current.data?.signals).toHaveLength(0);
	});
});

describe("Home live projection hooks", () => {
	it("pins the next decision to the current close and rejects an older ready package", async () => {
		vi.stubEnv("VITE_USE_MOCK", "false");
		const currentDay = "2026-07-03";
		const requested = vi.fn();
		server.use(
			http.get("/api/v1/ingestion/close-readiness", () =>
				HttpResponse.json({
					data: { trade_date: currentDay, calendar_status: "open", datasets: [], deadlines: [], mail: [] },
				}),
			),
			http.get("/api/v1/manual/daily-decision/v3", ({ request }) => {
				requested(new URL(request.url).searchParams.get("trade_date"));
				return HttpResponse.json({ data: { ...liveDailyDecisionV3, readiness: "ready" } });
			}),
		);
		const { result } = renderHook(() => useDecisionBanner(), { wrapper: createWrapper() });
		await waitFor(() => expect(result.current.isError).toBe(true));
		expect(requested).toHaveBeenCalledExactlyOnceWith(currentDay);
		expect(result.current.error?.message).toBe("决策信号日与查询不一致");
	});

	it("preserves the explicit account gate when a package belongs to another account", async () => {
		vi.stubEnv("VITE_USE_MOCK", "false");
		const url = window.location.href;
		window.history.replaceState(window.history.state, "", "/?trade_date=2026-07-02&account_id=another-account");
		try {
			const { result } = renderHook(() => useDecisionBanner(), { wrapper: createWrapper() });
			await waitFor(() => expect(result.current.error?.message).toBe("决策账户与查询不一致"));
			expect(result.current.data).toBeUndefined();
		} finally {
			window.history.replaceState(window.history.state, "", url);
		}
	});

	it("clears the previous day's actionable projection when refetch rejects an older package", async () => {
		vi.stubEnv("VITE_USE_MOCK", "false");
		const { result } = renderHook(() => usePendingActions(), { wrapper: createWrapper() });
		await waitFor(() => expect(result.current.data?.actions).toHaveLength(1));
		expect(result.current.error).toBeNull();

		server.use(
			http.get("/api/v1/ingestion/close-readiness", () =>
				HttpResponse.json({
					data: { trade_date: "2026-07-03", calendar_status: "open", datasets: [], deadlines: [], mail: [] },
				}),
			),
		);
		await act(async () => {
			await result.current.refetch();
		});
		await waitFor(() => expect(result.current.error?.message).toBe("决策信号日与查询不一致"));
		expect(result.current.data).toBeUndefined();
	});

	it("fails closed when app composition omits the live MarketContext provider", async () => {
		vi.stubEnv("VITE_USE_MOCK", "false");
		const market = renderHook(() => useMarketPulseMetrics(), { wrapper: createWrapper() });

		await waitFor(() => expect(market.result.current.isError).toBe(true));
		expect(market.result.current.error).toEqual(new Error("live MarketContext requires an app workflow provider"));
	});

	it("shares Daily Decision V3 while sourcing the market brief from exact MarketContext evidence", async () => {
		vi.stubEnv("VITE_USE_MOCK", "false");
		const wrapper = createWrapper();
		const loadMarketContext = vi.fn(() => fetchMarketContext(CURRENT_MARKET_CONTEXT_SCOPE));
		const decision = renderHook(() => useDecisionBanner(), { wrapper });
		const pulse = renderHook(() => useHomePulse(), { wrapper });
		const market = renderHook(() => useMarketPulseMetrics(loadMarketContext), { wrapper });

		await waitFor(() => expect(decision.result.current.isSuccess).toBe(true));
		await waitFor(() => expect(pulse.result.current.isSuccess).toBe(true));
		await waitFor(() => expect(market.result.current.isSuccess).toBe(true));
		expect(loadMarketContext).toHaveBeenCalledOnce();

		expect(decision.result.current.data).toMatchObject({ dailyPnl: 197, ivix: null, northboundFlow: null });
		expect(pulse.result.current.data).toMatchObject({ pendingActions: 1, runningJobs: null });
		expect(market.result.current.data).toMatchObject({
			brief: {
				status: "ready",
				statusLabel: "可用",
				regimeLabel: "风险偏好",
				evidenceRefs: ["dataset://stock_daily/breadth@2026-08-31", "dataset://macro_indicators/surprise@2026-08-31"],
			},
			metrics: [
				{ label: "市场环境", value: "风险偏好", change: "可用 · 得分 +0.28" },
				{ label: "市场宽度", value: "42.0%", change: "上行" },
				{ label: "全球市场 1日", value: "-0.60%", change: "下行" },
				{ label: "宏观意外", value: "+0.31", change: "上行" },
			],
		});
	});
});
