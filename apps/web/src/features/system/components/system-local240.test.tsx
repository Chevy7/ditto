import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import type { SystemDataHealth } from "../api/system";
import { formatDatasetKeyZh, formatReadinessDetail, statusBadgeVariant, statusLabelZh } from "../lib/system-format";
import { waveEvidence } from "../model/wave-evidence";
import { SystemSettingsPage } from "./settings-page";
import { SystemOverviewLeft } from "./system-overview-left";

vi.mock("@tanstack/react-router", () => ({
	useNavigate: () => vi.fn(),
}));

const baseHealth: SystemDataHealth = {
	overall_status: "degraded",
	current_clock: {
		as_of_date: "2026-12-31",
		phase: "POST_CLOSE",
	},
	lake_initialized: true,
	service_alive: true,
	sqlite_size_bytes: 1024,
	sqlite_budget_bytes: 10240,
	sqlite_within_budget: true,
	blocking_unresolved_count: 0,
	returned_sample_count: 0,
	sample_limit: 100,
	total_unresolved_count: 0,
	datasets: [],
	anomalies: [],
	drift_logs: [],
	use_readiness: [
		{
			use_key: "factor_research",
			label: "因子研究",
			status: "lagging",
			latest_available_date: "2026-12-17",
			target_date: "2026-12-31",
			lagging_datasets: ["eq_fin_indicator"],
		},
	],
	waves: [
		{
			wave: "wave4",
			label: "盘前波 (08:45)",
			cron: "45 8 * * 1-5",
			schedule_time_shanghai: "08:45",
			latest_status: "pending",
			ready_datasets: 0,
			total_datasets: 10,
			target_date_executed: false,
			expected_business_date: "2026-12-31",
			cutoff_status: "overdue",
			lagging_datasets: ["etf_nav_daily", "eq_bar_daily", "corp_share_unlock_events"],
		},
	],
	upstream_sources: [
		{
			provider: "fred",
			role: "secondary",
			active: true,
			status: "unconfigured",
			detail: "缺少 API Key",
		},
	],
	scheduler: {
		running: true,
		alive: true,
		heartbeat_at: "2026-12-31T20:16:00+08:00",
		timezone: "Asia/Shanghai",
		active_wave: null,
	},
};

function wrapper() {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

describe("local-240 System V03 / D03", () => {
	it("formats lagging readiness concisely and separates wave4 execution status from lagging datasets", () => {
		expect(statusLabelZh("lagging")).toBe("滞后");
		expect(statusBadgeVariant("lagging")).toBe("warning");
		const detail = formatReadinessDetail(baseHealth.current_clock, baseHealth.use_readiness![0]!);
		expect(detail).toContain("可用至 12-17 · 12-31 样本未齐");
		expect(detail).toContain("A股财务指标 (eq_fin_indicator)");
		expect(formatDatasetKeyZh("macro_us_indicator_vintages")).toBe("海外宏观与美债 (macro_us_indicator_vintages)");
		expect(formatDatasetKeyZh("custom_unknown_table")).toBe("custom_unknown_table");

		const ev = waveEvidence(baseHealth, baseHealth.waves[0]!);
		expect(ev.executionStatus).toBe("目标日尚未执行");
		expect(ev.summary).toContain("0/10 表就绪");
		expect(ev.failures).toContain("etf_nav_daily");
	});

	it("renders 1:1 ResizeObserver SVG clock axis with fontSize >= 12 and unexecuted wave4 badge", () => {
		render(
			<SystemOverviewLeft
				health={baseHealth}
				selectedWaveKey="wave4"
				triggeringWave={null}
				waveBlocked={() => false}
				onSelectWave={vi.fn()}
				onTriggerWave={vi.fn()}
				onRecoveryAction={vi.fn()}
				isRecoveryPending={() => false}
			/>,
		);
		const axis = screen.getByTestId("system-proportional-clock-axis");
		const svg = axis.querySelector("svg");
		expect(svg).toBeTruthy();
		expect(svg?.getAttribute("viewBox")).toMatch(/^0 0 \d+ 56$/);
		const texts = axis.querySelectorAll("svg text");
		expect(texts.length).toBeGreaterThanOrEqual(8);
		for (const t of texts) {
			expect(Number(t.getAttribute("font-size"))).toBeGreaterThanOrEqual(12);
		}
		expect(screen.getByTestId("system-wave-unexecuted-wave4")).toHaveTextContent("目标日未执行");
		expect(screen.getByTestId("system-wave-lagging-wave4")).toHaveTextContent("etf_nav_daily");
	});

	it("never renders green active badge alongside unconfigured FRED and scopes impact to macro_us_indicator_vintages", async () => {
		server.use(
			http.get("*/api/v1/system/data-health", () => HttpResponse.json({ data: baseHealth })),
			http.get("*/api/v1/system/alerts/preferences", () =>
				HttpResponse.json({
					data: {
						channels: {
							macos_available: false,
							email_configured: false,
						},
						rules: [],
					},
				}),
			),
		);
		render(<SystemSettingsPage />, { wrapper: wrapper() });
		const fredRow = await screen.findByTestId("settings-source-fred");
		expect(fredRow).toHaveTextContent("未配置");
		expect(fredRow).not.toHaveTextContent("活跃");
		expect(fredRow).toHaveTextContent("macro_us_indicator_vintages");
		expect(screen.getByTestId("settings-use-readiness-summary")).toHaveTextContent("可用至 12-17 · 12-31 样本未齐");
	});
});
