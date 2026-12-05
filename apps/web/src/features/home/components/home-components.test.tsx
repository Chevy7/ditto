import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchMarketContext } from "@/features/markets";
import { useUIPreferences } from "@/features/shell/hooks/use-ui-preferences";
import { mockDecisionBanner, mockHomePulse } from "@/mocks/fixtures/home";
import { homeHandlers } from "@/mocks/handlers/home";
import { portfolioHandlers } from "@/mocks/handlers/portfolio";
import { server } from "@/mocks/server";
import { currentDecisionKey } from "../hooks/use-home-live-projection";
import { BannerSection } from "./banner-section";
import { CloseDataHealth } from "./close-data-health";
import { DataHealthSection } from "./data-health-section";
import { GlobalAlertsSection } from "./global-alerts-section";
import { HomePage } from "./home-page";
import { MarketPulseSection } from "./market-pulse-section";
import { PriorityQueueSection } from "./priority-queue-section";
import { PulseSection } from "./pulse-section";
import { ResearchProgressSection } from "./research-progress-section";

it.each([
	["pending", "FUYAO_COVERAGE_UNVERIFIED"],
	["no_events", null],
])("renders the quiet Fuyao snapshot conservatively for %s", async (status, reason) => {
	const at = "2026-11-19T14:10:00Z";
	server.use(
		http.get("*/api/v1/ingestion/close-readiness", () =>
			HttpResponse.json({
				data: {
					trade_date: "2026-11-19",
					checked_at: at,
					calendar_status: "open",
					datasets: [],
					deadlines: [],
					mail: [],
					adjustment_reconciliation: {
						status,
						reason,
						primary_window_start: "2026-10-10",
						primary_cutoff: at,
						completed_at: at,
						primary_changes: 0,
						secondary_events: 0,
						comparable: 0,
					},
				},
			}),
		),
	);
	render(<CloseDataHealth />, { wrapper: createWrapper() });

	expect(await screen.findByText("复权对账 当前快照未观察到事件 · 0 项可比")).toBeInTheDocument();
});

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

function loadMarketContext() {
	return fetchMarketContext(CURRENT_MARKET_CONTEXT_SCOPE);
}

function createQueryClient(): QueryClient {
	return new QueryClient({
		defaultOptions: {
			queries: { retry: false, refetchOnWindowFocus: false },
		},
	});
}

function createWrapper(queryClient = createQueryClient()) {
	return function Wrapper({ children }: { children: ReactNode }) {
		return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
	};
}

beforeEach(() => {
	server.use(...homeHandlers, ...portfolioHandlers);
});

it("shows legacy margin evidence as unverified at the original cutoff", async () => {
	server.use(
		http.get("*/api/v1/ingestion/close-readiness", () =>
			HttpResponse.json({
				data: {
					trade_date: "2026-11-26",
					checked_at: "2026-11-27T02:00:00Z",
					calendar_status: "open",
					datasets: [],
					deadlines: [],
					mail: [],
					margin: {
						trade_date: "2026-11-26",
						status: "stored_unverified",
						latest_status: "stored_unverified",
					},
				},
			}),
		),
	);
	render(<CloseDataHealth />, { wrapper: createWrapper() });
	expect(await screen.findByText("两融 2026-11-26 · 09:15 待核验 · 旧凭据待核验")).toBeInTheDocument();
});

