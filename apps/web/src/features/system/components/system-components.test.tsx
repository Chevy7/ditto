import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { useUIPreferences } from "@/features/shell";
import { systemHandlers } from "@/mocks/handlers/system";
import { server } from "@/mocks/server";
import { SystemSettingsPage } from "./settings-page";
import { SystemPage } from "./system-page";

function createWrapper() {
	const queryClient = new QueryClient({
		defaultOptions: {
			queries: { retry: false, refetchOnWindowFocus: false },
			mutations: { retry: false },
		},
	});
	return function Wrapper({ children }: { children: ReactNode }) {
		return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
	};
}

beforeEach(() => {
	window.localStorage.clear();
	document.documentElement.removeAttribute("data-theme");
	document.documentElement.removeAttribute("data-density");
	document.documentElement.removeAttribute("data-market-region");
	server.use(...systemHandlers);
});

describe("SystemPage v2", () => {
	it("renders all 5 operational layers: affected-uses banner, 4-wave timeline, watermark matrix, dq_anomalies, and drift log", async () => {
		render(<SystemPage />, { wrapper: createWrapper() });

		expect(await screen.findByTestId("system-affected-banner")).toHaveTextContent("ETF 盘后净值与情绪待 Wave 2/3 同步");
		expect(screen.getByTestId("system-affected-banner")).toHaveTextContent("service:alive");
		expect(screen.getByTestId("system-use-readiness")).toHaveTextContent("看盘");
		expect(screen.getByTestId("system-use-readiness")).toHaveTextContent("因子研究");
		expect(screen.getByTestId("system-use-next_day_signals")).toHaveTextContent("degraded");
		expect(screen.getByTestId("system-waves-timeline")).toHaveTextContent("Wave 1 · 盘后行情");
		expect(screen.getByTestId("system-wave-wave4")).toHaveTextContent("08:45");
		expect(screen.getByTestId("system-scheduler-card")).toHaveTextContent("Asia/Shanghai");
		expect(screen.getByTestId("system-backup-card")).toHaveTextContent("trading");
		expect(screen.getByTestId("system-databases-card")).toHaveTextContent("trading.sqlite (v1)");
		expect(screen.getByTestId("system-watermarks-table")).toHaveTextContent("equity_daily");
		expect(screen.getByTestId("system-anomalies-table")).toHaveTextContent("ADJ_SUSPECT_JUMP");
		expect(screen.getByTestId("system-drift-panel")).toHaveTextContent("macro_fred_alfred");
	});

	it("triggers a manual wave run from the 4-wave timeline and displays its receipt", async () => {
		render(<SystemPage />, { wrapper: createWrapper() });
		await screen.findByTestId("system-waves-timeline");

		fireEvent.click(screen.getByTestId("system-trigger-wave-wave3"));
		await waitFor(() => {
			expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("手动触发波次回执 · wave3");
		});
		expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("热备 completed");
	});

	it("executes real backend refetch, doctor, backup-sqlite, and fallback-source actions and displays receipts", async () => {
		render(<SystemPage />, { wrapper: createWrapper() });
		await screen.findByTestId("system-watermarks-table");

		fireEvent.change(screen.getByTestId("system-refetch-date"), { target: { value: "2026-10-15" } });
		fireEvent.click(screen.getByTestId("system-refetch-equity_daily"));
		await waitFor(() => {
			expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("定点重拉回执 · equity_daily");
		});

		fireEvent.click(screen.getByTestId("system-action-doctor"));
		await waitFor(() => {
			expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("ditto data doctor 体检回执");
		});

		fireEvent.click(screen.getByTestId("system-action-backup"));
		await waitFor(() => {
			expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("SQLite 热备完成");
		});
		// SHA-256 digest uses IdentityText (expandable full identity + copy button instead of manual slice).
		const shaToggle = screen.getByRole("button", { expanded: false });
		fireEvent.click(shaToggle);
		expect(screen.getByRole("button", { name: /复制/ })).toBeInTheDocument();

		// fuyao emergency fallback requires explicit confirmation before firing.
		fireEvent.click(screen.getByTestId("system-action-fallback"));
		expect(screen.getByTestId("system-fallback-confirm")).toBeInTheDocument();
		fireEvent.click(screen.getByTestId("system-fallback-confirm-cancel"));
		expect(screen.queryByTestId("system-fallback-confirm")).not.toBeInTheDocument();

		fireEvent.click(screen.getByTestId("system-action-fallback"));
		fireEvent.click(screen.getByTestId("system-fallback-confirm-submit"));
		await waitFor(() => {
			expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("fuyao 应急切源回执");
		});
	});

	it("disables fallback button on error/loading and locks sibling refetch buttons while a refetch is pending", async () => {
		const pending: { resolve?: (res: Response) => void } = {};
		server.use(
			http.post(
				"/api/v1/system/actions/refetch",
				() =>
					new Promise<Response>((resolve) => {
						pending.resolve = resolve;
					}),
			),
		);
		render(<SystemPage />, { wrapper: createWrapper() });
		await screen.findByTestId("system-watermarks-table");

		fireEvent.click(screen.getByTestId("system-refetch-equity_daily"));
		await waitFor(() => {
			expect(screen.getByTestId("system-refetch-equity_daily")).toBeDisabled();
			expect(screen.getByTestId("system-refetch-etf_daily")).toBeDisabled();
			expect(pending.resolve).toBeDefined();
		});

		pending.resolve?.(
			HttpResponse.json({
				data: {
					ok: true,
					dataset_key: "equity_daily",
					status: "completed",
					rows_fetched: 100,
					rows_written: 100,
					generation_id: 9,
					duration_ms: 120,
				},
			}),
		);
		await waitFor(() => {
			expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("定点重拉回执 · equity_daily");
		});
	});

	it("renders uninitialized lake state distinctly from service liveness with clickable recovery actions", async () => {
		const triggeredWaves: string[] = [];
		const refetchedDatasets: string[] = [];
		server.use(
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json({
					data: {
						overall_status: "degraded",
						service_alive: true,
						lake_initialized: false,
						latest_available_date: null,
						recommended_action: "bootstrap_lake",
						use_readiness: [
							{
								use_key: "market_watch",
								label: "看盘",
								status: "not_initialized",
								latest_available_date: null,
								required_datasets: ["equity_daily"],
								missing_datasets: ["equity_daily"],
								degraded_datasets: [],
								recovery_action: "bootstrap_lake",
							},
							{
								use_key: "selection",
								label: "选股",
								status: "blocked",
								latest_available_date: null,
								required_datasets: ["equity_daily"],
								missing_datasets: ["equity_daily"],
								degraded_datasets: [],
								recovery_action: "refetch:equity_daily",
							},
						],
						affected_uses: ["market_watch", "selection", "trading_calendar_unseeded"],
						current_clock: { as_of_date: "2026-10-16", phase: "POST_CLOSE" },
						waves: [],
						datasets: [
							{
								dataset_key: "equity_daily",
								family: "equity_daily",
								wave: "wave1",
								latest_business_date: null,
								row_count: 0,
								lake_generation_id: 0,
								status: "pending",
								source: "tushare",
								degraded_reason: null,
								optional_skip: false,
								updated_at: null,
							},
						],
						anomalies: [],
						drift_logs: [],
						sqlite_size_bytes: 1_048_576,
						sqlite_budget_bytes: 52_428_800,
						sqlite_within_budget: true,
						upstream_sources: [],
					},
				}),
			),
			http.post("/api/v1/system/actions/trigger-wave", async ({ request }) => {
				const body = (await request.json()) as { wave: string };
				triggeredWaves.push(body.wave);
				return HttpResponse.json({
					data: {
						ok: true,
						wave: body.wave,
						target_date: "2026-10-16",
						status: "success",
						failed_datasets: [],
						skipped_datasets: [],
						triggered_downstream_signal: false,
						backup_created: false,
						duration_ms: 85,
					},
				});
			}),
			http.post("/api/v1/system/actions/refetch", async ({ request }) => {
				const body = (await request.json()) as { dataset_key: string };
				refetchedDatasets.push(body.dataset_key);
				return HttpResponse.json({
					data: {
						ok: true,
						dataset_key: body.dataset_key,
						status: "completed",
						rows_fetched: 100,
						rows_written: 100,
						generation_id: 1,
						duration_ms: 90,
					},
				});
			}),
		);
		render(<SystemPage />, { wrapper: createWrapper() });
		expect(await screen.findByTestId("system-affected-banner")).toHaveTextContent("数据湖尚未完成初始化");
		expect(screen.getByTestId("system-affected-banner")).toHaveTextContent("service:alive");
		expect(screen.getByTestId("system-recommended-action")).toHaveTextContent("ditto data bootstrap");
		expect(screen.getByTestId("system-use-market_watch")).toHaveTextContent("not_initialized");

		fireEvent.click(screen.getByTestId("system-recommended-action-btn"));
		await waitFor(() => {
			expect(triggeredWaves).toEqual(["wave1"]);
		});

		fireEvent.click(screen.getByTestId("system-use-recover-selection"));
		await waitFor(() => {
			expect(refetchedDatasets).toEqual(["equity_daily"]);
		});
	});

	it("opens fallback confirmation for restore_primary_source and handles trigger_wave and readonly recovery actions", async () => {
		const triggeredWaves: string[] = [];
		server.use(
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json({
					data: {
						overall_status: "degraded",
						service_alive: true,
						lake_initialized: true,
						latest_available_date: "2026-10-16",
						recommended_action: "restore_primary_source",
						use_readiness: [
							{
								use_key: "market_watch",
								label: "看盘",
								status: "degraded",
								latest_available_date: "2026-10-16",
								required_datasets: ["equity_daily"],
								missing_datasets: [],
								degraded_datasets: ["equity_daily"],
								recovery_action: "restore_primary_source",
							},
							{
								use_key: "factor_research",
								label: "因子研究",
								status: "not_initialized",
								latest_available_date: null,
								required_datasets: ["equity_financial_ttm"],
								missing_datasets: ["equity_financial_ttm"],
								degraded_datasets: [],
								recovery_action: "trigger_wave:wave2",
							},
							{
								use_key: "review",
								label: "复盘",
								status: "degraded",
								latest_available_date: "2026-10-16",
								required_datasets: ["index_valuation"],
								missing_datasets: [],
								degraded_datasets: ["index_valuation"],
								recovery_action: "manual_vendor_check",
							},
						],
						affected_uses: ["emergency_fallback_active", "market_watch"],
						current_clock: { as_of_date: "2026-10-16", phase: "POST_CLOSE" },
						waves: [],
						datasets: [],
						anomalies: [],
						drift_logs: [],
						sqlite_size_bytes: 1_048_576,
						sqlite_budget_bytes: 52_428_800,
						sqlite_within_budget: true,
						upstream_sources: [
							{
								provider: "fuyao_fallback",
								status: "active",
								active: true,
								detail: "emergency fallback enabled",
							},
						],
					},
				}),
			),
			http.post("/api/v1/system/actions/trigger-wave", async ({ request }) => {
				const body = (await request.json()) as { wave: string };
				triggeredWaves.push(body.wave);
				return HttpResponse.json({
					data: {
						ok: true,
						wave: body.wave,
						target_date: "2026-10-16",
						status: "success",
						failed_datasets: [],
						skipped_datasets: [],
						triggered_downstream_signal: false,
						backup_created: false,
						duration_ms: 45,
					},
				});
			}),
		);
		render(<SystemPage />, { wrapper: createWrapper() });
		const restoreBtn = await screen.findByTestId("system-recommended-action-btn");
		expect(restoreBtn).toHaveTextContent("一键切回主源 Tushare");
		fireEvent.click(restoreBtn);
		expect(screen.getByTestId("system-fallback-confirm")).toBeInTheDocument();

		fireEvent.click(screen.getByTestId("system-use-recover-factor_research"));
		await waitFor(() => {
			expect(triggeredWaves).toEqual(["wave2"]);
		});
		expect(screen.getByTestId("system-use-review")).toHaveTextContent("修复：manual_vendor_check");
	});

	it("renders fail-closed error state when data-health API fails and keeps fallback disabled", async () => {
		server.use(
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json({ detail: "health store offline" }, { status: 503 }),
			),
		);
		render(<SystemPage />, { wrapper: createWrapper() });
		expect(await screen.findByRole("alert")).toHaveTextContent("无法加载数据健康状态");
		expect(screen.getByTestId("system-action-fallback")).toBeDisabled();
	});
});

