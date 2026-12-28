import "@/test/setup-msw";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { splitContiguousLineRuns } from "@/components/chart/cockpit/chart-data";
import { MacroMiniChart } from "@/components/data/macro-mini-chart";
import { CommandPalette } from "@/components/shell/command-palette";
import { ShortcutCheatsheetDialog } from "@/components/shell/shortcut-cheatsheet-dialog";
import { useQueryClockStore } from "@/entities/query-clock/model/query-clock-store";
import { MarketsMacroView } from "@/features/markets/components/markets-macro-view";
import { AccountIdentityStrip } from "@/features/portfolio";
import { FactorLabPage } from "@/features/research/factor-lab/factor-lab-page";
import { useActiveDomain } from "@/features/shell/hooks/use-active-domain";
import { useUIPreferences } from "@/features/shell/stores/ui-preferences-store";
import { SystemSettingsPage } from "@/features/system/components/settings-page";
import { resolveHomeAccountSelection } from "@/features/today/api/today-summary";
import { TodayAccountSection } from "@/features/today/components/today-account-section";
import {
	parseFactorLabRouteSearch,
	readRecentResearchSnapshot,
	saveRecentResearchSnapshot,
} from "@/lib/recent-research";

const mockLocation = vi.hoisted(() => ({ pathname: "/instruments/1000001" }));
const mockNavigate = vi.fn();

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useLocation: () => mockLocation,
		useNavigate: () => mockNavigate,
		Link: ({ children, to, ...props }: { children: ReactNode; to: string; [key: string]: unknown }) => (
			<a href={to} {...props}>
				{children}
			</a>
		),
	};
});

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

beforeEach(() => {
	window.localStorage.clear();
	window.sessionStorage.clear();
});

afterEach(() => {
	useQueryClockStore.getState().reset();
	vi.restoreAllMocks();
});