it.each([
	["late registration", "2026-11-19T16:01:02.003Z", "20261120-000102.003 · 数据截至 2026-11-19 · 01234567"],
	["missing registration time", null, "数据截至 2026-11-19 · 01234567"],
	["same-day correction", null, "数据截至 2026-11-19 · 01234567"],
])("labels the exact available release for %s", async (scenario, publishedAt, label) => {
	const version = "0123456789abcdef".repeat(4);
	const archivedId = "a".repeat(64);
	const corrected = scenario === "same-day correction";
	server.use(
		http.get("/api/v1/ingestion/close-readiness", () =>
			HttpResponse.json({
				data: {
					trade_date: corrected ? "2026-11-19" : "2026-11-20",
					checked_at: "2026-11-20T08:00:00Z",
					calendar_status: "open",
					datasets: [],
					publication: corrected
						? {
								status: "blocked",
								data_version_id: archivedId,
								reason: "VERSION_UNAVAILABLE",
								published_at: "2026-11-19T14:00:00Z",
							}
						: null,
					last_available_release: {
						data_version_id: version,
						through: "2026-11-19",
						published_at: publishedAt,
						verified_at: "2026-11-20T08:00:00Z",
					},
					deadlines: [],
					mail: [],
				},
			}),
		),
	);
	const user = userEvent.setup();
	render(<CloseDataHealth />, { wrapper: createWrapper() });
	await expect(screen.findByText("A 股 · 可用至 2026-11-19")).resolves.toBeVisible();
	await user.click(screen.getByText("查看详情"));
	await user.click(await screen.findByRole("button", { name: label }));
	expect(screen.getByRole("link", { name: "查看回测资格" })).toHaveAttribute("href", "/research/backtests");
	expect(screen.getByText(version)).toBeInTheDocument();
	await user.click(screen.getByRole("button", { name: "复制完整标识" }));
	expect(await navigator.clipboard.readText()).toBe(version);
	if (corrected) {
		expect(screen.getByText("该日运行记录").closest("p")).toHaveTextContent("已登记的规范版本不可用");
		expect(
			screen.getByRole("button", { name: "20261119-220000.000 · 业务日 2026-11-19 · aaaaaaaa" }),
		).toBeInTheDocument();
	}
});

it.each([false, true])("shows independent close scopes when ETF unavailable is %s", async (unavailable) => {
	const day = "2026-11-19";
	const stock = "a".repeat(64);
	const etf = "e".repeat(64);
	const at = "2026-11-20T02:18:20.000Z";
	server.use(
		http.get("/api/v1/ingestion/close-readiness", () =>
			HttpResponse.json({
				data: {
					trade_date: day,
					calendar_status: "open",
					checked_at: at,
					datasets: [],
					publication: {
						status: unavailable ? "blocked" : "published",
						data_version_id: stock,
						etf_data_version_id: etf,
						published_at: at,
						etf_published_at: at,
						factor_status: "not_configured",
						scope_issues: unavailable ? { csi_etf_broad: "VERSION_UNAVAILABLE" } : null,
					},
					last_available_release: { data_version_id: stock, through: day, published_at: at },
					scope_verified_at: unavailable ? { csi_a_share: at } : { csi_a_share: at, csi_etf_broad: at },
					deadlines: [],
					mail: [],
				},
			}),
		),
	);
	const user = userEvent.setup();
	render(<CloseDataHealth />, { wrapper: createWrapper() });
	await expect(screen.findByText(unavailable ? /规范发布 一侧就绪/ : /规范发布 已发布/)).resolves.toBeInTheDocument();
	expect(screen.getByText(`A 股 · 可用至 ${day}`)).toBeVisible();
	expect(screen.getByText(unavailable ? "ETF · 暂无已核验发布" : `ETF · 可用至 ${day}`)).toBeVisible();
	await user.click(screen.getByText("查看详情"));
	expect(screen.getByRole("button", { name: /20261120-101820.000.*aaaaaaaa/ })).toBeInTheDocument();
	expect(screen.getByRole("button", { name: /20261120-101820.000.*eeeeeeee/ })).toBeInTheDocument();
	expect(
		screen.getByText(unavailable ? "ETF 价格与执行 · 已登记的规范版本不可用" : "ETF 价格与执行 · 有核验回执"),
	).toBeInTheDocument();
	expect(screen.getByText(/A 股归档最近核验于/)).toBeInTheDocument();
	if (!unavailable) expect(screen.getByText(/ETF 归档最近核验于/)).toBeInTheDocument();
});

