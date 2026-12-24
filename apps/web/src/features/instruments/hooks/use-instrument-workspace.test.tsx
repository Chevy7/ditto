import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { clampIndicatorEndDate, useIndicatorSeries } from "./use-instrument-workspace";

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

	it("clamps indicator endDate strictly to QueryClock POST_CLOSE and PRE_OPEN bounds", () => {
		expect(clampIndicatorEndDate("2026-12-12", { mode: "live", asOfDate: null, phase: "POST_CLOSE" })).toBe(
			"2026-12-12",
		);
		expect(
			clampIndicatorEndDate("2026-12-12", { mode: "historical", asOfDate: "2026-06-01", phase: "POST_CLOSE" }),
		).toBe("2026-06-01");
		expect(clampIndicatorEndDate("2026-12-12", { mode: "historical", asOfDate: "2026-06-01", phase: "PRE_OPEN" })).toBe(
			"2026-05-31",
		);
		expect(
			clampIndicatorEndDate("2026-05-01", { mode: "historical", asOfDate: "2026-06-01", phase: "POST_CLOSE" }),
		).toBe("2026-05-01");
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
					allowExperimental: false,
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
					allowExperimental: false,
					indicators: ["ma"],
				}),
			{ wrapper: createWrapper() },
		);
		expect(outOfBounds.current.fetchStatus).toBe("idle");
		expect(capturedEndDates).toEqual([]);
	});
});
