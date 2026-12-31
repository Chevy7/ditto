import { useMutation } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { Button } from "@/components/ui/button";
import { useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { dateYearsBefore, isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import {
	type BlockBootstrapResult,
	type CostBreakevenStatus,
	type CostSensitivityPoint,
	type CostSensitivityResult,
	type RebalanceRobustnessGrade,
	type RebalanceTimingSensitivityResult,
	type RebalanceTimingSlot,
	type RobustnessAssetClass,
	type RobustnessPriceMode,
	type RobustnessRebalanceFreq,
	runBlockBootstrap,
	runCostSensitivity,
	runRebalanceTimingSensitivity,
} from "../api/backtest-robustness";

export interface BacktestRobustnessPanelProps {
	readonly runId: string;
	readonly strategyId?: string | null;
	readonly defaultStartDate?: string | null;
	readonly defaultEndDate?: string | null;
	readonly defaultRebalanceFreq?: string | null;
}

const GRADE_META: Readonly<Record<RebalanceRobustnessGrade, { readonly label: string; readonly cls: string }>> = {
	robust: {
		label: "稳健 · 无明显调仓日运气偏差",
		cls: "border-(--status-ok-fg)/40 bg-(--status-ok-bg) text-(--status-ok-fg)",
	},
	moderate: {
		label: "中度敏感 · 需留意调仓节奏",
		cls: "border-(--status-warn-fg)/40 bg-(--status-warn-bg) text-(--status-warn-fg)",
	},
	luck_sensitive: {
		label: "运气敏感 · 调仓日离散过高",
		cls: "border-(--status-danger-fg)/40 bg-(--status-danger-bg) text-(--status-danger-fg)",
	},
};

const BREAKEVEN_STATUS_LABEL: Readonly<Record<CostBreakevenStatus, string>> = {
	interpolated: "区间内盈亏平衡",
	extrapolated: "外推安全边际",
	already_negative: "基准成本已转负",
	insensitive: "对成本倍数不敏感",
};

const INPUT_CLS =
	"h-8 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data text-xs text-(--color-foreground) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

function normalizeRebalanceFreq(raw?: string | null): RobustnessRebalanceFreq {
	if (raw === "daily" || raw === "weekly" || raw === "monthly") return raw;
	return "weekly";
}

function CostSensitivitySvgChart({ result }: { readonly result: CostSensitivityResult }) {
	const containerRef = useRef<HTMLDivElement | null>(null);
	const [width, setWidth] = useState(620);

	useEffect(() => {
		const el = containerRef.current;
		if (!el) return;
		const measure = () => {
			const w = el.getBoundingClientRect().width;
			if (w > 120) setWidth(Math.max(280, Math.round(w)));
		};
		measure();
		if (typeof ResizeObserver === "undefined") return;
		const observer = new ResizeObserver(measure);
		observer.observe(el);
		return () => observer.disconnect();
	}, []);

	const height = 200;
	const padL = 48;
	const padR = 52;
	const padT = 18;
	const padB = 30;
	const plotW = width - padL - padR;
	const plotH = height - padT - padB;

	const geom = useMemo(() => {
		const pts = result.points;
		if (pts.length === 0) return null;
		const mults = pts.map((p) => p.multiplier);
		const xMin = Math.min(...mults);
		const xMax = Math.max(xMin + 0.5, ...mults);
		const sharpes = pts.map((p) => p.sharpe);
		const sMin = Math.min(0, ...sharpes);
		const sMax = Math.max(0.5, ...sharpes);
		const sSpan = Math.max(0.2, sMax - sMin);
		const ySMin = sMin - sSpan * 0.1;
		const ySMax = sMax + sSpan * 0.1;

		const rets = pts.map((p) => p.annualReturnPct);
		const rMin = Math.min(0, ...rets);
		const rMax = Math.max(5, ...rets);
		const rSpan = Math.max(2, rMax - rMin);
		const yRMin = rMin - rSpan * 0.1;
		const yRMax = rMax + rSpan * 0.1;

		const toX = (m: number) =>
			pts.length === 1 ? padL + plotW / 2 : padL + ((m - xMin) / Math.max(1e-6, xMax - xMin)) * plotW;
		const toYS = (s: number) => padT + ((ySMax - s) / Math.max(1e-6, ySMax - ySMin)) * plotH;
		const toYR = (r: number) => padT + ((yRMax - r) / Math.max(1e-6, yRMax - yRMin)) * plotH;

		const sharpeCoords = pts.map((p) => ({ x: toX(p.multiplier), y: toYS(p.sharpe), pt: p }));
		const retCoords = pts.map((p) => ({ x: toX(p.multiplier), y: toYR(p.annualReturnPct), pt: p }));

		const sTicks = [ySMin, (ySMin + ySMax) / 2, ySMax].map((v) => ({ v, y: toYS(v), label: v.toFixed(2) }));
		const rTicks = [yRMin, (yRMin + yRMax) / 2, yRMax].map((v) => ({ v, y: toYR(v), label: `${v.toFixed(1)}%` }));

		const breakevenX =
			result.breakevenCostMultiple !== null &&
			result.breakevenCostMultiple >= xMin &&
			result.breakevenCostMultiple <= xMax
				? toX(result.breakevenCostMultiple)
				: null;

		return {
			sharpeCoords,
			retCoords,
			sharpeLine: sharpeCoords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" "),
			retLine: retCoords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" "),
			zeroY: toYS(0),
			showZero: ySMin < 0 && ySMax > 0,
			sTicks,
			rTicks,
			breakevenX,
		};
	}, [plotH, plotW, result.breakevenCostMultiple, result.points]);

	if (!geom) return null;

	return (
		<div ref={containerRef} data-testid="backtest-cost-sensitivity-svg" className="space-y-1.5">
			<div className="flex flex-wrap items-center justify-between gap-2 text-xs">
				<span className="font-medium text-(--color-foreground)">成本倍数衰减曲线（左轴 Sharpe · 右轴年化收益 %）</span>
				<div className="flex items-center gap-3 text-(--color-foreground-secondary)">
					<span className="inline-flex items-center gap-1">
						<svg width="14" height="6" viewBox="0 0 14 6" aria-hidden="true">
							<line x1="0" y1="3" x2="14" y2="3" stroke="var(--chart-run-1)" strokeWidth="2.5" />
						</svg>
						Sharpe
					</span>
					<span className="inline-flex items-center gap-1">
						<svg width="14" height="6" viewBox="0 0 14 6" aria-hidden="true">
							<line x1="0" y1="3" x2="14" y2="3" stroke="var(--chart-run-5)" strokeWidth="2" strokeDasharray="3 2" />
						</svg>
						年化收益 %
					</span>
				</div>
			</div>

			<svg
				viewBox={`0 0 ${width} ${height}`}
				width="100%"
				height={height}
				role="img"
				aria-label="交易成本倍数 1x 至 3x 敏感度衰减曲线"
				className="block w-full rounded-(--radius-xs) bg-(--chart-bg)"
			>
				{geom.sTicks.map((t) => (
					<g key={`s-${t.label}`}>
						<line x1={padL} y1={t.y} x2={width - padR} y2={t.y} stroke="var(--chart-grid)" strokeWidth="1" />
						<text
							x={padL - 6}
							y={t.y + 3}
							textAnchor="end"
							fontSize="12"
							fill="var(--chart-run-1)"
							className="font-data"
						>
							{t.label}
						</text>
					</g>
				))}
				{geom.rTicks.map((t) => (
					<text
						key={`r-${t.label}`}
						x={width - padR + 6}
						y={t.y + 3}
						textAnchor="start"
						fontSize="12"
						fill="var(--chart-run-5)"
						className="font-data"
					>
						{t.label}
					</text>
				))}
				{geom.showZero && (
					<line
						x1={padL}
						y1={geom.zeroY}
						x2={width - padR}
						y2={geom.zeroY}
						stroke="var(--chart-zero-line)"
						strokeWidth="1"
						strokeDasharray="3 3"
					/>
				)}
				{geom.breakevenX !== null && (
					<line
						x1={geom.breakevenX}
						y1={padT}
						x2={geom.breakevenX}
						y2={height - padB}
						stroke="var(--status-danger-fg)"
						strokeWidth="1.5"
						strokeDasharray="4 3"
					/>
				)}
				{geom.sharpeCoords.length > 1 && (
					<polyline fill="none" stroke="var(--chart-run-1)" strokeWidth="2.2" points={geom.sharpeLine} />
				)}
				{geom.retCoords.length > 1 && (
					<polyline
						fill="none"
						stroke="var(--chart-run-5)"
						strokeWidth="2"
						strokeDasharray="4 3"
						points={geom.retLine}
					/>
				)}
				{geom.sharpeCoords.map((c) => (
					<g key={`pt-${c.pt.multiplier}`}>
						<circle cx={c.x} cy={c.y} r="3.5" fill="var(--chart-run-1)">
							<title>{`${c.pt.multiplier}× · Sharpe ${c.pt.sharpe.toFixed(2)} · 滑点 ${c.pt.baseSlippageBps.toFixed(1)}bps`}</title>
						</circle>
						<text
							x={c.x}
							y={height - 8}
							textAnchor="middle"
							fontSize="12"
							fill="var(--chart-axis-text)"
							className="font-data"
						>
							{c.pt.multiplier}×
						</text>
					</g>
				))}
				{geom.retCoords.map((c) => (
					<circle key={`ret-${c.pt.multiplier}`} cx={c.x} cy={c.y} r="3" fill="var(--chart-run-5)">
						<title>{`${c.pt.multiplier}× · 年化 ${c.pt.annualReturnPct.toFixed(2)}% · 拖累 ${c.pt.costDragPct.toFixed(2)}%`}</title>
					</circle>
				))}
			</svg>
		</div>
	);
}