it("shows a recovered scope even when the new proof precedes the recovery receipt", async () => {
	const day = "2026-11-30";
	const stock = "a".repeat(64);
	const etf = "e".repeat(64);
	const at = (minute: string) => `2026-11-30T14:${minute}:00Z`;
	const publication = {
		status: "published",
		checked_at: at("52"),
		data_version_id: stock,
		etf_data_version_id: etf,
		published_at: at("12"),
		etf_published_at: at("13"),
		invalidated_at: at("47"),
		recovered_at: at("52"),
	};
	server.use(
		http.get("/api/v1/ingestion/close-readiness", () =>
			HttpResponse.json({
				data: {
					trade_date: day,
					checked_at: at("53"),
					calendar_status: "open",
					datasets: [],
					mail: [],
					publication,
					scope_verified_at: { csi_a_share: at("14"), csi_etf_broad: at("51") },
					publication_history: [
						{
							...publication,
							checked_at: at("47"),
							status: "blocked",
							scope_issues: { csi_etf_broad: "VERSION_UNAVAILABLE" },
						},
					],
					deadlines: [
						{
							scheduled_at: at("45"),
							checked_at: at("45"),
							missing: [],
							status: "ready_by_deadline",
							scope_status: { csi_a_share: "ready_by_deadline", csi_etf_broad: "ready_by_deadline" },
						},
					],
				},
			}),
		),
	);
	render(<CloseDataHealth />, { wrapper: createWrapper() });
	const scopes = within(await screen.findByRole("list", { name: "分范围可用日期" }));
	expect(scopes.getByText("已恢复 · 价格与执行研究").closest("li")).toHaveTextContent(`ETF · 可用至 ${day}`);
	expect(scopes.getByText("已核验 · 价格与执行研究").closest("li")).toHaveTextContent(`A 股 · 可用至 ${day}`);
	expect(scopes.getByText(/复核恢复于/)).toBeVisible();
});

it("reads the selected day's adjustment evidence independently of publication", async () => {
	const day = "2026-11-17";
	const hash = "923e201fb2a1".padEnd(64, "0");
	const status = "2026-11-17T14:01:00Z";
	server.use(
		http.get("/api/v1/ingestion/close-readiness", ({ request }) => {
			const selected = new URL(request.url).searchParams.get("trade_date");
			return HttpResponse.json({
				data: {
					trade_date: selected ?? "2026-11-19",
					checked_at: status,
					calendar_status: "open",
					publication: { status: "published", factor_status: "not_configured" },
					datasets: [],
					deadlines: [],
					mail: [],
					adjustment_reconciliation:
						selected === day
							? {
									status: "partial",
									primary_changes: 11,
									secondary_events: 10,
									paired: 10,
									comparable: 10,
									within_tolerance: 10,
									conflicts: 0,
									primary_window_start: "2026-10-08",
									primary_cutoff: status,
									fuyao_sha256: hash,
									fuyao_observed_at: status,
									completed_at: status,
									findings: [
										{ ticker: "920892.BJ", reason: "primary_only" },
										{ ticker: "920067.BJ", reason: "first_listing_no_prior_factor" },
										{ ticker: "600001.SH", reason: "future_rule_reason" },
									],
									previous_closes: [{ ticker: "600000.SH", trade_date: "2026-11-16", close: 20 }],
								}
							: undefined,
				},
			});
		}),
	);
	const user = userEvent.setup();
	render(<CloseDataHealth />, { wrapper: createWrapper() });
	expect(await screen.findByText("复权对账 无留存证据")).toBeInTheDocument();
	await user.click(screen.getByText("查看详情"));
	const dateInput = screen.getByLabelText("目标交易日");
	fireEvent.change(dateInput, { target: { value: day } });
	expect(await screen.findByText("复权对账 部分覆盖 · 10 项可比")).toBeInTheDocument();
	expect(screen.getByText(/规范发布 有回执，待核验/)).toBeInTheDocument();
	expect(screen.getByText(/920892.BJ · 仅主源因子变化/)).toBeVisible();
	expect(screen.getByText("920067.BJ · 上市首日，前值不适用（当日辅源留存未见该证券事件）")).toBeVisible();
	expect(screen.getByText("600001.SH · future_rule_reason")).toBeVisible();
	expect(screen.getByText(/主源因子变化 11 · Fuyao 事件 10/)).toBeVisible();
	expect(screen.getByText(/供应商发布时间 未知/)).toBeVisible();
	await user.click(screen.getByText("对账使用的原始前收（1）"));
	expect(screen.getByText("600000.SH · 2026-11-16 · 20")).toBeVisible();
	window.history.replaceState(window.history.state, "", "/");
});

