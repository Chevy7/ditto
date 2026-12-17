import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { lazy, Suspense, useMemo, useState } from "react";
import {
	fetchIntradayBars,
	fetchIntradayVolumeProfile,
	type IntradayOverlayLiteral,
	intradayQueryKeys,
} from "@/api/intraday";
import type { BarPeriod, CockpitMarker, CockpitPriceZone } from "@/components/chart";
import { LinkedQuickChartSplit } from "@/components/shell";
import { Button } from "@/components/ui/button";
import { toCockpitBars, tradeDateToUnix, useInstrumentChart } from "@/features/instruments";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore } from "@/features/shell";
import {
	INTRADAY_PERIOD_OPTIONS,
	isIntradayBarPeriod,
	mapIntradayBarsToCockpit,
	mapVolumeProfileToSpec,
} from "@/lib/intraday-chart-mapping";
import { dateYearsBefore, isValidIsoCalendarDate } from "@/lib/iso-calendar-date";

const LazyChartCockpit = lazy(() => import("@/components/chart").then((module) => ({ default: module.ChartCockpit })));

export interface LinkedQuickChartTarget {
	readonly instrumentId: number;
	readonly ticker: string;
	readonly name: string;
	readonly observeDate?: string | null;
	readonly startDate?: string | null;
	readonly markers?: readonly CockpitMarker[];
	readonly priceZones?: readonly CockpitPriceZone[];
	readonly initialFocusTime?: number | null;
	readonly extraPanels?: ReactNode;
}

export interface LinkedQuickChartWorkflowProps {
	readonly children: ReactNode;
	readonly open: boolean;
	readonly target: LinkedQuickChartTarget | null;
	readonly onClose: () => void;
	readonly returnFocusEl?: HTMLElement | null;
}

function defaultShanghaiToday(): string {
	const now = new Date(Date.now() + 8 * 60 * 60 * 1000);
	return now.toISOString().slice(0, 10);
}

