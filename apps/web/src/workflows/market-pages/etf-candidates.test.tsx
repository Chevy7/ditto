import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { expect, it } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { ETFCandidates } from "./etf-candidates";

function wrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

it("selects a real ETF entity and exposes asynchronous NAV and missing evidence", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("/api/v1/markets/etf-reference-snapshots", () =>
			HttpResponse.json({ data: ["snapshot:recorded:etf:one"] }),
		),
		http.get("/api/v1/markets/etf-candidates", ({ request }) => {
			const exposure = new URL(request.url).searchParams.get("exposure");
			const price = {
				value: 1.2,
				unit: "CNY",
				observed_on: "2026-09-29",
				published_at: "2026-09-29T18:00:00",
				source: "recorded",
				source_snapshot_id: "snapshot:recorded:etf:one",
				eligibility: "display",
				missing_reason: null,
				effective_from: "2026-09-29",
				effective_to: null,
			};
			return HttpResponse.json({
				data:
					exposure && exposure !== "NDX"
						? []
						: [
								{
									instrument_id: 2000003,
									ticker: "513100",
									name: "跨境 ETF",
									exchange: "SSE",
									is_active: true,
									fields: {
										tracking_index: { ...price, value: "NDX", unit: "index" },
										price_close: price,
										nav: { ...price, value: 1.1, observed_on: "2026-09-27" },
										iopv: { ...price, value: null, missing_reason: "no_qualified_observation" },
									},
									tracking: {
										status: "unavailable",
										reason: "currency_or_benchmark_mismatch",
										sample_count: 252,
										tracking_deviation_rate: null,
										tracking_error_rate: null,
										start_date: "2025-10-01",
										end_date: "2026-09-30",
										currency: null,
										benchmark_code: "NDX",
										source_snapshot_id: "snapshot:recorded:etf:one",
										calendar_snapshot_ids: ["snapshot:recorded:calendar:one"],
										method: "252 aligned daily returns",
									},
								},
							],
			});
		}),
	);
	render(<ETFCandidates />, { wrapper: wrapper() });
	await screen.findByRole("option", { name: "snapshot:recorded:etf:one" });
	await user.selectOptions(await screen.findByLabelText("来源快照"), "snapshot:recorded:etf:one");
	await user.type(screen.getByLabelText("指数暴露"), "NDX");
	await user.click(await screen.findByText(/跨境 ETF · 513100 · NDX/));
	const nav = screen.getByText("最近已披露 NAV").parentElement;
	expect(nav).toHaveTextContent("2026-09-27");
	expect(screen.getByText("IOPV").parentElement).toHaveTextContent("no_qualified_observation");
	expect(screen.getByText(/市价与 NAV 可异步/)).toBeInTheDocument();
	expect(screen.getByText(/同口径跟踪评价不可计算：currency_or_benchmark_mismatch/)).toBeInTheDocument();
	expect(screen.getByText(/已对齐 252\/252 日收益 · 基准 NDX/)).toBeInTheDocument();
});

it("anchors naive Shanghai cutoff to +08:00 UTC and preserves manual date edits across clock hydration", async () => {
	const user = userEvent.setup();
	const capturedCutoffs: string[] = [];
	act(() => {
		useQueryClockStore.getState().enterHistorical("2026-12-23", "PRE_OPEN");
	});
	server.use(
		http.get("/api/v1/markets/etf-reference-snapshots", ({ request }) => {
			capturedCutoffs.push(new URL(request.url).searchParams.get("cutoff") ?? "");
			return HttpResponse.json({ data: [] });
		}),
	);
	render(<ETFCandidates />, { wrapper: wrapper() });
	await screen.findByText("没有已披露的 ETF 参考快照。");
	expect(capturedCutoffs[0]).toBe("2026-12-23T01:00:00Z");

	const asofInput = screen.getByLabelText("研究日期") as HTMLInputElement;
	await user.clear(asofInput);
	await user.type(asofInput, "2026-11-15");
	act(() => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
	});
	expect(asofInput.value).toBe("2026-11-15");
	act(() => {
		useQueryClockStore.getState().returnToLive();
	});
});