describe("SystemSettingsPage v15", () => {
	it("updates V15 Mist/Carbon theme, CN/Intl market colors, 35/42/50px density, home account, and live collapsible Token & De-colorized Corner Inspector", async () => {
		useUIPreferences.setState({ theme: "mist", density: "standard", marketRegion: "cn", defaultHomeAccount: "model" });
		render(
			<SystemSettingsPage
				availableAccounts={[
					{ accountId: "manual-main", name: "手工主账户", kind: "manual" },
					{ accountId: "paper-01", name: "趋势模拟盘", kind: "paper" },
				]}
			/>,
			{ wrapper: createWrapper() },
		);

		await waitFor(() => {
			expect(screen.getByTestId("settings-upstream-sources")).toHaveTextContent("tushare");
		});
		expect(screen.getByTestId("settings-upstream-sources")).toHaveTextContent("fuyao");
		expect(screen.getByTestId("settings-tradingview-link")).toHaveAttribute("href", "https://www.tradingview.com/");
		expect(screen.queryByText("暂不可用")).not.toBeInTheDocument();

		fireEvent.click(screen.getByTestId("settings-theme-carbon"));
		expect(document.documentElement).toHaveAttribute("data-theme", "carbon");

		fireEvent.click(screen.getByTestId("settings-region-intl"));
		expect(document.documentElement).toHaveAttribute("data-market-region", "intl");

		fireEvent.click(screen.getByTestId("settings-density-compact"));
		expect(document.documentElement).toHaveAttribute("data-density", "compact");
		expect(screen.getByTestId("settings-density-compact")).toHaveTextContent("紧凑 (35px)");
		expect(screen.getByTestId("settings-density-standard")).toHaveTextContent("标准 (42px)");
		expect(screen.getByTestId("settings-density-relaxed")).toHaveTextContent("宽松 (50px)");

		expect(screen.getByTestId("settings-home-account-fallback")).toHaveTextContent("手工主账户");
		const accountSelect = screen.getByTestId("settings-home-account-select");
		fireEvent.change(accountSelect, { target: { value: "paper-01" } });
		expect(accountSelect).toHaveValue("paper-01");
		expect(screen.queryByTestId("settings-home-account-fallback")).not.toBeInTheDocument();

		// Collapsible live Token & De-colorized Corner Inspector
		const inspectorToggle = screen.getByTestId("settings-token-inspector-toggle");
		expect(inspectorToggle).toHaveAttribute("aria-expanded", "false");
		fireEvent.click(inspectorToggle);
		expect(inspectorToggle).toHaveAttribute("aria-expanded", "true");

		const canvas = screen.getByTestId("token-inspector-canvas");
		expect(canvas).toHaveTextContent("行情热图");
		expect(canvas).toHaveTextContent("统计发散");
		expect(canvas).toHaveTextContent("纳斯达克 100 ETF");
		expect(canvas.className).not.toContain("grayscale");

		const grayToggle = screen.getByTestId("token-inspector-grayscale-toggle");
		fireEvent.click(grayToggle);
		expect(grayToggle).toHaveAttribute("aria-pressed", "true");
		expect(canvas.className).toContain("grayscale");
	});
});
