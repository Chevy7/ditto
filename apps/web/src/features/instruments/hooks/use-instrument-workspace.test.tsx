import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { clampDailyEndDate, useCapitalProfile, useEtfNav, useIndicatorSeries } from "./use-instrument-workspace";

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return function Wrapper({ children }: { children: ReactNode }) {
		return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
	};
}

describe("useIndicatorSeries QueryClock PIT truncation", () => {
	beforeEach(() => {
		useQueryClockStore.getState().reset();
	});

	it("caps live indicators before the opening auction, without advancing beyond the request", () => {
		const clock = { mode: "live", asOfDate: "2026-12-23", phase: "PRE_OPEN" } as const;
		expect(clampDailyEndDate("2026-12-23", clock)).toBe("2026-12-22");
		expect(clampDailyEndDate("2026-12-18", clock)).toBe("2026-12-18");
	});

	it("keeps live ETF NAV and capital overlays on the same date and phase as the chart", async () => {
		const reads = new Map<string, (string | null)[]>();
		for (const endpoint of ["etf-nav", "capital-profile"]) {
			server.use(
				http.get(`/api/v1/instruments/:id/${endpoint}`, ({ request }) => {
					const q = new URL(request.url).searchParams;
					reads.set(endpoint, [q.get("as_of_date"), q.get("phase")]);
				}),
			);
		}
		useQueryClockStore.getState().setLiveBoundary("2026-12-23", "PRE_OPEN");
		const range = { startDate: "2026-10-01", endDate: "2026-12-23" };
		renderHook(() => [useEtfNav("1000004", range), useCapitalProfile("1000001", range)], { wrapper: createWrapper() });
		await waitFor(() => expect(reads.size).toBe(2));
		expect(reads.get("etf-nav")).toEqual(["2026-12-23", "PRE_OPEN"]);
		expect(reads.get("capital-profile")).toEqual(["2026-12-23", "PRE_OPEN"]);
	});

	it("clamps indicator endDate strictly to QueryClock POST_CLOSE and PRE_OPEN bounds", () => {
		expect(clampDailyEndDate("2026-12-12", { mode: "live", asOfDate: null, phase: "POST_CLOSE" })).toBe("2026-12-12");
		expect(clampDailyEndDate("2026-12-12", { mode: "historical", asOfDate: "2026-06-01", phase: "POST_CLOSE" })).toBe(
			"2026-06-01",
		);
		expect(clampDailyEndDate("2026-12-12", { mode: "historical", asOfDate: "2026-06-01", phase: "PRE_OPEN" })).toBe(
			"2026-05-31",
		);
		expect(clampDailyEndDate("2026-05-01", { mode: "historical", asOfDate: "2026-06-01", phase: "POST_CLOSE" })).toBe(
			"2026-05-01",
		);
	});

	it("sends clamped end_date in historical QueryClock mode and disables queries when clamped end < start", async () => {
		const capturedEndDates: string[] = [];
		server.use(
			http.get("/api/v1/instruments/:id/indicator-series", ({ request }) => {
				const endDate = new URL(request.url).searchParams.get("end_date") ?? "";
				capturedEndDates.push(endDate);
				return HttpResponse.json({
					data: {
						instrument_id: 1000001,
						adjustment: "none",
						registry_version: "technical-indicator-registry.v1",
						trade_dates: [endDate],
						series: [{ name: "ma_5", window: 5, values: [100.0] }],
					},
				});
			}),
		);

		useQueryClockStore.getState().setLiveBoundary("2026-12-12", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-06-01", "PRE_OPEN");

		const { result } = renderHook(
			() =>
				useIndicatorSeries("1000001", {
					startDate: "2026-01-01",
					endDate: "2026-12-12",
					adjustment: "none",
					indicators: ["ma"],
				}),
			{ wrapper: createWrapper() },
		);

		await waitFor(() => {
			expect(result.current.isSuccess).toBe(true);
		});
		expect(capturedEndDates).toEqual(["2026-05-31"]);

		// When clamped endDate < startDate, the query stays disabled (fail-closed, zero network call).
		capturedEndDates.length = 0;
		const { result: outOfBounds } = renderHook(
			() =>
				useIndicatorSeries("1000001", {
					startDate: "2026-06-15",
					endDate: "2026-12-12",
					adjustment: "none",
					indicators: ["ma"],
				}),
			{ wrapper: createWrapper() },
		);
		expect(outOfBounds.current.fetchStatus).toBe("idle");
		expect(capturedEndDates).toEqual([]);
	});
});
