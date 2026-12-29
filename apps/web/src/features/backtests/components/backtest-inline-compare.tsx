import { useQueries, useQuery } from "@tanstack/react-query";
import { useMemo, useRef } from "react";
import { MacroMiniChart } from "@/components/data";
import { Button } from "@/components/ui/button";
import { DittoIcon } from "@/components/ui/ditto-icon";
import type { InlineComparison } from "../hooks/use-report-comparison";
import { runColor, runLineStyle } from "../lib/multi-run-mapping";
import { formatNav } from "../lib/nav-chart-mapping";
import { validNav } from "../lib/report-evidence";
import { backtestDisplayTitle } from "../lib/run-display";
import { backtestCompareDivergenceQueryOptions, backtestNavQueryOptions } from "../queries/backtest-queries";
import type { BacktestRun } from "../types";

export interface BacktestInlineCompareProps {
	readonly caliber: InlineComparison;
	readonly runs: readonly BacktestRun[];
	readonly pinnedDate: string | null;
	readonly onPinnedDateChange: (date: string | null) => void;
	readonly directCompareHref: string | null;
}

export function BacktestInlineCompare({
	caliber,
	runs,
	pinnedDate,
	onPinnedDateChange,
	directCompareHref,
}: BacktestInlineCompareProps) {
	const dateAxis = useRef<SVGLineElement>(null);
	const navQueries = useQueries({
		queries: runs.map((run) => ({
			...backtestNavQueryOptions(run.runId, { staleTime: 60_000, throwOnError: false }),
			enabled: caliber.state === "ready" && caliber.members.includes(run.runId),
		})),
	});

	const pair = useQuery(
		backtestCompareDivergenceQueryOptions(
			caliber.state === "ready" ? (runs[0]?.runId ?? "") : "",
			runs[1]?.runId ?? "",
		),
	);
	const verified =
		caliber.state === "ready" &&
		pair.data &&
		!pair.isError &&
		pair.data.analysis.comparison_status !== "incomparable_no_overlap";
	const aligned = useMemo(() => {
		const seriesMaps = runs
			.map((run, idx) => {
				const query = navQueries[idx];
				const pts = query?.isSuccess ? query.data : [];
				const baseNav = pts.find((p) => Number.isFinite(p.nav) && p.nav > 0)?.nav ?? null;
				const map = new Map<string, number>();
				if (baseNav && validNav(pts)) {
					for (const pt of pts) {
						map.set(pt.tradeDate, pt.nav / baseNav);
					}
				}
				return { run, map, idx };
			})
			.filter((item) => caliber.state === "ready" && caliber.members.includes(item.run.runId));

		const dateSet = new Set<string>();
		for (const item of seriesMaps) {
			for (const d of item.map.keys()) dateSet.add(d);
		}
		const dates = [...dateSet].sort();

		const series = seriesMaps.map(({ run, map, idx }) => ({
			id: run.runId,
			label: idx === 0 ? "基线" : idx === 1 ? "变体" : `运行 ${idx + 1}`,
			title: backtestDisplayTitle(run),
			formatEndValue: formatNav,
			values: dates.map((d) => map.get(d) ?? null),
			color: runColor(idx),
			lineStyle: runLineStyle(idx),
		}));

		return { dates, series };
	}, [navQueries, runs, caliber]);

	const activeDate = pinnedDate && aligned.dates.includes(pinnedDate) ? pinnedDate : (aligned.dates.at(-1) ?? null);
	const anchorDelta = useMemo(() => {
		if (!verified || !activeDate || aligned.series.length < 2) return null;
		if (aligned.series[0]?.values[0] == null || aligned.series[1]?.values[0] == null) return null;
		const idx = aligned.dates.indexOf(activeDate);
		if (idx < 0) return null;
		const baseVal = aligned.series[0]?.values[idx] ?? null;
		const varVal = aligned.series[1]?.values[idx] ?? null;
		if (baseVal === null || varVal === null) return null;
		return {
			basePct: (baseVal - 1) * 100,
			varPct: (varVal - 1) * 100,
			excessPp: (varVal - baseVal) * 100,
		};
	}, [verified, activeDate, aligned.dates, aligned.series]);

	const isLoading = navQueries.some((q) => q.isLoading);

	if (runs.length < 2) return null;

	const sampleDates =
		aligned.dates.length <= 5
			? aligned.dates
			: [
					aligned.dates[Math.floor(aligned.dates.length * 0.25)],
					aligned.dates[Math.floor(aligned.dates.length * 0.5)],
					aligned.dates[Math.floor(aligned.dates.length * 0.75)],
					aligned.dates.at(-1),
				].filter((d): d is string => d !== undefined);

	return (
		<section
			aria-label="原地净值对比"
			data-testid="backtest-inline-compare"
			className="space-y-2.5 border-t border-(--border-subtle) pt-3"
		>
			<div className="flex flex-wrap items-center justify-between gap-2 text-xs">
				<div className="flex flex-wrap items-center gap-2">
					<h2 className="font-semibold text-(--text-primary)">
						原地归一净值对比{caliber.state === "ready" && `（${caliber.members.length} 条运行 · 首点 = 1.00）`}
					</h2>
					{anchorDelta && activeDate && (
						<span data-testid="backtest-inline-anchor-delta" className="font-data tabular-nums text-(--text-secondary)">
							<DittoIcon name="pin" size={12} className="mr-1 inline-block text-(--brand-accent)" />
							{activeDate}：基线 {anchorDelta.basePct >= 0 ? "+" : "−"}
							{Math.abs(anchorDelta.basePct).toFixed(2)}% · 变体 {anchorDelta.varPct >= 0 ? "+" : "−"}
							{Math.abs(anchorDelta.varPct).toFixed(2)}% · Δ{" "}
							<strong className={anchorDelta.excessPp >= 0 ? "text-(--market-up-fg)" : "text-(--market-down-fg)"}>
								{anchorDelta.excessPp >= 0 ? "+" : "−"}
								{Math.abs(anchorDelta.excessPp).toFixed(2)} pp
							</strong>
						</span>
					)}
				</div>
				<div className="flex items-center gap-1.5">
					{pinnedDate && (
						<Button size="xs" variant="ghost" onClick={() => onPinnedDateChange(null)}>
							清除锚点
						</Button>
					)}
					{directCompareHref && (
						<a
							href={directCompareHref}
							className="inline-flex items-center gap-1 text-xs font-medium text-(--brand-accent) hover:underline"
						>
							进入全屏对比台
							<DittoIcon name="arrow-right" size={12} />
						</a>
					)}
				</div>
			</div>

			{caliber.state === "ready" && caliber.notice && (
				<p className="text-xs text-(--text-secondary)" data-testid="backtest-inline-caliber-unknown">
					{caliber.notice}
				</p>
			)}
			{caliber.state === "blocked" ? (
				<p data-testid="backtest-inline-caliber-warning" role="status" className="text-xs text-(--status-warn-fg)">
					{caliber.notice}
				</p>
			) : caliber.state === "pending" ? (
				<p className="text-xs text-(--text-secondary)">{caliber.notice}</p>
			) : isLoading ? (
				<p className="text-xs text-(--text-tertiary)">正在加载所选运行的净值序列…</p>
			) : aligned.dates.length === 0 ? (
				<p className="text-sm text-(--text-secondary)">所选运行尚无净值序列，完成后自动呈现对比曲线。</p>
			) : (
				<>
					<ul aria-label="对比运行" className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-(--text-secondary)">
						{aligned.series.map((item) => (
							<li key={item.id} className="min-w-0 wrap-anywhere">
								<strong className="text-(--text-primary)">{item.label}</strong> {item.title}{" "}
								<span className="font-data">{item.id}</span>
							</li>
						))}
					</ul>
					{/* biome-ignore lint/a11y/noStaticElementInteractions: 点击对比曲线位置直接钉住分歧锚点日，下方同步提供键盘按钮组。 */}
					{/* biome-ignore lint/a11y/useKeyWithClickEvents: 键盘操作通过下方锚点日期按钮组完整覆盖。 */}
					<div
						data-testid="backtest-inline-chart-click-surface"
						className="cursor-crosshair"
						onClick={(event) => {
							const axis = dateAxis.current?.getBoundingClientRect();
							if (!axis || axis.width <= 0 || event.clientY > Math.ceil(axis.bottom)) return;
							// Clicks use whole CSS pixels, but the two endpoints can be fractional.
							if (event.clientX < Math.floor(axis.left) || event.clientX > Math.ceil(axis.right)) return;
							const ratio = Math.max(0, Math.min(1, (event.clientX - axis.left) / axis.width));
							const index = Math.round(ratio * (aligned.dates.length - 1));
							const targetDate = aligned.dates[index];
							if (targetDate) {
								onPinnedDateChange(pinnedDate === targetDate ? null : targetDate);
							}
						}}
					>
						<MacroMiniChart
							title="多运行归一净值叠加（首点 = 1.00 · 点击曲线可钉住分歧锚点日）"
							ariaLabel="已选回测运行的原地归一净值对比曲线"
							dates={aligned.dates}
							dateAxisRef={dateAxis}
							height={176}
							series={aligned.series}
						/>
					</div>
					<div className="flex flex-wrap items-center gap-1.5 text-xs">
						<span className="text-(--text-tertiary)">钉住分歧锚点日：</span>
						{sampleDates.map((date) => {
							const active = pinnedDate === date;
							return (
								<button
									key={date}
									type="button"
									aria-pressed={active}
									onClick={() => onPinnedDateChange(active ? null : date)}
									className={`rounded-(--radius-xs) border px-1.5 py-0.5 font-data tabular-nums transition-colors ${
										active
											? "border-(--brand-accent) bg-(--brand-accent-subtle) text-(--brand-accent)"
											: "border-(--border-subtle) text-(--text-secondary) hover:border-(--border-strong)"
									}`}
								>
									{date}
								</button>
							);
						})}
					</div>
				</>
			)}
		</section>
	);
}
