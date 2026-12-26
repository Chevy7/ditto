import { useQuery } from "@tanstack/react-query";
import { lazy, Suspense, useMemo, useState } from "react";
import type { BarPeriod } from "@/components/chart";
import { InstrumentAutocomplete, type InstrumentAutocompleteOption } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import type { QuickChartSyncGroup } from "@/components/shell";
import { Button } from "@/components/ui/button";
import {
	type chartMinuteClock,
	INTRADAY_PERIOD_OPTIONS,
	instrumentEntityQueries,
	isIntradayBarPeriod,
	mapIntradayBarsToCockpit,
	resolvePricePrecision,
} from "@/entities/instrument";
import { toCockpitBars, tradeDateToUnix, useInstrumentChart, useInstrumentDetail } from "@/features/instruments";

const LazyChartCockpit = lazy(() => import("@/components/chart").then((module) => ({ default: module.ChartCockpit })));

export interface LinkedQuickChartPaneCardProps {
	readonly paneIndex: number;
	readonly defaultPeriod: BarPeriod;
	readonly defaultInstrumentId: number;
	readonly defaultTicker: string;
	readonly defaultName: string;
	readonly startDate: string;
	readonly effectiveEndDate: string;
	readonly minuteClock: ReturnType<typeof chartMinuteClock>;
	readonly clockPhase: "PRE_OPEN" | "POST_CLOSE";
	readonly clockAsOfDate: string | null;
	readonly inheritedSyncGroup: QuickChartSyncGroup;
	readonly symbolOptions: readonly InstrumentAutocompleteOption[];
	readonly onSymbolSearchQueryChange?: (q: string) => void;
	readonly height?: number;
}

