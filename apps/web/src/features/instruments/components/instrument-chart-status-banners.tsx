import { useEffect, useRef } from "react";
import type { BarPeriod } from "@/components/chart/cockpit/chart-data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { IdentityText } from "@/components/ui/identity-text";
import { describeApiError } from "@/lib/api-error-text";
import { ErrorState } from "@/lib/error-boundary";
import { shortIdentity } from "@/lib/short-identity";
import { StaleIndicator } from "@/lib/stale-indicator";
import type { EtfNavResponse } from "../api/indicator-overlays";
import type { InstrumentChart } from "../api/instrument-workspace";
import type { InstrumentDrillContext } from "../types";

export interface InstrumentChartStatusBannersProps {
	readonly id: string;
	readonly period: BarPeriod;
	readonly drill?: InstrumentDrillContext | undefined;
	readonly anchoredEndDate: string | null;
	readonly endDate: string;
	readonly chartAsOf: string | null;
	readonly queryData: InstrumentChart | undefined;
	readonly queryError: unknown;
	readonly queryIsLoading: boolean;
	readonly queryIsError: boolean;
	readonly onRetryChart: () => void;
	readonly hasEffectiveAnswer: boolean;
	readonly effectiveLatestBar: InstrumentChart["bars"][number] | undefined;
	readonly navUnavailable: boolean;
	readonly navCoverage: EtfNavResponse["data_coverage"] | null;
	readonly navUnavailableTitle: string;
	readonly overlayShown: boolean;
	readonly intradaySelected: boolean;
	readonly intradayFallbackActive: boolean;
	readonly intradayIsLoading: boolean;
	readonly intradayDegradedReason?: string | null | undefined;
	readonly intradayError: unknown;
	readonly onRetryIntraday: () => void;
	readonly usingIntraday: boolean;
	readonly experimentalBlocked: boolean;
}

