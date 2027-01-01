import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { BrinsonAttributionChart } from "./brinson-attribution-chart";
import { ExecutionAlphaWaterfall, formatVetoCounterfactualRuleZh } from "./execution-alpha-waterfall";
import { InstrumentAutocomplete } from "./instrument-autocomplete";
import { MonthlyPnlCalendarHeatmap } from "./monthly-pnl-calendar-heatmap";
import { computeLocalPreTrade1R, PreTrade1RCalculator } from "./pre-trade-1r-calculator";
import { MaeMfeScatterPlot } from "./vis-primitives/mae-mfe-scatter";

describe("Phase 3 semantic data components (B1)", () => {
	it("renders ExecutionAlphaWaterfall, supports click & keyboard cross-filtering, and reports reconciliation", () => {
		const onSelectLeg = vi.fn();
		const legs = [
			{
				legId: "friction" as const,
				label: "执行摩擦",
				deltaReturn: -0.004,
				linkedTradeIds: ["t1"],
				linkedVetoIds: [],
				detailNote: "滑点与冲击成本",
			},
			{
				legId: "timing" as const,
				label: "择时价差",
				deltaReturn: 0.008,
				linkedTradeIds: ["t2"],
				linkedVetoIds: [],
				detailNote: "ICT FVG 回踩低吸",
			},
			{
				legId: "veto" as const,
				label: "否决 Alpha",
				deltaReturn: 0.005,
				linkedTradeIds: [],
				linkedVetoIds: ["v1"],
				detailNote: "避开威科夫 UTAD",
			},
			{
				legId: "override_exit" as const,
				label: "覆盖与离场",
				deltaReturn: -0.001,
				linkedTradeIds: ["t3"],
				linkedVetoIds: [],
				detailNote: "提前半仓止盈",
			},
		];

		const { rerender } = render(
			<ExecutionAlphaWaterfall
				modelReturn={0.05}
				paperReturn={0.046}
				manualReturn={0.058}
				legs={legs}
				identityError={0}
				selectedLegId={null}
				onSelectLeg={onSelectLeg}
			/>,
		);

		expect(screen.getByTestId("execution-alpha-waterfall-reconcile")).toHaveTextContent("对平");
		const timingBar = screen.getByTestId("execution-alpha-waterfall-bar-timing");
		fireEvent.mouseEnter(timingBar);
		expect(screen.getByText(/ICT FVG 回踩低吸/)).toBeInTheDocument();
		fireEvent.click(timingBar);
		expect(onSelectLeg).toHaveBeenCalledWith("timing");

		fireEvent.keyDown(timingBar, { key: "Enter" });
		expect(onSelectLeg).toHaveBeenCalledTimes(2);

		rerender(
			<ExecutionAlphaWaterfall
				modelReturn={0.05}
				paperReturn={0.046}
				manualReturn={0.058}
				legs={legs}
				identityError={0.002}
				selectedLegId="timing"
				onSelectLeg={onSelectLeg}
			/>,
		);
		expect(screen.getByTestId("execution-alpha-waterfall-reconcile")).toHaveTextContent("误差");
		fireEvent.click(screen.getByRole("button", { name: "清除筛选" }));
		expect(onSelectLeg).toHaveBeenCalledWith(null);
	});

	it("clears resting pill hover on ArrowRight, steps from clicked pill, and localizes veto counterfactual rule", () => {
		const onSelectLeg = vi.fn();
		const onSelectStep = vi.fn();
		const legs = [
			{
				legId: "friction" as const,
				label: "执行摩擦",
				deltaReturn: -0.004,
				linkedTradeIds: [],
				linkedVetoIds: [],
				detailNote: "缺少逐笔映射",
			},
			{
				legId: "timing" as const,
				label: "择时价差",
				deltaReturn: 0.002,
				linkedTradeIds: ["t2"],
				linkedVetoIds: [],
				detailNote: "入场价偏离",
			},
		];
		render(
			<ExecutionAlphaWaterfall
				modelReturn={0.05}
				paperReturn={0.046}
				manualReturn={0.048}
				legs={legs}
				identityError={0}
				selectedLegId={null}
				onSelectLeg={onSelectLeg}
				onSelectStep={onSelectStep}
				vetoCounterfactualRule="T+5 trading_days close (clamped to end_date); paper_parity_costs(slippage_bps=2, commission=0.0003, stamp_duty=0.0005, transfer_fee=1e-05, etf_tax_exempt=true)"
			/>,
		);

		expect(
			formatVetoCounterfactualRuleZh(
				"T+5 trading_days close (clamped to end_date); paper_parity_costs(slippage_bps=2, commission=0.0003, stamp_duty=0.0005, transfer_fee=1e-05, etf_tax_exempt=true)",
			),
		).toBe(
			"按 T+5 交易日收盘重算（受复盘截止日截断）；模拟盘同口径计费（滑点 2 bps、佣金 0.0003、印花税 0.0005、过户费 1e-05、ETF 免印花税）",
		);
		expect(formatVetoCounterfactualRuleZh("next_open_to_hold_horizon")).toBe("按次日开盘至持有期末重算");
		expect(formatVetoCounterfactualRuleZh("custom_rule")).toBe("custom_rule");
		expect(screen.getByTestId("execution-alpha-waterfall-veto-rule")).toHaveTextContent("按 T+5 交易日收盘重算");

		const frictionPill = screen.getByTestId("execution-alpha-waterfall-bar-friction");
		fireEvent.focus(frictionPill);
		expect(screen.getByText(/缺少逐笔映射/)).toBeInTheDocument();
		fireEvent.blur(frictionPill);
		fireEvent.mouseEnter(frictionPill);
		expect(screen.getByText(/缺少逐笔映射/)).toBeInTheDocument();

		// Stepping from the clicked pill itself must advance to the next bar (paper) and clear resting friction hover
		fireEvent.keyDown(frictionPill, { key: "ArrowRight" });
		expect(onSelectStep).toHaveBeenCalledWith("paper");
		expect(screen.queryByText(/缺少逐笔映射/)).not.toBeInTheDocument();
		expect(screen.getByText(/锚点快照/)).toBeInTheDocument();

		fireEvent.keyDown(frictionPill, { key: "ArrowLeft" });
		expect(onSelectStep).toHaveBeenCalledWith("model");
		fireEvent.keyDown(frictionPill, { key: "Home" });
		expect(onSelectStep).toHaveBeenCalledWith("model");
		fireEvent.keyDown(frictionPill, { key: "End" });
		expect(onSelectStep).toHaveBeenCalledWith("manual");
	});

	it("observes container resizes and cleans up ResizeObserver on waterfall and MaeMfeScatterPlot", () => {
		const originalRO = globalThis.ResizeObserver;
		const disconnectSpy = vi.fn();
		const observeSpy = vi.fn();
		globalThis.ResizeObserver = class MockRO {
			private readonly cb: ResizeObserverCallback;
			constructor(cb: ResizeObserverCallback) {
				this.cb = cb;
			}
			observe(target: Element) {
				observeSpy(target);
				this.cb([], this as unknown as ResizeObserver);
			}
			unobserve() {}
			disconnect() {
				disconnectSpy();
			}
		} as unknown as typeof ResizeObserver;
		const rectSpy = vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
			width: 480,
			height: 240,
			top: 0,
			left: 0,
			bottom: 240,
			right: 480,
			x: 0,
			y: 0,
			toJSON: () => ({}),
		} as DOMRect);
		try {
			const wf = render(
				<ExecutionAlphaWaterfall
					modelReturn={0.05}
					paperReturn={0.045}
					manualReturn={0.048}
					legs={[]}
					steps={[
						{
							stepIndex: 0,
							stepId: "model",
							stepKind: "anchor",
							label: "模型",
							deltaReturn: 0.05,
							startValue: 0,
							endValue: 0.05,
							linkedTradeIds: [],
							linkedVetoIds: [],
							detailNote: "基准",
						},
						{
							stepIndex: 1,
							stepId: "friction",
							stepKind: "delta",
							label: "执行摩擦",
							deltaReturn: -0.005,
							startValue: 0.05,
							endValue: 0.045,
							linkedTradeIds: [],
							linkedVetoIds: [],
							detailNote: "滑点",
						},
					]}
					identityError={0}
				/>,
			);
			wf.unmount();

			const scatter = render(
				<MaeMfeScatterPlot
					points={[
						{ id: "p1", label: "600519.SH", maePct: -1.2, mfePct: 3.4, rMultiple: 1.5, tradeDate: "2026-10-14" },
					]}
				/>,
			);
			scatter.unmount();

			expect(observeSpy).toHaveBeenCalledTimes(2);
			expect(disconnectSpy).toHaveBeenCalledTimes(2);
		} finally {
			rectSpy.mockRestore();
			globalThis.ResizeObserver = originalRO;
		}
	});

	it("renders BrinsonAttributionChart with identity badge and empty state", () => {
		const { rerender } = render(
			<BrinsonAttributionChart
				portfolioReturn={0.062}
				benchmarkReturn={0.04}
				excessReturn={0.022}
				totalAllocation={0.008}
				totalSelection={0.011}
				totalInteraction={0.003}
				residualError={0}
				buckets={[
					{
						bucket: "电子",
						avgPortfolioWeight: 0.45,
						avgBenchmarkWeight: 0.25,
						portfolioReturn: 0.09,
						benchmarkReturn: 0.06,
						allocationEffect: 0.004,
						selectionEffect: 0.0075,
						interactionEffect: 0.006,
						totalEffect: 0.0175,
					},
					{
						bucket: "Cash",
						avgPortfolioWeight: 0.1,
						avgBenchmarkWeight: 0.0,
						portfolioReturn: 0,
						benchmarkReturn: 0,
						allocationEffect: -0.004,
						selectionEffect: 0,
						interactionEffect: 0,
						totalEffect: -0.004,
					},
				]}
			/>,
		);

		expect(screen.getByTestId("brinson-attribution-chart-identity")).toHaveTextContent("Σ(A+S+I) = 超额");
		expect(screen.getByTestId("brinson-attribution-chart-row-电子")).toBeInTheDocument();
		expect(screen.getByTestId("brinson-attribution-chart-row-Cash")).toBeInTheDocument();

		rerender(
			<BrinsonAttributionChart
				portfolioReturn={0}
				benchmarkReturn={0}
				excessReturn={0}
				totalAllocation={0}
				totalSelection={0}
				totalInteraction={0}
				residualError={0.001}
				buckets={[]}
			/>,
		);
		expect(screen.getByText("当前期间暂无可归因持仓桶。")).toBeInTheDocument();
		expect(screen.getByTestId("brinson-attribution-chart-identity")).toHaveTextContent("残差");
	});

	it("renders MonthlyPnlCalendarHeatmap, supports date click and month navigation", () => {
		const onSelectDate = vi.fn();
		const onChangeMonth = vi.fn();
		render(
			<MonthlyPnlCalendarHeatmap
				year={2026}
				month={12}
				selectedDate="2026-12-03"
				onSelectDate={onSelectDate}
				onChangeMonth={onChangeMonth}
				days={[
					{
						tradeDate: "2026-12-03",
						realizedPnl: 12500,
						totalPnl: 12500,
						fillCount: 2,
						structureTagCount: 1,
						disciplineViolationCount: 0,
						planCount: 1,
						hasReviewNote: true,
						tags: ["ICT_FVG"],
					},
					{
						tradeDate: "2026-12-04",
						realizedPnl: -2000,
						totalPnl: -2000,
						fillCount: 1,
						structureTagCount: 0,
						disciplineViolationCount: 1,
						planCount: 0,
						hasReviewNote: false,
						tags: ["违纪_追高"],
					},
				]}
			/>,
		);

		expect(screen.getByText(/违纪 1 日/)).toBeInTheDocument();
		const day3 = screen.getByTestId("monthly-pnl-calendar-day-2026-12-03");
		expect(day3).toHaveAttribute("aria-pressed", "true");
		fireEvent.click(screen.getByTestId("monthly-pnl-calendar-day-2026-12-04"));
		expect(onSelectDate).toHaveBeenCalledWith("2026-12-04");

		fireEvent.click(screen.getByRole("button", { name: "上个月" }));
		expect(onChangeMonth).toHaveBeenCalledWith(2026, 11);
		fireEvent.click(screen.getByRole("button", { name: "下个月" }));
		expect(onChangeMonth).toHaveBeenCalledWith(2027, 1);
	});

	it("does not let a 0.96% single risk conceal an industry overrun or preserve it after editing", () => {
		render(
			<PreTrade1RCalculator
				instrumentCode="688981.SH"
				initialEntryPrice={95.13}
				initialStopPrice={83.13}
				initialRiskPct={1}
				initialCapital={250000}
				serverResult={{
					lotStep: 200,
					isStarBoard: true,
					suggestedShares: 200,
					notionalAmount: 19026,
					positionWeightPct: 7.6104,
					risk1r: 2400,
					actualRiskPct: 0.96,
					rewardRiskRatio: null,
					instrumentIndustry: "电子",
					preBuyIndustryWeightPct: 31.4896,
					postBuyIndustryWeightPct: 39.1,
					postBuyIndustryBreakdown: [],
				}}
			/>,
		);
		const calc = screen.getByTestId("pre-trade-1r-calculator");
		expect(calc).toHaveTextContent("0.9600%");
		expect(calc).toHaveTextContent("39.1% / 30% · 超 9.1 个百分点");
		expect(calc).toHaveTextContent("起报 200 股 · 递增 1 股");
		fireEvent.change(screen.getByLabelText("总资金"), { target: { value: "100000" } });
		expect(calc).not.toHaveTextContent("39.1%");
		expect(screen.getByTestId("pre-trade-1r-calculator-shares")).toHaveTextContent("0 股");
	});
	it("computes PreTrade1RCalculator with Main 100 / STAR 200 lot floor (Option A) and applies to order", () => {
		// Main board: capital 250,000, 1% risk = 2,500, entry 10.00, stop 9.20 => risk/share = 0.80 => raw = 3125 => floor 100 = 3100
		const mainRes = computeLocalPreTrade1R({
			totalCapital: 250_000,
			riskPct: 0.01,
			entryPrice: 10,
			stopPrice: 9.2,
			targetPrice: 12,
			instrumentCode: "600519.SH",
		});
		expect(mainRes.lotStep).toBe(100);
		expect(mainRes.suggestedShares).toBe(3100);
		expect(mainRes.risk1r).toBeCloseTo(2480, 4);
		expect(mainRes.rewardRiskRatio).toBeCloseTo(2.5, 4);

		// STAR board 688*: min 200, step 1 (0 when raw < 200; 250 stays 250; 199 -> 0; 201 -> 201)
		const starRes = computeLocalPreTrade1R({
			totalCapital: 250_000,
			riskPct: 0.01,
			entryPrice: 100,
			stopPrice: 90,
			instrumentCode: "688981.SH",
		});
		expect(starRes.isStarBoard).toBe(true);
		expect(starRes.lotStep).toBe(200);
		expect(starRes.suggestedShares).toBe(250);

		const precise = (totalCapital: number, stopPrice: number, availableCash?: number) =>
			computeLocalPreTrade1R({
				totalCapital,
				riskPct: 0.01,
				entryPrice: 95.64,
				stopPrice,
				instrumentCode: "688981.SH",
				availableCash,
			});
		expect(precise(250000, 83.125).suggestedShares).toBe(0);
		expect(precise(250300, 83.125).suggestedShares).toBe(200);
		expect(precise(250300, 83.125, 19127.99).suggestedShares).toBe(0);
		expect(precise(250300, 83.125, 19128).suggestedShares).toBe(200);
		expect(precise(251551.5, 83.125).suggestedShares).toBe(201);
		const star199 = computeLocalPreTrade1R({
			totalCapital: 199_000,
			riskPct: 0.01,
			entryPrice: 100,
			stopPrice: 90,
			instrumentCode: "688981.SH",
		});
		expect(star199.suggestedShares).toBe(0);

		const star200 = computeLocalPreTrade1R({
			totalCapital: 200_000,
			riskPct: 0.01,
			entryPrice: 100,
			stopPrice: 90,
			instrumentCode: "688981.SH",
		});
		expect(star200.suggestedShares).toBe(200);

		const star201 = computeLocalPreTrade1R({
			totalCapital: 201_000,
			riskPct: 0.01,
			entryPrice: 100,
			stopPrice: 90,
			instrumentCode: "688981.SH",
		});
		expect(star201.suggestedShares).toBe(201);

		const bse101 = computeLocalPreTrade1R({
			totalCapital: 101_000,
			riskPct: 0.01,
			entryPrice: 50,
			stopPrice: 40,
			instrumentCode: "830799.BJ",
		});
		expect(bse101.suggestedShares).toBe(101);

		const starZero = computeLocalPreTrade1R({
			totalCapital: 100_000,
			riskPct: 0.01,
			entryPrice: 100,
			stopPrice: 90,
			instrumentCode: "688981.SH",
		});
		expect(starZero.suggestedShares).toBe(0);

		// STAR CDR 689* also uses min 200 / step 1 matching backend position_sizing.py
		const starCdr = computeLocalPreTrade1R({
			totalCapital: 250_000,
			riskPct: 0.01,
			entryPrice: 100,
			stopPrice: 90,
			instrumentCode: "689009.SH",
		});
		expect(starCdr.isStarBoard).toBe(true);
		expect(starCdr.lotStep).toBe(200);
		expect(starCdr.suggestedShares).toBe(250);

		// Convertible bond 11*/12* uses min 10 / step 10 / tick 0.001
		const cb = computeLocalPreTrade1R({
			totalCapital: 100_000,
			riskPct: 0.01,
			entryPrice: 110,
			stopPrice: 100,
			instrumentCode: "113050.SH",
		});
		expect(cb.lotStep).toBe(10);
		expect(cb.suggestedShares).toBe(100);

		const onCalculateServer = vi.fn();
		const onApplyToOrder = vi.fn();
		render(
			<PreTrade1RCalculator
				instrumentCode="600519.SH"
				instrumentName="贵州茅台"
				initialCapital={250_000}
				initialRiskPct={1}
				initialEntryPrice={10}
				initialStopPrice={9.2}
				initialTargetPrice={12}
				serverResult={{
					lotStep: 100,
					isStarBoard: false,
					suggestedShares: 3100,
					notionalAmount: 31_000,
					positionWeightPct: 12.4,
					risk1r: 2480,
					actualRiskPct: 0.992,
					rewardRiskRatio: 2.5,
					instrumentIndustry: "食品饮料",
					preBuyIndustryWeightPct: 10.0,
					postBuyIndustryWeightPct: 22.4,
					postBuyIndustryBreakdown: [{ industry: "食品饮料", preBuyWeightPct: 10.0, postBuyWeightPct: 22.4 }],
				}}
				onCalculateServer={onCalculateServer}
				onApplyToOrder={onApplyToOrder}
			/>,
		);

		expect(screen.getByTestId("pre-trade-1r-calculator-shares")).toHaveTextContent("3,100 股");
		fireEvent.click(screen.getByRole("button", { name: "核算行业集中度" }));
		expect(onCalculateServer).toHaveBeenCalledTimes(1);
		fireEvent.click(screen.getByRole("button", { name: /带入实盘录单/ }));
		expect(onApplyToOrder).toHaveBeenCalledWith({
			suggestedShares: 3100,
			entryPrice: 10,
			stopPrice: 9.2,
			targetPrice: 12,
			risk1r: 2480,
		});

		// Editing entryPrice invalidates stale serverResult so displayed & applied values match live local math.
		fireEvent.change(screen.getByLabelText("计划入场价"), { target: { value: "20" } });
		expect(screen.getByTestId("pre-trade-1r-calculator-stale-hint")).toBeInTheDocument();
		fireEvent.change(screen.getByLabelText("结构止损价"), { target: { value: "18" } });
		// 250,000 * 1% = 2,500; risk/share = 2 => raw 1,250 => floor 100 = 1,200 shares (not stale 3,100)
		expect(screen.getByTestId("pre-trade-1r-calculator-shares")).toHaveTextContent("1,200 股");

		// Invalid stop >= entry displays validation alert.
		fireEvent.change(screen.getByLabelText("结构止损价"), { target: { value: "21" } });
		expect(screen.getByRole("alert")).toHaveTextContent("结构止损价须大于 0 且低于入场价");

		// Exercise remaining local calculator inputs + weight/cash caps and validation edges
		fireEvent.change(screen.getByLabelText("总资金（元）"), { target: { value: "500000" } });
		fireEvent.change(screen.getByLabelText("单笔风险（%）"), { target: { value: "1.5" } });
		fireEvent.change(screen.getByLabelText("计划目标价"), { target: { value: "26" } });
		fireEvent.change(screen.getByLabelText("结构止损价"), { target: { value: "18" } });

		expect(
			computeLocalPreTrade1R({ totalCapital: 0, riskPct: 0.01, entryPrice: 10, stopPrice: 9 }).validationError,
		).toContain("总资金");
		expect(
			computeLocalPreTrade1R({ totalCapital: 100_000, riskPct: 0.25, entryPrice: 10, stopPrice: 9 }).validationError,
		).toContain("单笔风险比例");
		expect(
			computeLocalPreTrade1R({ totalCapital: 100_000, riskPct: 0.01, entryPrice: 0, stopPrice: 9 }).validationError,
		).toContain("计划入场价");
		const capped = computeLocalPreTrade1R({
			totalCapital: 100_000,
			riskPct: 0.05,
			entryPrice: 10,
			stopPrice: 9.9,
			maxPositionWeight: 0.2,
			availableCash: 10_000,
		});
		expect(capped.cappedByWeight).toBe(true);
		expect(capped.cappedByCash).toBe(true);
		expect(capped.suggestedShares).toBe(1000);
	});

	it("filters InstrumentAutocomplete by ticker, Chinese name, and pinyin initials with keyboard selection", () => {
		const onSelect = vi.fn();
		const onQueryChange = vi.fn();
		const options = [
			{ instrumentId: 101, tsCode: "600519.SH", name: "贵州茅台", exchange: "SSE", assetClass: "stock" },
			{ instrumentId: 102, tsCode: "510300.SH", name: "沪深300ETF", exchange: "SSE", assetClass: "etf" },
			{ instrumentId: 103, tsCode: "000001.SZ", name: "平安银行", exchange: "SZSE", assetClass: "stock" },
		];

		render(<InstrumentAutocomplete options={options} value={null} onSelect={onSelect} onQueryChange={onQueryChange} />);

		const input = screen.getByRole("combobox");
		fireEvent.focus(input);
		fireEvent.change(input, { target: { value: "gzmt" } });
		expect(onQueryChange).toHaveBeenCalledWith("gzmt");
		expect(screen.getByRole("option", { name: /贵州茅台/ })).toBeInTheDocument();
		expect(screen.queryByRole("option", { name: /平安银行/ })).not.toBeInTheDocument();

		fireEvent.keyDown(input, { key: "ArrowDown" });
		fireEvent.keyDown(input, { key: "ArrowUp" });
		fireEvent.keyDown(input, { key: "Enter" });
		expect(onSelect).toHaveBeenCalledWith(options[0]);
		fireEvent.keyDown(input, { key: "Escape" });

		// Loading & empty states + clear button
		const { rerender } = render(
			<InstrumentAutocomplete
				options={[]}
				value={options[0]!}
				isLoading
				onSelect={onSelect}
				onQueryChange={onQueryChange}
			/>,
		);
		const inputs = screen.getAllByRole("combobox");
		fireEvent.focus(inputs[1]!);
		expect(screen.getByText("正在检索标的…")).toBeInTheDocument();
		// Editing text away from committed option immediately clears selection so stale instrumentId is never submitted.
		onSelect.mockClear();
		fireEvent.change(inputs[1]!, { target: { value: "000001" } });
		expect(onSelect).toHaveBeenCalledWith(null);
		fireEvent.click(screen.getByRole("button", { name: "清除已选标的" }));
		expect(onSelect).toHaveBeenCalledWith(null);

		rerender(
			<InstrumentAutocomplete
				options={[]}
				value={null}
				isLoading={false}
				onSelect={onSelect}
				onQueryChange={onQueryChange}
			/>,
		);
		fireEvent.focus(screen.getAllByRole("combobox")[1]!);
		expect(screen.getByText(/未匹配到标的/)).toBeInTheDocument();
	});
});
