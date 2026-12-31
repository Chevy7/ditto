import { type BarPeriod, formatBarTimestamp } from "@/components/chart/cockpit/chart-data";
import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { StaleIndicator } from "@/lib/stale-indicator";
import type { BarAdjustment } from "../api/instrument-workspace";
import { BAR_PERIOD_OPTIONS } from "../lib/chart-mapping";
import type { IndicatorToggles } from "../lib/indicator-overlays";

export type ChartBenchmarkKey = "none" | "hs300" | "zz500" | "zz1000" | `watchlist:${number}`;
export type ChartLayoutMode = "single" | "1+2";

export const BENCHMARK_OPTIONS: ReadonlyArray<{
	readonly value: "none" | "hs300" | "zz500" | "zz1000";
	readonly label: string;
	readonly canonicalTicker?: string;
	readonly etfTicker?: string;
	readonly searchQuery?: string;
}> = [
	{ value: "none", label: "无基准对比" },
	{ value: "hs300", label: "沪深300", canonicalTicker: "000300.SH", etfTicker: "510300", searchQuery: "300" },
	{ value: "zz500", label: "中证500", canonicalTicker: "000905.SH", etfTicker: "510500", searchQuery: "500" },
	{ value: "zz1000", label: "中证1000", canonicalTicker: "000852.SH", etfTicker: "512100", searchQuery: "1000" },
];

export interface WatchlistCompareOption {
	readonly instrumentId: number;
	readonly label: string;
}

const ADJUSTMENT_OPTIONS: ReadonlyArray<{ readonly value: BarAdjustment; readonly label: string }> = [
	{ value: "none", label: "原始" },
	{ value: "qfq", label: "前复权" },
	{ value: "hfq", label: "后复权" },
];

function formatSigned(value: number, digits = 2): string {
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	return `${sign}${Math.abs(value).toFixed(digits)}`;
}

export interface InstrumentChartToolbarProps {
	readonly id: string;
	readonly isHalted: boolean;
	readonly isEtf: boolean;
	readonly period: BarPeriod;
	readonly onPeriodChange: (period: BarPeriod) => void;
	readonly adjustment: BarAdjustment;
	readonly onAdjustmentChange: (adj: BarAdjustment) => void;
	readonly startDate: string;
	readonly onStartDateChange: (value: string) => void;
	readonly endDate: string;
	readonly onEndDateChange: (value: string) => void;
	readonly weeklyCutoff: string;
	readonly onWeeklyCutoffChange: (value: string) => void;
	readonly chartAsOf: string | null;
	readonly benchmark: ChartBenchmarkKey;
	readonly onBenchmarkChange: (next: ChartBenchmarkKey) => void;
	readonly watchlistCompareOptions?: readonly WatchlistCompareOption[];
	readonly benchmarkStatusNote?: string | null;
	readonly layoutMode: ChartLayoutMode;
	readonly onLayoutModeChange: (next: ChartLayoutMode) => void;
	readonly focusMode: boolean;
	readonly onToggleFocusMode: () => void;
	readonly showPlanLines: boolean;
	readonly planLinesDisabled: boolean;
	readonly onTogglePlanLines: () => void;
	readonly hasDualContext: boolean;
	readonly candidateLabel: string;
	readonly candidateHeaderText?: string | null | undefined;
	readonly planHeaderText?: string | null | undefined;
	readonly planSwitchDateLabel?: string | null | undefined;
	readonly hasBothObjects: boolean;
	readonly activeObjectMode: "tomorrow_candidate" | "today_plan";
	readonly onSwitchObjectMode: () => void;
	readonly intradaySelected: boolean;
	readonly minuteAdjustment: BarAdjustment | null;
	readonly intradayToggles: {
		readonly vwap: boolean;
		readonly referenceLines: boolean;
		readonly vpoc: boolean;
		readonly structure: boolean;
	};
	readonly onIntradayToggleChange: (key: "vwap" | "referenceLines" | "vpoc" | "structure", value: boolean) => void;
	readonly toggles: IndicatorToggles;
	readonly onIndicatorToggleChange: (key: keyof IndicatorToggles, value: boolean) => void;
	readonly replaySupported: boolean;
	readonly replayActive: boolean;
	readonly replayCutoffIndex: number;
	readonly replayCutoffTime: number | null;
	readonly replayTotalBars: number;
	readonly replayCanStepBack: boolean;
	readonly replayCanStepForward: boolean;
	readonly onToggleReplay: () => void;
	readonly onStepReplay: (delta: -1 | 1) => void;
	readonly quoteComparison: string | null;
	readonly mainPeriod: BarPeriod;
	readonly effectiveAnswer: {
		readonly close: number;
		readonly change: number | null;
		readonly changePercent: number | null;
		readonly direction: "up" | "down" | "flat";
		readonly tradeDate: string;
		readonly windowLow: number;
		readonly windowHigh: number;
	} | null;
	readonly pricePrecision?: { readonly precision: number; readonly minMove: number } | undefined;
	readonly stale: boolean;
	readonly latestPriceDate: string | null;
	readonly staleReason: string | null;
	readonly sourcesSummary: string;
	readonly sourceIdentities: string;
	readonly knowledgeCutoff?: string | undefined;
	readonly publicationCutoff?: string | undefined;
	readonly degradedSource?: string | null | undefined;
	readonly anchoredEndDate?: string | null | undefined;
	readonly availabilityNote?: string | null | undefined;
	readonly overlayExportNote?: string | null | undefined;
	readonly hasActionableDiagnostic?: boolean | undefined;
}

