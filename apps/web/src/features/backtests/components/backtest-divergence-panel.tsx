import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import {
	createComparisonEvidence,
	deleteComparisonEvidence,
	researchWorkspaceKeys,
	researchWorkspaceQueries,
	type SavedComparisonEvidenceResponse,
} from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";
import { comparisonFee, comparisonFeeDelta } from "../lib/comparison-fees";
import { divergenceLabel } from "../lib/divergence-readings";
import { formatRawFeeDelta, runColor, runLineStyle, runSlotMarker } from "../lib/multi-run-mapping";
import { backtestCompareDivergenceQueryOptions } from "../queries/backtest-queries";

export interface RealCalendarPlotPoint {
	readonly date: string;
	readonly x: number;
	readonly y: number | null;
}

export interface BenchmarkCalendarPoint {
	readonly tradeDate: string;
	readonly value: number | null;
}

type CurveSlots = { readonly baseline: number; readonly variant: number };

const linePatterns = {
	solid: { label: "实线", dash: undefined },
	dashed: { label: "虚线", dash: "5 2" },
	dotted: { label: "点线", dash: "1.5 2" },
};

function curve(slot: number) {
	const pattern = linePatterns[runLineStyle(slot)];
	return { stroke: runColor(slot), strokeDasharray: pattern.dash };
}

function curveSymbol(slot: number, slots: CurveSlots) {
	if (runLineStyle(slots.baseline) !== runLineStyle(slots.variant)) return "";
	// Each repeat of the three line styles gets its own shape, regardless of comparison direction.
	return runSlotMarker(slot);
}

function curveLabel(slot: number, slots: CurveSlots) {
	const symbol = curveSymbol(slot, slots);
	const label = linePatterns[runLineStyle(slot)].label;
	return symbol ? `${symbol} ${label}` : label;
}

function curveMarkers(points: readonly RealCalendarPlotPoint[], slot: number, slots: CurveSlots) {
	const symbol = curveSymbol(slot, slots);
	if (!symbol) return null;
	const style = { stroke: runColor(slot), strokeWidth: 1.6, fill: "none" };
	const marks = [];
	// Start at the last observation and keep the number of marks bounded even for multi-year runs.
	let lastX = Infinity;
	for (let i = points.length - 1; i >= 0; i--) {
		const point = points[i];
		if (!point || point.y === null || !Number.isFinite(point.y) || lastX - point.x < 88) continue;
		const { date, x, y } = point;
		lastX = x;
		if (symbol === "○") {
			marks.push(<circle key={date} cx={x} cy={y} r={2.5} {...style} />);
		} else if (symbol === "□") {
			marks.push(<rect key={date} x={x - 4} y={y - 4} width={8} height={8} {...style} />);
		} else {
			marks.push(<polygon key={date} points={`${x},${y - 5} ${x - 5},${y + 4} ${x + 5},${y + 4}`} {...style} />);
		}
	}
	return <g pointerEvents="none">{marks}</g>;
}

export interface BacktestDivergencePanelProps {
	readonly slots: CurveSlots;
	readonly baselineRunId: string;
	readonly baselineLabel?: string | undefined;
	readonly variantLabel?: string | undefined;
	readonly variantRunId: string;
	readonly activeSubTab: string;
	readonly cursorDate: string | null;
	readonly zoomStart: string;
	readonly zoomEnd: string;
	readonly benchmarkPoints?: readonly BenchmarkCalendarPoint[] | undefined;
	readonly onJumpToDate: (isoDate: string) => void;
	readonly onApplyEvidence: (evidence: SavedComparisonEvidenceResponse) => void;
}

const DAY_MS = 86_400_000;
const CALENDAR_GAP_BREAK_DAYS = 5;
const SVG_W = 540;
const OVERVIEW_H = 104;
const ZOOM_H = 148;
const PAD_X = 16;
const PAD_Y = 14;

function isoToDayNumber(iso: string): number {
	const ms = Date.parse(`${iso}T00:00:00Z`);
	return Number.isFinite(ms) ? Math.floor(ms / DAY_MS) : 0;
}

/**
 * Pure real-calendar gap-breaking SVG path builder:
 * Splits path into disconnected `M ... L ...` subpaths whenever `y === null` OR when
 * two consecutive calendar timestamps exceed `CALENDAR_GAP_BREAK_DAYS` (never bridges gaps).
 */
