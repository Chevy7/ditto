import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { StrategyStudioSession as StrategyStudioPage } from "@/workflows/strategy-studio";
import * as strategyV3Api from "../api/strategy";
import { StrategyListPage } from "./strategy-list-page";

const mockNavigate = vi.fn();

vi.mock("@/components/chart", async () => {
	const actual = await vi.importActual<typeof import("@/components/chart")>("@/components/chart");
	return {
		...actual,
		ChartCockpit: ({ ariaLabel }: { readonly ariaLabel?: string }) => (
			<section data-testid="mock-chart-cockpit" aria-label={ariaLabel} />
		),
	};
});

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useNavigate: () => mockNavigate,
		Link: ({
			to,
			params,
			search,
			children,
			...rest
		}: {
			to: string;
			params?: Record<string, string>;
			search?: Record<string, string | undefined>;
			children?: ReactNode;
			[key: string]: unknown;
		}) => {
			let href = to;
			if (params) {
				for (const [k, v] of Object.entries(params)) href = href.replace(`$${k}`, v);
			}
			if (search) {
				const qs = new URLSearchParams(
					Object.entries(search).filter((entry): entry is [string, string] => typeof entry[1] === "string"),
				).toString();
				if (qs) href = `${href}?${qs}`;
			}
			return (
				<a href={href} {...rest}>
					{children}
				</a>
			);
		},
	};
});

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

const DEMO_STRATEGY: strategyV3Api.StrategySpecResponse = {
	strategy_id: "strat-n3c",
	version: 1,
	name: "小市值质量反转研究策略",
	description: "研究草稿对照策略",
	universe: {
		asset_class: "stock",
		universe_id: null,
		instrument_ids: null,
		exclude_st: true,
		exclude_suspended: true,
		min_listing_days: 60,
		exclude_one_word_limit: true,
		allowed_boards: ["MAIN"],
		min_adv_20d: 10_000_000,
		exclude_recent_unlock_30d: true,
		exclude_recent_holder_reduce_30d: false,
		exclude_recent_earnings_loss_30d: false,
		min_market_cap: null,
		max_market_cap: null,
	},
	alpha: {
		factors: [
			{
				name: "small-cap-quality-rev",
				expression: "cs_rank(fin.roe_ttm) - cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
				weight: 1,
				direction: "desc",
			},
		],
		composite_expression: "cs_rank(fin.roe_ttm) - cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
		combine_method: "equal_weight",
		holding_period: 5,
		top_k: 20,
		winsorize_mad: 5,
		standardize: "zscore",
		neutralize_industry: true,
		neutralize_size: false,
		filter_rules: [],
	},
	regime: {
		macro_regime_filter: "none",
		breadth_min_ratio: null,
		benchmark_ma_window: null,
		trailing_stop_mode: "none",
		trailing_stop_rate: null,
		april_small_cap_empty: false,
	},
	allocation: {
		allocation_method: "equal_weight",
		max_single_weight: 0.1,
		min_weight: 0.01,
		cash_target: 0,
		enter_rank: 10,
		exit_rank: 30,
		rebalance_freq: "weekly",
		rebalance_interval_days: null,
	},
	execution: {
		price_mode: "next_open",
		commission_rate: 0.00025,
		stamp_duty_rate: 0.0005,
		transfer_fee_rate: 0.00001,
		base_slippage_bps: 5,
		impact_model: "square_root",
		impact_y: 0.25,
		max_adv_participation: 0.05,
	},
	state: "draft",
	auto_follow_paper: false,
	paper_price_mode: "next_open",
	parent_spec_hash: null,
	parent_version: null,
	source_screener_id: null,
	spec_hash: "abcdef1234567890",
	created_at: "2026-09-20T09:00:00Z",
	updated_at: "2026-09-20T09:00:00Z",
	paper_binding: null,
};

