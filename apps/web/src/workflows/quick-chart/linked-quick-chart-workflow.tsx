import { useNavigate } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { lazy, Suspense, useMemo } from "react";
import type { CockpitMarker, CockpitPriceZone } from "@/components/chart";
import { LinkedQuickChartSplit } from "@/components/shell";
import { toCockpitBars, tradeDateToUnix, useInstrumentChart } from "@/features/instruments";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore } from "@/features/shell";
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

	const chartQuery = useInstrumentChart(instrumentId, {
		adjustment: "none",
		allowExperimental: false,
		startDate,
		endDate: effectiveEndDate,
		period: "daily",
	});

	const bars = useMemo(() => (chartQuery.data ? toCockpitBars(chartQuery.data.bars) : []), [chartQuery.data]);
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
				<div className="space-y-3">
					{chartQuery.isLoading ? (
						<div
							data-testid="quick-chart-loading"
							className="py-8 text-center text-xs text-(--color-foreground-secondary)"
						>
							正在加载 K 线行情…
						</div>
					) : chartQuery.isError ? (
						<div data-testid="quick-chart-error" className="py-8 text-center text-xs text-(--color-risk-critical-fg)">
							行情加载失败：{chartQuery.error instanceof Error ? chartQuery.error.message : "未知错误"}
						</div>
					) : bars.length === 0 ? (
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
								key={target?.instrumentId ?? "none"}
								chartId={`quick-chart-${target?.instrumentId ?? "none"}`}
								rangeId={`quick-chart-range-${target?.instrumentId ?? "none"}`}
								ariaLabel={`${target?.ticker ?? ""} ${target?.name ?? ""} 联动 K 线快查`}
								series={[
									{
										id: "price",
										label: target?.ticker ?? "价格",
										kind: "candle",
										color: "var(--chart-series-up)",
										bars,
									},
								]}
								showVolumePane
								height={340}
								{...(target?.markers && target.markers.length > 0 ? { markers: target.markers } : {})}
								{...(target?.priceZones && target.priceZones.length > 0 ? { priceZones: target.priceZones } : {})}
								{...(target?.initialFocusTime !== undefined ? { initialFocusTime: target.initialFocusTime } : {})}
								asOf={asOfTime !== null ? { time: asOfTime, label: `QueryClock ${clockAsOfDate}` } : null}
								asOfIsDecisionClock={clockMode === "historical"}
								identity={{
									dataSourceName: chartQuery.data?.sources.join(",") || "ditto-lake",
									asOfIso: chartQuery.data?.as_of ?? null,
									snapshotId: chartQuery.data?.source_snapshot_ids.join(",") ?? null,
									adjustment: chartQuery.data?.adjustment ?? "none",
									period: chartQuery.data?.period ?? "daily",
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
