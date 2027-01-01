import { useEffect, useMemo, useRef, useState } from "react";
import { ChartCockpit, type CockpitSeriesSpec } from "@/components/chart";
import {
	CorrelationMatrixGrid,
	DeviationBar,
	DittoTable,
	type DittoTableColumn,
	HoldingDecayZeroBars,
	StatHeatmapGrid,
} from "@/components/data";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import type { ConcentrationAblationResponse, StudyValidationScopeLiteral } from "@/entities/query-clock";
import {
	type AnnualIcRow,
	type CombineMethodParam,
	type DropOneContribution,
	EVALUATION_COST_BPS,
	type FactorCombineResult,
	type FactorCorrelationResult,
	type FactorCrossSectionEntry,
	type FactorEvaluateResult,
	type MacroRegimeDimensionParam,
	type StrategyBlock2Draft,
} from "../api/factor-lab";
import { FactorMonthlyIcSlider } from "./factor-monthly-ic-slider";
import { FactorResearchQuestionsPanel } from "./factor-research-questions-panel";
import { RollingRidgeWeightsChart } from "./rolling-ridge-weights-chart";
import type { ScratchpadEntry } from "./scratchpad-storage";
import type { StudyProcessing } from "./study-evaluation";

export interface FactorQuickChartSelection {
	readonly instrumentId: number;
	readonly tsCode: string;
	readonly name: string;
	readonly industry: string;
	readonly factorValue: number;
	readonly close: number | null;
	readonly circMv: number | null;
	readonly pctChange: number | null;
	readonly latestDate: string | null;
}

export interface FactorQuadrantDiagnosticsProps {
	readonly result: FactorEvaluateResult;
	readonly onSelectHorizon: (horizon: number) => void;
	readonly scratchpad: readonly ScratchpadEntry[];
	readonly onRestoreScratchpad: (entry: ScratchpadEntry) => void;
	readonly excludedMonths: readonly string[];
	readonly toggleExclusion: (month: string) => void;
	readonly pinnedMonth: string | null;
	readonly setPinnedMonth: (month: string | null) => void;
	readonly diagnosticsTab: "primary" | "secondary";
	readonly onDiagnosticsTabChange: (tab: "primary" | "secondary") => void;
	readonly activeBottomTab: "scratchpad" | "cross-section" | "combiner";
	readonly onBottomTabChange: (tab: "scratchpad" | "cross-section" | "combiner") => void;
	readonly candidateFactors: readonly { readonly name: string; readonly expression: string }[];
	readonly correlationResult: FactorCorrelationResult | null;
	readonly correlationPending: boolean;
	readonly correlationError?: string | null;
	readonly onRunCorrelation: (factors: readonly { readonly name: string; readonly expression: string }[]) => void;
	readonly combineResult: FactorCombineResult | null;
	readonly combinePending: boolean;
	readonly combineError?: string | null;
	readonly onRunCombine: (
		factors: readonly { readonly name: string; readonly expression: string }[],
		method: CombineMethodParam,
	) => void;
	readonly onSendBlock2Draft: (draft: StrategyBlock2Draft) => void;
	readonly onOpenQuickChart?: (selection: FactorQuickChartSelection) => void;
	readonly presetKey?: string | undefined;
	readonly assetClass?: "stock" | "etf" | undefined;
	readonly universeScope: string;
	readonly processing: StudyProcessing;
	readonly startDate?: string | undefined;
	readonly endDate?: string | undefined;
	readonly validationTarget?: string;
	readonly onValidationTargetChange?: (target: string) => void;
	readonly regimeHighlight?: string | null | undefined;
	readonly onRegimeHighlightChange?: ((regime: string | null) => void) | undefined;
	readonly observationMonth?: string | null | undefined;
	readonly onObservationMonthChange?: ((ym: string) => void) | undefined;
	readonly autoFocusTargetMonth?: string | null | undefined;
	readonly validationScope?: StudyValidationScopeLiteral | undefined;
	readonly onValidationScopeChange?: ((scope: StudyValidationScopeLiteral) => void) | undefined;
	readonly ablationActive?: boolean | undefined;
	readonly ablationResult?: ConcentrationAblationResponse | null | undefined;
	readonly onAblationChange?: ((active: boolean, data: ConcentrationAblationResponse | null) => void) | undefined;
	readonly onOpenFalsifiedArchive?: (() => void) | undefined;
	readonly onNavigateToStrategyLibrary?: (() => void) | undefined;
	readonly regimeDimension?: MacroRegimeDimensionParam | undefined;
	readonly onRegimeDimensionChange?: ((dimension: MacroRegimeDimensionParam) => void) | undefined;
}

const MACRO_REGIME_DIMENSIONS: readonly { readonly id: MacroRegimeDimensionParam; readonly label: string }[] = [
	{ id: "erp", label: "ERP" },
	{ id: "net_liquidity", label: "净流动性" },
	{ id: "breadth", label: "市场宽度" },
	{ id: "volatility", label: "波动率" },
] as const;

const QUANTILE_COLORS = [
	"var(--chart-quantile-1)",
	"var(--chart-quantile-2)",
	"var(--chart-quantile-3)",
	"var(--chart-quantile-4)",
	"var(--chart-quantile-5)",
] as const;

const MONTHS = ["1月", "2月", "3月", "4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月"] as const;

function dateToUnix(iso: string): number {
	return Math.floor(Date.parse(`${iso}T00:00:00Z`) / 1000);
}

function formatPct(value: number, digits = 2): string {
	const pct = value * 100;
	const sign = pct > 0 ? "+" : pct < 0 ? "−" : "";
	return `${sign}${Math.abs(pct).toFixed(digits)}%`;
}

function formatSigned(value: number, digits = 3): string {
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	return `${sign}${Math.abs(value).toFixed(digits)}`;
}

