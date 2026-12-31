import { useMemo } from "react";
import { ApiError } from "@/api/errors";
import { ChartCockpit } from "@/components/chart";
import { CapacityDecayChart, DittoTable, type DittoTableColumn, MonthlyReturnMatrix } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { describeApiError } from "@/lib/api-error-text";
import { useBacktestBenchmark, useBacktestNav, useBacktestReport, useBacktestRun } from "../hooks";
import { backtestExportContext } from "../lib/export-context";
import {
	alignedBenchmarkPoints,
	archivedBenchmarkLabel,
	benchmarkGapCount,
	drawdownBands,
	drawdownPoints,
	excessPoints,
	formatNav,
	formatSignedPercent,
	normalizedNavPoints,
} from "../lib/nav-chart-mapping";
import { benchmarkPath, drawdownMessages, reportPath } from "../lib/report-evidence";
import { formatRunTime } from "../lib/run-display";
import type { CapacityCurvePoint, DrawdownAnatomyItem, RegimePerformanceRow } from "../types";

interface BacktestOverviewProps {
	readonly jobId: string;
}

function dateToUnix(iso: string): number {
	return Math.floor(Date.parse(`${iso}T00:00:00Z`) / 1000);
}

function formatCapitalWan(capitalCny: number): string {
	const wan = capitalCny / 10_000;
	return `${wan.toLocaleString("zh-CN", { maximumFractionDigits: 0 })} 万`;
}