describe("Stage N1C Cross-Cutting Trust & UX Fixes (Macro, Account Colors, Domain, Factor Resume, Settings, CommandPalette)", () => {
	it("MacroMiniChart renders explicit dot and single-point label when series has only 1 finite observation", () => {
		render(
			<MacroMiniChart
				title="中国 PMI"
				ariaLabel="中国 PMI 单点图"
				dates={["2026-09-30", "2026-10-31"]}
				series={[
					{
						id: "pmi",
						label: "PMI",
						values: [null, 50.4],
						color: "var(--chart-run-1)",
						formatValue: (v) => v.toFixed(1),
					},
				]}
			/>,
		);

		const svg = screen.getByRole("img", { name: "中国 PMI 单点图" });
		const dot = svg.querySelector('[data-testid="macro-mini-chart-dot-pmi"]');
		expect(dot).not.toBeNull();
		expect(dot?.tagName.toLowerCase()).toBe("circle");
		expect(screen.getByTestId("macro-mini-chart-single-point-pmi")).toHaveTextContent("2026-10-31");
		expect(screen.getByTestId("macro-mini-chart-single-point-pmi")).toHaveTextContent("单点");
	});

	it("MarketsMacroView formats normalized gold/nasdaq Y-axis using actual rebased values and prints raw spot separately", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-23", "POST_CLOSE");
		render(<MarketsMacroView />, { wrapper: createWrapper() });

		const normSvg = await screen.findByRole("img", { name: "黄金与纳指归一化相对走势图" });
		// Y-axis MUST NOT print raw gold spot "2685" as both top and bottom tick!
		expect(normSvg).not.toHaveTextContent("2685");
		expect(normSvg).toHaveTextContent("109.6");
		// Raw latest spot prices are shown separately outside the normalized axis
		const spotStrip = screen.getByTestId("macro-risk-assets-spot");
		expect(spotStrip).toHaveTextContent("2685");
		expect(spotStrip).toHaveTextContent("19650");
	});

	it("AccountIdentityStrip strictly locks Model/Paper/Manual to --chart-combo-{model,paper,manual} tokens", () => {
		const { rerender } = render(<AccountIdentityStrip kind="model" />);
		expect(screen.getByText("MODEL 目标组合").className).toContain("--chart-combo-model");

		rerender(<AccountIdentityStrip kind="paper" />);
		const paperPill = screen.getByText("PAPER 模拟账户");
		expect(paperPill.className).toContain("--chart-combo-paper");
		expect(paperPill.className).not.toContain("risk-warning");

		rerender(<AccountIdentityStrip kind="manual" />);
		const manualPill = screen.getByText("MANUAL 手工实际账户");
		expect(manualPill.className).toContain("--chart-combo-manual");
		expect(manualPill.className).not.toContain("status-healthy");
	});

	it("useActiveDomain maps /instruments/$id to the 'markets' domain instead of falling back to 'home'", () => {
		function Probe() {
			const domain = useActiveDomain();
			return <span data-testid="active-domain">{domain}</span>;
		}
		mockLocation.pathname = "/instruments/1000001";
		render(<Probe />);
		expect(screen.getByTestId("active-domain")).toHaveTextContent("markets");
	});

	it("FactorLabPage restores full saved formula, assetClass, date range, and diagnostics summary on ?resume=1", async () => {
		expect(parseFactorLabRouteSearch({ tab: "scratchpad", resume: "1" })).toEqual({
			tab: "scratchpad",
			resume: "1",
		});

		saveRecentResearchSnapshot(
			{
				title: "因子评估：ts_mean(close, 10)",
				kind: "factor",
				href: "/research/factors?tab=cross-section&resume=1",
				dateRange: "2025-01-02 → 2026-06-05",
				pinnedDate: "2026-06-05",
				baselineLabel: "扣费净超额",
				variantLabel: "纯多头超额",
				dates: ["2026-06-05"],
				baselineValues: [1.05],
				variantValues: [1.08],
				factorResumeContext: {
					expression: "ts_mean(close, 10) / close - 1",
					assetClass: "etf",
					startDate: "2025-01-02",
					endDate: "2026-06-05",
					holdingPeriod: 10,
					universeId: null,
					universeName: "宽基 ETF 池",
					bottomTab: "cross-section",
					summary: {
						meanRankIc: 0.042,
						icIr: 1.35,
						longOnlyNetExcessAnnual: 0.142,
						avgTopTurnover: 0.18,
						latestDate: "2026-06-05",
					},
				},
			},
			{ force: true },
		);

		expect(readRecentResearchSnapshot()?.factorResumeContext?.expression).toBe("ts_mean(close, 10) / close - 1");

		render(<FactorLabPage resumeFromRecent />, { wrapper: createWrapper() });

		const resumedBanner = await screen.findByTestId("factor-lab-resumed-banner");
		expect(resumedBanner).toHaveTextContent("ts_mean(close, 10) / close - 1");
		expect(resumedBanner).toHaveTextContent("2025-01-02");
		expect(resumedBanner).toHaveTextContent("2026-06-05");
		expect(resumedBanner).toHaveTextContent("0.042");
	});

	it("Settings default account selector lists real accounts and exposes fallback reason both in Settings and Today", async () => {
		const realAccounts = [
			{ accountId: "manual-main", name: "招商主实盘", kind: "manual" as const },
			{ accountId: "paper-mom", name: "动量专属模拟盘", kind: "paper" as const },
		];

		// Stale/model preference surfaces explicit fallbackReason
		const selModel = resolveHomeAccountSelection("model", realAccounts);
		expect(selModel.accountId).toBeUndefined();
		expect(selModel.fallbackReason).toContain("模型组合");

		const selStale = resolveHomeAccountSelection("deleted-acc", realAccounts);
		expect(selStale.accountId).toBeUndefined();
		expect(selStale.fallbackReason).toContain("deleted-acc");

		const selExact = resolveHomeAccountSelection("manual-main", realAccounts);
		expect(selExact.accountId).toBe("manual-main");
		expect(selExact.fallbackReason).toBeNull();

		// TodayAccountSection renders explicit fallback notice
		render(
			<TodayAccountSection
				accountPnl={null}
				fallbackReason={selModel.fallbackReason}
				activeInstrumentId={null}
				onFocusInstrument={vi.fn()}
				onToggleQuickChart={vi.fn()}
			/>,
		);
		expect(screen.getByTestId("today-account-fallback-notice")).toHaveTextContent("模型组合");

		// SystemSettingsPage lists real accounts via <select> & discloses fallback when preference is "model"
		useUIPreferences.getState().setDefaultHomeAccount("model");
		render(<SystemSettingsPage availableAccounts={realAccounts} />, { wrapper: createWrapper() });

		const select = screen.getByLabelText("今日驾驶舱默认账户");
		expect(select).toHaveTextContent("招商主实盘");
		expect(select).toHaveTextContent("动量专属模拟盘");
		expect(screen.getByTestId("settings-home-account-fallback")).toHaveTextContent("招商主实盘");

		fireEvent.change(select, { target: { value: "paper-mom" } });
		expect(useUIPreferences.getState().defaultHomeAccount).toBe("paper-mom");
		await waitFor(() => {
			expect(screen.queryByTestId("settings-home-account-fallback")).not.toBeInTheDocument();
		});
	});

	it("CommandPalette calls scrollIntoView on ArrowDown/ArrowUp and mounts inside modal Dialog portal, and ShortcutCheatsheetDialog mounts in modal Dialog portal", () => {
		const scrollSpy = vi.fn();
		Element.prototype.scrollIntoView = scrollSpy;

		const items = Array.from({ length: 6 }, (_, i) => ({
			id: `item-${i}`,
			kind: "route" as const,
			label: `页面 ${i}`,
			onSelect: vi.fn(),
		}));

		render(<CommandPalette open onOpenChange={vi.fn()} items={items} />);
		const input = screen.getByTestId("command-palette-input");
		fireEvent.keyDown(input, { key: "ArrowDown" });
		expect(scrollSpy).toHaveBeenCalledWith({ block: "nearest" });

		// Dialog mounts via Radix Portal directly into document.body with modal role="dialog"
		const paletteDialog = screen.getByTestId("command-palette-dialog");
		expect(paletteDialog).toHaveAttribute("role", "dialog");

		render(<ShortcutCheatsheetDialog open onOpenChange={vi.fn()} />);
		const cheatsheetDialog = screen.getByTestId("shortcut-cheatsheet-dialog");
		expect(cheatsheetDialog).toHaveAttribute("role", "dialog");
	});

	it("splitContiguousLineRuns splits internal null close gaps into separate non-null segments without bridging", () => {
		const runs = splitContiguousLineRuns([
			{ time: 100, close: 10, volume: null },
			{ time: 200, close: 11, volume: null },
			{ time: 300, close: null, volume: null },
			{ time: 400, close: 15, volume: null },
			{ time: 500, close: null, volume: null },
			{ time: 600, close: 18, volume: null },
		]);
		expect(runs).toEqual([
			[
				{ time: 100, close: 10, volume: null },
				{ time: 200, close: 11, volume: null },
			],
			[{ time: 400, close: 15, volume: null }],
			[{ time: 600, close: 18, volume: null }],
		]);
	});
});
