import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { buildBacktestCompareHref, markIndependentCompareTab, saveRecentResearchSnapshot } from "@/lib/recent-research";
import { resolveSafeContinueRoute, TodayContinueRail } from "./today-continue-rail";

const capturedLinks: Array<{ to: string; params?: unknown; search?: unknown }> = [];

vi.mock("@tanstack/react-router", async (importOriginal) => ({
	...(await importOriginal<typeof import("@tanstack/react-router")>()),
	Link: ({
		to,
		params,
		search,
		children,
		className,
		...rest
	}: {
		to: string;
		params?: unknown;
		search?: unknown;
		children: ReactNode;
		className?: string;
		[key: string]: unknown;
	}) => {
		capturedLinks.push({ to, params, search });
		const qs =
			search && typeof search === "object"
				? new URLSearchParams(
						Object.entries(search as Record<string, string>).filter(([, v]) => typeof v === "string"),
					).toString()
				: "";
		const href = qs ? `${to}?${qs}` : to;
		return (
			<a href={href} className={className} data-to={to} {...rest}>
				{children}
			</a>
		);
	},
}));

describe("TodayContinueRail query preservation & route hygiene", () => {
	beforeEach(() => {
		capturedLinks.length = 0;
		window.localStorage.clear();
		window.sessionStorage.clear();
	});

	it("keeps data readiness first and focused when research arrives late", () => {
		const readiness = <button type="button">数据用途</button>;
		const view = render(<TodayContinueRail readiness={readiness} />);
		const control = screen.getByRole("button", { name: "数据用途" });
		control.focus();
		view.rerender(
			<TodayContinueRail
				readiness={readiness}
				snapshot={{
					title: "晚到的因子研究",
					baselineLabel: "基线",
					variantLabel: "变体",
					kind: "factor",
					href: "/research/factors",
					dateRange: "2024-10-08 → 2024-11-15",
					dates: [],
					baselineValues: [],
					variantValues: [],
				}}
			/>,
		);
		expect(control).toHaveFocus();
		const resume = screen.getByRole("link", { name: "一键续研" });
		expect(control.compareDocumentPosition(resume)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
	});

	it("preserves compare tab, runs, date range, and pinnedDate query params on 一键续研", () => {
		const href =
			"/research/backtests/run-base?tab=compare&runs=run-base,run-var&baseline=run-base&variant=run-var&from=2024-10-08&to=2024-11-15&pinnedDate=2024-11-09";
		const resolved = resolveSafeContinueRoute(href);
		expect(resolved).toEqual({
			to: "/research/backtests/$id",
			params: { id: "run-base" },
			search: {
				tab: "compare",
				runs: "run-base,run-var",
				baseline: "run-base",
				variant: "run-var",
				from: "2024-10-08",
				to: "2024-11-15",
				pinnedDate: "2024-11-09",
			},
		});

		render(
			<TodayContinueRail
				snapshot={{
					title: "基线 核心质量动量@33 → 变体 核心质量动量@34",
					kind: "backtest",
					href,
					dateRange: "2024-10-08 → 2024-11-15",
					pinnedDate: "2024-11-09",
					baselineLabel: "基线",
					variantLabel: "变体",
					dates: ["2024-10-08", "2024-11-09"],
					baselineValues: [100, 99.4],
					variantValues: [100, 99.2],
				}}
			/>,
		);
		const link = screen.getByRole("link", { name: /一键续研/ });
		expect(link).toHaveAccessibleDescription(/基线 核心质量动量@33 → 变体 核心质量动量@34.*钉住 2024-11-09/);
		expect(link.getAttribute("href")).toContain("tab=compare");
		expect(link.getAttribute("href")).toContain("pinnedDate=2024-11-09");
		expect(link.getAttribute("href")).toContain("from=2024-10-08");
		expect(link.getAttribute("href")).toContain("to=2024-11-15");
	});

	it("falls back safely away from deleted /research/reviews route", () => {
		const resolved = resolveSafeContinueRoute("/research/reviews?foo=bar");
		expect(resolved.to).toBe("/research/backtests");
	});

	it("preserves Factor Lab query params and respects primary-tab write gating", () => {
		expect(resolveSafeContinueRoute("/research/factors?factor=mom_20d&tab=combiner")).toEqual({
			to: "/research/factors",
			search: { factor: "mom_20d", tab: "combiner" },
		});

		markIndependentCompareTab(true);
		const wrote = saveRecentResearchSnapshot({
			title: "被拦截的对照页",
			kind: "backtest",
			href: "/research/backtests",
			dateRange: "2024-01-01 → 2024-12-31",
			baselineLabel: "A",
			variantLabel: "B",
			dates: [],
			baselineValues: [],
			variantValues: [],
		});
		expect(wrote).toBe(false);
	});

	it.each(["33333333", "1234e567", "99999999999999999999"])("reads a v1 saved comparison without coercing %s", (id) => {
		const legacy = `/research/backtests/${id}?tab=compare&runs=11111111%2C22222222%2C${id}&baseline=${id}&variant=22222222`;
		expect(resolveSafeContinueRoute(legacy)).toMatchObject({
			params: { id },
			search: { runs: `11111111,22222222,${id}`, baseline: id, variant: "22222222" },
		});
		expect(resolveSafeContinueRoute(`${legacy}&baseline=11111111`)).toMatchObject({
			search: { tab: "compare", invalidRuns: true },
		});
	});
	it("continues a manual pair of numeric reports with the same direction as the router", () => {
		const href = buildBacktestCompareHref({
			primaryRunId: "11111111",
			tab: "compare",
			runs: ["11111111", "22222222", "33333333"],
			baseline: "33333333",
			variant: "22222222",
		});
		expect(resolveSafeContinueRoute(href)).toMatchObject({
			to: "/research/backtests/$id",
			search: { tab: "compare", runs: "11111111,22222222,33333333", baseline: "33333333", variant: "22222222" },
		});
	});
	it("round-trips percent-encoded colon run IDs cleanly through resolveSafeContinueRoute", () => {
		const href = buildBacktestCompareHref({
			primaryRunId: "run:2025:1",
			tab: "compare",
			runs: ["run:2025:1", "run:2025:2"],
			baseline: "run:2025:1",
			variant: "run:2025:2",
		});
		const resolved = resolveSafeContinueRoute(href);
		expect(resolved).toMatchObject({
			to: "/research/backtests/$id",
			params: { id: "run:2025:1" },
			search: { tab: "compare", baseline: "run:2025:1", variant: "run:2025:2" },
		});
	});

	it.each(["crash_breadth", "concentration"] as const)(
		"renders a direct %s counterexample-month research jump card (Spec A8)",
		(question) => {
			render(
				<TodayContinueRail
					studyDrafts={[
						{
							study_id: "study-small-cap-3of3",
							preset_key: "small-cap-quality-rev",
							formula: "cs_rank(fin.roe_ttm) - cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
							universe_scope: "csi800",
							start_date: "2024-01-01",
							end_date: "2026-09-30",
							cost_bps: 15,
							question_type: question,
							regime_highlight: "上行",
							validation_scope: "all_target_regime",
							ablated_months: [],
							observation_months: ["2026-03", "2026-06", "2026-09"],
							active_month: "2026-09",
							trial_max_weight: 0.08,
							checked_at: "2026-09-30",
							origin_snapshot: { target_regime: "crash", strategy_id: "momentum", strategy_version: 33 },
							updated_at: "2026-09-30T15:30:00Z",
							requires_reevaluation: false,
							scope_evaluation: null,
						},
					]}
				/>,
			);

			const card = screen.getByTestId("today-counterexample-research-card");
			expect(card).toHaveTextContent("2026-09");
			expect(card).toHaveTextContent(
				question === "concentration" ? "收益是否依赖少数月份" : "急跌月过滤后，IC 是否改善",
			);
			expect(card).toHaveTextContent("原策略 momentum v33");
			const jumpLink = screen.getByTestId("today-counterexample-jump-link");
			expect(jumpLink.getAttribute("href")).toContain("/research/factors");
			expect(jumpLink.getAttribute("href")).toContain("month=2026-09");
			expect(jumpLink.getAttribute("href")).toContain("studyId=study-small-cap-3of3");
		},
	);
});