export function buildRealCalendarPathSegments(points: readonly RealCalendarPlotPoint[]): readonly string[] {
	const segments: string[] = [];
	let current: string[] = [];
	let prevDay: number | null = null;

	const flush = () => {
		if (current.length > 0) {
			segments.push(current.join(" "));
			current = [];
		}
	};

	for (const pt of points) {
		if (pt.y === null || !Number.isFinite(pt.y)) {
			flush();
			prevDay = null;
			continue;
		}
		const dayNum = isoToDayNumber(pt.date);
		if (prevDay !== null && dayNum - prevDay > CALENDAR_GAP_BREAK_DAYS) {
			flush();
		}
		const cmd = current.length === 0 ? "M" : "L";
		current.push(`${cmd} ${Number(pt.x.toFixed(2))} ${Number(pt.y.toFixed(2))}`);
		prevDay = dayNum;
	}
	flush();
	return segments;
}

function fmtSignedPp(val: number | null | undefined): string {
	if (val === null || val === undefined || !Number.isFinite(val)) return "—";
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${Math.abs(val).toFixed(2)} pp`;
}

interface DualCalendarSeriesChartProps {
	readonly slots: CurveSlots;
	readonly testId: string;
	readonly ariaLabel: string;
	readonly height: number;
	readonly dates: readonly string[];
	readonly baselineVals: readonly (number | null)[];
	readonly variantVals: readonly (number | null)[];
	readonly benchmarkVals: readonly (number | null)[];
	readonly cursorDate: string | null;
	readonly highlightStart?: string | undefined;
	readonly highlightEnd?: string | undefined;
	readonly hatchPatternId: string;
	readonly onSelectDate?: ((iso: string) => void) | undefined;
}

function RealCalendarDualSvg({
	slots,
	testId,
	ariaLabel,
	height,
	dates,
	baselineVals,
	variantVals,
	benchmarkVals,
	cursorDate,
	highlightStart,
	highlightEnd,
	hatchPatternId,
	onSelectDate,
}: DualCalendarSeriesChartProps) {
	if (dates.length === 0) {
		return (
			<div
				data-testid={testId}
				className="flex h-24 items-center justify-center rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) text-xs text-(--text-tertiary)"
			>
				暂无历日序列数据
			</div>
		);
	}

	const dayNums = dates.map(isoToDayNumber);
	const minDay = Math.min(...dayNums);
	const maxDay = Math.max(minDay + 1, ...dayNums);
	const toX = (iso: string) => PAD_X + ((isoToDayNumber(iso) - minDay) / (maxDay - minDay)) * (SVG_W - PAD_X * 2);

	const numericVals = [...baselineVals, ...variantVals, ...benchmarkVals].filter(
		(v): v is number => v !== null && Number.isFinite(v),
	);
	const minV = numericVals.length > 0 ? Math.min(...numericVals) : 95;
	const maxV = numericVals.length > 0 ? Math.max(...numericVals) : 105;
	const vSpan = Math.max(0.01, maxV - minV);
	const toY = (v: number | null) => (v === null ? null : PAD_Y + ((maxV - v) / vSpan) * (height - PAD_Y * 2));

	const project = (values: readonly (number | null)[]) =>
		dates.map((date, i) => ({ date, x: toX(date), y: toY(values[i] ?? null) }));
	const basePoints = project(baselineVals);
	const varPoints = project(variantVals);
	const baseSegments = buildRealCalendarPathSegments(basePoints);
	const varSegments = buildRealCalendarPathSegments(varPoints);
	const benchSegments = buildRealCalendarPathSegments(project(benchmarkVals));

	// Detect missing-benchmark calendar regions ONLY when benchmark data is actually present
	const hasAnyBenchmark = benchmarkVals.some((v) => v !== null && Number.isFinite(v));
	const missingBenchBands: { readonly date: string; readonly x: number; readonly width: number }[] = [];
	if (hasAnyBenchmark) {
		for (const [i, dateIso] of dates.entries()) {
			if (benchmarkVals[i] === null) {
				const cx = toX(dateIso);
				const prevDate = i > 0 ? dates[i - 1] : undefined;
				const nextDate = i < dates.length - 1 ? dates[i + 1] : undefined;
				const prevX = prevDate !== undefined ? toX(prevDate) : Math.max(PAD_X, cx - 10);
				const nextX = nextDate !== undefined ? toX(nextDate) : Math.min(SVG_W - PAD_X, cx + 10);
				const left = (prevX + cx) / 2;
				const right = (cx + nextX) / 2;
				missingBenchBands.push({ date: dateIso, x: left, width: Math.max(6, right - left) });
			}
		}
	}

	const hlX1 = highlightStart ? Math.max(PAD_X, Math.min(SVG_W - PAD_X, toX(highlightStart))) : null;
	const hlX2 = highlightEnd ? Math.max(PAD_X, Math.min(SVG_W - PAD_X, toX(highlightEnd))) : null;
	const cursorIdx = cursorDate ? dates.indexOf(cursorDate) : -1;
	const cursorDateValue = cursorIdx >= 0 ? dates[cursorIdx] : undefined;
	const cursorX = cursorDateValue !== undefined ? toX(cursorDateValue) : null;
	const resolvedCursorIdx = cursorIdx >= 0 ? cursorIdx : Math.max(0, dates.length - 1);

	const svgElement = (
		<svg
			data-testid={testId}
			role={onSelectDate ? undefined : "img"}
			aria-label={onSelectDate ? undefined : ariaLabel}
			aria-hidden={onSelectDate ? "true" : undefined}
			viewBox={`0 0 ${SVG_W} ${height}`}
			className="w-full rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas)"
		>
			<defs>
				<pattern
					id={hatchPatternId}
					width="6"
					height="6"
					patternTransform="rotate(45 0 0)"
					patternUnits="userSpaceOnUse"
				>
					<rect width="6" height="6" fill="var(--chart-gap)" />
					<line x1="0" y1="0" x2="0" y2="6" stroke="var(--chart-gap-hatch)" strokeWidth="2" />
				</pattern>
			</defs>

			{/* Hatched missing-benchmark regions */}
			{missingBenchBands.map((band, idx) => (
				<rect
					key={band.date}
					data-testid={`${testId}-hatch-${idx}`}
					x={band.x}
					y={PAD_Y}
					width={band.width}
					height={height - PAD_Y * 2}
					fill={`url(#${hatchPatternId})`}
				/>
			))}

			{/* Linked zoom window brush overlay on overview */}
			{hlX1 !== null && hlX2 !== null && hlX2 > hlX1 && (
				<rect
					x={hlX1}
					y={PAD_Y}
					width={hlX2 - hlX1}
					height={height - PAD_Y * 2}
					fill="var(--brand-accent-subtle)"
					stroke="var(--brand-accent)"
					strokeWidth={1}
					strokeDasharray="3 2"
				/>
			)}

			{/* Benchmark (neutral thin line with true gap breaking) */}
			{benchSegments.map((d) => (
				<path
					key={`bench-${d}`}
					d={d}
					fill="none"
					stroke="var(--chart-series-neutral)"
					strokeWidth={1.2}
					strokeDasharray="2 2"
				/>
			))}

			{/* Baseline */}
			{baseSegments.map((d) => (
				<path key={`base-${d}`} d={d} fill="none" {...curve(slots.baseline)} strokeWidth={1.8} />
			))}

			{/* Variant */}
			{varSegments.map((d) => (
				<path key={`var-${d}`} d={d} fill="none" {...curve(slots.variant)} strokeWidth={1.8} />
			))}

			{curveMarkers(basePoints, slots.baseline, slots)}
			{curveMarkers(varPoints, slots.variant, slots)}

			{/* Cursor guide */}
			{cursorX !== null && (
				<line
					x1={cursorX}
					x2={cursorX}
					y1={PAD_Y}
					y2={height - PAD_Y}
					stroke="var(--border-focus)"
					strokeWidth={1.25}
					strokeDasharray="2 2"
				/>
			)}

			{/* Clickable semantic date markers (event-delegated to outer slider — zero nested interactive controls) */}
			{onSelectDate &&
				dates.map((iso) => {
					const cx = toX(iso);
					return (
						<g key={iso}>
							<circle
								cx={cx}
								cy={height - 6}
								r={3}
								fill={iso === cursorDate ? "var(--border-focus)" : "var(--chart-axis-text)"}
							/>
							<rect
								x={cx - 6}
								y={height - 14}
								width={12}
								height={14}
								fill="transparent"
								data-iso-date={iso}
								className="cursor-pointer"
							/>
						</g>
					);
				})}
		</svg>
	);

	if (!onSelectDate) return svgElement;

	const stepDate = (nextIdx: number) => {
		const clamped = Math.max(0, Math.min(dates.length - 1, nextIdx));
		const targetIso = dates[clamped];
		if (targetIso) onSelectDate(targetIso);
	};

	return (
		<div
			role="slider"
			tabIndex={0}
			aria-label={ariaLabel}
			aria-valuemin={0}
			aria-valuemax={Math.max(0, dates.length - 1)}
			aria-valuenow={resolvedCursorIdx}
			aria-valuetext={dates[resolvedCursorIdx] ?? ""}
			onKeyDown={(event) => {
				if (event.key === "ArrowLeft") {
					event.preventDefault();
					stepDate(resolvedCursorIdx - 1);
				} else if (event.key === "ArrowRight") {
					event.preventDefault();
					stepDate(resolvedCursorIdx + 1);
				} else if (event.key === "Home") {
					event.preventDefault();
					stepDate(0);
				} else if (event.key === "End") {
					event.preventDefault();
					stepDate(dates.length - 1);
				}
			}}
			onClick={(event) => {
				const iso = (event.target as Element | null)?.closest?.("[data-iso-date]")?.getAttribute("data-iso-date");
				if (iso) onSelectDate(iso);
			}}
			className="rounded-(--radius-3) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
		>
			{svgElement}
		</div>
	);
}