describe("PulseSection", () => {
	it.each([
		["lunch", "午间休市"],
		["call_auction", "集合竞价"],
		["close", "已收盘"],
		[null, "交易阶段不可用"],
	])("distinguishes %s from a live trading session", async (session, label) => {
		server.use(http.get("/api/home/pulse", () => HttpResponse.json({ ...mockHomePulse, session })));
		render(<PulseSection />, { wrapper: createWrapper() });
		await expect(screen.findByText(label)).resolves.toBeInTheDocument();
		expect(document.querySelector('[class*="dot-live-pulse"]')).not.toBeInTheDocument();
	});

	it("渲染脉动薄条", async () => {
		render(<PulseSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("盈亏")).resolves.toBeInTheDocument();
		await expect(screen.findByText("待处理")).resolves.toBeInTheDocument();
		await expect(screen.findByText("运行中")).resolves.toBeInTheDocument();
	});

	it("显示交易阶段", async () => {
		render(<PulseSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("盘中交易")).resolves.toBeInTheDocument();
	});

	it("显示盈亏百分比", async () => {
		render(<PulseSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("+0.34%")).resolves.toBeInTheDocument();
	});

	it("使用原型 24px 首页状态条高度", async () => {
		render(<PulseSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("盈亏")).resolves.toBeInTheDocument();
		const strip = document.querySelector("[data-slot='pulse-strip']");
		expect(strip).toHaveClass("h-[var(--height-status-bar)]");
	});
});

describe("BannerSection", () => {
	it("渲染决策横幅", async () => {
		render(<BannerSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("今日主决策")).resolves.toBeInTheDocument();
	});

	it("主动作进入真实信号与风控路由", async () => {
		render(<BannerSection />, { wrapper: createWrapper() });

		await expect(screen.findByRole("link", { name: "复核信号" })).resolves.toHaveAttribute("href", "/portfolio/review");
		expect(screen.getByRole("link", { name: "查看风控" })).toHaveAttribute("href", "/portfolio/risk");
	});

	it("只显示聚合合同能提供的三个影响指标", async () => {
		render(<BannerSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("杠杆率")).resolves.toBeInTheDocument();
		await expect(screen.findByText("回撤")).resolves.toBeInTheDocument();
		await expect(screen.findByText("风险利用率")).resolves.toBeInTheDocument();
	});

	it("不把 mock sparkline 伪装成 live 证据", async () => {
		render(<BannerSection />, { wrapper: createWrapper() });

		const banner = await screen.findByTestId("decision-banner");
		const svg = banner.querySelector("svg");
		expect(svg).not.toBeInTheDocument();
	});

	it("渲染响应中的判断文案", async () => {
		render(<BannerSection />, { wrapper: createWrapper() });

		await expect(screen.findByText(mockDecisionBanner.suggestion)).resolves.toBeInTheDocument();
	});
});