describe("Stage N3C Strategy Studio 3/3 vs 2/3 study drafts & Strategy Library topic grouping", () => {
	beforeEach(() => {
		vi.restoreAllMocks();
		mockNavigate.mockReset();
		useQueryClockStore.getState().reset();
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue(DEMO_STRATEGY);
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: "strat-n3c",
			version: 1,
			spec_hash: "abcdef1234567890",
			parent_version: null,
			parent_spec_hash: null,
			diffs: [],
		});
		vi.spyOn(strategyV3Api, "listStrategies").mockResolvedValue([DEMO_STRATEGY]);
	});

	it("toggles 3/3 vs 2/3 validation scope keeping positive month in-place and rendering 待对照 for null post_filter_ic", async () => {
		const user = userEvent.setup();
		let cloned = false;
		let currentScope: "all_target_regime" | "failed_only" = "all_target_regime";

		const makeDraft = (scope: "all_target_regime" | "failed_only") => ({
			study_id: "study-small-cap-3of3",
			preset_key: "small-cap-quality-rev",
			formula: "cs_rank(fin.roe_ttm) - cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
			universe_scope: "csi800",
			start_date: "2024-01-01",
			end_date: "2026-09-30",
			cost_bps: 15,
			question_type: "crash_breadth" as const,
			regime_highlight: "急跌",
			validation_scope: scope,
			ablated_months: [],
			observation_months: ["2026-03", "2026-06", "2026-09"],
			active_month: "2026-09",
			trial_max_weight: 0.08,
			checked_at: "2026-09-30",
			origin_snapshot: {},
			updated_at: "2026-09-30T15:30:00Z",
			scope_evaluation: {
				validation_scope: scope,
				target_regime: "crash",
				paired_post_filter_month_count: 1,
				paired_ratio_label: scope === "failed_only" ? "1 / 2" : "1 / 3",
				mean_ic_delta: 0.08,
				total_count: 4,
				included_count: scope === "failed_only" ? 2 : 3,
				scope_ratio_label: scope === "failed_only" ? "仅验证失效月 2 / 3" : "全部急跌月 3 / 3",
				mean_included_ic: scope === "failed_only" ? -0.055 : -0.003,
				mean_post_filter_ic: 0.018,
				rows: [
					{
						month: "2026-01",
						raw_ic: 0.04,
						post_filter_ic: null,
						regime: "震荡",
						included: false,
						exclusion_reason: "不属于目标环境",
					},
					{
						month: "2026-03",
						raw_ic: -0.062,
						post_filter_ic: 0.018,
						regime: "急跌",
						included: true,
						exclusion_reason: null,
					},
					{
						month: "2026-06",
						raw_ic: -0.048,
						post_filter_ic: null,
						regime: "急跌",
						included: true,
						exclusion_reason: null,
					},
					{
						month: "2026-09",
						raw_ic: 0.1,
						post_filter_ic: null,
						regime: "急跌",
						included: scope !== "failed_only",
						exclusion_reason: scope === "failed_only" ? "本次未纳入 · 原读数为正" : null,
					},
				],
			},
		});

		server.use(
			http.get("/api/v1/research/study-drafts", () =>
				HttpResponse.json({
					data: {
						drafts: [makeDraft(currentScope), ...(cloned ? [{ ...makeDraft(currentScope), study_id: "copy-1" }] : [])],
					},
				}),
			),
			http.post("/api/v1/research/study-drafts", async ({ request }) => {
				const payload = await request.json();
				expect(payload).toMatchObject({ validation_scope: "failed_only" });
				cloned = true;
				return HttpResponse.json({ data: { ...makeDraft(currentScope), study_id: "copy-1" } }, { status: 201 });
			}),
			http.put("/api/v1/research/study-drafts/:studyId", async ({ request }) => {
				const body = (await request.json()) as { validation_scope?: "all_target_regime" | "failed_only" };
				if (body.validation_scope) currentScope = body.validation_scope;
				return HttpResponse.json({ data: makeDraft(currentScope) });
			}),
		);

		renderWithQuery(<StrategyStudioPage strategyId="strat-n3c" initialStudyId="study-small-cap-3of3" />);

		expect(await screen.findByTestId("strategy-study-draft-panel")).toBeInTheDocument();
		const study = await screen.findByRole("option", { name: /小市值质量反转.*观察 2026-09/ });
		expect(study).not.toHaveTextContent("study-small-cap-3of3");
		expect(await screen.findByTestId("study-scope-row-2026-06")).toHaveTextContent("待对照");
		expect(screen.getByTestId("study-scope-row-2026-06")).not.toHaveTextContent("0.000");

		expect(screen.getByTestId("study-scope-row-2026-09")).toHaveAttribute("aria-selected", "true");
		const ordered = ["2026-03", "2026-06", "2026-09", "2026-01"].map((m) => `study-scope-row-${m}`);
		const tableMonths = () => screen.getAllByTestId(/^study-scope-row-/).map((el) => el.dataset["testid"]);
		expect(tableMonths()).toEqual(ordered);
		expect(screen.getByText(/急跌月在前/)).toBeVisible();
		expect(screen.getByTestId("strategy-study-draft-panel")).toHaveTextContent("急跌月过滤后，IC 是否改善");
		expect(screen.getByTestId("strategy-study-draft-panel")).toHaveTextContent("缺同月对照 2026-06、2026-09");
		await user.click(screen.getByRole("button", { name: "定位配对月 2026-03" }));
		expect(screen.getByTestId("study-scope-row-2026-03")).toHaveFocus();
		// Switch from 3/3 to 2/3
		await user.click(screen.getByTestId("study-scope-toggle-failed_only"));

		await waitFor(() => {
			expect(screen.getByTestId("study-scope-row-2026-09")).toHaveTextContent("本次未纳入 · 原读数为正");
		});
		// Row stays in-place with original positive reading +0.100
		expect(screen.getByTestId("study-scope-row-2026-09")).toHaveTextContent("+0.100");
		expect(screen.getByTestId("study-scope-ratio-badge")).toHaveTextContent("2 / 3");

		expect(screen.getByTestId("study-scope-row-2026-09")).toHaveAttribute("aria-selected", "true");
		expect(screen.getByTestId("study-scope-paired-badge")).toHaveTextContent("1 / 2");
		expect(screen.getByTestId("strategy-study-draft-panel")).toHaveTextContent("同月配对 IC 变化 +0.080");
		expect(tableMonths()).toEqual(ordered);
		expect(screen.getByTestId("strategy-study-draft-panel")).not.toHaveTextContent("缺同月对照 2026-06、2026-09");
		// Save as distinct draft identity
		await user.click(screen.getByTestId("study-draft-save-new"));
		await waitFor(() => {
			expect(cloned).toBe(true);
			expect(screen.getByTestId("study-draft-select")).toHaveValue("copy-1");
			expect(screen.getByTestId("study-draft-save-new")).not.toBeDisabled();
		});
		const options = within(screen.getByTestId("study-draft-select"));
		expect(options.getByRole("option", { name: /study-small-cap-3of3/ })).toHaveValue("study-small-cap-3of3");
		expect(options.getByRole("option", { name: /copy-1/ })).toHaveValue("copy-1");
	});

	it.each([
		[null, 2, "截止日 2 只 · 策略未限定成员名单"],
		[[2, 1], 2, "截止日 2 只 · 指定名单与原池截止日成员一致"],
		[[1, 3], 2, "截止日 2 只 · 指定名单与原池截止日成员不同"],
		[[2, 1], undefined, "截止日 数量待核 · 指定名单与原池截止日成员一致"],
		[[2, 1], 3, "截止日 3 只 · 原池成员数与摘要不符"],
		[[2, 1], "2", "截止日 数量待核 · 原池成员数与摘要不符"],
	] as const)("核对策略名单 %j 与保存数量 %j，手动套用日期不替换名单", async (ids, count, expected) => {
		useQueryClockStore.getState().setLiveBoundary("2026-06-05", "POST_CLOSE");
		vi.mocked(strategyV3Api.getStrategy).mockResolvedValue({
			...DEMO_STRATEGY,
			universe: { ...DEMO_STRATEGY.universe, instrument_ids: ids ? [...ids] : null },
		});
		const draft = {
			study_id: "custom-month",
			preset_key: "custom-factor",
			formula: "eq.close",
			universe_scope: "custom_core",
			start_date: "2025-11-03",
			end_date: "2026-06-05",
			question_type: "concentration",
			validation_scope: "full",
			ablated_months: [],
			observation_months: [],
			active_month: null,
			updated_at: "2026-06-05T09:08:00Z",
			origin_snapshot: {
				member_count: count,
				member_digest: "17f8af97ad4a7f7639a4c9171d5185cbafb85462877a4746c21bdb0a4f940ca0",
			},
		};
		server.use(http.get("/api/v1/research/study-drafts", () => HttpResponse.json({ data: { drafts: [draft] } })));
		renderWithQuery(<StrategyStudioPage strategyId="strat-n3c" initialStudyId={draft.study_id} />);
		const panel = await screen.findByTestId("strategy-study-draft-panel");
		await waitFor(() => expect(panel).toHaveTextContent(`原池 custom_core · ${expected}`));
		const apply = within(panel).getByRole("button", { name: "仅套用研究日期" });
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-04", "POST_CLOSE"));
		expect(apply).toBeDisabled();
		act(() => useQueryClockStore.getState().returnToLive());
		fireEvent.click(apply);
		expect(panel).toHaveTextContent("回测日期一致");
		expect(panel).toHaveTextContent(expected);
	});

	it("reopens the pressure question independently of the validation scope and current strategy", async () => {
		const pressureDraft = {
			study_id: "study:cf60909191f94e42",
			preset_key: "custom-factor",
			formula: "ts_pct_change(eq.close,5)",
			universe_scope: "csi800",
			start_date: "2025-11-03",
			end_date: "2026-06-05",
			question_type: "concentration",
			regime_highlight: "上行",
			validation_scope: "all_target_regime",
			ablated_months: ["2026-01", "2026-04"],
			observation_months: ["2026-04"],
			active_month: "2026-04",
			origin_snapshot: { target_regime: "急跌", holding_period: 5 },
			updated_at: "2026-12-30T09:08:00Z",
			scope_evaluation: {
				validation_scope: "all_target_regime",
				target_regime: "crash",
				rows: [{ month: "2026-05", regime: "crash", included: true, raw_ic: 0.254, post_filter_ic: null }],
				paired_post_filter_month_count: 0,
				paired_ratio_label: "0 / 1",
				included_count: 1,
				mean_ic_delta: null,
			},
		};
		const incomplete = {
			...pressureDraft,
			study_id: "incomplete",
			origin_snapshot: { ...pressureDraft.origin_snapshot, strategy_id: "strat-n3c" },
		};
		server.use(
			http.get("/api/v1/research/study-drafts", () =>
				HttpResponse.json({ data: { drafts: [incomplete, pressureDraft] } }),
			),
		);
		renderWithQuery(<StrategyStudioPage strategyId="strat-n3c" initialStudyId={pressureDraft.study_id} />);
		await screen.findByTestId("study-scope-row-2026-05");
		const panel = within(screen.getByTestId("strategy-study-draft-panel"));
		expect(panel.getByRole("heading")).toHaveTextContent("收益是否依赖少数月份？");
		expect(panel.getByText(/收益置零/)).toHaveTextContent("2026-01、2026-04");
		expect(panel.getByRole("status")).toHaveTextContent("未绑定策略版本");
		expect(panel.getByRole("status")).toHaveTextContent("未应用到当前策略");
		expect(panel.getByRole("link", { name: "2026-04" })).toHaveAttribute(
			"href",
			"/research/factors?month=2026-04&studyId=study%3Acf60909191f94e42",
		);
		expect(panel.getByTestId("study-scope-paired-badge")).toHaveTextContent("0 / 1");
		fireEvent.change(panel.getByRole("combobox"), { target: { value: "incomplete" } });
		expect(panel.getByRole("status")).toHaveTextContent("原策略版本待核");
		expect(panel.getByRole("status")).not.toHaveTextContent("与保存时不同");
	});

	it("keeps the 18 original months, bookmarks and unknown change after removing the only control", async () => {
		let failed = false;
		const draft = () => {
			const scope = failed ? "failed_only" : "all_target_regime";
			const rows = Array.from({ length: 18 }, (_, index) => {
				const month = new Date(Date.UTC(2025, 6 + index, 1)).toISOString().slice(0, 7);
				const raw = month === "2025-09" ? -0.02 : month === "2026-03" ? -0.03 : month === "2026-09" ? 0.1 : null;
				return {
					month,
					raw_ic: raw ?? 0.04,
					regime: raw === null ? "oscillation" : "crash",
					post_filter_ic: null,
					included: raw !== null && (!failed || raw < 0),
				};
			});
			return {
				study_id: "removed",
				preset_key: "small-cap-quality-rev",
				formula: "eq.close",
				universe_scope: "csi800",
				start_date: "2025-07-01",
				end_date: "2026-12-15",
				question_type: "crash_breadth",
				validation_scope: scope,
				ablated_months: [],
				observation_months: rows.map((row) => row.month),
				active_month: "2026-09",
				origin_snapshot: { pinned_month: "2025-09", holding_period: 5, strategy_id: "strat-n3c", strategy_version: 2 },
				updated_at: "2026-12-15T15:30:00Z",
				scope_evaluation: {
					validation_scope: scope,
					target_regime: "crash",
					rows,
					paired_post_filter_month_count: 0,
					paired_ratio_label: failed ? "0 / 2" : "0 / 3",
					scope_ratio_label: failed ? "2 / 3" : "3 / 3",
					included_count: failed ? 2 : 3,
					mean_ic_delta: null,
				},
			};
		};
		server.use(
			http.get("/api/v1/research/study-drafts", () => HttpResponse.json({ data: { drafts: [draft()] } })),
			http.put("/api/v1/research/study-drafts/removed", async ({ request }) => {
				const body = await request.json();
				failed =
					!!body &&
					typeof body === "object" &&
					"validation_scope" in body &&
					body["validation_scope"] === "failed_only";
				return HttpResponse.json({ data: draft() });
			}),
		);
		renderWithQuery(<StrategyStudioPage strategyId="strat-n3c" initialStudyId="removed" initialMonth="2026-03" />);
		const row = await screen.findByTestId("study-scope-row-2026-09");
		const panel = screen.getByTestId("strategy-study-draft-panel");
		expect(panel).toHaveTextContent("原策略 strat-n3c v2");
		expect(panel).toHaveTextContent("工作室版本与保存时不同");
		expect(screen.getByTestId("study-paired-verdict")).toHaveTextContent("0/3 可配对，无法计算同月改善差值");
		expect(screen.getByTestId("study-paired-verdict")).not.toHaveTextContent("+0.000");
		expect(screen.getByTestId("study-target-months-summary").children).toHaveLength(3);
		expect(screen.getByTestId("study-full-timeline-disclosure").querySelector("summary")).toHaveTextContent(
			"展开全部 18 个月时间轴",
		);
		expect(screen.getByTestId("study-full-timeline-disclosure")).not.toHaveAttribute("open");
		expect(screen.getByTestId("study-saved-month-badge")).toHaveTextContent("保存时 2026-09");
		expect(screen.getByTestId("study-preview-month-badge")).toHaveTextContent("预览 2026-03");
		expect(screen.getByTestId("study-binding-partition-badge")).toHaveTextContent("已绑定历史版本");
		for (const [scope, label] of [
			["all_target_regime", "0 / 3"],
			["failed_only", "0 / 2"],
			["all_target_regime", "0 / 3"],
		] as const) {
			if (failed !== (scope === "failed_only")) fireEvent.click(screen.getByTestId(`study-scope-toggle-${scope}`));
			await waitFor(() => expect(screen.getByTestId("study-scope-paired-badge")).toHaveTextContent(label));
			expect(screen.getAllByTestId(/^study-scope-row-/)).toHaveLength(18);
			expect(screen.getByTestId("study-scope-row-2026-09")).toBe(row);
			expect(row).toHaveTextContent("+0.100");
			expect(panel).toHaveTextContent("保存时 2026-09 · 当前观察 2026-03 · 原固定 2025-09");
			expect(panel).toHaveTextContent("缺同月有效对照，无法判断改善");
			expect(screen.queryByRole("button", { name: /定位配对月/ })).toBeNull();
		}
	});

	it("renders empty study drafts prompt and creates initial 3/3 study draft on click", async () => {
		const user = userEvent.setup();
		let created = false;
		server.use(
			http.get("/api/v1/research/study-drafts", () =>
				HttpResponse.json({
					data: {
						drafts: created
							? [
									{
										study_id: "study-initial-created",
										preset_key: "小市值质量反转研究策略",
										formula: "cs_rank(fin.roe_ttm)",
										universe_scope: "csi800",
										start_date: "2024-01-01",
										end_date: "2026-09-30",
										cost_bps: 15,
										question_type: "crash_breadth",
										regime_highlight: "急跌",
										validation_scope: "all_target_regime",
										ablated_months: [],
										observation_months: ["2026-03", "2026-06", "2026-09"],
										active_month: "2026-09",
										trial_max_weight: null,
										checked_at: null,
										origin_snapshot: {},
										updated_at: "2026-09-30T15:30:00Z",
										scope_evaluation: null,
									},
								]
							: [],
					},
				}),
			),
			http.post("/api/v1/research/study-drafts", async ({ request }) => {
				expect(await request.json()).toMatchObject({
					universe_scope: "all_stock",
					origin_snapshot: { strategy_id: "strat-n3c", strategy_version: 1, asset_class: "stock", holding_period: 5 },
				});
				created = true;
				return HttpResponse.json(
					{
						data: {
							study_id: "study-initial-created",
							preset_key: "小市值质量反转研究策略",
							formula: "cs_rank(fin.roe_ttm)",
							universe_scope: "csi800",
							start_date: "2024-01-01",
							end_date: "2026-09-30",
							cost_bps: 15,
							question_type: "crash_breadth",
							regime_highlight: "急跌",
							validation_scope: "all_target_regime",
							ablated_months: [],
							observation_months: ["2026-03", "2026-06", "2026-09"],
							active_month: "2026-09",
							trial_max_weight: null,
							checked_at: null,
							origin_snapshot: {},
							updated_at: "2026-09-30T15:30:00Z",
							scope_evaluation: null,
						},
					},
					{ status: 201 },
				);
			}),
		);

		renderWithQuery(<StrategyStudioPage strategyId="strat-n3c" />);
		const createBtn = await screen.findByTestId("study-draft-create-initial");
		await user.click(createBtn);
		expect(await screen.findByTestId("study-scope-ratio-badge")).toHaveTextContent("全部目标环境月");
	});

	it("groups study drafts by factor topic on Strategy Library with scope, exclusion condition, month bookmarks & historical banner", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-09-18", "POST_CLOSE");

		server.use(
			http.get("/api/v1/research/study-drafts", () =>
				HttpResponse.json({
					data: {
						drafts: [
							{
								study_id: "study-sc-3of3",
								preset_key: "small-cap-quality-rev",
								formula: "cs_rank(fin.roe_ttm)",
								universe_scope: "csi800",
								start_date: "2024-01-01",
								end_date: "2026-09-30",
								cost_bps: 15,
								question_type: "crash_breadth",
								regime_highlight: "急跌",
								validation_scope: "all_target_regime",
								ablated_months: [],
								observation_months: ["2026-03", "2026-06", "2026-09"],
								active_month: "2026-09",
								trial_max_weight: null,
								checked_at: null,
								origin_snapshot: {},
								updated_at: "2026-09-30T15:30:00Z",
								scope_evaluation: null,
							},
							{
								study_id: "study-sc-2of3",
								preset_key: "small-cap-quality-rev",
								formula: "cs_rank(fin.roe_ttm)",
								universe_scope: "csi800",
								start_date: "2024-01-01",
								end_date: "2026-09-30",
								cost_bps: 15,
								question_type: "crash_breadth",
								regime_highlight: "急跌",
								validation_scope: "failed_only",
								ablated_months: ["2026-02", "2026-08"],
								observation_months: ["2026-03", "2026-06", "2026-09"],
								active_month: "2026-03",
								trial_max_weight: null,
								checked_at: null,
								origin_snapshot: {},
								updated_at: "2026-09-30T16:00:00Z",
								scope_evaluation: null,
							},
						],
					},
				}),
			),
		);

		renderWithQuery(<StrategyListPage />);

		expect(screen.getByTestId("historical-independent-banner")).toHaveTextContent("独立时段 · 账本与计划只读");
		const topicGroup = await screen.findByTestId("strategy-library-topic-small-cap-quality-rev");
		expect(topicGroup).toHaveTextContent("全部目标环境月");
		expect(screen.getByTestId("strategy-library-draft-study-sc-2of3")).toHaveTextContent("中证 800");
		expect(screen.getByTestId("strategy-library-draft-study-sc-2of3")).toHaveTextContent("观察 2026-03");
		expect(topicGroup).toHaveTextContent("小市值质量反转");
		expect(topicGroup).toHaveTextContent("保存 2026-10-01 00:00");
		expect(topicGroup).toHaveTextContent("急跌");
		expect(screen.queryByRole("link", { name: "在 Studio 续研" })).not.toBeInTheDocument();
		const choice = screen.getByRole("combobox", { name: "续研策略" });
		expect(choice).toHaveValue("");
		fireEvent.keyDown(choice, { key: "ArrowDown" });
		expect(choice).toHaveValue("strat-n3c");
		fireEvent.keyDown(choice, { key: "ArrowUp" });
		expect(choice).toHaveValue("");
		expect(screen.queryByRole("link", { name: /在 小市值质量反转研究策略 v1 续研/ })).not.toBeInTheDocument();
		fireEvent.change(screen.getByRole("combobox", { name: "续研策略" }), { target: { value: "strat-n3c" } });
		expect(screen.getAllByRole("link", { name: /在 小市值质量反转研究策略 v1 续研/ })).toHaveLength(2);
		expect(topicGroup).toHaveTextContent("仅验证失效月");
		expect(topicGroup).toHaveTextContent("仅纳入方向校正后失效月");
		expect(topicGroup).toHaveTextContent("2026-02、2026-08");
		const monthBookmark = screen.getByTestId("study-bookmark-study-sc-3of3-2026-09");
		expect(monthBookmark).toHaveAttribute("href", "/research/factors?month=2026-09&studyId=study-sc-3of3");
	});
});