export function InstrumentChartStatusBanners({
	id,
	period,
	drill,
	anchoredEndDate,
	endDate,
	chartAsOf,
	queryData,
	queryError,
	queryIsLoading,
	queryIsError,
	onRetryChart,
	hasEffectiveAnswer,
	effectiveLatestBar,
	navUnavailable,
	navCoverage,
	navUnavailableTitle,
	overlayShown,
	intradaySelected,
	intradayFallbackActive,
	intradayIsLoading,
	intradayDegradedReason,
	intradayError,
	onRetryIntraday,
	usingIntraday,
	experimentalBlocked,
}: InstrumentChartStatusBannersProps) {
	// 下钻状态条挂载即滚入最近滚动祖先（block:"nearest"）：已完整可见时是
	// no-op；跨界（任意边缘）时最小滚动到完整可见——落地瞬间不呈现半裁形态。
	const drillBannerRef = useRef<HTMLDivElement | null>(null);
	useEffect(() => {
		if (!drill) return;
		const element = drillBannerRef.current;
		if (!element || typeof element.scrollIntoView !== "function") return;
		element.scrollIntoView({ block: "nearest" });
		const followUp = requestAnimationFrame(() => element.scrollIntoView({ block: "nearest" }));
		return () => cancelAnimationFrame(followUp);
	}, [drill]);

	const latestWeek = queryData?.bars.at(-1)?.week;
	const emptyWeek = queryData?.latest_week?.price_sessions.length === 0 ? queryData.latest_week : null;
	const stale = queryData?.stale_reason != null;
	const missingSessions = queryData?.missing_sessions ?? [];
	const partial = queryData?.bars.some((bar) => bar.partial) ?? false;

	const showDiagnosticStrip = Boolean(
		missingSessions.length > 0 ||
			effectiveLatestBar ||
			latestWeek ||
			partial ||
			(!hasEffectiveAnswer && queryData && (stale || queryData.latest_price_date)) ||
			emptyWeek ||
			queryData?.provisional_adjustment ||
			queryData?.missing_adjustment_sessions?.length ||
			navUnavailable ||
			overlayShown,
	);

	return (
		<>
			{drill && (
				<div
					ref={drillBannerRef}
					data-state="drill-focus"
					data-testid={`drill-focus-${id}`}
					className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-(--color-border-subtle) bg-(--color-interaction-hover-subtle-bg) px-3 py-2.5 text-xs leading-5"
				>
					<span className="font-medium text-(--color-foreground)">回测买卖点下钻</span>
					<span className="font-data text-(--color-foreground-secondary)">
						{drill.direction === "buy" ? "买入" : "卖出"} · {drill.date}
					</span>
					<span className="font-data text-(--color-foreground-secondary)">
						run <IdentityText value={drill.runId} />
					</span>
					<span className="font-data text-(--color-foreground-secondary)">as_of {drill.asOf || "—"}</span>
					<span className="text-(--color-foreground-secondary)">决策线为源 run as_of；K 线按当前图表来源截止</span>
					{drill.runId.trim() ? (
						<a
							href={`/research/backtests/${encodeURIComponent(drill.runId)}`}
							className="font-medium text-(--color-accent) underline underline-offset-2 hover:text-(--brand-accent-hover)"
						>
							返回回测 {shortIdentity(drill.runId)}
						</a>
					) : null}
				</div>
			)}

			{anchoredEndDate && (
				<div
					data-state="observe-anchor"
					data-testid={`observe-anchor-${id}`}
					className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-(--color-border-subtle) px-3 py-1.5 text-xs"
				>
					<span className="font-medium text-(--color-foreground)">观察日锚定</span>
					<span className="font-data text-(--color-foreground-secondary)">{anchoredEndDate}</span>
					<span className="text-(--color-foreground-tertiary)">
						来自观察面（自选/筛选）的同一交易日；
						{endDate === anchoredEndDate ? "K 线截至该日" : "截至日期已手动覆盖"} ·{" "}
						{chartAsOf ? "使用所选信息截止" : "知识截止为服务端当前时钟"}
					</span>
				</div>
			)}

			{showDiagnosticStrip && (
				<div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 border-b border-(--border-subtle) px-3 py-1 text-xs text-(--text-tertiary)">
					{!hasEffectiveAnswer && queryData && (stale || queryData.latest_price_date) && (
						<span className="inline-flex items-center gap-1.5 whitespace-nowrap">
							{stale && <StaleIndicator isStale />}
							数据截至 {queryData.latest_price_date ?? "—"}
							{stale &&
								` · ${queryData.stale_reason === "missing_expected_session" ? "交易日价格缺失" : "当前没有可见价格"}`}
						</span>
					)}
					{missingSessions.length > 0 && (
						<details data-testid={`chart-gaps-${id}`} data-state="bars-partial">
							<summary className="cursor-pointer list-none underline underline-offset-2">
								缺失交易日 {missingSessions.length} 天（展开查看）
							</summary>
							<span className="tabular-nums break-words">{missingSessions.join("、")}</span>
						</details>
					)}
					{effectiveLatestBar && (
						<span className="font-data tabular-nums">
							价格可得 {effectiveLatestBar.available_at} · 发布 {effectiveLatestBar.published_at}
						</span>
					)}
					{latestWeek && (
						<details>
							<summary className="cursor-pointer underline underline-offset-2">
								{latestWeek.status === "closed"
									? "已收周"
									: latestWeek.status === "forming"
										? "本周形成中"
										: "周线数据不完整"}
								{" · 最后开市日 "}
								{latestWeek.last_open_session ?? "待证"}
								{" · 已含日线 "}
								{latestWeek.price_sessions.length} 日
							</summary>
							<p>日线 {latestWeek.price_sessions.join("、")}</p>
							{latestWeek.no_trade_sessions.length > 0 && <p>已证无交易 {latestWeek.no_trade_sessions.join("、")}</p>}
							{latestWeek.uncovered_sessions.length > 0 && <p>未纳入 {latestWeek.uncovered_sessions.join("、")}</p>}
							{latestWeek.missing_adjustment_sessions.length > 0 && (
								<p>复权待证 {latestWeek.missing_adjustment_sessions.join("、")}</p>
							)}
						</details>
					)}
					{partial && (!latestWeek || queryData?.bars.slice(0, -1).some((bar) => bar.partial)) && (
						<span data-state="bars-partial">部分周期不完整</span>
					)}
					{emptyWeek && (
						<span>
							请求末周
							{emptyWeek.status === "forming" ? "形成中" : emptyWeek.status === "no_trades" ? "无交易" : "数据不完整"}
							{" · 最后开市日 "}
							{emptyWeek.last_open_session ?? "待证或休市"}
							{" · 已含日线 0 日"}
							{emptyWeek.uncovered_sessions.length > 0 && ` · 未纳入 ${emptyWeek.uncovered_sessions.join("、")}`}
						</span>
					)}
					{queryData?.provisional_adjustment && (
						<span>
							{queryData.adjustment_anchor_date
								? `前复权暂按 ${queryData.adjustment_anchor_date} 已知因子对齐，最新锚尚待证。`
								: "前复权锚待证。当前没有具备复权依据的日线。"}
						</span>
					)}
					{queryData?.missing_adjustment_sessions?.length ? (
						<details>
							<summary className="cursor-pointer underline">
								复权待证 {queryData.missing_adjustment_sessions.length} 个交易日
							</summary>
							<p className="break-words">{queryData.missing_adjustment_sessions.join("、")}</p>
						</details>
					) : null}
					{navUnavailable && (
						<span data-state="nav-unavailable" title={navUnavailableTitle}>
							净值数据不可得
							{navCoverage?.measured_end ? `（库内至 ${navCoverage.measured_end}）` : ""}
						</span>
					)}
					{overlayShown && <span>CSV 导出仅含 K 线；叠加线（MA/轨道/净值）不入导出，身份见图例</span>}
				</div>
			)}

			{intradayFallbackActive && (
				<div
					role="status"
					data-testid="intraday-fallback-banner"
					className="mx-3 mt-2 flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--feedback-banner-warning-border) bg-(--status-warn-bg) px-3 py-2 text-xs text-(--status-warn-fg)"
				>
					<span>
						日内分钟源暂不可用（
						{intradayDegradedReason ?? describeApiError(intradayError)}
						），已优雅回退日线视图并保留所选周期 {period}。
					</span>
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="intraday-retry-button"
						onClick={onRetryIntraday}
					>
						恢复分钟源
					</Button>
				</div>
			)}

			{((intradaySelected && intradayIsLoading && !queryData) || (!intradaySelected && queryIsLoading)) && (
				<LoadingSkeleton variant="chart" />
			)}
			{!intradaySelected && queryIsError && !experimentalBlocked && (
				<ErrorState description={describeApiError(queryError)} onRetry={onRetryChart} />
			)}
			{experimentalBlocked && (
				<div
					data-state="experimental-disabled"
					className="m-3 rounded-(--radius-3) border border-(--border-default) bg-(--surface-panel-base) p-4 text-sm text-(--text-secondary)"
				>
					该资产类别行情数据集尚未晋级（实验性数据成熟度门控，fail closed）。
					<br />
					可在「区间与复权」中勾选「包含实验性研究数据」用于研究浏览。
					<button
						type="button"
						onClick={onRetryChart}
						className="mt-3 rounded-md border border-(--color-border-primary) bg-(--color-surface-1) px-3 py-1.5 text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
					>
						重试
					</button>
				</div>
			)}
			{!usingIntraday && queryData?.bars.length === 0 && (
				<div className="p-10 text-center text-sm text-(--text-tertiary)">
					所选日期范围没有可见行情；可放宽日期范围或在数据看台确认该标的的摄取覆盖。
				</div>
			)}
		</>
	);
}