describe("HomePage", () => {
	it("withdraws an open order handoff if the selected decision loses evidence", async () => {
		vi.stubEnv("VITE_USE_MOCK", "false");
		const user = userEvent.setup();
		const queryClient = createQueryClient();
		render(<HomePage loadMarketContext={loadMarketContext} />, { wrapper: createWrapper(queryClient) });
		await user.click(await within(screen.getByTestId("priority-queue")).findByRole("button", { name: "查看详情" }));
		await user.click(await screen.findByRole("button", { name: "形成订单前检查" }));
		expect(await screen.findByRole("link", { name: "进入信号收件箱复核" })).toBeVisible();

		server.use(http.get("/api/v1/manual/daily-decision/v3", () => HttpResponse.error()));
		await act(async () => {
			await queryClient.invalidateQueries({ queryKey: currentDecisionKey });
		});
		await waitFor(() => expect(screen.queryByRole("dialog", { name: "订单交接确认" })).not.toBeInTheDocument());
	});

	it("live 模式保留同一 Command Center 工作面而不是整页占位", async () => {
		vi.stubEnv("VITE_USE_MOCK", "false");
		render(<HomePage loadMarketContext={loadMarketContext} />, { wrapper: createWrapper() });

		await expect(screen.findByText("今日优先事项")).resolves.toBeInTheDocument();
		await expect(screen.findByText("#510300 BUY 建议待人工复核")).resolves.toBeInTheDocument();
		expect(screen.getByText("Daily Decision V3 要求人工复核后再形成执行意图。")).toBeInTheDocument();
		const risk = screen.getByRole("link", { name: "查看风控" });
		expect(risk).toHaveAttribute(
			"href",
			"/portfolio/risk?strategy_id=seed_etf_industry_rotation&trade_date=2026-07-02&account_id=paper-a",
		);
		await expect(screen.findAllByText("风险偏好")).resolves.toHaveLength(2);
		expect(screen.getByText("今日变化与驱动")).toBeInTheDocument();
		expect(screen.getByText("证据 2 · 快照 7")).toBeInTheDocument();
		expect(screen.getByText("Agent 投影不可用；Daily Decision V3 未提供 Agent findings。")).toBeInTheDocument();
		expect(screen.queryByText("贵州茅台（600519）出现卖出信号")).not.toBeInTheDocument();
		expect(document.querySelector("[data-slot='main']")).toBeInTheDocument();
		expect(document.querySelector("[data-slot='sidebar']")).toBeInTheDocument();
		expect(screen.queryByText("prototype only")).not.toBeInTheDocument();
	});

	it("暴露 Home 主区和次级区审计目标并移除猜测高度", async () => {
		render(<HomePage />, { wrapper: createWrapper() });

		await expect(screen.findByText("今日优先事项")).resolves.toBeInTheDocument();
		const main = document.querySelector("[data-slot='home-main']");
		const primary = document.querySelector("[data-slot='home-primary']");
		const secondary = document.querySelector("[data-slot='home-secondary']");

		expect(main).toBeInTheDocument();
		expect(primary).toBeInTheDocument();
		expect(primary).not.toHaveClass("max-h-[66%]");
		expect(secondary).toBeInTheDocument();
	});

	it("不再用即将推出占位符挤占今日工作面", async () => {
		render(<HomePage />, { wrapper: createWrapper() });

		await expect(screen.findByText("今日优先事项")).resolves.toBeInTheDocument();
		expect(screen.queryByText("自定义工作区 — 即将推出")).not.toBeInTheDocument();
		expect(document.querySelector("[data-slot='home-secondary']")).toBeInTheDocument();
	});

	it("从优先事项打开信号证据并经二次确认交接到 Manual/Paper 复核", async () => {
		const user = userEvent.setup();
		render(<HomePage />, { wrapper: createWrapper() });

		await screen.findByText("贵州茅台（600519）出现卖出信号");
		const detailsButton = screen.getAllByRole("button", { name: "查看详情" })[0];
		if (!detailsButton) throw new Error("expected signal details button");
		await user.click(detailsButton);

		const evidence = await screen.findByRole("dialog", { name: "信号证据" });
		expect(evidence).toHaveTextContent("RSI 背离叠加放量");
		await user.click(within(evidence).getByRole("button", { name: "形成订单前检查" }));

		const handoff = await screen.findByRole("dialog", { name: "订单交接确认" });
		expect(handoff).toHaveTextContent("不会在 Home 自动创建 Paper 订单或成交");
		expect(within(handoff).getByRole("link", { name: "进入信号收件箱复核" })).toHaveAttribute(
			"href",
			"/portfolio/review",
		);
	});

	it("工作台设置只修改真实侧栏偏好", async () => {
		const user = userEvent.setup();
		render(<HomePage />, { wrapper: createWrapper() });

		await user.click(await screen.findByRole("button", { name: "工作台设置" }));
		const settings = await screen.findByRole("dialog", { name: "工作台设置" });
		await user.click(within(settings).getByRole("button", { name: "折叠右侧栏" }));

		expect(useUIPreferences.getState().sidebarCollapsed).toBe(true);
	});

	it("AI 建议 overlay 明确是只读后端证据摘要", async () => {
		const user = userEvent.setup();
		render(<HomePage />, { wrapper: createWrapper() });

		await user.click(await screen.findByRole("button", { name: "决策证据" }));
		const evidence = await screen.findByRole("dialog", { name: "AI 决策证据" });
		expect(evidence).toHaveTextContent("只读证据摘要");
		expect(evidence).toHaveTextContent("未调用模型");
	});
});