export function LinkedQuickChartPaneCard({
	paneIndex,
	defaultPeriod,
	defaultInstrumentId,
	defaultTicker,
	defaultName,
	startDate,
	effectiveEndDate,
	minuteClock,
	clockPhase,
	clockAsOfDate,
	inheritedSyncGroup,
	symbolOptions,
	onSymbolSearchQueryChange,
	height = 240,
}: LinkedQuickChartPaneCardProps) {
	const { clockMode } = minuteClock;
	const [period, setPeriod] = useState<BarPeriod>(defaultPeriod);
	const [paneGroupOverride, setPaneGroupOverride] = useState<QuickChartSyncGroup | null>(null);
	const [customSymbol, setCustomSymbol] = useState<InstrumentAutocompleteOption | null>(null);
	const [showSymbolPicker, setShowSymbolPicker] = useState(false);

	const activeInstrumentId = customSymbol?.instrumentId ?? defaultInstrumentId;
	const activeTicker = customSymbol?.tsCode ?? defaultTicker;
	const activeName = customSymbol?.name ?? defaultName;
	const effectiveGroup = paneGroupOverride ?? inheritedSyncGroup;
	const rangeId =
		effectiveGroup === "none"
			? `quick-grid-indep-${paneIndex}-${activeInstrumentId}`
			: `quick-grid-group-${effectiveGroup}`;

	const intradaySelected = isIntradayBarPeriod(period);
	const detail = useInstrumentDetail(String(activeInstrumentId));
	const pricePrecision = useMemo(
		() =>
			resolvePricePrecision({
				priceIncrement: detail.data?.price_increment,
				assetClass: detail.data?.asset_class ?? customSymbol?.assetClass,
			}),
		[detail.data?.price_increment, detail.data?.asset_class, customSymbol?.assetClass],
	);
	const chartQuery = useInstrumentChart(
		String(activeInstrumentId),
		{
			adjustment: "none",
			...(clockMode === "historical" && clockAsOfDate ? { asOfDate: clockAsOfDate, phase: clockPhase } : {}),
			startDate,
			endDate: effectiveEndDate,
			period: intradaySelected ? "daily" : period,
		},
		{ keepPrevious: false },
	);

	const intradayQuery = useQuery(
		instrumentEntityQueries.intradayBars({
			keyInstrumentId: activeInstrumentId,
			period: intradaySelected ? period : "15m",
			adjustment: "none",
			...minuteClock,
			lookbackDays: 5,
			overlays: ["vwap"],
			refresh: clockMode === "live",
			enabled: Boolean(activeInstrumentId > 0 && intradaySelected),
			keepPrevious: false,
		}),
	);

	const usingIntraday =
		intradaySelected &&
		!intradayQuery.isError &&
		!intradayQuery.data?.fallback_to_daily &&
		(intradayQuery.data?.bars?.length ?? 0) > 0;
	const dailyBars = useMemo(() => (chartQuery.data ? toCockpitBars(chartQuery.data.bars) : []), [chartQuery.data]);
	const mappedIntraday = useMemo(
		() =>
			usingIntraday
				? mapIntradayBarsToCockpit(
						intradayQuery.data,
						{
							showReferenceLines: false,
							showVwap: true,
							showStructure: false,
						},
						pricePrecision,
					)
				: null,
		[intradayQuery.data, usingIntraday, pricePrecision],
	);
	const activeBars = mappedIntraday ? mappedIntraday.bars : dailyBars;
	const asOfTime = useMemo(
		() => (clockMode === "historical" && clockAsOfDate ? tradeDateToUnix(clockAsOfDate) : null),
		[clockAsOfDate, clockMode],
	);

	const cycleGroup = () => {
		const order: readonly QuickChartSyncGroup[] = ["A", "B", "none"];
		const nextIdx = (order.indexOf(effectiveGroup) + 1) % order.length;
		setPaneGroupOverride(order[nextIdx] ?? "A");
	};

	return (
		<div
			data-testid={`quick-chart-grid-pane-${paneIndex}`}
			data-pane-sync-group={effectiveGroup}
			data-pane-range-id={rangeId}
			className="flex flex-col gap-1.5 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) p-2"
		>
			<div className="flex flex-wrap items-center justify-between gap-1.5 border-b border-(--border-subtle) pb-1.5 text-xs">
				<div className="flex min-w-0 items-center gap-1.5">
					<span className="truncate font-data font-semibold text-(--text-primary)">{activeTicker}</span>
					<span className="truncate text-(--text-tertiary)">{activeName}</span>
					<button
						type="button"
						data-testid={`quick-chart-pane-${paneIndex}-symbol-toggle`}
						onClick={() => setShowSymbolPicker((v) => !v)}
						className="rounded-(--radius-2) border border-(--border-subtle) px-1.5 py-0.5 text-xs text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg)"
					>
						{customSymbol ? "换标" : "对比"}
					</button>
					{customSymbol && (
						<button
							type="button"
							data-testid={`quick-chart-pane-${paneIndex}-symbol-reset`}
							onClick={() => setCustomSymbol(null)}
							className="text-xs text-(--text-tertiary) hover:text-(--text-primary)"
						>
							跟随主标
						</button>
					)}
				</div>
				<div className="flex items-center gap-1">
					<select
						aria-label={`窗格 ${paneIndex + 1} 周期`}
						data-testid={`quick-chart-pane-${paneIndex}-period`}
						value={period}
						onChange={(e) => setPeriod(e.currentTarget.value as BarPeriod)}
						className="h-6 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-strip) px-1.5 text-xs text-(--text-primary)"
					>
						{INTRADAY_PERIOD_OPTIONS.map((opt) => (
							<option key={opt.value} value={opt.value}>
								{opt.label}
							</option>
						))}
					</select>
					<button
						type="button"
						data-testid={`quick-chart-pane-${paneIndex}-group-btn`}
						title="点击切换该窗格十字线/缩放联动组（A / B / 独立）"
						onClick={cycleGroup}
						className="h-6 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-strip) px-1.5 font-data text-xs text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg)"
					>
						{effectiveGroup === "none" ? "独立" : `${effectiveGroup}组`}
					</button>
				</div>
			</div>

			{showSymbolPicker && (
				<div className="pb-1">
					<InstrumentAutocomplete
						label={`窗格 ${paneIndex + 1} 对比标的`}
						options={symbolOptions}
						value={customSymbol}
						onQueryChange={onSymbolSearchQueryChange}
						onSelect={(opt) => {
							setCustomSymbol(opt);
							setShowSymbolPicker(false);
						}}
						placeholder="代码/名称切换对比标的…"
						testId={`quick-chart-pane-${paneIndex}-symbol-input`}
					/>
				</div>
			)}

			{!detail.data ? (
				detail.isError ? (
					<div role="status" className="p-3 text-sm">
						证券精度待核{" "}
						<Button type="button" variant="outline" size="xs" onClick={() => void detail.refetch()}>
							重试证券信息
						</Button>
					</div>
				) : (
					<LoadingSkeleton variant="chart" />
				)
			) : activeBars.length === 0 ? (
				chartQuery.isLoading || (intradaySelected && intradayQuery.isLoading) ? (
					<LoadingSkeleton variant="chart" />
				) : (
					<p className="py-6 text-center text-xs text-(--text-tertiary)">暂无该周期 K 线样本</p>
				)
			) : (
				<Suspense fallback={<LoadingSkeleton variant="chart" />}>
					<LazyChartCockpit
						key={`pane-${paneIndex}-${activeInstrumentId}-${usingIntraday ? period : "daily"}`}
						chartId={`quick-chart-pane-${paneIndex}-${activeInstrumentId}`}
						rangeId={rangeId}
						ariaLabel={`窗格 ${paneIndex + 1} ${activeTicker} ${activeName} ${period} 联动图表`}
						series={[
							{
								id: "price",
								label: activeTicker,
								kind: "candle",
								color: "var(--chart-series-up)",
								bars: activeBars,
							},
						]}
						overlays={mappedIntraday?.overlays ?? []}
						timeVisible={usingIntraday}
						pricePrecision={pricePrecision}
						showVolumePane
						height={height}
						asOf={!usingIntraday && asOfTime !== null ? { time: asOfTime, label: `QueryClock ${clockAsOfDate}` } : null}
						asOfIsDecisionClock={clockMode === "historical"}
						identity={{
							dataSourceName: usingIntraday
								? `分钟线 ${intradayQuery.data?.source ?? "eltdx"}`
								: chartQuery.data?.sources.join(",") || "ditto-lake",
							asOfIso: usingIntraday ? (intradayQuery.data?.fetched_at ?? null) : (chartQuery.data?.as_of ?? null),
							snapshotId: usingIntraday ? null : (chartQuery.data?.source_snapshot_ids.join(",") ?? null),
							adjustment: chartQuery.data?.adjustment ?? "none",
							period: usingIntraday ? period : (chartQuery.data?.period ?? "daily"),
						}}
					/>
				</Suspense>
			)}
		</div>
	);
}