/**
 * V15 2-Row Compact Chart Control Bar (total height <= 80px, replacing legacy 5-layer 190px stack).
 * Row 1 (36px): Primary answer readout + halt indicator + dual-object toggle + benchmark comparison + 1+2 layout + Focus (F).
 * Row 2 (36px): 5 timeframes + Plan/VWAP/VPOC + Indicators Popover + Range & Adjustment Popover + Bar Replay.
 */
export function InstrumentChartToolbar(props: InstrumentChartToolbarProps) {
	const {
		isHalted,
		isEtf,
		period,
		onPeriodChange,
		adjustment,
		onAdjustmentChange,
		startDate,
		onStartDateChange,
		endDate,
		onEndDateChange,
		weeklyCutoff,
		onWeeklyCutoffChange,
		chartAsOf,
		benchmark,
		onBenchmarkChange,
		watchlistCompareOptions = [],
		benchmarkStatusNote,
		layoutMode,
		onLayoutModeChange,
		focusMode,
		onToggleFocusMode,
		showPlanLines,
		onTogglePlanLines,
		hasDualContext,
		candidateLabel,
		candidateHeaderText,
		planHeaderText,
		planSwitchDateLabel,
		hasBothObjects,
		activeObjectMode,
		onSwitchObjectMode,
		intradaySelected,
		minuteAdjustment,
		intradayToggles,
		onIntradayToggleChange,
		toggles,
		onIndicatorToggleChange,
		replaySupported,
		replayActive,
		replayCutoffIndex,
		replayTotalBars,
		replayCanStepBack,
		replayCanStepForward,
		onToggleReplay,
		onStepReplay,
		effectiveAnswer,
		pricePrecision,
		stale,
		latestPriceDate,
		staleReason,
		sourcesSummary,
		sourceIdentities,
		knowledgeCutoff,
		publicationCutoff,
		degradedSource,
		anchoredEndDate = null,
		availabilityNote = null,
		overlayExportNote = null,
		hasActionableDiagnostic = false,
	} = props;

	const activeIndicatorCount = intradaySelected
		? Object.values(intradayToggles).filter(Boolean).length
		: Object.values(toggles).filter(Boolean).length;

	return (
		<div
			data-testid="instrument-chart-two-row-toolbar"
			data-info-unit="instrument-chart-toolbar"
			className="hairline-band flex flex-col divide-y divide-(--border-subtle) bg-(--surface-panel-base) text-sm"
		>
			{/* Keep each context readable when quotes and their clocks need a second line. */}
			<div
				data-testid="instrument-chart-toolbar-row1"
				className="flex min-h-7 flex-nowrap items-center justify-between gap-2 overflow-x-auto whitespace-nowrap bg-(--surface-strip) px-3 py-0"
			>
				<div className="flex min-w-0 flex-wrap items-center gap-x-2.5 gap-y-0.5">
					{isHalted && (
						<span
							data-testid="chart-persistent-halt-indicator"
							className="rounded-(--radius-2) border border-(--status-warn-fg)/50 bg-(--status-warn-bg) px-1.5 py-0.5 font-semibold text-(--status-warn-fg)"
						>
							停牌 · 当前暂停交易
						</span>
					)}

					{props.quoteComparison ? (
						<span
							data-testid="chart-quote-basis"
							className="font-data text-sm whitespace-normal text-(--text-primary) tabular-nums"
						>
							{props.quoteComparison}
						</span>
					) : (
						effectiveAnswer && (
							<div data-primary-answer className="inline-flex flex-wrap items-baseline gap-2">
								<span data-answer-metric className="font-tabular text-sm font-semibold text-(--text-primary)">
									{effectiveAnswer.close.toFixed(pricePrecision?.precision ?? 2)}
								</span>
								<span
									data-answer-metric
									className={`font-tabular font-medium ${
										effectiveAnswer.direction === "up"
											? "text-(--color-market-up)"
											: effectiveAnswer.direction === "down"
												? "text-(--color-market-down)"
												: "text-(--text-secondary)"
									}`}
								>
									{effectiveAnswer.change !== null
										? formatSigned(effectiveAnswer.change, pricePrecision?.precision ?? 2)
										: "—"}{" "}
									{effectiveAnswer.changePercent !== null ? `(${formatSigned(effectiveAnswer.changePercent)}%)` : ""}
								</span>
								<span data-answer-scope className="font-data text-(--text-tertiary)">
									{props.mainPeriod === "daily" && "日线截至 "}
									{replayActive && props.replayCutoffTime !== null && intradaySelected
										? formatBarTimestamp(props.replayCutoffTime, true)
										: effectiveAnswer.tradeDate}{" "}
									{props.mainPeriod === "daily"
										? "收盘"
										: props.mainPeriod === "weekly"
											? "周线"
											: props.mainPeriod === "monthly"
												? "月线"
												: `${props.mainPeriod} 回放`}{" "}
									· 区间 {effectiveAnswer.windowLow.toFixed(pricePrecision?.precision ?? 2)}–
									{effectiveAnswer.windowHigh.toFixed(pricePrecision?.precision ?? 2)}
								</span>
								{(stale || (latestPriceDate && latestPriceDate !== effectiveAnswer.tradeDate)) && (
									<span className="inline-flex items-center gap-1 font-data text-(--text-tertiary)">
										{stale && <StaleIndicator isStale />}
										数据截至 {latestPriceDate ?? "—"}
										{stale &&
											` · ${staleReason === "missing_expected_session" ? "交易日价格缺失" : "当前没有可见价格"}`}
									</span>
								)}
							</div>
						)
					)}

					{anchoredEndDate && (
						<span
							data-state="observe-anchor"
							data-testid={`observe-anchor-${props.id}`}
							title={`观察日锚定 ${anchoredEndDate} · 来自观察面（自选/筛选）的同一交易日；${endDate === anchoredEndDate ? "K 线截至该日" : "截至日期已手动覆盖"} · ${chartAsOf ? "使用所选信息截止" : "知识截止为服务端当前时钟"}`}
							className="inline-flex items-center gap-1 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-1.5 py-0.5 font-data text-sm text-(--text-secondary)"
						>
							<span>锚定 {anchoredEndDate}</span>
							<span className="text-(--text-tertiary)">
								· {endDate === anchoredEndDate ? "K 线截至该日" : "截至日期已手动覆盖"}
							</span>
						</span>
					)}
					{hasDualContext && (
						<span data-testid="chart-active-object-header" className="text-(--text-secondary)">
							<strong className="text-(--text-primary)">
								{activeObjectMode === "today_plan"
									? (planHeaderText ?? "已有计划")
									: (candidateHeaderText ?? candidateLabel)}
							</strong>
						</span>
					)}
					{hasBothObjects && (
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="chart-dual-object-switch-btn"
							onClick={onSwitchObjectMode}
						>
							{activeObjectMode === "tomorrow_candidate"
								? planSwitchDateLabel
									? `查看 ${planSwitchDateLabel} 已有计划`
									: "查看已有计划"
								: `切回${candidateLabel}`}
						</Button>
					)}
				</div>
			</div>

			{/* Row 2 (<= 32px): Period, layers, range, comparison and layout controls */}
			<div
				data-testid="instrument-chart-toolbar-row2"
				data-info-unit="instrument-chart-indicators"
				className="flex min-h-8 flex-nowrap items-center gap-1.5 overflow-x-auto whitespace-nowrap px-3 py-0"
			>
				<div data-testid="chart-周期-control">
					<SegmentedControl
						ariaLabel="周期"
						size="xs"
						value={period}
						onValueChange={onPeriodChange}
						options={BAR_PERIOD_OPTIONS}
					/>
				</div>

				<span className="shrink-0 font-data text-(--text-secondary)">
					{replayActive ? "[ / ] 本图逐柱" : "[ / ] 全局交易日"}
				</span>

				<div className="inline-flex items-center gap-1">
					<Button
						type="button"
						size="xs"
						variant={showPlanLines ? "default" : "outline"}
						aria-pressed={showPlanLines}
						data-testid="chart-toggle-plan-lines"
						disabled={props.planLinesDisabled}
						onClick={onTogglePlanLines}
					>
						计划线
					</Button>
					<Button
						type="button"
						size="xs"
						variant={intradayToggles.vwap ? "default" : "outline"}
						aria-pressed={intradayToggles.vwap}
						data-testid="intraday-toggle-vwap"
						onClick={() => onIntradayToggleChange("vwap", !intradayToggles.vwap)}
					>
						VWAP
					</Button>
					<Button
						type="button"
						size="xs"
						variant={intradayToggles.vpoc ? "default" : "outline"}
						aria-pressed={intradayToggles.vpoc}
						data-testid="intraday-toggle-vpoc"
						onClick={() => onIntradayToggleChange("vpoc", !intradayToggles.vpoc)}
					>
						VPOC
					</Button>
				</div>

				{/* Indicators Popover */}
				<Popover>
					<PopoverTrigger
						data-testid="chart-indicators-popover-trigger"
						className="inline-flex h-6 items-center gap-1 rounded-(--radius-3) border border-(--border-default) bg-(--surface-panel-base) px-2.5 text-sm font-medium text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary)"
					>
						<span>指标</span>
						{activeIndicatorCount > 0 && (
							<span className="font-tabular text-(--brand-accent)">({activeIndicatorCount})</span>
						)}
						<DittoIcon name="caret-down" size={11} className="text-(--text-tertiary)" />
					</PopoverTrigger>
					<PopoverContent align="start" className="w-72 space-y-2.5">
						<div className="font-semibold text-(--text-primary)">
							{intradaySelected ? "日内微结构图层" : "日线技术与结构指标"}
						</div>
						{intradaySelected ? (
							<div className="grid grid-cols-2 gap-2">
								{(
									[
										["vwap", "VWAP ±1σ/2σ"],
										["referenceLines", "PDH/PDL/ORB"],
										["vpoc", "VPOC 分布"],
										["structure", "FVG/Sweep/威科夫"],
									] as const
								).map(([key, label]) => (
									<DittoCheckbox
										key={key}
										checked={intradayToggles[key]}
										onCheckedChange={(checked) => onIntradayToggleChange(key, checked)}
										label={label}
										testId={`intraday-popover-toggle-${key}`}
									/>
								))}
							</div>
						) : (
							<div className="grid grid-cols-2 gap-2">
								{(
									[
										["ma", "MA(5/20/60)"],
										["donchian", "DON(20)"],
										["macd", "MACD"],
										["rsi", "RSI"],
										["atr", "ATR"],
										["swing", "Swing H/L"],
										["fvg", "ICT FVG"],
										["rvol", "相对量 RVOL"],
										["smartMoney", isEtf ? "主力/份额流" : "主力净流"],
									] as const
								).map(([key, label]) => (
									<DittoCheckbox
										key={key}
										checked={toggles[key]}
										disabled={period !== "daily"}
										onCheckedChange={(checked) => onIndicatorToggleChange(key, checked)}
										label={label}
										testId={`indicator-toggle-${key}`}
									/>
								))}
								{isEtf && !chartAsOf && (
									<DittoCheckbox
										checked={toggles.nav}
										onCheckedChange={(checked) => onIndicatorToggleChange("nav", checked)}
										label="ETF 净值"
										testId="indicator-toggle-nav"
									/>
								)}
							</div>
						)}
						{!intradaySelected && period !== "daily" && (
							<p className="text-(--text-tertiary)">技术指标叠加仅在日线周期下生效。</p>
						)}
					</PopoverContent>
				</Popover>

				{/* Range & Adjustment Popover */}
				<Popover>
					<PopoverTrigger
						data-testid="chart-range-adj-popover-trigger"
						className="inline-flex h-6 items-center gap-1 rounded-(--radius-3) border border-(--border-default) bg-(--surface-panel-base) px-2.5 text-sm font-medium text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary)"
					>
						<span>
							{minuteAdjustment && minuteAdjustment !== adjustment ? "分钟原始 · 日线" : "区间与复权"}（
							{adjustment === "none" ? "原始" : adjustment === "qfq" ? "前复权" : "后复权"}）
						</span>
						<DittoIcon name="caret-down" size={11} className="text-(--text-tertiary)" />
					</PopoverTrigger>
					<PopoverContent align="start" className="w-80 space-y-3">
						<div className="space-y-1">
							<span className="text-(--text-secondary)">复权口径</span>
							<div data-testid="chart-复权-control">
								<SegmentedControl
									ariaLabel="复权"
									size="xs"
									value={adjustment}
									onValueChange={onAdjustmentChange}
									options={ADJUSTMENT_OPTIONS}
								/>
							</div>
						</div>

						<div className="grid grid-cols-2 gap-2">
							<div className="space-y-1">
								<span className="text-(--text-secondary)">开始日期</span>
								<DittoDateInput ariaLabel="开始日期" value={startDate} onChange={onStartDateChange} />
							</div>
							<div className="space-y-1">
								<span className="text-(--text-secondary)">截至日期</span>
								<DittoDateInput ariaLabel="截至日期" value={endDate} onChange={onEndDateChange} />
							</div>
						</div>

						{period === "weekly" && (
							<label className="grid gap-1 text-(--text-secondary)">
								<span>信息截止（北京时间，选填）</span>
								<input
									type="datetime-local"
									value={weeklyCutoff}
									onChange={(event) => onWeeklyCutoffChange(event.currentTarget.value)}
									className="rounded-(--radius-3) border border-(--border-default) bg-(--surface-panel-base) px-2 py-1 font-data text-sm text-(--text-primary)"
								/>
							</label>
						)}

						<div className="border-t border-(--border-subtle) pt-2 text-(--text-tertiary)">
							<p className="font-data">{sourcesSummary}</p>
							{sourceIdentities && <p className="mt-0.5 break-all font-data">{sourceIdentities}</p>}
							{availabilityNote && <p className="mt-0.5 font-data">{availabilityNote}</p>}
							{overlayExportNote && <p className="mt-0.5">{overlayExportNote}</p>}
						</div>
					</PopoverContent>
				</Popover>

				<div className="flex shrink-0 flex-nowrap items-center gap-1.5">
					<select
						aria-label="叠加对比基准"
						data-testid="chart-benchmark-select"
						value={benchmark}
						onChange={(e) => onBenchmarkChange(e.currentTarget.value as ChartBenchmarkKey)}
						className="h-6 rounded-(--radius-3) border border-(--border-default) bg-(--surface-panel-base) px-2 text-sm text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
					>
						<optgroup label="宽基指数">
							{BENCHMARK_OPTIONS.map((opt) => (
								<option key={opt.value} value={opt.value}>
									{opt.label}
								</option>
							))}
						</optgroup>
						{watchlistCompareOptions.length > 0 && (
							<optgroup label="自选标的">
								{watchlistCompareOptions.map((opt) => (
									<option key={opt.instrumentId} value={`watchlist:${opt.instrumentId}`}>
										自选 · {opt.label}
									</option>
								))}
							</optgroup>
						)}
					</select>
					{benchmarkStatusNote && (
						<span data-testid="chart-benchmark-status" className="text-(--status-warn-fg)">
							{benchmarkStatusNote}
						</span>
					)}

					<SegmentedControl
						testId="chart-layout-mode"
						ariaLabel="图表布局模式"
						size="xs"
						value={layoutMode}
						onValueChange={onLayoutModeChange}
						options={[
							{ value: "single", label: "单图" },
							{ value: "1+2", label: "1+2 主从" },
						]}
					/>

					<Button
						type="button"
						size="xs"
						variant={focusMode ? "default" : "outline"}
						aria-pressed={focusMode}
						data-testid="chart-focus-mode-btn"
						onClick={onToggleFocusMode}
					>
						{focusMode ? "退出专注 (F)" : "专注 (F)"}
					</Button>
				</div>
				{/* Hidden accessible metadata reflecting exact PIT contract for tests & screen readers */}
				<span className="sr-only">
					{minuteAdjustment ? `分钟复权：${minuteAdjustment} · 日线` : ""}复权：{adjustment}
					{knowledgeCutoff ? ` · 可得截止 ${knowledgeCutoff}` : ""}
					{publicationCutoff ? ` · 发布截止 ${publicationCutoff}` : ""}
					{sourceIdentities ? ` · ${sourceIdentities}` : ""}
					{!hasActionableDiagnostic && availabilityNote ? ` · ${availabilityNote}` : ""}
					{!hasActionableDiagnostic && overlayExportNote ? ` · ${overlayExportNote}` : ""}
				</span>

				{degradedSource && (
					<span
						data-testid="intraday-degraded-source-badge"
						className="rounded-(--radius-2) bg-(--status-warn-bg) px-1.5 py-0.5 font-data text-(--status-warn-fg)"
					>
						降级源：{degradedSource}
					</span>
				)}

				{replaySupported && (
					<div className="ml-auto flex items-center gap-1">
						<Button
							type="button"
							size="xs"
							variant={replayActive ? "default" : "outline"}
							aria-pressed={replayActive}
							data-testid="instrument-bar-replay-toggle"
							onClick={onToggleReplay}
						>
							{replayActive ? `逐根推演 (${replayCutoffIndex + 1}/${replayTotalBars}) · Esc 退出` : "逐根推演"}
						</Button>
						{replayActive && (
							<>
								<Button
									type="button"
									size="xs"
									variant="outline"
									aria-label="上一根 K 线"
									disabled={!replayCanStepBack}
									onClick={() => onStepReplay(-1)}
								>
									[
								</Button>
								<Button
									type="button"
									size="xs"
									variant="outline"
									aria-label="下一根 K 线"
									disabled={!replayCanStepForward}
									onClick={() => onStepReplay(1)}
								>
									]
								</Button>
							</>
						)}
					</div>
				)}
			</div>
		</div>
	);
}