export function FactorQuadrantDiagnostics({
	result,
	onSelectHorizon,
	scratchpad,
	onRestoreScratchpad,
	excludedMonths,
	toggleExclusion,
	pinnedMonth,
	setPinnedMonth,
	diagnosticsTab,
	onDiagnosticsTabChange,
	activeBottomTab,
	onBottomTabChange,
	candidateFactors,
	correlationResult,
	correlationPending,
	correlationError = null,
	onRunCorrelation,
	combineResult,
	combinePending,
	combineError = null,
	onRunCombine,
	onSendBlock2Draft,
	onOpenQuickChart,
	presetKey = "custom-factor",
	assetClass = "stock",
	universeScope,
	processing,
	startDate = "2024-01-01",
	endDate = "2026-10-15",
	validationTarget = "急跌",
	onValidationTargetChange,
	regimeHighlight = null,
	onRegimeHighlightChange,
	observationMonth = null,
	onObservationMonthChange,
	autoFocusTargetMonth = null,
	validationScope = "all_target_regime",
	onValidationScopeChange,
	ablationActive = false,
	ablationResult = null,
	onAblationChange,
	onOpenFalsifiedArchive,
	onNavigateToStrategyLibrary,
	regimeDimension = "erp",
	onRegimeDimensionChange,
}: FactorQuadrantDiagnosticsProps) {
	const [hoverMonth, setHoverMonth] = useState<string | null>(null);
	const [crossSectionSide, setCrossSectionSide] = useState<"top" | "bottom">("top");
	const [activeHoldingKey, setActiveHoldingKey] = useState<string | null>(null);
	const [compareScratchpadId, setCompareScratchpadId] = useState<string | null>(null);
	const [combineMethod, setCombineMethod] = useState<CombineMethodParam>("icir_weighted");
	const [selectedFactorNames, setSelectedFactorNames] = useState<readonly string[]>(() =>
		candidateFactors.slice(0, 3).map((item) => item.name),
	);
	const userCustomizedFactorsRef = useRef(false);
	const [block2SentNotice, setBlock2SentNotice] = useState(false);

	// Keep selected factors synced when candidate pool changes (e.g., async preset load or asset-class switch)
	// without inverting manual user toggles.
	useEffect(() => {
		const validNames = new Set(candidateFactors.map((item) => item.name));
		setSelectedFactorNames((prev) => {
			const kept = prev.filter((name) => validNames.has(name));
			if (!userCustomizedFactorsRef.current && kept.length < 2) {
				return candidateFactors.slice(0, 3).map((item) => item.name);
			}
			return kept;
		});
	}, [candidateFactors]);

	// Quadrant ①: IC / Rolling IR dual-axis series + Monthly IC StatHeatmapGrid
	const icChartSeries = useMemo<readonly CockpitSeriesSpec[]>(() => {
		const icBars = result.icSeries.map((pt) => ({
			time: dateToUnix(pt.tradeDate),
			close: pt.ic,
			volume: null,
		}));
		const irBars = result.icSeries.map((pt) => ({
			time: dateToUnix(pt.tradeDate),
			close: pt.rollingIr,
			volume: null,
		}));
		return [
			{
				id: "rank-ic",
				label: "日 Rank IC",
				color: "var(--chart-run-1)",
				lineWidth: 2,
				bars: icBars,
				format: (v) => formatSigned(v, 3),
			},
			{
				id: "rolling-ir",
				label: "滚动 IR",
				color: "var(--chart-run-2)",
				lineStyle: "dashed",
				lineWidth: 2,
				priceScaleId: "left",
				bars: irBars,
				format: (v) => formatSigned(v, 2),
			},
		];
	}, [result.icSeries]);

	const monthlyHeatmap = useMemo(() => {
		const years = [...new Set(result.monthlyIc.map((item) => item.year))].sort((a, b) => b - a);
		const byKey = new Map(result.monthlyIc.map((item) => [`${item.year}-${item.month}`, item]));
		const cells = years.map((year) =>
			Array.from({ length: 12 }, (_, idx) => {
				const item = byKey.get(`${year}-${idx + 1}`);
				return item
					? { value: item.meanIc, displayText: formatSigned(item.meanIc, 3), detail: `${item.days} 交易日` }
					: { value: null, displayText: "—", detail: "无样本" };
			}),
		);
		return { rowLabels: years.map(String), cells };
	}, [result.monthlyIc]);

	// Quadrant ②: Q1..Q5 + Long-only Excess & Net Excess NAV
	const monthEnds = useMemo(() => {
		// The service computes each month from the last finite top-quantile NAV.
		const prices = result.quantileNav["5"] ?? result.quantileNav["Q5"];
		const ends = new Map<string, string>();
		result.dates.forEach((date, index) => {
			if (Number.isFinite(prices?.[index])) ends.set(date.slice(0, 7), date);
		});
		return ends;
	}, [result.dates, result.quantileNav]);
	const quantileChartSeries = useMemo<readonly CockpitSeriesSpec[]>(() => {
		const times = result.dates.map(dateToUnix);
		const specs: CockpitSeriesSpec[] = Object.entries(result.quantileNav).map(([key, values], index) => ({
			id: `quantile-${key}`,
			label: /^\d+$/.test(key) ? `Q${key}` : key,
			color: QUANTILE_COLORS[index % QUANTILE_COLORS.length] ?? QUANTILE_COLORS[0],
			lineWidth: index === Object.keys(result.quantileNav).length - 1 ? 2 : 1,
			bars: times.map((time, idx) => ({ time, close: values[idx] ?? null, volume: null })),
			format: (v) => v.toFixed(3),
		}));
		if (result.longOnlyExcessNav.length === times.length) {
			specs.push({
				id: "long-only-excess",
				label: "纯多头超额",
				color: "var(--chart-ls-spread)",
				lineWidth: 2,
				bars: times.map((time, idx) => ({ time, close: result.longOnlyExcessNav[idx] ?? null, volume: null })),
				format: (v) => v.toFixed(3),
			});
		}
		if (result.longOnlyNetExcessNav.length === times.length) {
			specs.push({
				id: "long-only-net-excess",
				label: "扣费净超额",
				color: "var(--chart-run-1)",
				lineStyle: "dashed",
				lineWidth: 2,
				bars: times.map((time, idx) => ({ time, close: result.longOnlyNetExcessNav[idx] ?? null, volume: null })),
				format: (v) => v.toFixed(3),
			});
		}
		if (ablationActive && ablationResult && ablationResult.ablation.curve_points.length > 0) {
			specs.push({
				id: "q5-top2-ablated",
				label: "压力 Q5（去最佳两月）",
				color: "var(--status-warn-fg)",
				lineStyle: "dotted",
				lineWidth: 2,
				bars: ablationResult.ablation.curve_points.flatMap((pt) => {
					const end = monthEnds.get(pt.month);
					return end ? [{ time: dateToUnix(end), close: pt.ablated_q5_nav, volume: null }] : [];
				}),
				format: (v) => v.toFixed(3),
			});
		}
		return specs;
	}, [
		ablationActive,
		ablationResult,
		monthEnds,
		result.dates,
		result.longOnlyExcessNav,
		result.longOnlyNetExcessNav,
		result.quantileNav,
	]);

	// Quadrant ③: Macro Regime IC StatHeatmapGrid
	const regimeHeatmap = useMemo(() => {
		const rowLabels = result.regimeIc.map((r) => r.regime);
		const cells = result.regimeIc.map((r) => [
			{ value: r.meanIc, displayText: formatSigned(r.meanIc, 3), detail: `${r.days} 日` },
			{ value: r.icIr, displayText: formatSigned(r.icIr, 2), detail: `${r.days} 日` },
			{ value: r.longOnlyExcessAnnual, displayText: formatPct(r.longOnlyExcessAnnual, 1), detail: `${r.days} 日` },
		]);
		return { rowLabels, cells };
	}, [result.regimeIc]);

	// Active factors selected for Correlation / Combiner (strictly reflects user's selectedFactorNames)
	const effectiveFactors = useMemo(() => {
		const byName = new Map(candidateFactors.map((f) => [f.name, f]));
		return selectedFactorNames
			.map((name) => byName.get(name))
			.filter((f): f is { name: string; expression: string } => Boolean(f));
	}, [candidateFactors, selectedFactorNames]);

	const toggleCandidateFactor = (name: string) => {
		userCustomizedFactorsRef.current = true;
		setSelectedFactorNames((prev) => {
			if (prev.includes(name)) return prev.filter((item) => item !== name);
			if (prev.length >= 6) return prev;
			return [...prev, name];
		});
	};

	const holdings = crossSectionSide === "top" ? result.topHoldings : result.bottomHoldings;
	const holdingsColumns = useMemo<readonly DittoTableColumn<FactorCrossSectionEntry>[]>(
		() => [
			{
				id: "tsCode",
				header: "标的",
				alwaysVisible: true,
				sortable: true,
				sortKey: "tsCode",
				render: (r) => (
					<div className="flex items-center gap-1.5">
						<span className="font-data font-medium text-(--color-foreground)">{r.tsCode}</span>
						<span className="truncate text-(--color-foreground-secondary)">{r.name}</span>
					</div>
				),
			},
			{
				id: "industry",
				header: "申万行业",
				sortable: true,
				sortKey: "industry",
				render: (r) => <span>{r.industry || "—"}</span>,
			},
			{
				id: "factorValue",
				header: "因子得分",
				numeric: true,
				sortable: true,
				alwaysVisible: true,
				sortKey: "factorValue",
				render: (r) => <span className="font-data font-medium tabular-nums">{formatSigned(r.factorValue, 3)}</span>,
			},
			{
				id: "close",
				header: "收盘价",
				numeric: true,
				sortable: true,
				sortKey: "close",
				render: (r) => <span className="font-data tabular-nums">{r.close !== null ? r.close.toFixed(2) : "—"}</span>,
			},
			{
				id: "pctChange",
				header: "当日涨跌",
				numeric: true,
				sortable: true,
				sortKey: "pctChange",
				render: (r) => {
					if (r.pctChange === null) return <span>—</span>;
					const cls =
						r.pctChange > 0
							? "text-(--color-market-up)"
							: r.pctChange < 0
								? "text-(--color-market-down)"
								: "text-(--color-market-flat)";
					return (
						<span className={`font-data tabular-nums ${cls}`}>
							{r.pctChange > 0 ? "+" : r.pctChange < 0 ? "−" : ""}
							{Math.abs(r.pctChange).toFixed(2)}%
						</span>
					);
				},
			},
			{
				id: "circMv",
				header: "流通市值(亿)",
				numeric: true,
				sortable: true,
				sortKey: "circMv",
				render: (r) => (
					<span className="font-data tabular-nums">{r.circMv !== null ? (r.circMv / 1e8).toFixed(1) : "—"}</span>
				),
			},
		],
		[],
	);

	const scratchpadColumns = useMemo<readonly DittoTableColumn<ScratchpadEntry>[]>(
		() => [
			{
				id: "expression",
				header: "表达式",
				alwaysVisible: true,
				render: (r) => (
					<span className="block max-w-md truncate font-mono text-xs text-(--color-foreground)" title={r.expression}>
						{r.expression}
					</span>
				),
			},
			{
				id: "meanRankIc",
				header: "Rank IC",
				numeric: true,
				sortable: true,
				sortKey: "meanRankIc",
				render: (r) => <span className="font-data tabular-nums">{formatSigned(r.meanRankIc, 3)}</span>,
			},
			{
				id: "icIr",
				header: "ICIR",
				numeric: true,
				sortable: true,
				sortKey: "icIr",
				render: (r) => <span className="font-data tabular-nums">{formatSigned(r.icIr, 2)}</span>,
			},
			{
				id: "netExcess",
				header: "扣费净超额",
				numeric: true,
				sortable: true,
				sortKey: "longOnlyNetExcessAnnual",
				render: (r) => <span className="font-data tabular-nums">{formatPct(r.longOnlyNetExcessAnnual, 1)}</span>,
			},
			{
				id: "turnover",
				header: "换手率",
				numeric: true,
				sortable: true,
				sortKey: "avgTopTurnover",
				render: (r) => <span className="font-data tabular-nums">{(r.avgTopTurnover * 100).toFixed(1)}%</span>,
			},
			{
				id: "elapsed",
				header: "耗时",
				numeric: true,
				sortKey: "elapsedMs",
				render: (r) => <span className="font-data tabular-nums">{(r.elapsedMs / 1000).toFixed(2)}s</span>,
			},
			{
				id: "actions",
				header: "操作",
				alwaysVisible: true,
				render: (r) => (
					<div className="flex items-center gap-1">
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid={`scratchpad-restore-${r.id}`}
							onClick={() => onRestoreScratchpad(r)}
						>
							回退恢复
						</Button>
						<Button
							type="button"
							size="xs"
							variant={compareScratchpadId === r.id ? "default" : "outline"}
							onClick={() => setCompareScratchpadId((prev) => (prev === r.id ? null : r.id))}
						>
							对比
						</Button>
					</div>
				),
			},
		],
		[compareScratchpadId, onRestoreScratchpad],
	);

	const dropOneColumns = useMemo<readonly DittoTableColumn<DropOneContribution>[]>(
		() => [
			{
				id: "factorName",
				header: "因子",
				alwaysVisible: true,
				sortable: true,
				sortKey: "factorName",
				render: (r) => <span className="font-mono font-medium">{r.factorName}</span>,
			},
			{
				id: "weight",
				header: "权重",
				numeric: true,
				sortable: true,
				sortKey: "weight",
				render: (r) => <span className="font-data tabular-nums">{(r.weight * 100).toFixed(1)}%</span>,
			},
			{
				id: "deltaIc",
				header: "ΔIC (剔除边际)",
				numeric: true,
				sortable: true,
				alwaysVisible: true,
				sortKey: "deltaIc",
				render: (r) => <span className="font-data font-medium tabular-nums">{formatSigned(r.deltaIc, 4)}</span>,
			},
			{
				id: "deltaIr",
				header: "ΔIR",
				numeric: true,
				sortable: true,
				sortKey: "deltaIr",
				render: (r) => <span className="font-data tabular-nums">{formatSigned(r.deltaIr, 3)}</span>,
			},
			{
				id: "deltaExcess",
				header: "Δ纯多头超额",
				numeric: true,
				sortable: true,
				sortKey: "deltaLongOnlyExcess",
				render: (r) => <span className="font-data tabular-nums">{formatPct(r.deltaLongOnlyExcess, 2)}</span>,
			},
		],
		[],
	);

	const annualIcColumns = useMemo<readonly DittoTableColumn<AnnualIcRow>[]>(
		() => [
			{
				id: "year",
				header: "自然年",
				alwaysVisible: true,
				sortable: true,
				sortKey: "year",
				render: (r) => <span className="font-data font-semibold tabular-nums">{r.year}</span>,
			},
			{
				id: "meanIc",
				header: "年度 Rank IC",
				numeric: true,
				sortable: true,
				alwaysVisible: true,
				sortKey: "meanIc",
				render: (r) => <span className="font-data font-medium tabular-nums">{formatSigned(r.meanIc, 3)}</span>,
			},
			{
				id: "icIr",
				header: "年度 ICIR",
				numeric: true,
				sortable: true,
				alwaysVisible: true,
				sortKey: "icIr",
				render: (r) => <span className="font-data tabular-nums">{formatSigned(r.icIr, 2)}</span>,
			},
			{
				id: "hitRate",
				header: "IC 胜率",
				numeric: true,
				sortable: true,
				sortKey: "hitRate",
				render: (r) => <span className="font-data tabular-nums">{(r.hitRate * 100).toFixed(1)}%</span>,
			},
			{
				id: "days",
				header: "交易日数",
				numeric: true,
				sortable: true,
				sortKey: "days",
				render: (r) => <span className="font-data text-(--color-foreground-secondary) tabular-nums">{r.days}</span>,
			},
		],
		[],
	);

	const comparedEntry = scratchpad.find((item) => item.id === compareScratchpadId) ?? null;

	return (
		<div className="space-y-2" data-testid="factor-quadrant-diagnostics">
			{/* View switcher + compact KPI summary strip */}
			<div className="flex flex-wrap items-center justify-between gap-2">
				<SegmentedControl<"primary" | "secondary">
					testId="factor-diagnostics-view-tabs"
					ariaLabel="因子诊断视图切换"
					size="xs"
					value={diagnosticsTab}
					onValueChange={onDiagnosticsTabChange}
					options={[
						{ value: "primary", label: "核心核验", testId: "factor-view-tab-primary" },
						{ value: "secondary", label: "回归与稳定性", testId: "factor-view-tab-secondary" },
					]}
				/>
				<section
					aria-label="因子核心诊断指标"
					className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 pr-2 font-data text-xs tabular-nums text-(--color-foreground-secondary)"
				>
					<span>
						Rank IC <strong className="text-(--color-foreground)">{formatSigned(result.meanRankIc, 4)}</strong> (t=
						{result.icTStat.toFixed(2)})
					</span>
					<span>
						ICIR <strong className="text-(--color-foreground)">{formatSigned(result.icIr, 2)}</strong>
					</span>
					<span>
						年化超额 <strong className="text-(--color-foreground)">{formatPct(result.longOnlyExcessAnnual, 2)}</strong>
					</span>
					<span>
						扣费净超额{" "}
						<strong className="text-(--color-foreground)">{formatPct(result.longOnlyNetExcessAnnual, 2)}</strong>
					</span>
					<span>
						换手 <strong className="text-(--color-foreground)">{(result.avgTopTurnover * 100).toFixed(1)}%</strong>
					</span>
					<span>
						单调性 <strong className="text-(--color-foreground)">{result.monotonicity.toFixed(2)}</strong>
					</span>
				</section>
			</div>

			{diagnosticsTab === "primary" && (
				<div className="grid grid-cols-1 gap-2.5 lg:grid-cols-[minmax(0,62fr)_minmax(0,38fr)]">
					{/* Left 62%: Adjacent context strip + 3 Core First-Screen Charts (Q1-Q5 NAV + Monthly Rank IC Slider + Holding Decay) */}
					<div className="space-y-1.5">
						<div
							data-testid="factor-chart-adjacent-context"
							className="flex flex-wrap items-center gap-x-2.5 gap-y-1 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) px-2.5 py-1 text-xs text-(--text-secondary)"
						>
							<span className="font-medium text-(--text-primary)">问题：{validationTarget}时失效月数</span>
							<span className="font-data">池 {universeScope}</span>
							<span>方向：高分做多 Q5</span>
							<span className="font-data tabular-nums">成本 {EVALUATION_COST_BPS} bps</span>
							<span className="text-(--text-tertiary)">图例：Q1–Q5 分位 · 虚线扣费净超额 · 实线纯多头超额</span>
						</div>
						<ChartCockpit
							chartId="factor-lab-quantiles"
							rangeId="factor-lab-shared"
							ariaLabel={`${assetClass === "etf" ? "ETF" : "A 股"}分位净值与纯多头扣费净超额曲线`}
							series={quantileChartSeries}
							height={136}
							showRightEndLabels
							identity={{
								dataSourceName: `factor-lab-quantiles · H=${result.holdingPeriod}d`,
								asOfIso: result.latestDate,
								period: `${result.nDates} 交易日`,
							}}
						/>
						{onObservationMonthChange && (
							<FactorMonthlyIcSlider
								onHoverMonth={setHoverMonth}
								onPinMonth={setPinnedMonth}
								monthlyIc={result.monthlyIc}
								regimeNames={result.regimeIc.map((r) => r.regime)}
								regimeHighlight={regimeHighlight}
								observationMonth={observationMonth}
								hoverMonth={hoverMonth}
								pinnedMonth={pinnedMonth}
								onObservationMonthChange={onObservationMonthChange}
								autoFocusTargetMonth={autoFocusTargetMonth}
							/>
						)}
						<div className="space-y-1">
							<HoldingDecayZeroBars
								title="多期持有 IC 衰减（共用零基线）"
								subtitle={`当前 H=${result.holdingPeriod}d`}
								items={result.horizonDecay.map((pt) => ({
									key: String(pt.horizon),
									label: `${pt.horizon}d`,
									value: pt.meanIc,
									formattedValue: formatSigned(pt.meanIc, 3),
									emphasis: pt.horizon === result.holdingPeriod ? "accent" : "default",
								}))}
								activeKey={String(result.holdingPeriod)}
								onSelect={(key) => onSelectHorizon(Number(key))}
								testId="factor-horizon-decay-zero-bars"
							/>
							<div className="flex flex-wrap gap-1.5">
								{result.horizonDecay.map((pt) => {
									const active = pt.horizon === result.holdingPeriod;
									return (
										<button
											key={pt.horizon}
											type="button"
											aria-pressed={active}
											data-testid={`factor-decay-horizon-${pt.horizon}`}
											onClick={() => onSelectHorizon(pt.horizon)}
											className={`rounded-(--radius-sm) border px-2 py-0.5 font-data text-xs tabular-nums transition-colors ${
												active
													? "border-(--brand-accent) bg-(--color-surface-0) font-medium text-(--color-foreground)"
													: "border-(--color-border-subtle) bg-(--color-surface-0) text-(--color-foreground-secondary)"
											}`}
										>
											H={pt.horizon}d · IC {formatSigned(pt.meanIc, 3)} · IR {pt.icIr.toFixed(2)}
										</button>
									);
								})}
							</div>
						</div>
					</div>

					{/* Right 38%: Observation Month, Independent Regime Basis & Validation Scope Switches */}
					<div className="min-w-0">
						{onRegimeHighlightChange &&
						onObservationMonthChange &&
						onValidationScopeChange &&
						onAblationChange &&
						onValidationTargetChange &&
						onOpenFalsifiedArchive ? (
							<FactorResearchQuestionsPanel
								monthEnds={monthEnds}
								excludedMonths={excludedMonths}
								toggleExclusion={toggleExclusion}
								validationTarget={validationTarget}
								onValidationTargetChange={onValidationTargetChange}
								result={result}
								presetKey={presetKey}
								assetClass={assetClass}
								universeScope={universeScope}
								processing={processing}
								startDate={startDate}
								endDate={endDate}
								regimeHighlight={regimeHighlight}
								onRegimeHighlightChange={onRegimeHighlightChange}
								observationMonth={observationMonth}
								hoverMonth={hoverMonth}
								pinnedMonth={pinnedMonth}
								onObservationMonthChange={onObservationMonthChange}
								validationScope={validationScope}
								onValidationScopeChange={onValidationScopeChange}
								ablationActive={ablationActive}
								ablationResult={ablationResult}
								onAblationChange={onAblationChange}
								onOpenFalsifiedArchive={onOpenFalsifiedArchive}
								onNavigateToStrategyLibrary={onNavigateToStrategyLibrary}
							/>
						) : (
							<div className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs text-(--color-foreground-secondary)">
								当前样本 {result.nDates} 个交易日，日均截面 {Math.round(result.avgCrossSection)} 只标的。
							</div>
						)}
					</div>
				</div>
			)}

			{diagnosticsTab === "secondary" && (
				<div className="space-y-4">
					{/* Stage N4: Fama-MacBeth Newey-West HAC Card + Annual IC/IR Stability Matrix */}
					<div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
						<section
							aria-label="Fama-MacBeth Newey-West HAC 横截面检验"
							data-testid="factor-fama-macbeth-card"
							className="space-y-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs"
						>
							<div className="flex flex-wrap items-center justify-between gap-2">
								<h3 className="font-semibold text-(--color-foreground)">Fama-MacBeth 横截面回归 (Newey-West HAC)</h3>
								{result.famaMacbeth ? (
									<span
										className={`rounded-(--radius-xs) border px-1.5 py-0.5 font-data text-xs font-medium ${
											Math.abs(result.famaMacbeth.nwTStat) >= 2 && result.famaMacbeth.pValue < 0.05
												? "border-(--status-ok-fg)/40 bg-(--status-ok-bg) text-(--status-ok-fg)"
												: "border-(--status-warn-fg)/40 bg-(--status-warn-bg) text-(--status-warn-fg)"
										}`}
									>
										{Math.abs(result.famaMacbeth.nwTStat) >= 2 && result.famaMacbeth.pValue < 0.05
											? "HAC 显著 (|t|≥2)"
											: "HAC 未达显著门槛"}
									</span>
								) : null}
							</div>
							{result.famaMacbeth ? (
								<div className="space-y-2 font-data tabular-nums">
									<dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
										<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
											<dt className="font-sans text-(--color-foreground-secondary)">均值斜率</dt>
											<dd className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
												{formatSigned(result.famaMacbeth.meanSlope, 4)}
											</dd>
										</div>
										<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
											<dt className="font-sans text-(--color-foreground-secondary)">Newey-West t 值</dt>
											<dd className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
												{formatSigned(result.famaMacbeth.nwTStat, 2)}
											</dd>
										</div>
										<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
											<dt className="font-sans text-(--color-foreground-secondary)">双尾 p 值</dt>
											<dd className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
												{result.famaMacbeth.pValue.toFixed(4)}
											</dd>
										</div>
										<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
											<dt className="font-sans text-(--color-foreground-secondary)">有效横截面期数</dt>
											<dd className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
												{result.famaMacbeth.periods}
											</dd>
										</div>
									</dl>
									<p className="text-(--color-foreground-secondary)">
										HAC 滞后阶数 lag={result.famaMacbeth.nwLags} · 横截面平均 R²{" "}
										{(result.famaMacbeth.rSquaredAvg * 100).toFixed(2)}%
									</p>
								</div>
							) : (
								<p className="text-(--color-foreground-secondary)">
									当前区间横截面样本不足，暂无法计算 Fama-MacBeth Newey-West HAC 回归统计。
								</p>
							)}
						</section>

						<section
							aria-label="年度 IC/IR 稳定性矩阵"
							data-testid="factor-annual-ic-matrix"
							className="space-y-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs"
						>
							<div className="flex items-center justify-between gap-2">
								<h3 className="font-semibold text-(--color-foreground)">年度 IC / IR 稳定性矩阵</h3>
								<span className="font-data text-(--color-foreground-secondary) tabular-nums">
									覆盖 {result.annualIcMatrix.length} 个自然年
								</span>
							</div>
							<DittoTable
								tableId="factor-annual-ic-stability"
								caption="自然年 Rank IC 与 ICIR 稳定性"
								rows={result.annualIcMatrix}
								columns={annualIcColumns}
								getRowKey={(r) => String(r.year)}
								showPresetBar={false}
								emptyMessage="当前样本未跨自然年或无有效年度 IC 数据。"
							/>
						</section>
					</div>

					{/* Stage N3C: 3-Axis Decoupling Controls & 3 Inline Research Questions */}
					{onRegimeHighlightChange &&
						onObservationMonthChange &&
						onValidationScopeChange &&
						onAblationChange &&
						onValidationTargetChange &&
						onOpenFalsifiedArchive && (
							<FactorResearchQuestionsPanel
								monthEnds={monthEnds}
								excludedMonths={excludedMonths}
								toggleExclusion={toggleExclusion}
								validationTarget={validationTarget}
								onValidationTargetChange={onValidationTargetChange}
								result={result}
								presetKey={presetKey}
								assetClass={assetClass}
								universeScope={universeScope}
								processing={processing}
								startDate={startDate}
								endDate={endDate}
								regimeHighlight={regimeHighlight}
								onRegimeHighlightChange={onRegimeHighlightChange}
								observationMonth={observationMonth}
								hoverMonth={hoverMonth}
								pinnedMonth={pinnedMonth}
								onObservationMonthChange={onObservationMonthChange}
								validationScope={validationScope}
								onValidationScopeChange={onValidationScopeChange}
								ablationActive={ablationActive}
								ablationResult={ablationResult}
								onAblationChange={onAblationChange}
								onOpenFalsifiedArchive={onOpenFalsifiedArchive}
								onNavigateToStrategyLibrary={onNavigateToStrategyLibrary}
							/>
						)}

					{/* Quadrant ① & ② side-by-side on desktop */}
					<div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
						{/* Quadrant ①: IC / Rolling IR + Horizon Decay + Monthly IC Heatmap */}
						<div className="space-y-3" data-testid="factor-quadrant-ic">
							<ChartCockpit
								chartId="factor-lab-ic-ir"
								rangeId="factor-lab-shared"
								ariaLabel="因子日 Rank IC 与滚动 IR 双轴图"
								series={icChartSeries}
								height={240}
								showRightEndLabels
								identity={{
									dataSourceName: `factor-lab · ${result.dependencies.join(",") || "lake-v2"}`,
									asOfIso: result.latestDate,
									period: `H=${result.holdingPeriod}d`,
								}}
							/>

							{/* Multi-horizon Rank Decay (click horizon H to refresh quantiles) */}
							<div className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3">
								<div className="mb-2 flex flex-wrap items-center justify-between gap-2">
									<h3 className="text-xs font-semibold text-(--color-foreground)">
										多期秩衰减（点击任意持有期 H 即时联动刷新分位图）
									</h3>
									{result.rankAutocorrelation.length > 0 && (
										<span className="font-data text-xs text-(--color-foreground-secondary) tabular-nums">
											秩自相关：
											{result.rankAutocorrelation.map((pt) => `Lag${pt.lag} ${pt.autocorr.toFixed(2)}`).join(" · ")}
										</span>
									)}
								</div>
								<div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
									{result.horizonDecay.map((pt) => {
										const active = pt.horizon === result.holdingPeriod;
										return (
											<button
												key={pt.horizon}
												type="button"
												aria-pressed={active}
												data-testid={`factor-decay-horizon-${pt.horizon}`}
												onClick={() => onSelectHorizon(pt.horizon)}
												className={`rounded-(--radius-sm) border p-2 text-left transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
													active
														? "border-(--brand-accent) bg-(--color-surface-0)"
														: "border-(--color-border-subtle) bg-(--color-surface-0) hover:border-(--color-border)"
												}`}
											>
												<div className="flex items-center justify-between text-xs">
													<span className="font-data font-semibold text-(--color-foreground)">H={pt.horizon}d</span>
													<span className="font-data text-(--color-foreground-secondary) tabular-nums">
														IR {pt.icIr.toFixed(2)}
													</span>
												</div>
												<div className="mt-1 font-data text-sm font-semibold text-(--color-foreground) tabular-nums">
													IC {formatSigned(pt.meanIc, 3)}
												</div>
												<div className="font-data text-xs text-(--color-foreground-secondary) tabular-nums">
													超额 {formatPct(pt.longOnlyExcessAnnual, 1)}
												</div>
											</button>
										);
									})}
								</div>
							</div>

							{onObservationMonthChange && (
								<FactorMonthlyIcSlider
									onHoverMonth={setHoverMonth}
									onPinMonth={setPinnedMonth}
									monthlyIc={result.monthlyIc}
									regimeNames={result.regimeIc.map((r) => r.regime)}
									regimeHighlight={regimeHighlight}
									observationMonth={observationMonth}
									hoverMonth={hoverMonth}
									pinnedMonth={pinnedMonth}
									onObservationMonthChange={onObservationMonthChange}
									autoFocusTargetMonth={autoFocusTargetMonth}
								/>
							)}

							<HoldingDecayZeroBars
								title="多期持有 IC 衰减（共用零基线）"
								subtitle={`当前 H=${result.holdingPeriod}d`}
								items={result.horizonDecay.map((pt) => ({
									key: String(pt.horizon),
									label: `${pt.horizon}d`,
									value: pt.meanIc,
									formattedValue: formatSigned(pt.meanIc, 3),
									emphasis: pt.horizon === result.holdingPeriod ? "accent" : "default",
								}))}
								activeKey={String(result.holdingPeriod)}
								onSelect={(key) => onSelectHorizon(Number(key))}
								testId="factor-horizon-decay-zero-bars"
							/>

							<StatHeatmapGrid
								title="月度 Rank IC 热图"
								ariaLabel="月度 Rank IC 统计热图（深蓝负、中性灰 0.000、暖琥珀正）"
								rowHeaderLabel="年度"
								rowLabels={monthlyHeatmap.rowLabels}
								colLabels={MONTHS}
								cells={monthlyHeatmap.cells}
								testId="factor-monthly-ic-heatmap"
							/>
						</div>

						{/* Quadrant ②: Long-Only Top Excess + Net Excess + Q1-Q5 Monotonicity */}
						<div className="space-y-3" data-testid="factor-quadrant-quantiles">
							<ChartCockpit
								chartId="factor-lab-quantiles"
								rangeId="factor-lab-shared"
								ariaLabel={`${assetClass === "etf" ? "ETF" : "A 股"}分位净值与纯多头扣费净超额曲线`}
								series={quantileChartSeries}
								height={280}
								showRightEndLabels
								identity={{
									dataSourceName: `factor-lab-quantiles · H=${result.holdingPeriod}d`,
									asOfIso: result.latestDate,
									period: `${result.nDates} 交易日`,
								}}
							/>

							{/* Q1-Q5 Monotonicity Bars (pure SVG, zero inline style) */}
							<section
								aria-label="Q1–Q5 分位年化收益单调性"
								className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
							>
								<div className="mb-2 flex items-center justify-between text-xs">
									<h3 className="font-semibold text-(--color-foreground)">Q1–Q5 分位单调性（共享零线，年化收益 %）</h3>
									<span className="font-data text-(--color-foreground-secondary) tabular-nums">
										单调性 {result.monotonicity.toFixed(2)} · 有效日均 {Math.round(result.avgCrossSection)} 只
									</span>
								</div>
								<ul className="space-y-1.5">
									{(() => {
										const maxAbs = Math.max(0.05, ...result.quantiles.map((q) => Math.abs(q.annualReturn)));
										return result.quantiles.map((q) => {
											const half = Math.min(1, Math.abs(q.annualReturn) / maxAbs) * 48;
											const rectX = q.annualReturn >= 0 ? 50 : 50 - half;
											const fill = q.annualReturn >= 0 ? "var(--color-market-up)" : "var(--color-market-down)";
											return (
												<li
													key={q.quantile}
													className="grid grid-cols-[3.5rem_minmax(0,1fr)_9.5rem] items-center gap-2 text-xs"
												>
													<span className="font-data font-medium text-(--color-foreground)">Q{q.quantile}</span>
													<svg
														viewBox="0 0 100 12"
														preserveAspectRatio="none"
														aria-hidden="true"
														className="h-3 w-full"
													>
														<rect x="0" y="3" width="100" height="6" rx="1" fill="var(--color-surface-strip)" />
														<rect x={rectX} y="2" width={Math.max(0.8, half)} height="8" rx="1" fill={fill} />
														<line x1="50" y1="0" x2="50" y2="12" stroke="var(--chart-zero-line)" strokeWidth="1" />
													</svg>
													<span className="text-right font-data text-xs tabular-nums">
														<strong
															className={
																q.annualReturn >= 0 ? "text-(--color-market-up)" : "text-(--color-market-down)"
															}
														>
															{formatPct(q.annualReturn, 2)}
														</strong>{" "}
														<span className="text-(--color-foreground-secondary)">({Math.round(q.avgCount)}只)</span>
													</span>
												</li>
											);
										});
									})()}
								</ul>
							</section>

							{/* Quadrant ③: Real 4-Quadrant Macro Regime IC Selector + StatHeatmapGrid */}
							<section
								aria-label="宏观四象限市场状态 IC 分段诊断"
								data-testid="factor-macro-regime-section"
								className="space-y-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs"
							>
								<div className="flex flex-wrap items-center justify-between gap-2">
									<fieldset
										aria-label="宏观 Regime 维度"
										className="inline-flex flex-wrap items-center gap-1 border-0 p-0"
									>
										<span className="mr-1 font-semibold text-(--color-foreground)">宏观维度：</span>
										{MACRO_REGIME_DIMENSIONS.map((dim) => {
											const active = (result.regimeDimension ?? regimeDimension) === dim.id;
											return (
												<button
													key={dim.id}
													type="button"
													aria-pressed={active}
													data-testid={`factor-regime-dim-${dim.id}`}
													onClick={() => onRegimeDimensionChange?.(dim.id)}
													className={`rounded-(--radius-sm) border px-2 py-0.5 transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
														active
															? "border-(--brand-accent) bg-(--color-surface-0) font-medium text-(--brand-accent)"
															: "border-(--color-border-subtle) text-(--color-foreground-secondary)"
													}`}
												>
													{dim.label}
												</button>
											);
										})}
									</fieldset>
									<span
										data-testid="factor-regime-source-badge"
										className={`rounded-(--radius-xs) border px-1.5 py-0.5 font-data text-xs font-medium ${
											result.regimeSource === "macro_quadrant"
												? "border-(--status-ok-fg)/40 bg-(--status-ok-bg) text-(--status-ok-fg)"
												: "border-(--status-warn-fg)/40 bg-(--status-warn-bg) text-(--status-warn-fg)"
										}`}
									>
										{result.regimeSource === "macro_quadrant" ? "真实宏观四象限" : "20日涨跌回退切片"}
									</span>
								</div>
								{(result.regimeSource === "return_20d_fallback" || result.regimeFallbackReason) && (
									<div
										role="status"
										data-testid="factor-regime-fallback-notice"
										className="rounded-(--radius-xs) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-2.5 py-1.5 text-xs text-(--status-warn-fg)"
									>
										{result.regimeFallbackReason ??
											"所选区间真实宏观状态数据覆盖不足，已自动回退至 20 日涨跌分段切片。"}
									</div>
								)}
								<StatHeatmapGrid
									title="宏观 / 市场 Regime 分段 IC 热图"
									ariaLabel="宏观 Regime 分段 IC 热图"
									rowHeaderLabel="状态"
									rowLabels={regimeHeatmap.rowLabels}
									colLabels={["Rank IC", "ICIR", "纯多头超额"]}
									cells={regimeHeatmap.cells}
									testId="factor-regime-ic-heatmap"
								/>
							</section>
						</div>
					</div>

					{/* Correlation Matrix trigger & grid */}
					<section
						aria-label="多因子相关性矩阵面板"
						className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
					>
						<div className="mb-2 flex flex-wrap items-center justify-between gap-2">
							<span className="text-xs font-semibold text-(--color-foreground)">
								多因子 Spearman 相关性诊断（已选 {effectiveFactors.length} 因子）
							</span>
							<Button
								type="button"
								size="xs"
								variant="outline"
								disabled={correlationPending || effectiveFactors.length < 2}
								data-testid="factor-run-correlation"
								onClick={() => onRunCorrelation(effectiveFactors)}
							>
								{correlationPending ? "计算相关性中…" : "计算 Spearman 相关性矩阵"}
							</Button>
						</div>
						{correlationError && (
							<p
								role="alert"
								data-testid="factor-correlation-error"
								className="mb-2 rounded-(--radius-xs) border border-(--color-risk-critical-fg) bg-(--color-surface-0) px-2.5 py-1.5 text-xs text-(--color-risk-critical-fg)"
							>
								相关性计算失败：{correlationError}
							</p>
						)}
						{correlationResult ? (
							<CorrelationMatrixGrid
								factorNames={correlationResult.factorNames}
								matrix={correlationResult.matrix}
								nDates={correlationResult.nDates}
								testId="factor-correlation-matrix"
							/>
						) : (
							<p className="text-xs text-(--color-foreground-secondary)">
								点击右侧按钮按当前掩码与预处理口径计算 2–6 个候选因子的日均截面 Spearman 相关性矩阵。
							</p>
						)}
					</section>

					{/* Quadrant ④: 3 High-Frequency Embedded Tabs (Scratchpad / Top-Bottom 20 / Multi-Factor Combiner) */}
					<section
						aria-label="高频研究扩展工作区"
						data-testid="factor-bottom-tabs"
						className="rounded-(--radius-md) border border-(--color-border) bg-(--color-surface-1)"
					>
						<div
							role="tablist"
							aria-label="因子实验室子工作面"
							className="flex flex-wrap border-b border-(--color-border-subtle) px-3"
						>
							{(
								[
									{ id: "cross-section", label: `今日截面 Top/Bottom 20 (${result.topHoldings.length})` },
									{ id: "scratchpad", label: `最近 20 次 Scratchpad (${scratchpad.length})` },
									{ id: "combiner", label: "轻量多因子合成器 (Drop-One)" },
								] as const
							).map((tab) => (
								<button
									key={tab.id}
									type="button"
									role="tab"
									aria-selected={activeBottomTab === tab.id}
									data-testid={`factor-subtab-${tab.id}`}
									onClick={() => onBottomTabChange(tab.id)}
									className={`border-b-2 px-3 py-2 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
										activeBottomTab === tab.id
											? "border-(--brand-accent) text-(--brand-accent)"
											: "border-transparent text-(--color-foreground-secondary) hover:text-(--color-foreground)"
									}`}
								>
									{tab.label}
								</button>
							))}
						</div>

						<div className="p-3">
							{activeBottomTab === "cross-section" && (
								<div className="space-y-3" data-testid="factor-cross-section-panel">
									<div className="flex flex-wrap items-center justify-between gap-2">
										<div className="inline-flex rounded-(--radius-sm) border border-(--color-border)">
											<button
												type="button"
												aria-pressed={crossSectionSide === "top"}
												data-testid="factor-cross-top-btn"
												onClick={() => setCrossSectionSide("top")}
												className={`px-2.5 py-1 text-xs font-medium ${
													crossSectionSide === "top"
														? "bg-(--brand-accent) text-(--brand-accent-fg)"
														: "bg-(--color-surface-0) text-(--color-foreground-secondary)"
												}`}
											>
												Top 20（做多候选）
											</button>
											<button
												type="button"
												aria-pressed={crossSectionSide === "bottom"}
												data-testid="factor-cross-bottom-btn"
												onClick={() => setCrossSectionSide("bottom")}
												className={`px-2.5 py-1 text-xs font-medium ${
													crossSectionSide === "bottom"
														? "bg-(--brand-accent) text-(--brand-accent-fg)"
														: "bg-(--color-surface-0) text-(--color-foreground-secondary)"
												}`}
											>
												Bottom 20（尾部过滤）
											</button>
										</div>
										<span className="text-xs text-(--color-foreground-secondary)">
											最新截面日 {result.latestDate ?? "—"} · 键盘 J/K 切换行，按 Space 打开联动 K 线快查分屏
										</span>
									</div>

									<DittoTable
										tableId={`factor-cross-section-${crossSectionSide}`}
										caption={`截面 ${crossSectionSide === "top" ? "Top 20" : "Bottom 20"} 实票`}
										rows={holdings}
										columns={holdingsColumns}
										getRowKey={(r) => String(r.instrumentId)}
										activeRowKey={activeHoldingKey}
										onActiveRowChange={(row) => setActiveHoldingKey(String(row.instrumentId))}
										onToggleQuickChart={(row) => {
											setActiveHoldingKey(String(row.instrumentId));
											onOpenQuickChart?.({
												...row,
												latestDate: result.latestDate,
											});
										}}
										onEnterRow={(row) => {
											setActiveHoldingKey(String(row.instrumentId));
											onOpenQuickChart?.({
												...row,
												latestDate: result.latestDate,
											});
										}}
										emptyMessage="当前截面无可展示实票。"
									/>

									<div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
										<DeviationBar
											title="申万一级行业偏离"
											items={result.industryDeviations}
											testId="factor-industry-deviation"
										/>
										<DeviationBar
											title="流通市值分档偏离"
											items={result.mcapDeviations}
											testId="factor-mcap-deviation"
										/>
									</div>
								</div>
							)}

							{activeBottomTab === "scratchpad" && (
								<div className="space-y-3" data-testid="factor-scratchpad-panel">
									{comparedEntry && (
										<div
											data-testid="factor-scratchpad-diff"
											className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-sm) border border-(--brand-accent) bg-(--color-surface-0) px-3 py-2 text-xs"
										>
											<span>
												当前结果 vs 历史草稿：ΔIC{" "}
												<strong className="font-data tabular-nums">
													{formatSigned(result.meanRankIc - comparedEntry.meanRankIc, 4)}
												</strong>{" "}
												· ΔIR{" "}
												<strong className="font-data tabular-nums">
													{formatSigned(result.icIr - comparedEntry.icIr, 2)}
												</strong>{" "}
												· Δ扣费净超额{" "}
												<strong className="font-data tabular-nums">
													{formatPct(result.longOnlyNetExcessAnnual - comparedEntry.longOnlyNetExcessAnnual, 2)}
												</strong>
											</span>
											<Button type="button" size="xs" variant="outline" onClick={() => setCompareScratchpadId(null)}>
												关闭对比
											</Button>
										</div>
									)}
									<DittoTable
										tableId="factor-scratchpad-history"
										caption="最近 20 次 Scratchpad 会话草稿"
										rows={scratchpad}
										columns={scratchpadColumns}
										getRowKey={(r) => r.id}
										emptyMessage="完成首次评估后将自动记录最近 20 次表达式与指标。"
									/>
								</div>
							)}

							{activeBottomTab === "combiner" && (
								<div className="space-y-3" data-testid="factor-combiner-panel">
									<div className="flex flex-wrap items-center justify-between gap-2">
										<div className="flex flex-wrap items-center gap-1.5 text-xs">
											<span className="font-medium text-(--color-foreground)">合成方式：</span>
											{(
												[
													{ id: "equal_weight", label: "等权" },
													{ id: "icir_weighted", label: "ICIR 加权" },
													{ id: "sequential_orthogonalize", label: "顺序正交化" },
													{ id: "rolling_ridge", label: "滚动岭回归 (Walk-Forward Ridge)" },
												] as const
											).map((m) => (
												<button
													key={m.id}
													type="button"
													aria-pressed={combineMethod === m.id}
													data-testid={`combiner-method-${m.id}`}
													onClick={() => setCombineMethod(m.id)}
													className={`rounded-(--radius-sm) border px-2 py-0.5 ${
														combineMethod === m.id
															? "border-(--brand-accent) bg-(--color-surface-0) font-medium text-(--brand-accent)"
															: "border-(--color-border-subtle) text-(--color-foreground-secondary)"
													}`}
												>
													{m.label}
												</button>
											))}
										</div>
										<Button
											type="button"
											size="xs"
											disabled={combinePending || effectiveFactors.length < 2}
											data-testid="factor-run-combine"
											onClick={() => onRunCombine(effectiveFactors, combineMethod)}
										>
											{combinePending ? "合成与 Drop-One 计算中…" : `运行合成（${effectiveFactors.length} 因子）`}
										</Button>
									</div>

									<div className="flex flex-wrap gap-1.5 text-xs">
										{candidateFactors.map((factor) => {
											const selected = selectedFactorNames.includes(factor.name);
											return (
												<button
													key={factor.name}
													type="button"
													aria-pressed={selected}
													data-testid={`combiner-pick-${factor.name}`}
													onClick={() => toggleCandidateFactor(factor.name)}
													className={`rounded-(--radius-sm) border px-2 py-0.5 font-mono ${
														selected
															? "border-(--brand-accent) bg-(--color-surface-0) text-(--brand-accent)"
															: "border-(--color-border-subtle) text-(--color-foreground-secondary)"
													}`}
												>
													{selected ? "✓ " : "+ "}
													{factor.name}
												</button>
											);
										})}
									</div>
									{effectiveFactors.length < 2 && (
										<p className="text-xs text-(--color-foreground-secondary)">
											至少勾选 2 个同赛道因子方可计算相关性或合成。
										</p>
									)}
									{combineError && (
										<p
											role="alert"
											data-testid="factor-combine-error"
											className="rounded-(--radius-xs) border border-(--color-risk-critical-fg) bg-(--color-surface-0) px-2.5 py-1.5 text-xs text-(--color-risk-critical-fg)"
										>
											多因子合成失败：{combineError}
										</p>
									)}

									{combineResult && (
										<div className="space-y-3" data-testid="factor-combine-result">
											<div className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-0) px-3 py-2 text-xs">
												<div className="flex flex-wrap items-center gap-4 font-data tabular-nums">
													<span>合成 IC {formatSigned(combineResult.compositeIc, 4)}</span>
													<span>合成 IR {formatSigned(combineResult.compositeIr, 2)}</span>
													<span>合成纯多头超额 {formatPct(combineResult.compositeLongOnlyExcess, 2)}</span>
													<span className="text-(--color-foreground-secondary)">样本 {combineResult.nDates} 日</span>
												</div>
												<Button
													type="button"
													size="xs"
													data-testid="factor-send-block2"
													onClick={() => {
														onSendBlock2Draft(combineResult.block2Draft);
														setBlock2SentNotice(true);
													}}
												>
													送入策略打分 Block 2 →
												</Button>
											</div>
											{block2SentNotice && (
												<div
													data-testid="factor-block2-sent-notice"
													className="rounded-(--radius-xs) border border-(--brand-accent) bg-(--color-surface-0) px-3 py-1.5 text-xs text-(--brand-accent)"
												>
													已保存多因子 Block 2 打分草稿并准备交接至策略库。
												</div>
											)}
											{combineResult.rollingWeights.length > 0 && (
												<RollingRidgeWeightsChart folds={combineResult.rollingWeights} />
											)}
											<DittoTable
												tableId="factor-drop-one-contributions"
												caption="Drop-One 边际贡献归因"
												rows={combineResult.dropOne}
												columns={dropOneColumns}
												getRowKey={(r) => r.factorName}
												emptyMessage="暂无边际贡献数据。"
											/>
										</div>
									)}
								</div>
							)}
						</div>
					</section>
				</div>
			)}
		</div>
	);
}