export function BacktestOverview({ jobId }: BacktestOverviewProps) {
	const navQuery = useBacktestNav(jobId);
	const reportQuery = useBacktestReport(jobId);
	const shouldFetchBenchmark = reportQuery.isSuccess && reportQuery.data.benchmarkStatus !== "not_configured";
	const benchmarkQuery = useBacktestBenchmark(jobId, shouldFetchBenchmark);
	const runQuery = useBacktestRun(jobId);

	const evidence = useMemo(() => {
		const report = reportQuery.data;
		const rows = navQuery.data ?? [];
		const bars = normalizedNavPoints(rows);
		const basis = reportPath(
			rows,
			report
				? {
						initialCash: report.initialCash,
						finalNav: report.finalNav,
						reportedDrawdownPct: report.alphaStats?.maxDrawdown ?? null,
						currency: report.feeStatement?.currency ?? report.dividendStatement?.currency ?? null,
						plannedSessions: report.coverage?.plannedSessions ?? null,
						periodStart: report.periodStart,
						periodEnd: report.periodEnd,
					}
				: undefined,
		);
		const benchmark = shouldFetchBenchmark ? benchmarkQuery.data : undefined;
		const checked = benchmarkPath(rows, benchmark, report?.coverage?.plannedSessions);
		const allow =
			report?.benchmarkStatus !== "unavailable" &&
			report?.benchmarkStatus !== "not_configured" &&
			!report?.benchmarkGap &&
			!benchmarkQuery.isError;
		const aligned =
			benchmark &&
			allow &&
			(checked.status === "matched" || checked.status === "series_only" || checked.status === "partial") &&
			benchmark.dates[0] === rows[0]?.tradeDate
				? alignedBenchmarkPoints(bars, benchmark)
				: [];
		const hasBenchmark = aligned.some((b) => b.close !== null);
		const full = hasBenchmark && checked.status !== "partial";
		return {
			basis,
			checked,
			navBars: bars,
			hasBenchmark,
			hasExcess: full,
			benchmarkBars: aligned,
			excessBars: full ? excessPoints(bars, aligned) : [],
			drawdownBars: drawdownPoints(bars, basis.initialPeak),
			bands: drawdownBands(bars, basis.initialPeak),
			benchmarkGaps: benchmarkGapCount(aligned),
		};
	}, [navQuery.data, reportQuery.data, benchmarkQuery.data, benchmarkQuery.isError, shouldFetchBenchmark]);
	const {
		basis,
		checked,
		navBars,
		hasBenchmark,
		hasExcess,
		benchmarkBars,
		excessBars,
		drawdownBars,
		bands,
		benchmarkGaps,
	} = evidence;
	const benchmarkAvailable = hasBenchmark;

	const tearsheet = reportQuery.data?.tearsheetAnalytics ?? null;
	const rollingSharpeBars = useMemo(
		() =>
			(tearsheet?.rollingMetrics ?? [])
				.filter((pt) => pt.rollingSharpe60d !== null)
				.map((pt) => ({ time: dateToUnix(pt.tradeDate), close: pt.rollingSharpe60d, volume: null })),
		[tearsheet?.rollingMetrics],
	);

	const drawdownColumns = useMemo<readonly DittoTableColumn<DrawdownAnatomyItem>[]>(
		() => [
			{
				id: "rank",
				header: "#",
				alwaysVisible: true,
				render: (r) => <span className="font-data tabular-nums">#{r.rank}</span>,
			},
			{
				id: "peak",
				header: "峰值日",
				render: (r) => <span className="font-data tabular-nums">{r.peakDate}</span>,
			},
			{
				id: "trough",
				header: "谷底日",
				render: (r) => <span className="font-data tabular-nums">{r.troughDate}</span>,
			},
			{
				id: "recovery",
				header: "恢复日",
				render: (r) => <span className="font-data tabular-nums">{r.recoveryDate ?? "未恢复"}</span>,
			},
			{
				id: "depth",
				header: "回撤深度",
				numeric: true,
				alwaysVisible: true,
				sortable: true,
				sortKey: "depthPct",
				render: (r) => (
					<span className="font-data text-(--color-market-down) tabular-nums">{r.depthPct.toFixed(2)}%</span>
				),
			},
			{
				id: "days",
				header: "水下天数",
				numeric: true,
				sortable: true,
				sortKey: "underwaterDays",
				render: (r) => <span className="font-data tabular-nums">{r.underwaterDays} 日</span>,
			},
			{
				id: "drag",
				header: "最大拖累标的",
				render: (r) => <span className="font-data">{r.topDragInstrument ?? "—"}</span>,
			},
		],
		[],
	);

	const capacityColumns = useMemo<readonly DittoTableColumn<CapacityCurvePoint>[]>(
		() => [
			{
				id: "capital",
				header: "模拟资金规模",
				alwaysVisible: true,
				sortable: true,
				sortKey: "capitalCny",
				render: (r) => <span className="font-data font-medium tabular-nums">{formatCapitalWan(r.capitalCny)}</span>,
			},
			{
				id: "annualReturn",
				header: "年化收益",
				numeric: true,
				sortable: true,
				sortKey: "annualReturnPct",
				render: (r) => (
					<span className="font-data tabular-nums">
						{r.annualReturnPct >= 0 ? "+" : "−"}
						{Math.abs(r.annualReturnPct).toFixed(2)}%
					</span>
				),
			},
			{
				id: "sharpe",
				header: "Sharpe",
				numeric: true,
				sortable: true,
				sortKey: "sharpe",
				render: (r) => <span className="font-data tabular-nums">{r.sharpe.toFixed(2)}</span>,
			},
			{
				id: "maxDd",
				header: "最大回撤",
				numeric: true,
				sortKey: "maxDrawdownPct",
				render: (r) => <span className="font-data tabular-nums">{r.maxDrawdownPct.toFixed(2)}%</span>,
			},
			{
				id: "costDrag",
				header: "费滑拖累",
				numeric: true,
				sortKey: "costDragPct",
				render: (r) => <span className="font-data tabular-nums">{r.costDragPct.toFixed(2)}%</span>,
			},
			{
				id: "advCapped",
				header: "ADV 上限拦截",
				numeric: true,
				sortKey: "advCappedOrders",
				render: (r) => <span className="font-data tabular-nums">{r.advCappedOrders} 笔</span>,
			},
		],
		[],
	);

	const regimeColumns = useMemo<readonly DittoTableColumn<RegimePerformanceRow>[]>(
		() => [
			{
				id: "regime",
				header: "宏观 / 市场状态",
				alwaysVisible: true,
				render: (r) => <span className="font-medium">{r.regime}</span>,
			},
			{
				id: "days",
				header: "交易日",
				numeric: true,
				sortKey: "days",
				render: (r) => <span className="font-data tabular-nums">{r.days}</span>,
			},
			{
				id: "annualReturn",
				header: "年化收益",
				numeric: true,
				sortable: true,
				sortKey: "annualReturnPct",
				render: (r) => (
					<span
						className={`font-data tabular-nums ${
							r.annualReturnPct > 0
								? "text-(--color-market-up)"
								: r.annualReturnPct < 0
									? "text-(--color-market-down)"
									: "text-(--color-market-flat)"
						}`}
					>
						{r.annualReturnPct > 0 ? "+" : r.annualReturnPct < 0 ? "−" : ""}
						{Math.abs(r.annualReturnPct).toFixed(2)}%
					</span>
				),
			},
			{
				id: "sharpe",
				header: "Sharpe",
				numeric: true,
				sortable: true,
				sortKey: "sharpe",
				render: (r) => <span className="font-data tabular-nums">{r.sharpe.toFixed(2)}</span>,
			},
			{
				id: "maxDd",
				header: "最大回撤",
				numeric: true,
				sortKey: "maxDrawdownPct",
				render: (r) => <span className="font-data tabular-nums">{r.maxDrawdownPct.toFixed(2)}%</span>,
			},
			{
				id: "winRate",
				header: "日胜率",
				numeric: true,
				sortKey: "winRatePct",
				render: (r) => <span className="font-data tabular-nums">{r.winRatePct.toFixed(1)}%</span>,
			},
		],
		[],
	);

	if (navQuery.isLoading) {
		return <LoadingSkeleton variant="table" rows={6} />;
	}
	if (navQuery.error) {
		const message = describeApiError(navQuery.error);
		return (
			<div className="rounded-(--radius-md) border border-(--color-led-danger) bg-(--color-surface-1) p-4 text-xs">
				<p role="alert" className="text-(--color-led-danger)">
					{message}
				</p>
				<Button size="sm" variant="outline" className="mt-3" onClick={() => void navQuery.refetch()}>
					重试净值序列
				</Button>
			</div>
		);
	}

	const nav = navQuery.data ?? [];
	const lastNav = nav.at(-1)?.nav;
	const benchmark = shouldFetchBenchmark ? benchmarkQuery.data : undefined;
	const report = reportQuery.data;
	const archivedGap = report?.benchmarkGap;
	const lastBenchmarkNav = hasBenchmark ? (benchmarkBars.at(-1)?.close ?? null) : null;
	const reported = reportQuery.isSuccess ? (benchmark?.benchmarkReturn ?? runQuery.data?.benchmarkReturn) : null;
	const benchmarkError = shouldFetchBenchmark ? benchmarkQuery.error : null;
	const benchmarkErrorText = benchmarkError ? describeApiError(benchmarkError) : null;
	const benchmarkUnconfigured = benchmarkError instanceof ApiError && benchmarkError.status === 404;

	const hasOverfitLights = report && (report.trialCount != null || report.dsr != null || report.pbo != null);

	return (
		<div className="space-y-4">
			<div className="grid min-w-0 gap-3 xl:grid-cols-[minmax(0,1fr)_20rem]">
				<section
					data-info-level="l2"
					data-info-unit="nav-curve"
					className="min-w-0 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
				>
					<div className="flex items-baseline justify-between gap-3">
						<div>
							<h3 className="text-sm font-semibold text-(--color-foreground)">净值 vs 基准</h3>
							<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
								{hasBenchmark ? "策略与基准首日归一为 1" : "策略以首个收盘点归一为 1"} · 回撤起点为
								{basis.initialPeak == null ? "首个有效收盘点" : "执行前初始资金"}
							</p>
						</div>
						<span className="font-data text-xs text-(--color-foreground-secondary) tabular-nums">
							共 {nav.length} 个净值点
						</span>
					</div>
					{navBars.length > 0 ? (
						<div className="mt-3" data-state={benchmarkGaps > 0 ? "benchmark-partial" : undefined}>
							{benchmarkGaps > 0 && (
								<p data-testid={`benchmark-gaps-${jobId}`} className="mb-2 text-xs text-(--color-foreground-secondary)">
									基准缺口 {benchmarkGaps} 处（缺失区间断口渲染，不插值）
								</p>
							)}
							<ChartCockpit
								chartId={`backtest-nav-${jobId}`}
								rangeId={`backtest-${jobId}`}
								ariaLabel="策略净值与基准叠加，附超额收益与回撤水下曲线"
								height={380}
								showRightEndLabels
								series={[
									{
										id: "nav",
										label: "策略净值",
										bars: navBars,
										color: "var(--chart-run-1)",
										lineWidth: 2,
										format: formatNav,
									},
									...(hasBenchmark
										? [
												{
													id: "benchmark",
													label: "基准",
													bars: benchmarkBars,
													color: "var(--chart-series-neutral)",
													lineWidth: 1 as const,
													format: formatNav,
												},
											]
										: []),
								]}
								bands={bands}
								subPanes={[
									...(hasExcess
										? [
												{
													id: "excess",
													label: "超额收益（策略−基准）",
													series: [
														{
															id: "excess",
															label: "超额",
															points: excessBars,
															color: "var(--chart-run-2)",
															format: formatSignedPercent,
														},
													],
												},
											]
										: []),
									{
										id: "drawdown",
										label: "回撤（水下 %）",
										series: [
											{
												id: "drawdown",
												label: "回撤",
												points: drawdownBars,
												color: "var(--chart-series-down)",
												kind: "histogram" as const,
												format: formatSignedPercent,
											},
										],
										height: 104,
									},
									...(rollingSharpeBars.length > 0
										? [
												{
													id: "rolling-sharpe",
													label: "滚动 60 日 Sharpe",
													series: [
														{
															id: "rolling-sharpe-60d",
															label: "60d Sharpe",
															points: rollingSharpeBars,
															color: "var(--chart-run-3)",
															format: (v: number) => v.toFixed(2),
														},
													],
													height: 88,
												},
											]
										: []),
								]}
								identity={{
									dataSourceName: `运行产物（nav.parquet + 基准行情归一）；${backtestExportContext(jobId, `${runQuery.data?.strategyId || "未记录"}@${runQuery.data?.strategyVersion || "未记录"}`, reportQuery.data)}`,
									period: `${nav[0]?.tradeDate} → ${nav.at(-1)?.tradeDate}`,
									knowledgeCutoff: null,
									publicationCutoff: null,
								}}
								exportName={`backtest-nav-${jobId}`}
							/>
						</div>
					) : (
						<p className="mt-8 text-xs text-(--color-foreground-secondary)">
							{nav.length ? "净值序列无效，无法绘图。" : "运行尚未产出净值点。"}
						</p>
					)}
					{reportQuery.isError && (
						<div role="alert" data-state="benchmark-unavailable" className="mt-3 text-sm text-(--color-led-danger)">
							报告无法核对，暂停基准比较。{describeApiError(reportQuery.error)}
							<Button size="sm" variant="outline" onClick={() => void reportQuery.refetch()}>
								重读报告
							</Button>
						</div>
					)}
					{reportQuery.isSuccess &&
						!benchmarkQuery.isLoading &&
						!benchmarkErrorText &&
						!benchmarkAvailable &&
						nav.length > 0 && (
							<p data-state="benchmark-unavailable" className="mt-3 text-xs text-(--color-foreground-secondary)">
								{archivedGap
									? archivedBenchmarkLabel(reportQuery.data)
									: report?.benchmarkStatus === "not_configured"
										? "本运行未配置基准（benchmark 未发布）"
										: checked.status === "invalid"
											? "基准日期或净值无效"
											: checked.status === "conflict"
												? "基准摘要与序列冲突，暂停叠加"
												: checked.status === "partial"
													? "起始日不同，无法叠加"
													: "未找到冻结基准轨迹，无法复算"}
							</p>
						)}
					{benchmarkQuery.isLoading && (
						<p className="mt-3 text-xs text-(--color-foreground-secondary)">正在加载基准…</p>
					)}
					{benchmarkUnconfigured && nav.length > 0 && (
						<p data-state="benchmark-unavailable" className="mt-3 text-xs text-(--color-foreground-secondary)">
							本运行未配置基准（benchmark 未发布）
						</p>
					)}
					{benchmarkErrorText && !benchmarkUnconfigured && (
						<div data-state="benchmark-unavailable" className="mt-3 border-t border-(--color-border-subtle) pt-3">
							<p role="alert" className="text-xs text-(--color-led-danger)">
								{benchmarkErrorText}
							</p>
							<Button size="sm" variant="outline" className="mt-2" onClick={() => void benchmarkQuery.refetch()}>
								重试基准序列
							</Button>
						</div>
					)}
				</section>
				<aside
					data-info-level="l2"
					data-info-unit="nav-summary"
					className="flex flex-col gap-4 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
				>
					<div>
						<h3 className="text-sm font-semibold text-(--color-foreground)">序列证据</h3>
						<dl className="mt-3 grid grid-cols-[1fr_auto] gap-x-4 gap-y-2.5 text-xs">
							<dt className="text-(--color-foreground-secondary)">策略末值</dt>
							<dd className="font-data text-(--color-foreground) tabular-nums">{lastNav?.toFixed(4) ?? "未发布"}</dd>
							<dt className="text-(--color-foreground-secondary)">基准末值（归一）</dt>
							<dd className="font-data text-(--color-foreground) tabular-nums">
								{lastBenchmarkNav !== null ? lastBenchmarkNav.toFixed(4) : "未发布"}
							</dd>
							<dt className="text-(--color-foreground-secondary)">基准收益</dt>
							<dd data-testid="overview-benchmark-state" className="font-data text-(--color-foreground) tabular-nums">
								{(() => {
									const curveLen = benchmark?.navs.length ?? 0;
									const missingCloseDays = report?.benchmarkGap?.missingDates.length ?? 0;
									if (report?.benchmarkStatus === "not_configured" || benchmarkUnconfigured) {
										return "未配置基准";
									}
									if (missingCloseDays > 0) {
										return `缺基准收盘价 ${missingCloseDays} 日`;
									}
									if (hasExcess && checked.periodPct != null && curveLen > 0) {
										return `${checked.periodPct.toFixed(2)}% · ${curveLen} 点可复算`;
									}
									if (reported != null && curveLen === 0) {
										return `摘要 ${reported.toFixed(2)}% · 0 点待核`;
									}
									if (reported != null) {
										return `摘要 ${reported.toFixed(2)}% · 待核`;
									}
									if (curveLen > 0 && benchmarkGaps > 0) {
										return `缺基准收盘价 ${benchmarkGaps} 日`;
									}
									return "未发布";
								})()}
							</dd>
							<dt className="text-(--color-foreground-secondary)">基准点数</dt>
							<dd className="font-data text-(--color-foreground) tabular-nums">
								{(() => {
									const curveLen = benchmark?.navs.length;
									const missingCloseDays = report?.benchmarkGap?.missingDates.length ?? 0;
									if (report?.benchmarkStatus === "not_configured" || benchmarkUnconfigured) return "未配置基准";
									if (missingCloseDays > 0) return `缺基准收盘价 ${missingCloseDays} 日`;
									if (curveLen == null) return "未发布";
									if (curveLen === 0) return "0 点待核";
									return hasExcess && benchmarkGaps === 0 ? `${curveLen} 点可复算` : `${curveLen} 点`;
								})()}
							</dd>
							<dt className="text-(--color-foreground-secondary)">最深回撤（水下曲线）</dt>
							<dd className="font-data text-(--color-foreground) tabular-nums">
								{basis.deepestPct !== null ? formatSignedPercent(basis.deepestPct / 100) : "—"}
							</dd>
							<dt className="text-(--color-foreground-secondary)">回撤区间</dt>
							<dd className="font-data text-(--color-foreground) tabular-nums">
								{basis.deepestPct !== null ? `${bands.length} 处` : "—"}
							</dd>
							{report?.alphaStats?.totalSlippage != null && (
								<>
									<dt className="text-(--color-foreground-secondary)">总滑点冲击</dt>
									<dd className="font-data text-(--color-foreground) tabular-nums">
										{report.alphaStats.totalSlippage.toFixed(2)} 元
									</dd>
								</>
							)}
						</dl>
						<p className="mt-3 text-xs leading-5 text-(--color-foreground-secondary)">
							<span data-testid="drawdown-evidence">
								{drawdownMessages[basis.status]}
								{basis.troughDay ? ` · ${basis.peakDay} → ${basis.troughDay}` : ""}
							</span>
						</p>
						<details className="mt-2 break-words text-xs leading-5 text-(--text-secondary)">
							<summary>运行、成本与冻结来源</summary>
							<p>
								{jobId} · {report?.engineVersion ?? "版本未记"} · 归档 {formatRunTime(report?.artifactCreatedAt ?? "")}
							</p>
							<p>
								日末账户净值 · {nav[0]?.tradeDate ?? "—"} 至 {nav.at(-1)?.tradeDate ?? "—"} · 调仓{" "}
								{report?.rebalanceFreq || "未记"}
							</p>
							<p>
								初始资金 {report?.initialCash ?? "—"}{" "}
								{report?.feeStatement?.currency ?? report?.dividendStatement?.currency ?? "币种待核"} · 费用{" "}
								{report?.alphaStats?.totalFees ?? "—"} · {report?.feeStatement?.policy ?? "费率待核"}
							</p>
							<p>
								基准 {report?.benchmarkGap?.benchmarkTicker ?? report?.benchmarkInstrumentId ?? "标识未记"} · 请求{" "}
								{report?.coverage?.requestedStart ?? "—"} 至 {report?.coverage?.requestedEnd ?? "—"} · 数据版本{" "}
								{report?.coverage?.dataVersion ?? "未记"}
							</p>
							<p>冻结输入截止 {formatRunTime(report?.coverage?.cutoff ?? "")} · 归档时间不代表行情发布时间</p>
						</details>
					</div>

					{/* Walk-Forward / Trial Count / DSR / CSCV PBO Overfitting Risk Lights */}
					{hasOverfitLights && (
						<div
							data-testid="backtest-overfit-lights"
							className="space-y-2 border-t border-(--color-border-subtle) pt-3 text-xs"
						>
							<h4 className="font-semibold text-(--color-foreground)">防过拟合风险灯</h4>
							<div className="space-y-1.5 font-data tabular-nums">
								{report.trialCount != null && (
									<div className="flex items-center justify-between">
										<span className="text-(--color-foreground-secondary)">自动试验计数</span>
										<span>{report.trialCount} 次</span>
									</div>
								)}
								{report.dsr != null && (
									<div className="flex items-center justify-between">
										<span className="text-(--color-foreground-secondary)">DSR 显著概率</span>
										<span
											className={
												report.dsr >= 0.95
													? "text-(--color-risk-normal)"
													: report.dsr >= 0.8
														? "text-(--color-risk-warning-fg)"
														: "text-(--color-risk-critical-fg)"
											}
										>
											{(report.dsr * 100).toFixed(1)}% {report.dsr >= 0.95 ? "通过" : "偏低"}
										</span>
									</div>
								)}
								{report.pbo != null && (
									<div className="flex items-center justify-between">
										<span className="text-(--color-foreground-secondary)">CSCV PBO 过拟合率</span>
										<span
											className={
												report.pbo <= 0.25
													? "text-(--color-risk-normal)"
													: report.pbo <= 0.5
														? "text-(--color-risk-warning-fg)"
														: "text-(--color-risk-critical-fg)"
											}
										>
											{(report.pbo * 100).toFixed(1)}% {report.pbo <= 0.25 ? "稳健" : "警戒"}
										</span>
									</div>
								)}
							</div>
						</div>
					)}
				</aside>
			</div>

			{/* Tearsheet v2 Analytics: Monthly Matrix, Top-N Drawdowns, Capacity Curve, Macro Regime Performance */}
			{tearsheet && (
				<div className="space-y-4" data-testid="backtest-tearsheet-v2">
					{tearsheet.monthlyReturns.length > 0 && (
						<MonthlyReturnMatrix rows={tearsheet.monthlyReturns} testId="backtest-monthly-returns" />
					)}

					<div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
						{tearsheet.topDrawdowns.length > 0 && (
							<section className="space-y-2">
								<h4 className="text-xs font-semibold text-(--color-foreground)">Top-N 回撤解剖表</h4>
								<DittoTable
									tableId={`backtest-drawdowns-${jobId}`}
									tableTestId="backtest-top-drawdowns"
									caption="Top-N 历史回撤解剖"
									rows={tearsheet.topDrawdowns}
									columns={drawdownColumns}
									getRowKey={(r) => `${r.rank}-${r.peakDate}`}
									emptyMessage="无回撤区间记录。"
								/>
							</section>
						)}

						{tearsheet.capacityCurve.length > 0 && (
							<section className="space-y-3">
								<h4 className="text-xs font-semibold text-(--color-foreground)">
									资金容量曲线（50万 / 500万 / 2,000万）
								</h4>
								<CapacityDecayChart points={tearsheet.capacityCurve} testId={`backtest-capacity-chart-${jobId}`} />
								<DittoTable
									tableId={`backtest-capacity-${jobId}`}
									tableTestId="backtest-capacity-curve"
									caption="不同资金规模容量与滑点拖累"
									rows={tearsheet.capacityCurve}
									columns={capacityColumns}
									getRowKey={(r) => String(r.capitalCny)}
									emptyMessage="无资金容量测算。"
								/>
							</section>
						)}
					</div>

					{tearsheet.regimePerformance.length > 0 && (
						<section className="space-y-2">
							<h4 className="text-xs font-semibold text-(--color-foreground)">宏观 / 市场状态分段绩效</h4>
							<DittoTable
								tableId={`backtest-regime-${jobId}`}
								tableTestId="backtest-regime-performance"
								caption="宏观与市场状态分段绩效表"
								rows={tearsheet.regimePerformance}
								columns={regimeColumns}
								getRowKey={(r) => r.regime}
								emptyMessage="无分段绩效数据。"
							/>
						</section>
					)}
				</div>
			)}
		</div>
	);
}