describe("PriorityQueueSection", () => {
	it("渲染今日优先事项标题", async () => {
		render(<PriorityQueueSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("今日优先事项")).resolves.toBeInTheDocument();
	});

	it("显示 5 个待处理事项", async () => {
		render(<PriorityQueueSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("贵州茅台（600519）出现卖出信号")).resolves.toBeInTheDocument();
		await expect(screen.findByText("行业集中度超限 — 科技板块 > 35%")).resolves.toBeInTheDocument();
	});

	it("显示跨域关注项副标题", async () => {
		render(<PriorityQueueSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("跨域关注项")).resolves.toBeInTheDocument();
	});
});

describe("MarketPulseSection", () => {
	it("渲染市场脉搏标题", async () => {
		render(<MarketPulseSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("市场脉搏")).resolves.toBeInTheDocument();
	});

	it("显示 4 个市场脉搏指标", async () => {
		render(<MarketPulseSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("沪深300")).resolves.toBeInTheDocument();
		await expect(screen.findByText("波动率")).resolves.toBeInTheDocument();
		await expect(screen.findByText("涨跌比")).resolves.toBeInTheDocument();
		await expect(screen.findByText("北向资金")).resolves.toBeInTheDocument();
	});

	it("显示指标值和变化", async () => {
		render(<MarketPulseSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("3,432")).resolves.toBeInTheDocument();
		await expect(screen.findByText("+0.82%")).resolves.toBeInTheDocument();
	});

	it("为带数据的指标渲染 sparkline 图表", async () => {
		render(<MarketPulseSection />, { wrapper: createWrapper() });

		// 沪深300 有 sparkline 数据
		await expect(screen.findByText("沪深300")).resolves.toBeInTheDocument();
		const sparklines = document.querySelectorAll("[data-slot='sparkline']");
		// 4 个指标中有 3 个有 sparkline 数据
		expect(sparklines.length).toBeGreaterThanOrEqual(3);
	});
});

describe("GlobalAlertsSection", () => {
	it("渲染全局预警标题", async () => {
		render(<GlobalAlertsSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("全局预警")).resolves.toBeInTheDocument();
	});

	it("显示告警内容", async () => {
		render(<GlobalAlertsSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("组合 VaR 突破 95% 分位")).resolves.toBeInTheDocument();
	});
});

describe("DataHealthSection", () => {
	it("渲染数据健康标题", async () => {
		render(<DataHealthSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("数据健康")).resolves.toBeInTheDocument();
	});

	it("显示数据提供者列表", async () => {
		render(<DataHealthSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("行情数据")).resolves.toBeInTheDocument();
		await expect(screen.findByText("期权链")).resolves.toBeInTheDocument();
	});
});

describe("ResearchProgressSection", () => {
	it("渲染研究进展标题", async () => {
		render(<ResearchProgressSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("研究进展")).resolves.toBeInTheDocument();
	});

	it("显示研究动态副标题", async () => {
		render(<ResearchProgressSection />, { wrapper: createWrapper() });

		await expect(screen.findByText("研究动态")).resolves.toBeInTheDocument();
	});
});

describe("HomePage sidebar collapse", () => {
	beforeEach(() => {
		useUIPreferences.setState({ sidebarCollapsed: false });
	});

	it("renders expanded sidebar by default", async () => {
		render(<HomePage />, { wrapper: createWrapper() });

		await expect(screen.findByText("市场脉搏")).resolves.toBeInTheDocument();
	});

	it("renders collapsed sidebar when sidebarCollapsed is true", async () => {
		useUIPreferences.setState({ sidebarCollapsed: true });
		render(<HomePage />, { wrapper: createWrapper() });

		expect(screen.getByLabelText("市场脉搏")).toBeInTheDocument();
		expect(screen.getByLabelText("展开侧边栏")).toBeInTheDocument();
	});

	it("toggles sidebar on click", async () => {
		const user = userEvent.setup();
		render(<HomePage />, { wrapper: createWrapper() });

		await screen.findByText("今日优先事项");
		await user.click(screen.getByLabelText("折叠侧边栏"));
		expect(useUIPreferences.getState().sidebarCollapsed).toBe(true);
	});
});