export function LinkedQuickChartWorkflow({
	children,
	open,
	target,
	onClose,
	returnFocusEl,
}: LinkedQuickChartWorkflowProps) {
	const navigate = useNavigate();
	const clockMode = useQueryClockStore((state) => state.mode);
	const clockAsOfDate = useQueryClockStore((state) => state.asOfDate);
	const clockPhase = useQueryClockStore((state) => state.phase);
	const [period, setPeriod] = useState<BarPeriod>("daily");
	const [showVwap, setShowVwap] = useState(true);
	const [showRefLines, setShowRefLines] = useState(true);
	const [showVpoc, setShowVpoc] = useState(false);

	const effectiveEndDate = useMemo(() => {
		if (clockMode === "historical" && clockAsOfDate && isValidIsoCalendarDate(clockAsOfDate)) {
			return clockAsOfDate;
		}
		if (target?.observeDate && isValidIsoCalendarDate(target.observeDate)) {
			return target.observeDate;
		}
		return defaultShanghaiToday();
	}, [clockMode, clockAsOfDate, target?.observeDate]);

	const startDate = useMemo(() => {
		if (target?.startDate && isValidIsoCalendarDate(target.startDate) && target.startDate <= effectiveEndDate) {
			return target.startDate;
		}
		return dateYearsBefore(effectiveEndDate, 1);
	}, [effectiveEndDate, target?.startDate]);
	const instrumentId = open && target ? String(target.instrumentId) : "";
	const intradaySelected = isIntradayBarPeriod(period);

	const chartQuery = useInstrumentChart(instrumentId, {
		adjustment: "none",
		allowExperimental: false,
		startDate,
		endDate: effectiveEndDate,
		period: intradaySelected ? "daily" : period,
	});

	const activeOverlays = useMemo<readonly IntradayOverlayLiteral[]>(() => {
		const list: IntradayOverlayLiteral[] = [];
		if (showRefLines) list.push("reference_lines");
		if (showVwap) list.push("vwap");
		return list;
	}, [showRefLines, showVwap]);

	const intradayQuery = useQuery({
		queryKey: intradayQueryKeys.intradayBars({
			instrumentId: target?.instrumentId ?? 0,
			period: intradaySelected ? period : "15m",
			adjustment: "none",
			clockMode,
			asOfDate: clockMode === "historical" ? clockAsOfDate : effectiveEndDate,
			overlays: activeOverlays,
		}),
		queryFn: ({ signal }) =>
			fetchIntradayBars(
				{
					instrument_id: target?.instrumentId ?? 0,
					period: intradaySelected ? period : "15m",
					adjustment: "none",
					clock_mode: clockMode,
					as_of_date: clockMode === "historical" ? clockAsOfDate : effectiveEndDate,
					lookback_days: 5,
					overlays: [...activeOverlays],
					refresh: clockMode === "live",
				},
				signal,
			),
		enabled: Boolean(open && target && intradaySelected),
		retry: false,
	});

	const intradayFallbackActive =
		intradaySelected && (intradayQuery.isError || Boolean(intradayQuery.data?.fallback_to_daily));
	const usingIntraday = intradaySelected && !intradayFallbackActive && (intradayQuery.data?.bars?.length ?? 0) > 0;

	const vpTradeDate = intradayQuery.data?.bars?.at(-1)?.trade_date ?? effectiveEndDate;
	const vpQuery = useQuery({
		queryKey: intradayQueryKeys.volumeProfile(
			target?.instrumentId ?? 0,
			vpTradeDate,
			clockMode === "historical" ? clockAsOfDate : null,
		),
		queryFn: ({ signal }) =>
			fetchIntradayVolumeProfile(
				{
					instrument_id: target?.instrumentId ?? 0,
					trade_date: vpTradeDate,
					num_bins: 32,
					as_of_date: clockMode === "historical" ? clockAsOfDate : null,
				},
				signal,
			),
		enabled: Boolean(open && target && usingIntraday && showVpoc && vpTradeDate),
		retry: false,
	});

	const dailyBars = useMemo(() => (chartQuery.data ? toCockpitBars(chartQuery.data.bars) : []), [chartQuery.data]);
	const mappedIntraday = useMemo(
		() =>
			usingIntraday
				? mapIntradayBarsToCockpit(intradayQuery.data, {
						showReferenceLines: showRefLines,
						showVwap,
						showStructure: false,
					})
				: null,
		[intradayQuery.data, showRefLines, showVwap, usingIntraday],
	);
	const volumeProfile = useMemo(
		() => (usingIntraday && showVpoc ? mapVolumeProfileToSpec(vpQuery.data) : null),
		[showVpoc, usingIntraday, vpQuery.data],
	);

	const activeBars = mappedIntraday ? mappedIntraday.bars : dailyBars;
	const asOfTime = useMemo(
		() => (clockMode === "historical" && clockAsOfDate ? tradeDateToUnix(clockAsOfDate) : null),
		[clockMode, clockAsOfDate],
	);

	const subtitle = target
		? [
				target.ticker,
				clockMode === "historical" && clockAsOfDate
					? `历史 ${clockAsOfDate} ${clockPhase}`
					: target.observeDate
						? `观察日 ${target.observeDate}`
						: `截至 ${effectiveEndDate}`,
			].join(" · ")
		: undefined;

	return (
		<LinkedQuickChartSplit
			open={open && target !== null}
			onClose={onClose}
			title={target ? `${target.ticker} ${target.name}` : "联动 K 线快查"}
			{...(subtitle ? { subtitle } : {})}
			returnFocusEl={returnFocusEl ?? null}
			onExpandFullScreen={
				target
					? () => {
							onClose();
							const currentRoute = typeof window !== "undefined" ? window.location.pathname : "/";
							useNavigationTrailStore.getState().pushFrame({
								route: currentRoute,
								label: target.name || target.ticker,
								selectionKey: target.ticker,
							});
							void navigate({
								to: "/instruments/$id",
								params: { id: String(target.instrumentId) },
								search: {
									tab: "chart",
									...(target.observeDate && isValidIsoCalendarDate(target.observeDate)
										? { observeDate: target.observeDate }
										: {}),
								},
							});
						}
					: undefined
			}
			chartContent={
				<div className="space-y-2.5">
					{/* 5-tier period switcher + intraday overlays */}
					<div className="flex flex-wrap items-center justify-between gap-2">
						<fieldset
							aria-label="联动图表周期"
							className="inline-flex overflow-hidden rounded-(--radius-3) border border-(--border-strong) p-0"
						>
							{INTRADAY_PERIOD_OPTIONS.map((opt) => (
								<button
									key={opt.value}
									type="button"
									aria-pressed={period === opt.value}
									data-testid={`quick-chart-period-${opt.value}`}
									onClick={() => setPeriod(opt.value)}
									className={`min-h-6 min-w-6 px-2 py-1 text-xs transition-colors ${
										period === opt.value
											? "bg-(--interaction-selected-bg) font-medium text-(--text-primary)"
											: "bg-(--surface-panel-base) text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg)"
									}`}
								>
									{opt.label}
								</button>
							))}
						</fieldset>
						{intradaySelected && (
							<div className="flex flex-wrap items-center gap-2 text-xs text-(--text-secondary)">
								<label className="inline-flex items-center gap-1">
									<input type="checkbox" checked={showVwap} onChange={(e) => setShowVwap(e.currentTarget.checked)} />
									VWAP
								</label>
								<label className="inline-flex items-center gap-1">
									<input
										type="checkbox"
										checked={showRefLines}
										onChange={(e) => setShowRefLines(e.currentTarget.checked)}
									/>
									参考线
								</label>
								<label className="inline-flex items-center gap-1">
									<input type="checkbox" checked={showVpoc} onChange={(e) => setShowVpoc(e.currentTarget.checked)} />
									VPOC
								</label>
							</div>
						)}
					</div>

					{intradayFallbackActive && (
						<div
							role="status"
							data-testid="quick-chart-intraday-fallback"
							className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--feedback-banner-warning-border) bg-(--status-warn-bg) px-2.5 py-1.5 text-xs text-(--status-warn-fg)"
						>
							<span>分钟源暂不可用，已回退日线（保留 {period}）</span>
							<Button
								type="button"
								size="xs"
								variant="outline"
								data-testid="quick-chart-intraday-retry"
								onClick={() => void intradayQuery.refetch()}
							>
								恢复分钟源
							</Button>
						</div>
					)}

					{(!usingIntraday && chartQuery.isLoading) ||
					(intradaySelected && intradayQuery.isLoading && dailyBars.length === 0) ? (
						<div
							data-testid="quick-chart-loading"
							className="py-8 text-center text-xs text-(--color-foreground-secondary)"
						>
							正在加载 K 线行情…
						</div>
					) : !usingIntraday && chartQuery.isError ? (
						<div data-testid="quick-chart-error" className="py-8 text-center text-xs text-(--color-risk-critical-fg)">
							行情加载失败：{chartQuery.error instanceof Error ? chartQuery.error.message : "未知错误"}
						</div>
					) : activeBars.length === 0 ? (
						<div
							data-testid="quick-chart-empty"
							className="py-8 text-center text-xs text-(--color-foreground-secondary)"
						>
							当前观察区间内暂无可用 K 线记录
						</div>
					) : (
						<Suspense
							fallback={
								<div
									data-testid="quick-chart-loading"
									className="py-8 text-center text-xs text-(--color-foreground-secondary)"
								>
									正在初始化 K 线视图…
								</div>
							}
						>
							<LazyChartCockpit
								key={`${target?.instrumentId ?? "none"}-${usingIntraday ? period : "daily"}`}
								chartId={`quick-chart-${target?.instrumentId ?? "none"}`}
								rangeId={`quick-chart-range-${target?.instrumentId ?? "none"}`}
								ariaLabel={`${target?.ticker ?? ""} ${target?.name ?? ""} 联动 K 线快查`}
								series={[
									{
										id: "price",
										label: target?.ticker ?? "价格",
										kind: "candle",
										color: "var(--chart-series-up)",
										bars: activeBars,
									},
								]}
								overlays={mappedIntraday?.overlays ?? []}
								referenceLines={mappedIntraday?.referenceLines ?? []}
								volumeProfile={volumeProfile}
								priceLabels={mappedIntraday?.priceLabels ?? []}
								timeVisible={usingIntraday}
								showVolumePane
								height={340}
								{...(!usingIntraday && target?.markers && target.markers.length > 0 ? { markers: target.markers } : {})}
								{...(!usingIntraday && target?.priceZones && target.priceZones.length > 0
									? { priceZones: target.priceZones }
									: {})}
								{...(!usingIntraday && target?.initialFocusTime !== undefined
									? { initialFocusTime: target.initialFocusTime }
									: {})}
								asOf={
									!usingIntraday && asOfTime !== null ? { time: asOfTime, label: `QueryClock ${clockAsOfDate}` } : null
								}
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
					{target?.extraPanels && <div data-testid="quick-chart-extra-panels">{target.extraPanels}</div>}
				</div>
			}
		>
			{children}
		</LinkedQuickChartSplit>
	);
}