export function BacktestRobustnessPanel({
	runId,
	strategyId = null,
	defaultStartDate = null,
	defaultEndDate = null,
	defaultRebalanceFreq = null,
}: BacktestRobustnessPanelProps) {
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const effectiveAsOf =
		clockMode === "historical" && clockAsOfDate && isValidIsoCalendarDate(clockAsOfDate) ? clockAsOfDate : null;

	const fallbackEnd = effectiveAsOf ?? new Date().toISOString().slice(0, 10);
	const [startDate, setStartDate] = useState(
		defaultStartDate && isValidIsoCalendarDate(defaultStartDate) ? defaultStartDate : dateYearsBefore(fallbackEnd, 2),
	);
	const [endDate, setEndDate] = useState(
		defaultEndDate && isValidIsoCalendarDate(defaultEndDate) ? defaultEndDate : fallbackEnd,
	);
	const [targetStrategyId, setTargetStrategyId] = useState(strategyId ?? "");
	const [expression, setExpression] = useState("");
	const [assetClass, setAssetClass] = useState<RobustnessAssetClass>("stock");
	const [rebalanceFreq, setRebalanceFreq] = useState<RobustnessRebalanceFreq>(() =>
		normalizeRebalanceFreq(defaultRebalanceFreq),
	);
	const [priceMode, setPriceMode] = useState<RobustnessPriceMode>("next_open");

	// Block Bootstrap deterministic parameters
	const [bootstrapSeed, setBootstrapSeed] = useState(42);
	const [blockSize, setBlockSize] = useState(10);
	const [nSamples, setNSamples] = useState(1000);

	// Results & errors
	const [timingResult, setTimingResult] = useState<RebalanceTimingSensitivityResult | null>(null);
	const [timingError, setTimingError] = useState<string | null>(null);
	const [costResult, setCostResult] = useState<CostSensitivityResult | null>(null);
	const [costError, setCostError] = useState<string | null>(null);
	const [bootstrapResult, setBootstrapResult] = useState<BlockBootstrapResult | null>(null);
	const [bootstrapError, setBootstrapError] = useState<string | null>(null);

	const timingAbortRef = useRef<AbortController | null>(null);
	const costAbortRef = useRef<AbortController | null>(null);
	const bootstrapAbortRef = useRef<AbortController | null>(null);

	useEffect(() => {
		if (!effectiveAsOf) return;
		if (endDate > effectiveAsOf) setEndDate(effectiveAsOf);
		if (startDate > effectiveAsOf) setStartDate(dateYearsBefore(effectiveAsOf, 1));
	}, [effectiveAsOf, endDate, startDate]);

	useEffect(
		() => () => {
			timingAbortRef.current?.abort();
			costAbortRef.current?.abort();
			bootstrapAbortRef.current?.abort();
		},
		[],
	);

	const resolveClampedWindow = () => {
		const clampedEnd = effectiveAsOf && endDate > effectiveAsOf ? effectiveAsOf : endDate;
		const clampedStart =
			startDate > clampedEnd
				? isValidIsoCalendarDate(clampedEnd)
					? dateYearsBefore(clampedEnd, 1)
					: clampedEnd
				: startDate;
		return { startDate: clampedStart, endDate: clampedEnd };
	};

	const buildStrategyRunInput = () => {
		const win = resolveClampedWindow();
		const cleanExpr = expression.trim();
		const cleanStrategy = targetStrategyId.trim();
		return {
			startDate: win.startDate,
			endDate: win.endDate,
			asOfDate: effectiveAsOf,
			...(cleanExpr ? { expression: cleanExpr } : cleanStrategy ? { strategyId: cleanStrategy } : {}),
			assetClass,
			rebalanceFreq,
			priceMode,
		};
	};

	const timingMutation = useMutation({
		mutationFn: async () => {
			timingAbortRef.current?.abort();
			const controller = new AbortController();
			timingAbortRef.current = controller;
			setTimingError(null);
			const data = await runRebalanceTimingSensitivity(
				{
					...buildStrategyRunInput(),
					slots: [0, 1, 2, 3, 4],
				},
				controller.signal,
			);
			return { controller, data };
		},
		onSuccess: ({ controller, data }) => {
			if (timingAbortRef.current !== controller) return;
			setTimingResult(data);
		},
		onError: (err) => {
			if (err instanceof DOMException && err.name === "AbortError") return;
			setTimingError(describeApiError(err));
		},
	});

	const costMutation = useMutation({
		mutationFn: async () => {
			costAbortRef.current?.abort();
			const controller = new AbortController();
			costAbortRef.current = controller;
			setCostError(null);
			const data = await runCostSensitivity(
				{
					...buildStrategyRunInput(),
					multipliers: [1.0, 1.5, 2.0, 3.0],
				},
				controller.signal,
			);
			return { controller, data };
		},
		onSuccess: ({ controller, data }) => {
			if (costAbortRef.current !== controller) return;
			setCostResult(data);
		},
		onError: (err) => {
			if (err instanceof DOMException && err.name === "AbortError") return;
			setCostError(describeApiError(err));
		},
	});

	const bootstrapMutation = useMutation({
		mutationFn: async () => {
			bootstrapAbortRef.current?.abort();
			const controller = new AbortController();
			bootstrapAbortRef.current = controller;
			setBootstrapError(null);
			const data = await runBlockBootstrap(
				{
					runId,
					blockSize: Math.max(1, Math.min(252, Math.trunc(blockSize) || 10)),
					nSamples: Math.max(50, Math.min(10000, Math.trunc(nSamples) || 1000)),
					seed: Math.max(0, Math.trunc(bootstrapSeed) || 0),
				},
				controller.signal,
			);
			return { controller, data };
		},
		onSuccess: ({ controller, data }) => {
			if (bootstrapAbortRef.current !== controller) return;
			setBootstrapResult(data);
		},
		onError: (err) => {
			if (err instanceof DOMException && err.name === "AbortError") return;
			setBootstrapError(describeApiError(err));
		},
	});

	const slotColumns = useMemo<readonly DittoTableColumn<RebalanceTimingSlot>[]>(
		() => [
			{
				id: "weekday",
				header: "调仓日槽位",
				alwaysVisible: true,
				render: (s) => {
					const isBest = timingResult?.bestSlotIndex === s.slotIndex;
					const isWorst = timingResult?.worstSlotIndex === s.slotIndex;
					return (
						<span className="inline-flex items-center gap-1.5 font-medium text-(--color-foreground)">
							<span>{s.weekdayLabel}</span>
							{isBest && (
								<span className="rounded-(--radius-xs) bg-(--status-ok-bg) px-1 py-0.5 text-xs text-(--status-ok-fg)">
									最优
								</span>
							)}
							{isWorst && (
								<span className="rounded-(--radius-xs) bg-(--status-warn-bg) px-1 py-0.5 text-xs text-(--status-warn-fg)">
									最差
								</span>
							)}
						</span>
					);
				},
			},
			{
				id: "annualReturnPct",
				header: "年化收益",
				numeric: true,
				alwaysVisible: true,
				sortable: true,
				sortKey: "annualReturnPct",
				render: (s) => <span className="font-data tabular-nums">{s.annualReturnPct.toFixed(2)}%</span>,
			},
			{
				id: "sharpe",
				header: "Sharpe",
				numeric: true,
				alwaysVisible: true,
				sortable: true,
				sortKey: "sharpe",
				render: (s) => <span className="font-data font-semibold tabular-nums">{s.sharpe.toFixed(2)}</span>,
			},
			{
				id: "maxDrawdownPct",
				header: "最大回撤",
				numeric: true,
				alwaysVisible: true,
				sortable: true,
				sortKey: "maxDrawdownPct",
				render: (s) => <span className="font-data tabular-nums">{s.maxDrawdownPct.toFixed(2)}%</span>,
			},
			{
				id: "calmar",
				header: "Calmar",
				numeric: true,
				render: (s) => <span className="font-data tabular-nums">{s.calmar.toFixed(2)}</span>,
			},
			{
				id: "turnover",
				header: "总换手 / 次数",
				numeric: true,
				render: (s) => (
					<span className="font-data text-(--color-foreground-secondary) tabular-nums">
						{s.totalTurnover.toFixed(2)}x ({s.rebalanceCount})
					</span>
				),
			},
		],
		[timingResult?.bestSlotIndex, timingResult?.worstSlotIndex],
	);

	const costColumns = useMemo<readonly DittoTableColumn<CostSensitivityPoint>[]>(
		() => [
			{
				id: "multiplier",
				header: "成本倍数",
				alwaysVisible: true,
				render: (p) => <span className="font-data font-semibold tabular-nums">{p.multiplier}×</span>,
			},
			{
				id: "slippage",
				header: "滑点 / 冲击 Y",
				numeric: true,
				render: (p) => (
					<span className="font-data text-(--color-foreground-secondary) tabular-nums">
						{p.baseSlippageBps.toFixed(1)} bps / {p.impactY.toFixed(2)}
					</span>
				),
			},
			{
				id: "annualReturnPct",
				header: "年化收益",
				numeric: true,
				alwaysVisible: true,
				render: (p) => <span className="font-data tabular-nums">{p.annualReturnPct.toFixed(2)}%</span>,
			},
			{
				id: "sharpe",
				header: "Sharpe",
				numeric: true,
				alwaysVisible: true,
				render: (p) => <span className="font-data font-semibold tabular-nums">{p.sharpe.toFixed(2)}</span>,
			},
			{
				id: "maxDrawdownPct",
				header: "最大回撤",
				numeric: true,
				render: (p) => <span className="font-data tabular-nums">{p.maxDrawdownPct.toFixed(2)}%</span>,
			},
			{
				id: "costDragPct",
				header: "费滑拖累",
				numeric: true,
				render: (p) => <span className="font-data tabular-nums">{p.costDragPct.toFixed(2)}%</span>,
			},
		],
		[],
	);

	return (
		<div data-testid="backtest-robustness-panel" className="space-y-4 text-xs">
			{/* Shared stress-test context bar */}
			<section className="space-y-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3">
				<div className="flex flex-wrap items-center justify-between gap-2">
					<div>
						<h3 className="text-sm font-semibold text-(--color-foreground)">
							SOTA 稳健性压测 3 件套（调仓日运气 · 成本倍数衰减 · 10 日块状蒙特卡洛）
						</h3>
						<p className="text-(--color-foreground-secondary)">
							绑定当前运行 <span className="font-data">{runId}</span>
							{effectiveAsOf ? ` · PIT 截止 ${effectiveAsOf}` : ""}；支持按策略 ID 或临时 DSL 表达式独立压测。
						</p>
					</div>
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="robustness-run-all"
						disabled={timingMutation.isPending || costMutation.isPending || bootstrapMutation.isPending}
						onClick={() => {
							timingMutation.mutate();
							costMutation.mutate();
							bootstrapMutation.mutate();
						}}
					>
						一键运行全部 3 项压测
					</Button>
				</div>

				<div className="grid grid-cols-2 gap-2 md:grid-cols-3 lg:grid-cols-6">
					<label className="space-y-1">
						<span className="text-(--color-foreground-secondary)">策略 ID</span>
						<input
							type="text"
							value={targetStrategyId}
							onChange={(e) => setTargetStrategyId(e.currentTarget.value)}
							placeholder="strategy_id"
							className={INPUT_CLS}
						/>
					</label>
					<label className="space-y-1">
						<span className="text-(--color-foreground-secondary)">开始日</span>
						<input
							type="date"
							value={startDate}
							onChange={(e) => setStartDate(e.currentTarget.value)}
							className={INPUT_CLS}
						/>
					</label>
					<label className="space-y-1">
						<span className="text-(--color-foreground-secondary)">结束日</span>
						<input
							type="date"
							value={endDate}
							max={effectiveAsOf ?? undefined}
							onChange={(e) => setEndDate(e.currentTarget.value)}
							className={INPUT_CLS}
						/>
					</label>
					<label className="space-y-1">
						<span className="text-(--color-foreground-secondary)">资产类别</span>
						<select
							value={assetClass}
							onChange={(e) => setAssetClass(e.currentTarget.value as RobustnessAssetClass)}
							className={INPUT_CLS}
						>
							<option value="stock">A 股</option>
							<option value="etf">ETF</option>
						</select>
					</label>
					<label className="space-y-1">
						<span className="text-(--color-foreground-secondary)">调仓频率</span>
						<select
							value={rebalanceFreq}
							onChange={(e) => setRebalanceFreq(e.currentTarget.value as RobustnessRebalanceFreq)}
							className={INPUT_CLS}
						>
							<option value="weekly">周频</option>
							<option value="monthly">月频</option>
							<option value="daily">日频</option>
						</select>
					</label>
					<label className="space-y-1">
						<span className="text-(--color-foreground-secondary)">成交价口径</span>
						<select
							value={priceMode}
							onChange={(e) => setPriceMode(e.currentTarget.value as RobustnessPriceMode)}
							className={INPUT_CLS}
						>
							<option value="next_open">次日开盘</option>
							<option value="next_vwap">次日均价</option>
							<option value="close">当日收盘</option>
						</select>
					</label>
					<label className="col-span-2 space-y-1 md:col-span-3 lg:col-span-6">
						<span className="text-(--color-foreground-secondary)">可选覆盖 DSL 表达式（留空则使用策略 ID）</span>
						<input
							type="text"
							value={expression}
							onChange={(e) => setExpression(e.currentTarget.value)}
							placeholder="留空按策略 ID 压测；或填入临时表达式如 ts_slope(etf.close, 20)"
							className={INPUT_CLS}
						/>
					</label>
				</div>
			</section>

			{/* Pack 1: Rebalance-Timing Luck Matrix */}
			<section
				aria-label="调仓日运气偏移矩阵"
				className="space-y-3 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
			>
				<div className="flex flex-wrap items-center justify-between gap-2">
					<div>
						<h4 className="text-sm font-semibold text-(--color-foreground)">
							1. 调仓日运气偏移矩阵（周一至周五 5 槽位）
						</h4>
						<p className="text-(--color-foreground-secondary)">
							检验周频/双周频调仓是否依赖碰巧选对周几；输出 5 组绩效表与夏普极差/标准差评估。
						</p>
					</div>
					<Button
						type="button"
						size="xs"
						disabled={timingMutation.isPending}
						data-testid="robustness-run-timing"
						onClick={() => timingMutation.mutate()}
					>
						{timingMutation.isPending ? "并行计算 5 槽位中…" : "运行调仓日偏移检验"}
					</Button>
				</div>

				{timingError && (
					<p
						role="alert"
						data-testid="robustness-timing-error"
						className="rounded-(--radius-xs) border border-(--status-danger-fg) bg-(--status-danger-bg) px-2.5 py-1.5 text-(--status-danger-fg)"
					>
						调仓日偏移检验失败：{timingError}
					</p>
				)}

				{timingResult && (
					<div data-testid="robustness-timing-result" className="space-y-2.5">
						<div className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) px-3 py-2">
							<div className="flex flex-wrap items-center gap-3 font-data tabular-nums">
								<span>
									Sharpe 均值{" "}
									<strong className="text-(--color-foreground)">{timingResult.sharpeMean.toFixed(2)}</strong>
								</span>
								<span>
									极差 <strong className="text-(--color-foreground)">{timingResult.sharpeRange.toFixed(2)}</strong>
								</span>
								<span>
									标准差 <strong className="text-(--color-foreground)">{timingResult.sharpeStd.toFixed(2)}</strong>
								</span>
								<span>
									最差最大回撤{" "}
									<strong className="text-(--color-foreground)">{timingResult.maxDrawdownWorstPct.toFixed(2)}%</strong>
								</span>
							</div>
							<span
								data-testid="robustness-timing-grade-badge"
								className={`rounded-(--radius-xs) border px-2 py-0.5 text-xs font-medium ${GRADE_META[timingResult.robustnessGrade].cls}`}
							>
								{GRADE_META[timingResult.robustnessGrade].label}
							</span>
						</div>
						<p className="text-(--color-foreground-secondary)">{timingResult.assessmentNote}</p>
						<DittoTable
							tableId="robustness-rebalance-timing-slots"
							caption="周一至周五调仓偏移绩效表"
							rows={timingResult.slots}
							columns={slotColumns}
							getRowKey={(s) => String(s.slotIndex)}
							showPresetBar={false}
							emptyMessage="暂无槽位回测数据。"
						/>
					</div>
				)}
			</section>

			{/* Pack 2: Cost Multiplier Sensitivity Curve */}
			<section
				aria-label="交易成本倍数敏感度曲线"
				className="space-y-3 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
			>
				<div className="flex flex-wrap items-center justify-between gap-2">
					<div>
						<h4 className="text-sm font-semibold text-(--color-foreground)">
							2. 交易成本敏感度衰减曲线（1× / 1.5× / 2× / 3×）
						</h4>
						<p className="text-(--color-foreground-secondary)">
							批量放大滑点与冲击系数评估真实安全边际，计算盈亏平衡成本倍数。
						</p>
					</div>
					<Button
						type="button"
						size="xs"
						disabled={costMutation.isPending}
						data-testid="robustness-run-cost"
						onClick={() => costMutation.mutate()}
					>
						{costMutation.isPending ? "测算成本敏感度中…" : "运行成本敏感度压测"}
					</Button>
				</div>

				{costError && (
					<p
						role="alert"
						data-testid="robustness-cost-error"
						className="rounded-(--radius-xs) border border-(--status-danger-fg) bg-(--status-danger-bg) px-2.5 py-1.5 text-(--status-danger-fg)"
					>
						成本敏感度测算失败：{costError}
					</p>
				)}

				{costResult && (
					<div data-testid="robustness-cost-result" className="space-y-3">
						<div className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) px-3 py-2">
							<div className="flex flex-wrap items-center gap-4 font-data tabular-nums">
								<span>
									盈亏平衡成本倍数{" "}
									<strong className="text-(--brand-accent)">
										{costResult.breakevenCostMultiple !== null
											? `${costResult.breakevenCostMultiple.toFixed(2)}×`
											: "—"}
									</strong>
								</span>
								<span>
									基准 Sharpe{" "}
									<strong className="text-(--color-foreground)">{costResult.baselineSharpe.toFixed(2)}</strong>
								</span>
								<span>
									最差 Sharpe <strong className="text-(--color-foreground)">{costResult.worstSharpe.toFixed(2)}</strong>
								</span>
							</div>
							<span className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-0.5 text-(--color-foreground-secondary)">
								{BREAKEVEN_STATUS_LABEL[costResult.breakevenStatus]}
							</span>
						</div>

						<CostSensitivitySvgChart result={costResult} />

						<DittoTable
							tableId="robustness-cost-sensitivity-points"
							caption="1× / 1.5× / 2× / 3× 交易成本敏感度明细"
							rows={costResult.points}
							columns={costColumns}
							getRowKey={(p) => String(p.multiplier)}
							showPresetBar={false}
							emptyMessage="暂无成本敏感度数据点。"
						/>
					</div>
				)}
			</section>

			{/* Pack 3: 10-Day Block Bootstrap Monte Carlo */}
			<section
				aria-label="10 日块状 Block Bootstrap 蒙特卡洛检验"
				className="space-y-3 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
			>
				<div className="flex flex-wrap items-end justify-between gap-2">
					<div>
						<h4 className="text-sm font-semibold text-(--color-foreground)">
							3. 10 日块状 Block Bootstrap 蒙特卡洛回撤与收益置信区间
						</h4>
						<p className="text-(--color-foreground-secondary)">
							保留日收益序列自相关与波动聚集特性；固定随机种子 100% 确定性复现 p50 / p95 / p99 尾部区间。
						</p>
					</div>
					<div className="flex flex-wrap items-end gap-2">
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							随机种子 (Seed)
							<input
								type="number"
								min={0}
								step={1}
								value={bootstrapSeed}
								onChange={(e) => setBootstrapSeed(Math.max(0, Number.parseInt(e.currentTarget.value, 10) || 0))}
								className="h-8 w-24 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data tabular-nums"
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							块长 (日)
							<input
								type="number"
								min={1}
								max={252}
								step={1}
								value={blockSize}
								onChange={(e) => setBlockSize(Math.max(1, Number.parseInt(e.currentTarget.value, 10) || 10))}
								className="h-8 w-20 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data tabular-nums"
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							重采样次数
							<input
								type="number"
								min={50}
								max={10000}
								step={50}
								value={nSamples}
								onChange={(e) => setNSamples(Math.max(50, Number.parseInt(e.currentTarget.value, 10) || 1000))}
								className="h-8 w-24 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data tabular-nums"
							/>
						</label>
						<Button
							type="button"
							size="xs"
							disabled={bootstrapMutation.isPending}
							data-testid="robustness-run-bootstrap"
							onClick={() => bootstrapMutation.mutate()}
						>
							{bootstrapMutation.isPending ? "蒙特卡洛重采样中…" : "运行 10 日块状蒙特卡洛"}
						</Button>
					</div>
				</div>

				{bootstrapError && (
					<p
						role="alert"
						data-testid="robustness-bootstrap-error"
						className="rounded-(--radius-xs) border border-(--status-danger-fg) bg-(--status-danger-bg) px-2.5 py-1.5 text-(--status-danger-fg)"
					>
						块状蒙特卡洛检验失败：{bootstrapError}
					</p>
				)}

				{bootstrapResult && (
					<div data-testid="robustness-bootstrap-result" className="space-y-3">
						<div className="flex flex-wrap items-center gap-4 rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) px-3 py-2 font-data tabular-nums">
							<span>
								Seed <strong className="text-(--color-foreground)">{bootstrapResult.seed}</strong>
							</span>
							<span>
								块长 <strong className="text-(--color-foreground)">{bootstrapResult.effectiveBlockSize}d</strong> ·{" "}
								{bootstrapResult.nSamples.toLocaleString("en-US")} 次重采样 ({bootstrapResult.nObservations} 日)
							</span>
							<span>
								亏损概率{" "}
								<strong className="text-(--status-warn-fg)">{(bootstrapResult.probLoss * 100).toFixed(1)}%</strong>
							</span>
							<span className="text-(--color-foreground-secondary)">
								Lag-1 自相关：观测 {bootstrapResult.observedLag1Autocorr.toFixed(3)} vs 重采样均值{" "}
								{bootstrapResult.bootstrapMeanLag1Autocorr.toFixed(3)}
							</span>
						</div>

						<div className="grid gap-3 md:grid-cols-2">
							<div className="space-y-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-0) p-3">
								<div className="flex items-center justify-between">
									<h5 className="font-semibold text-(--color-foreground)">最大回撤幅值置信区间 (%)</h5>
									<span className="font-data text-(--color-foreground-secondary) tabular-nums">
										观测 {bootstrapResult.observedMaxDrawdownPct.toFixed(1)}%
									</span>
								</div>
								<dl className="grid grid-cols-3 gap-2 font-data tabular-nums">
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-1) p-2">
										<dt className="font-sans text-(--color-foreground-secondary)">p50 中位回撤</dt>
										<dd className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
											{bootstrapResult.maxDrawdownPct.p50.toFixed(1)}%
										</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) p-2">
										<dt className="font-sans text-(--status-warn-fg)">p95 尾部回撤</dt>
										<dd className="mt-0.5 text-sm font-semibold text-(--status-warn-fg)">
											{bootstrapResult.maxDrawdownPct.p95.toFixed(1)}%
										</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--status-danger-fg)/40 bg-(--status-danger-bg) p-2">
										<dt className="font-sans text-(--status-danger-fg)">p99 极端回撤</dt>
										<dd className="mt-0.5 text-sm font-semibold text-(--status-danger-fg)">
											{bootstrapResult.maxDrawdownPct.p99.toFixed(1)}%
										</dd>
									</div>
								</dl>
							</div>

							<div className="space-y-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-0) p-3">
								<div className="flex items-center justify-between">
									<h5 className="font-semibold text-(--color-foreground)">期末累计收益置信区间 (%)</h5>
									<span className="font-data text-(--color-foreground-secondary) tabular-nums">
										观测 {bootstrapResult.observedTerminalReturnPct.toFixed(1)}%
									</span>
								</div>
								<dl className="grid grid-cols-3 gap-2 font-data tabular-nums">
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-1) p-2">
										<dt className="font-sans text-(--color-foreground-secondary)">p50 中位收益</dt>
										<dd className="mt-0.5 text-sm font-semibold text-(--color-foreground)">
											{bootstrapResult.terminalReturnPct.p50.toFixed(1)}%
										</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-1) p-2">
										<dt className="font-sans text-(--color-foreground-secondary)">p95 上分位</dt>
										<dd className="mt-0.5 text-sm font-semibold text-(--status-ok-fg)">
											{bootstrapResult.terminalReturnPct.p95.toFixed(1)}%
										</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-1) p-2">
										<dt className="font-sans text-(--color-foreground-secondary)">p99 上极值</dt>
										<dd className="mt-0.5 text-sm font-semibold text-(--brand-accent)">
											{bootstrapResult.terminalReturnPct.p99.toFixed(1)}%
										</dd>
									</div>
								</dl>
								<div className="font-data text-(--color-foreground-secondary) tabular-nums">
									下尾部收益：p05 {bootstrapResult.terminalReturnPct.p05.toFixed(1)}% · p01{" "}
									{bootstrapResult.terminalReturnPct.p01.toFixed(1)}% · Sharpe p50{" "}
									{bootstrapResult.sharpe.p50.toFixed(2)}
								</div>
							</div>
						</div>
					</div>
				)}
			</section>
		</div>
	);
}