/**
 * Stage N3C Backtest Compare Divergence & Saved Comparison Evidence Panel (US 23):
 * - Linked full-period overview + fixed zoom window on true calendar-day x-axis with real gap breaking & hatched missing-benchmark regions
 * - Auto-detected First Divergence Day strictly separating `分歧当日收益差` from `分歧后 5 日持仓影响` (NEVER summed!)
 * - 4-item cost breakdown table (佣金 / 印花税 / 过户费 / 滑点)
 * - SQLite-persisted `saved_comparison_evidences` with inline receipt & exact reopen
 */
export function BacktestDivergencePanel({
	slots,
	baselineRunId,
	baselineLabel,
	variantLabel,
	variantRunId,
	activeSubTab,
	cursorDate,
	zoomStart,
	zoomEnd,
	benchmarkPoints = [],
	onJumpToDate,
	onApplyEvidence,
}: BacktestDivergencePanelProps) {
	const queryClient = useQueryClient();
	const patternId = useId();
	const [judgmentInput, setJudgmentInput] = useState("");
	const [savedReceipt, setSavedReceipt] = useState<SavedComparisonEvidenceResponse | null>(null);
	const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

	const divergenceQuery = useQuery(backtestCompareDivergenceQueryOptions(baselineRunId, variantRunId));

	const evidencesQueryKey = researchWorkspaceKeys.comparisonEvidences({ baselineRunId, variantRunId });
	const evidencesQuery = useQuery(
		researchWorkspaceQueries.comparisonEvidences(
			{ baselineRunId, variantRunId },
			{ enabled: Boolean(baselineRunId && variantRunId) },
		),
	);

	const fullPeriod = divergenceQuery.data?.analysis.aligned_series;
	const savedIdentity = `${baselineRunId} ${baselineLabel || "—"} → ${variantRunId} ${variantLabel || "—"} · 全期 ${fullPeriod?.[0]?.trade_date ?? "—"} 至 ${fullPeriod?.at(-1)?.trade_date ?? "—"}`;
	const saveEvidenceMutation = useMutation({
		mutationFn: () =>
			createComparisonEvidence({
				baseline_run_id: baselineRunId,
				variant_run_id: variantRunId,
				active_tab: activeSubTab,
				cursor_date: cursorDate,
				zoom_start: zoomStart || null,
				zoom_end: zoomEnd || null,
				snapshot_readings: {
					comparison_identity: savedIdentity,
					comparison_status: divergenceQuery.data?.analysis.comparison_status ?? null,
					post_window_observed_days: divergenceQuery.data?.analysis.post_window_observed_days ?? null,
					common_date_count: divergenceQuery.data?.analysis.common_date_count ?? null,
					first_divergence_date: divergenceQuery.data?.analysis.first_divergence_date ?? null,
					same_day_return_diff_pp: divergenceQuery.data?.analysis.same_day_return_diff_pp ?? null,
					post_5d_cumulative_diff_pp: divergenceQuery.data?.analysis.post_5d_cumulative_diff_pp ?? null,
				},
				user_judgment: judgmentInput.trim(),
			}),
		onSuccess: (created) => {
			setSavedReceipt(created);
			setJudgmentInput("");
			void queryClient.invalidateQueries({ queryKey: evidencesQueryKey });
		},
	});

	const deleteEvidenceMutation = useMutation({
		mutationFn: (evidenceId: string) => deleteComparisonEvidence(evidenceId),
		onSuccess: () => {
			setConfirmDeleteId(null);
			void queryClient.invalidateQueries({ queryKey: evidencesQueryKey });
		},
	});

	const analysis = divergenceQuery.isError ? undefined : divergenceQuery.data?.analysis;
	const costs = analysis?.cost_breakdown;
	const benchMap = useMemo(
		() => new Map(benchmarkPoints.map((pt) => [pt.tradeDate, pt.value] as const)),
		[benchmarkPoints],
	);

	const fullCalendarData = useMemo(() => {
		const pts = analysis?.aligned_series ?? [];
		const anchorBase = pts[0]?.baseline_nav ?? 1;
		const anchorVar = pts[0]?.variant_nav ?? 1;
		return {
			dates: pts.map((p) => p.trade_date),
			baselineVals: pts.map((p) => (anchorBase > 0 ? (p.baseline_nav / anchorBase) * 100 : null)),
			variantVals: pts.map((p) => (anchorVar > 0 ? (p.variant_nav / anchorVar) * 100 : null)),
			benchmarkVals: pts.map((p) => (benchMap.has(p.trade_date) ? (benchMap.get(p.trade_date) ?? null) : null)),
		};
	}, [analysis?.aligned_series, benchMap]);

	const zoomCalendarData = useMemo(() => {
		const indexedDates = fullCalendarData.dates.map((d, idx) => ({ d, idx }));
		const filtered = indexedDates.filter(({ d }) => (!zoomStart || d >= zoomStart) && (!zoomEnd || d <= zoomEnd));
		const target = filtered.length > 0 ? filtered : indexedDates;
		return {
			dates: target.map(({ d }) => d),
			baselineVals: target.map(({ idx }) => fullCalendarData.baselineVals[idx] ?? null),
			variantVals: target.map(({ idx }) => fullCalendarData.variantVals[idx] ?? null),
			benchmarkVals: target.map(({ idx }) => fullCalendarData.benchmarkVals[idx] ?? null),
		};
	}, [fullCalendarData, zoomEnd, zoomStart]);

	const evidences = evidencesQuery.data?.evidences ?? [];

	return (
		<section
			aria-label="首分歧日归因、真实历日断线与比较证据留痕"
			data-testid="backtest-divergence-panel"
			className="space-y-3 rounded-(--radius-4) border border-(--border-default) bg-(--surface-panel-base) p-3 text-xs"
		>
			{/* Default Headline: Coincident Summary OR Auto-Detected First Divergence Day */}
			<header className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2">
				<div className="space-y-0.5">
					<h3 className="text-sm font-semibold text-(--text-primary)">首分歧日分离归因与真实历日对照</h3>
					{analysis && (
						<p
							className="flex flex-wrap items-center gap-x-2 gap-y-0.5 font-medium"
							data-testid="divergence-reading"
							data-status={analysis.comparison_status}
						>
							<span>
								{divergenceLabel(analysis)} · {variantRunId} − {baselineRunId} · 共同 {analysis.common_date_count} 日 ·
								阈值 ≥ 0.15 个百分点
							</span>
							{costs && formatRawFeeDelta(costs.delta.total_cost) !== null && (
								<span data-testid="divergence-fee-delta" className="font-data tabular-nums text-(--text-secondary)">
									费用差 {formatRawFeeDelta(costs.delta.total_cost)}
								</span>
							)}
							{analysis.unexplained_return_diff_pp !== undefined && analysis.unexplained_return_diff_pp !== null && (
								<span
									data-testid="divergence-unexplained-diff"
									className="rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-1.5 py-0.5 font-data tabular-nums text-(--status-warn-fg)"
								>
									未解释收益差 {fmtSignedPp(analysis.unexplained_return_diff_pp)}
								</span>
							)}
						</p>
					)}
					<p data-testid="divergence-headline" className="text-(--text-secondary)">
						{divergenceQuery.isLoading
							? "正在扫描两版净值首分歧日与 4 项费用明细…"
							: divergenceQuery.isError
								? "首分歧日分析读取失败"
								: (analysis?.summary_sentence ?? "缺少可核对的收益差")}
					</p>
				</div>
				{(() => {
					const isDivergent =
						analysis?.comparison_status === "divergent" || analysis?.comparison_status === "divergent_short_window";
					const firstDivDate = isDivergent ? analysis.first_divergence_date : null;
					if (!firstDivDate) return null;
					return (
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="divergence-jump-first-day"
							onClick={() => onJumpToDate(firstDivDate)}
						>
							定位首分歧日 {firstDivDate}
						</Button>
					);
				})()}
			</header>

			{divergenceQuery.isError && (
				<div
					role="alert"
					data-testid="divergence-query-error"
					className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--status-danger-fg)/50 bg-(--status-danger-bg) px-2.5 py-2 text-xs text-(--status-danger-fg)"
				>
					<span>首分歧日分析读取失败：{describeApiError(divergenceQuery.error)}</span>
					<Button type="button" size="xs" variant="outline" onClick={() => void divergenceQuery.refetch()}>
						重试
					</Button>
				</div>
			)}

			{/* Strictly Separated Same-Day Diff vs Post-5d Impact (NEVER summed!) */}
			{analysis && (
				<div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
					<article
						data-testid="divergence-same-day-diff"
						className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5"
					>
						<div className="flex items-baseline justify-between gap-2">
							<h4 className="font-semibold text-(--text-primary)">分歧当日收益差</h4>
							<span className="font-data text-(--text-tertiary)">
								{analysis.comparison_status === "incomparable_no_overlap"
									? "不可比较"
									: `首分歧日 ${analysis.first_divergence_date ?? "—"}`}
							</span>
						</div>
						<p className="mt-1 font-data text-lg font-semibold text-(--text-primary) tabular-nums">
							{fmtSignedPp(analysis.same_day_return_diff_pp)}
						</p>
						<p className="mt-1 text-(--text-tertiary)">仅计分歧当日，后续窗口从下一个交易日开始。</p>
					</article>

					<article
						data-testid="divergence-post-5d-impact"
						className="space-y-1.5 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5"
					>
						<div className="flex items-baseline justify-between gap-2">
							<h4 className="font-semibold text-(--text-primary)">分歧后 5 日复合收益差</h4>
							<span className="font-data text-(--text-tertiary) tabular-nums">
								{analysis.comparison_status === "divergent_short_window"
									? `仅观察 ${analysis.post_window_observed_days ?? analysis.post_5d_window_dates.length} 日（不足 5 日）`
									: analysis.post_5d_window_dates.length > 0
										? `${analysis.post_5d_window_dates[0]} → ${analysis.post_5d_window_dates.at(-1)}`
										: "无后续窗口"}
							</span>
						</div>
						<p className="font-data text-lg font-semibold text-(--text-primary) tabular-nums">
							{fmtSignedPp(analysis.post_5d_cumulative_diff_pp)}
						</p>
						{analysis.post_5d_impact_contributors.length > 0 && (
							<div>分歧后 5 日持仓影响 · 仅列已观察的 {analysis.post_window_observed_days} 日估算</div>
						)}
						{analysis.post_5d_impact_contributors.length > 0 && (
							<ul className="space-y-0.5 font-data tabular-nums">
								{analysis.post_5d_impact_contributors.slice(0, 4).map((c) => (
									<li key={c.instrument_id} className="flex items-center justify-between text-(--text-secondary)">
										<span>
											{c.symbol ?? `#${c.instrument_id}`} {c.name ?? ""}（权重差 {c.weight_diff >= 0 ? "+" : "−"}
											{(Math.abs(c.weight_diff) * 100).toFixed(1)}%）
										</span>
										<strong className="text-(--text-primary)">{fmtSignedPp(c.impact_pp)}</strong>
									</li>
								))}
							</ul>
						)}
					</article>
				</div>
			)}

			{fullCalendarData.dates.length > 0 && (
				<div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-(--text-secondary) [overflow-wrap:anywhere]">
					<span>两图净值 · 首日 100</span>
					<span>
						{curveLabel(slots.variant, slots)} · 变体 {variantRunId}
					</span>
					<span>
						{curveLabel(slots.baseline, slots)} · 基线 {baselineRunId}
					</span>
					{fullCalendarData.benchmarkVals.some((v) => v !== null) && <span>细虚线 · 市场基准</span>}
				</div>
			)}
			<div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
				<div className="space-y-1">
					<div className="flex items-center justify-between text-(--text-secondary)">
						<span className="font-medium text-(--text-primary)">全期真实历日概览（按自然日排布 · 缺数真断线）</span>
						<span className="font-data text-xs text-(--text-tertiary)">斜纹：基准缺失</span>
					</div>
					<RealCalendarDualSvg
						slots={slots}
						testId="divergence-real-calendar-overview"
						ariaLabel="全期真实历日净值与基准缺数斜纹概览图"
						height={OVERVIEW_H}
						dates={fullCalendarData.dates}
						baselineVals={fullCalendarData.baselineVals}
						variantVals={fullCalendarData.variantVals}
						benchmarkVals={fullCalendarData.benchmarkVals}
						cursorDate={cursorDate}
						highlightStart={zoomStart}
						highlightEnd={zoomEnd}
						hatchPatternId={`${patternId}-ov`}
						onSelectDate={onJumpToDate}
					/>
				</div>

				<div className="space-y-1">
					<div className="flex items-center justify-between text-(--text-secondary)">
						<span className="font-medium text-(--text-primary)">
							联动局部缩放窗（{zoomStart || fullCalendarData.dates[0] || "—"} →{" "}
							{zoomEnd || fullCalendarData.dates.at(-1) || "—"}）
						</span>
						<span className="font-data text-xs text-(--text-tertiary)">游标 {cursorDate ?? "未固定"}</span>
					</div>
					<RealCalendarDualSvg
						slots={slots}
						testId="divergence-real-calendar-zoom"
						ariaLabel="联动固定局部缩放窗真实历日图"
						height={ZOOM_H}
						dates={zoomCalendarData.dates}
						baselineVals={zoomCalendarData.baselineVals}
						variantVals={zoomCalendarData.variantVals}
						benchmarkVals={zoomCalendarData.benchmarkVals}
						cursorDate={cursorDate}
						hatchPatternId={`${patternId}-zm`}
						onSelectDate={onJumpToDate}
					/>
				</div>
			</div>

			{/* 4-Item Cost Breakdown Comparison Table */}
			{analysis && !costs && analysis.comparison_status !== "incomparable_no_overlap" && (
				<p className="text-xs text-(--text-secondary)">缺完整逐笔费用，暂不比较四项费用。</p>
			)}
			{analysis && costs && analysis.comparison_status !== "incomparable_no_overlap" && (
				<div className="space-y-1.5">
					<h4 className="font-semibold text-(--text-primary)">4 项执行成本对照单（佣金 / 印花税 / 过户费 / 滑点）</h4>
					<div className="overflow-x-auto rounded-(--radius-3) border border-(--border-subtle)">
						<table data-testid="divergence-cost-breakdown-table" className="w-full border-collapse text-xs">
							<thead>
								<tr className="border-b border-(--border-subtle) bg-(--surface-canvas) text-(--text-tertiary)">
									<th className="px-2.5 py-1.5 text-left font-medium">费用项</th>
									<th className="px-2 py-1.5 text-right font-medium">基线 ({baselineRunId})</th>
									<th className="px-2 py-1.5 text-right font-medium">变体 ({variantRunId})</th>
									<th className="px-2.5 py-1.5 text-right font-medium">差值（变体 − 基线）</th>
								</tr>
							</thead>
							<tbody className="divide-y divide-(--border-subtle) font-data tabular-nums">
								{(
									[
										{ key: "commission", label: "佣金" },
										{ key: "stamp_duty", label: "印花税" },
										{ key: "transfer_fee", label: "过户费" },
										{ key: "slippage", label: "滑点" },
										{ key: "total_cost", label: "总成本合计" },
									] as const
								).map((item) => (
									<tr key={item.key} className={item.key === "total_cost" ? "bg-(--surface-canvas) font-semibold" : ""}>
										<td className="px-2.5 py-1.5 font-sans text-(--text-primary)">{item.label}</td>
										<td className="px-2 py-1.5 text-right text-(--text-secondary)">
											¥{comparisonFee(costs.baseline[item.key])}
										</td>
										<td className="px-2 py-1.5 text-right text-(--text-secondary)">
											¥{comparisonFee(costs.variant[item.key])}
										</td>
										<td className="px-2.5 py-1.5 text-right text-(--text-primary)">
											{comparisonFeeDelta(costs.delta[item.key], "¥")}
										</td>
									</tr>
								))}
							</tbody>
						</table>
					</div>
				</div>
			)}

			{/* Persisted Saved Comparison Evidence Receipt & Exact Reopen */}
			<div className="space-y-2 border-t border-(--border-subtle) pt-2.5">
				<div className="flex flex-wrap items-center justify-between gap-2">
					<h4 className="font-semibold text-(--text-primary)">保存比较证据（冻结游标日、缩放窗与子标签）</h4>
					<span className="font-data text-(--text-tertiary) tabular-nums">
						游标 {cursorDate ?? "未固定"} · 窗口 {zoomStart || "全期"} → {zoomEnd || "全期"} · 标签 {activeSubTab}
					</span>
				</div>
				<div className="flex flex-col gap-2 sm:flex-row">
					<input
						type="text"
						aria-label="比较证据结论"
						data-testid="evidence-judgment-input"
						value={judgmentInput}
						onChange={(e) => setJudgmentInput(e.currentTarget.value)}
						placeholder="记录本次首分歧日与费用对比结论…"
						className="h-8 min-w-0 flex-1 rounded-(--radius-3) border border-(--border-default) bg-(--surface-canvas) px-2.5 text-xs text-(--text-primary)"
					/>
					<Button
						type="button"
						size="xs"
						data-testid="evidence-save-btn"
						disabled={saveEvidenceMutation.isPending || !divergenceQuery.isSuccess || divergenceQuery.isFetching}
						onClick={() => saveEvidenceMutation.mutate()}
					>
						{saveEvidenceMutation.isPending ? "保存证据…" : "保存比较证据"}
					</Button>
				</div>

				{(saveEvidenceMutation.isError || deleteEvidenceMutation.isError) && (
					<p
						role="alert"
						data-testid="evidence-mutation-error"
						className="rounded-(--radius-3) border border-(--status-danger-fg)/50 bg-(--status-danger-bg) px-2.5 py-1.5 text-xs text-(--status-danger-fg)"
					>
						{saveEvidenceMutation.isError
							? `保存比较证据失败：${describeApiError(saveEvidenceMutation.error)}`
							: `删除比较证据失败：${describeApiError(deleteEvidenceMutation.error)}`}
					</p>
				)}

				{savedReceipt && (
					<div
						role="status"
						data-testid="saved-evidence-receipt"
						className="rounded-(--radius-3) border border-(--brand-accent) bg-(--brand-accent-subtle) px-2.5 py-1.5 font-data text-xs text-(--text-primary)"
					>
						已保存比较证据 {savedReceipt.evidence_id} ·{" "}
						{typeof savedReceipt.snapshot_readings["comparison_identity"] === "string"
							? savedReceipt.snapshot_readings["comparison_identity"]
							: `${savedReceipt.baseline_run_id} → ${savedReceipt.variant_run_id}`}{" "}
						· 游标日 {savedReceipt.cursor_date ?? "未固定"} · 缩放窗 {savedReceipt.zoom_start ?? "—"} →{" "}
						{savedReceipt.zoom_end ?? "—"} · 子标签 {savedReceipt.active_tab}
					</div>
				)}

				{evidencesQuery.isError ? (
					<div
						role="alert"
						data-testid="evidence-query-error"
						className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--status-danger-fg)/50 bg-(--status-danger-bg) px-2.5 py-2 text-xs text-(--status-danger-fg)"
					>
						<span>读取已保存比较证据失败：{describeApiError(evidencesQuery.error)}</span>
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="evidence-query-retry"
							onClick={() => void evidencesQuery.refetch()}
						>
							重试
						</Button>
					</div>
				) : evidences.length > 0 ? (
					<ul className="space-y-1.5">
						{evidences.map((ev) => (
							<li
								key={ev.evidence_id}
								className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) px-2.5 py-1.5"
							>
								<div className="min-w-0 flex-1">
									<div className="font-data text-(--text-primary)">
										{ev.evidence_id} · 游标 {ev.cursor_date ?? "—"} · 窗口 {ev.zoom_start ?? "—"} → {ev.zoom_end ?? "—"}{" "}
										· 标签 {ev.active_tab}
									</div>
									{ev.user_judgment && <p className="text-(--text-secondary)">{ev.user_judgment}</p>}
								</div>
								<div className="flex shrink-0 items-center gap-2">
									<Button
										type="button"
										size="xs"
										variant="outline"
										data-testid={`evidence-reopen-${ev.evidence_id}`}
										onClick={() => onApplyEvidence(ev)}
									>
										原样重开
									</Button>
									{confirmDeleteId === ev.evidence_id ? (
										<span className="inline-flex items-center gap-1">
											<Button
												type="button"
												size="xs"
												variant="destructive"
												data-testid={`evidence-delete-confirm-${ev.evidence_id}`}
												disabled={deleteEvidenceMutation.isPending}
												onClick={() => deleteEvidenceMutation.mutate(ev.evidence_id)}
											>
												确认删除
											</Button>
											<Button type="button" size="xs" variant="outline" onClick={() => setConfirmDeleteId(null)}>
												取消
											</Button>
										</span>
									) : (
										<button
											type="button"
											data-testid={`evidence-delete-${ev.evidence_id}`}
											disabled={deleteEvidenceMutation.isPending}
											onClick={() => setConfirmDeleteId(ev.evidence_id)}
											className="text-xs text-(--status-danger-fg) hover:underline"
										>
											删除
										</button>
									)}
								</div>
							</li>
						))}
					</ul>
				) : null}
			</div>
		</section>
	);
}
