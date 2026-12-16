import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";
import {
	ChartCockpit,
	type CockpitBar,
	type CockpitMarker,
	type CockpitPriceZone,
	type CockpitSubPane,
	resolveChartTheme,
} from "@/components/chart";
import {
	BrinsonAttributionChart,
	ContributionBar,
	DittoTable,
	type DittoTableColumn,
	type ExecutionAlphaLegId,
	ExecutionAlphaWaterfall,
	MonthlyPnlCalendarHeatmap,
} from "@/components/data";
import { Button } from "@/components/ui/button";
import { useQueryClockStore } from "@/features/shell";
import { useBarReplay } from "@/hooks/use-bar-replay";
import { shanghaiTodayIso } from "@/lib/format-market";
import { fetchManualAccounts } from "../api/manual-accounts";
import { fetchPaperAccounts } from "../api/paper-accounts";
import { tradingKeys } from "../api/query-keys";
import {
	fetchReplayMoneyflow,
	fetchReviewCalendar,
	fetchReviewCockpit,
	fetchReviewTagStats,
	fetchReviewTrades,
	type PlanDeviationItemResponse,
	reviewCockpitKeys,
	type TagExpectancyRowResponse,
	type TradeOverlayBundleResponse,
	type TradeReplayMetricsResponse,
} from "../api/review-cockpit";
import { triggerBlobDownload } from "../lib/download";

export interface ReviewStrategyOption {
	readonly strategyId: string;
	readonly name: string;
}

export interface ReviewInstrumentLabel {
	readonly tsCode: string;
	readonly name: string;
}

export interface ReviewCockpitPageProps {
	readonly initialAccountId?: string | undefined;
	readonly initialAccountKind?: "manual" | "paper" | undefined;
	readonly initialStartDate?: string | undefined;
	readonly initialEndDate?: string | undefined;
	readonly initialExpandedPlanId?: string | undefined;
	readonly strategyOptions?: readonly ReviewStrategyOption[] | undefined;
	readonly instrumentLabelsById?: Readonly<Record<number, ReviewInstrumentLabel>> | undefined;
}

const MISSING_COMPARATOR_LABELS: Readonly<Record<string, string>> = {
	paper_account_id: "独立 Paper 模拟账户",
	paper_account_missing: "独立 Paper 模拟账户",
	strategy_id: "对照 Model 策略基线",
	model_strategy_missing: "对照 Model 策略基线",
	model_signals: "区间内 Model 策略调仓信号",
	model_signals_missing: "区间内 Model 策略调仓信号",
	paper_history: "区间内 Paper 账户净值历史",
	paper_history_missing: "区间内 Paper 账户净值历史",
};

const BENCHMARK_INDEX_OPTIONS: readonly { readonly code: string; readonly label: string }[] = [
	{ code: "", label: "基准：自动匹配策略池" },
	{ code: "000300.SH", label: "沪深 300 (000300.SH)" },
	{ code: "000905.SH", label: "中证 500 (000905.SH)" },
	{ code: "000852.SH", label: "中证 1000 (000852.SH)" },
];

type PeriodPreset = "week" | "month" | "quarter" | "custom";

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 font-data text-xs text-(--color-foreground) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

function isoDateOffset(anchorIso: string, deltaDays: number): string {
	const d = new Date(`${anchorIso}T00:00:00Z`);
	if (Number.isNaN(d.getTime())) return anchorIso;
	d.setUTCDate(d.getUTCDate() + deltaDays);
	return d.toISOString().slice(0, 10);
}

function isoToUnix(iso: string): number {
	return Math.floor(Date.parse(`${iso}T00:00:00Z`) / 1000);
}

function fmtMoney(val: number): string {
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 0, maximumFractionDigits: 2 }).format(val);
}

function fmtSignedMoney(val: number): string {
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${fmtMoney(Math.abs(val))}`;
}

function fmtSignedPct(val: number): string {
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${(Math.abs(val) * 100).toFixed(2)}%`;
}

function buildReviewMarkdown(params: {
	readonly accountId: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly cockpit: Awaited<ReturnType<typeof fetchReviewCockpit>>;
	readonly tagRows: readonly TagExpectancyRowResponse[];
}): string {
	const { accountId, startDate, endDate, cockpit, tagRows } = params;
	const ci = cockpit.cash_identity;
	const wf = cockpit.alpha_waterfall;
	const br = cockpit.brinson;
	const lines = [
		`# Ditto 深度复盘备忘录（${accountId} · ${startDate} ~ ${endDate}）`,
		"",
		`- PIT 口径：账户 \`${accountId}\`（${cockpit.account_kind}），复盘区间 \`${startDate}\` 至 \`${endDate}\``,
		`- 资金恒等式：期初 ${fmtMoney(ci.opening_equity)} + 净入金 ${fmtSignedMoney(ci.net_external_inflow)} + 扣费后损益 ${fmtSignedMoney(ci.net_pnl_after_fees)} = 期末 ${fmtMoney(ci.ending_equity)}（总变化 ${fmtSignedMoney(ci.total_change)} 元）`,
		wf
			? `- 四腿执行 Alpha：Model ${(wf.model_return * 100).toFixed(2)}% → Paper ${(wf.paper_return * 100).toFixed(2)}% → Manual ${(wf.manual_return * 100).toFixed(2)}%（摩擦 ${(wf.delta_friction * 100).toFixed(2)}% / 择时 ${(wf.delta_timing * 100).toFixed(2)}% / 否决 ${(wf.delta_veto * 100).toFixed(2)}% / 覆盖与离场 ${(wf.delta_override_exit * 100).toFixed(2)}%）`
			: "- 执行 Alpha 瀑布：当前缺少独立 Paper 对照或策略信号基线，未满足三轨可比条件",
		`- Brinson 归因：超额 ${(br.excess_return * 100).toFixed(2)}% = 配置 ${(br.total_allocation * 100).toFixed(2)}% + 选股 ${(br.total_selection * 100).toFixed(2)}% + 交互 ${(br.total_interaction * 100).toFixed(2)}%`,
		"",
		"## PA / ICT / 威科夫标签 1R 期望矩阵",
		"| 标签 | 笔数 | 胜率 | 1R样本 | 期望R | 平均MAE(R) | 平均MFE(R) |",
		"|---|---:|---:|---:|---:|---:|---:|",
		...tagRows.map(
			(r) =>
				`| ${r.tag} | ${r.trade_count} | ${(r.win_rate * 100).toFixed(1)}% | ${r.r_sample_count} | ${r.expectancy_r !== null ? r.expectancy_r.toFixed(2) : "—"} | ${r.avg_mae_r !== null ? r.avg_mae_r.toFixed(2) : "—"} | ${r.avg_mfe_r !== null ? r.avg_mfe_r.toFixed(2) : "—"} |`,
		),
	];
	return lines.join("\n");
}

function buildTradesCsv(
	accountId: string,
	startDate: string,
	endDate: string,
	trades: readonly TradeReplayMetricsResponse[],
): string {
	const header = [
		`# PIT_ACCOUNT=${accountId},PERIOD=${startDate}..${endDate}`,
		"trade_id,ts_code,name,entry_date,exit_date,entry_price,exit_price,quantity,net_pnl,return_pct,mae_pct,mfe_pct,risk_1r,realized_r,tags",
	];
	const rows = trades.map((t) =>
		[
			t.trade_id,
			t.ts_code,
			`"${t.name.replaceAll('"', '""')}"`,
			t.entry_date,
			t.exit_date ?? "",
			t.entry_price,
			t.exit_price,
			t.quantity,
			t.net_pnl.toFixed(2),
			t.return_pct.toFixed(4),
			t.mae_pct.toFixed(4),
			t.mfe_pct.toFixed(4),
			t.risk_1r ?? "",
			t.realized_r ?? "",
			`"${t.tags.join(";")}"`,
		].join(","),
	);
	return [...header, ...rows].join("\n");
}

function exportSummaryPng(params: {
	readonly accountId: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly cockpit: Awaited<ReturnType<typeof fetchReviewCockpit>>;
}): void {
	const canvas = document.createElement("canvas");
	canvas.width = 960;
	canvas.height = 420;
	const ctx = canvas.getContext("2d");
	if (!ctx) return;
	const theme = resolveChartTheme();
	const styles = window.getComputedStyle(document.documentElement);
	const bg = styles.getPropertyValue("--surface-app").trim() || theme.background;
	const fg = styles.getPropertyValue("--text-primary").trim() || theme.axisText;
	const sub = styles.getPropertyValue("--text-secondary").trim() || theme.neutral;
	ctx.fillStyle = bg;
	ctx.fillRect(0, 0, canvas.width, canvas.height);
	ctx.fillStyle = fg;
	ctx.font = "600 22px sans-serif";
	ctx.fillText(`Ditto 复盘摘要 · ${params.accountId} (${params.startDate} ~ ${params.endDate})`, 32, 48);
	const ci = params.cockpit.cash_identity;
	const wf = params.cockpit.alpha_waterfall;
	ctx.font = "500 18px monospace";
	ctx.fillText(
		`总资产变化: ${fmtSignedMoney(ci.total_change)} 元  |  净入金: ${fmtSignedMoney(ci.net_external_inflow)} 元  |  扣费后损益: ${fmtSignedMoney(ci.net_pnl_after_fees)} 元`,
		32,
		104,
	);
	ctx.fillText(
		`期初 ${fmtMoney(ci.opening_equity)} + 净入金 ${fmtSignedMoney(ci.net_external_inflow)} + 损益 ${fmtSignedMoney(ci.net_pnl_after_fees)} = 期末 ${fmtMoney(ci.ending_equity)}`,
		32,
		142,
	);
	ctx.fillText(
		wf
			? `Model ${(wf.model_return * 100).toFixed(2)}% -> Paper ${(wf.paper_return * 100).toFixed(2)}% -> Manual ${(wf.manual_return * 100).toFixed(2)}%`
			: "Model / Paper / Manual: 未满足三轨可比条件",
		32,
		194,
	);
	ctx.fillStyle = sub;
	ctx.font = "400 14px monospace";
	ctx.fillText(
		`PIT 口径: 账户 ${params.accountId} | 区间 ${params.startDate}..${params.endDate} | 交易 ${params.cockpit.trade_count} 笔 | 1R样本 ${params.cockpit.r_sample_count} 笔`,
		32,
		376,
	);
	canvas.toBlob((blob) => {
		if (blob) triggerBlobDownload(`ditto-review-${params.accountId}-${params.startDate}-${params.endDate}.png`, blob);
	}, "image/png");
}

function TradeReplayDrawer({
	trade,
	overlayBundle,
	onClose,
}: {
	readonly trade: TradeReplayMetricsResponse;
	readonly overlayBundle: TradeOverlayBundleResponse | null;
	readonly onClose: () => void;
}) {
	const [showSwing, setShowSwing] = useState(false);
	const [showFvg, setShowFvg] = useState(false);
	const [showRvol, setShowRvol] = useState(false);
	const [showSmartMoney, setShowSmartMoney] = useState(false);

	const barDateStart = overlayBundle?.bars[0]?.trade_date ?? trade.entry_date;
	const barDateEnd = overlayBundle?.bars.at(-1)?.trade_date ?? trade.exit_date ?? trade.entry_date;
	const moneyflowQuery = useQuery({
		queryKey: ["portfolio-review-replay-moneyflow", trade.instrument_id, barDateStart, barDateEnd],
		queryFn: () =>
			fetchReplayMoneyflow({
				instrumentId: trade.instrument_id,
				startDate: barDateStart,
				endDate: barDateEnd,
			}),
		enabled: showSmartMoney && Boolean(trade.instrument_id),
	});

	const rawBars = useMemo<readonly CockpitBar[]>(
		() =>
			(overlayBundle?.bars ?? []).map((b) => ({
				time: isoToUnix(b.trade_date),
				open: b.open,
				high: b.high,
				low: b.low,
				close: b.close,
				volume: b.volume,
			})),
		[overlayBundle?.bars],
	);

	const rawMarkers = useMemo<readonly CockpitMarker[]>(() => {
		const list: CockpitMarker[] = [];
		const entryTime = isoToUnix(trade.entry_date);
		if (trade.signal_id) {
			list.push({
				id: `sig-${trade.trade_id}`,
				time: entryTime,
				kind: "signal",
				direction: "buy",
				label: "模型信号日",
			});
		}
		list.push({
			id: `buy-${trade.trade_id}`,
			time: entryTime,
			kind: "buy",
			label: `买入 @${trade.entry_price.toFixed(2)}`,
		});
		if (trade.exit_date) {
			list.push({
				id: `sell-${trade.trade_id}`,
				time: isoToUnix(trade.exit_date),
				kind: "sell",
				label: `卖出 @${trade.exit_price.toFixed(2)}`,
			});
		}
		if (showSwing && overlayBundle) {
			for (const pt of overlayBundle.swing_points) {
				list.push({
					id: `sw-${pt.trade_date}-${pt.kind}`,
					time: isoToUnix(pt.trade_date),
					confirmedTime: isoToUnix(pt.confirmed_date),
					kind: pt.kind,
					label: pt.kind === "swing_high" ? "SH" : "SL",
				});
			}
		}
		return list;
	}, [overlayBundle, showSwing, trade]);

	const rawPriceZones = useMemo<readonly CockpitPriceZone[]>(() => {
		const zones: CockpitPriceZone[] = [];
		const entryTime = isoToUnix(trade.entry_date);
		const endTime = trade.exit_date ? isoToUnix(trade.exit_date) : (rawBars.at(-1)?.time ?? entryTime);
		if (trade.mae_price > 0 && trade.mfe_price > trade.mae_price) {
			zones.push({
				id: `mae-mfe-${trade.trade_id}`,
				from: entryTime,
				to: Math.max(entryTime, endTime),
				// Full-trade MAE/MFE extremes are only known at trade exit (PIT anti-lookahead).
				confirmedTime: Math.max(entryTime, endTime),
				lowPrice: trade.mae_price,
				highPrice: trade.mfe_price,
				color: "var(--chart-run-5)",
				label: `MAE ${trade.mae_price.toFixed(2)} / MFE ${trade.mfe_price.toFixed(2)}`,
			});
		}
		if (showFvg && overlayBundle) {
			const lastTime = rawBars.at(-1)?.time ?? endTime;
			for (const fvg of overlayBundle.fvg_zones) {
				zones.push({
					id: `fvg-${fvg.start_date}-${fvg.kind}`,
					from: isoToUnix(fvg.start_date),
					to: lastTime,
					confirmedTime: isoToUnix(fvg.confirmed_date),
					lowPrice: fvg.low_price,
					highPrice: fvg.high_price,
					color: fvg.kind === "bullish" ? "var(--market-up-fg)" : "var(--market-down-fg)",
					label: fvg.kind === "bullish" ? "ICT Bull FVG" : "ICT Bear FVG",
				});
			}
		}
		return zones;
	}, [overlayBundle, rawBars, showFvg, trade]);

	const rawSubPanes = useMemo<readonly CockpitSubPane[]>(() => {
		const panes: CockpitSubPane[] = [];
		if (showRvol && overlayBundle && overlayBundle.relative_volume.length > 0) {
			panes.push({
				id: "rvol",
				label: "相对成交量 RVOL（纯前序基准）",
				series: [
					{
						id: "rvol",
						label: "RVOL",
						kind: "histogram",
						color: "var(--chart-run-1)",
						points: overlayBundle.relative_volume.map((pt) => ({
							time: isoToUnix(pt.trade_date),
							close: pt.relative_volume,
							volume: null,
						})),
					},
				],
			});
		}
		const mfRows = moneyflowQuery.data?.moneyflow?.rows ?? [];
		if (showSmartMoney && mfRows.length > 0) {
			const pts = mfRows
				.filter((row) => row.net_mf_amount != null)
				.map((row) => ({
					time: isoToUnix(row.trade_date),
					close: row.net_mf_amount as number,
					volume: null,
				}))
				.sort((a, b) => a.time - b.time);
			if (pts.length > 0) {
				panes.push({
					id: "smart-money",
					label: "主力资金净流（Smart Money）",
					series: [
						{
							id: "smart_money_net_flow",
							label: "主力净流",
							kind: "histogram",
							color: "var(--chart-run-3)",
							points: pts,
						},
					],
				});
			}
		}
		return panes;
	}, [moneyflowQuery.data, overlayBundle, showRvol, showSmartMoney]);

	const replay = useBarReplay({
		bars: rawBars,
		markers: rawMarkers,
		priceZones: rawPriceZones,
		subPanes: rawSubPanes,
	});

	const entryUnix = isoToUnix(trade.entry_date);
	const exitUnix = trade.exit_date ? isoToUnix(trade.exit_date) : null;
	const replayRevealsExit =
		!replay.replayActive || (exitUnix !== null && replay.cutoffTime !== null && replay.cutoffTime >= exitUnix);
	const replayRunningExtremes = useMemo(() => {
		if (!replay.replayActive || replay.cutoffTime === null || replay.cutoffTime < entryUnix) return null;
		let minLow = Number.POSITIVE_INFINITY;
		let maxHigh = Number.NEGATIVE_INFINITY;
		for (const bar of replay.visibleBars) {
			if (bar.time < entryUnix) continue;
			const lo = bar.low ?? bar.close;
			const hi = bar.high ?? bar.close;
			if (lo !== null && lo < minLow) minLow = lo;
			if (hi !== null && hi > maxHigh) maxHigh = hi;
		}
		if (!Number.isFinite(minLow) || !Number.isFinite(maxHigh) || trade.entry_price <= 0) return null;
		return {
			maePct: (minLow - trade.entry_price) / trade.entry_price,
			mfePct: (maxHigh - trade.entry_price) / trade.entry_price,
		};
	}, [entryUnix, replay.cutoffTime, replay.replayActive, replay.visibleBars, trade.entry_price]);

	return (
		<section
			aria-label="K 线交易回放与逐根推演"
			data-testid="review-trade-replay-drawer"
			className="rounded-(--radius-md) border border-(--brand-accent) bg-(--color-surface-1) p-3 space-y-3"
		>
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
				<div>
					<h3 className="text-sm font-semibold text-(--color-foreground)">
						K 线交易回放 · {trade.ts_code} {trade.name}
					</h3>
					<p
						data-testid="review-replay-header-metrics"
						className="mt-0.5 font-data text-xs text-(--color-foreground-secondary)"
					>
						{replay.replayActive && !replayRevealsExit ? (
							<>
								推演截止第 {replay.cutoffIndex + 1}/{replay.totalBars} 根 · 入场 {trade.entry_date} @
								{trade.entry_price.toFixed(2)}
								{replayRunningExtremes
									? ` · 截至当前 MAE ${fmtSignedPct(replayRunningExtremes.maePct)} · MFE ${fmtSignedPct(replayRunningExtremes.mfePct)}`
									: " · 尚未到达入场日"}
								{" · 未来离场与终态 R 已隐匿"}
							</>
						) : (
							<>
								入场 {trade.entry_date} @{trade.entry_price.toFixed(2)} · 离场 {trade.exit_date ?? "持仓中"} @
								{trade.exit_price.toFixed(2)} · MAE {fmtSignedPct(trade.mae_pct)} · MFE {fmtSignedPct(trade.mfe_pct)}
								{trade.realized_r !== null ? ` · 实际 ${trade.realized_r.toFixed(2)}R` : ""}
							</>
						)}
					</p>
				</div>
				<div className="flex flex-wrap items-center gap-2 text-xs">
					<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
						<input type="checkbox" checked={showSwing} onChange={(e) => setShowSwing(e.currentTarget.checked)} />
						Swing H/L
					</label>
					<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
						<input type="checkbox" checked={showFvg} onChange={(e) => setShowFvg(e.currentTarget.checked)} />
						ICT FVG
					</label>
					<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
						<input type="checkbox" checked={showRvol} onChange={(e) => setShowRvol(e.currentTarget.checked)} />
						相对量 RVOL
					</label>
					<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
						<input
							type="checkbox"
							checked={showSmartMoney}
							onChange={(e) => setShowSmartMoney(e.currentTarget.checked)}
						/>
						主力资金流
					</label>
					<Button
						size="sm"
						variant={replay.replayActive ? "default" : "secondary"}
						onClick={replay.toggleReplay}
						data-testid="review-bar-replay-toggle"
					>
						{replay.replayActive ? `推演中 (${replay.cutoffIndex + 1}/${replay.totalBars}) · 退出` : "逐根推演 [ / ]"}
					</Button>
					{replay.replayActive && (
						<>
							<Button size="sm" variant="secondary" disabled={!replay.canStepBack} onClick={() => replay.step(-1)}>
								上根 [
							</Button>
							<Button size="sm" variant="secondary" disabled={!replay.canStepForward} onClick={() => replay.step(1)}>
								下根 ]
							</Button>
						</>
					)}
					<Button size="sm" variant="secondary" onClick={onClose}>
						关闭回放
					</Button>
				</div>
			</div>

			{replay.visibleBars.length === 0 ? (
				<p className="py-6 text-center text-xs text-(--color-foreground-secondary)">
					该交易区间内暂无本地日 K 线快照。
				</p>
			) : (
				<ChartCockpit
					chartId={`review-replay-${trade.trade_id}`}
					rangeId={`review-replay-${trade.trade_id}`}
					ariaLabel={`${trade.ts_code} 交易 K 线回放`}
					series={[
						{
							id: "price",
							label: trade.ts_code,
							kind: "candle",
							color: "var(--chart-series-up)",
							bars: replay.visibleBars,
						},
					]}
					markers={replay.visibleMarkers}
					priceZones={replay.visiblePriceZones}
					subPanes={replay.visibleSubPanes}
					showVolumePane
					height={340}
					identity={{
						dataSourceName: `ReviewReplay ${trade.trade_id}`,
						asOfIso: trade.exit_date ?? trade.entry_date,
					}}
				/>
			)}
		</section>
	);
}

/**
 * Quantitative x PA/ICT/Wyckoff Depth Review Cockpit (/portfolio/review).
 * Enforces §1.2-§1.3 Weekly Review B / Capital Bar A signed cash identity (zero 100% stacked bars)
 * and deviation-first plan comparison.
 */
export function ReviewCockpitPage({
	initialAccountId,
	initialAccountKind,
	initialStartDate,
	initialEndDate,
	initialExpandedPlanId,
	strategyOptions = [],
	instrumentLabelsById = {},
}: ReviewCockpitPageProps = {}) {
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockLiveDate = useQueryClockStore((s) => s.liveDate);
	const isHistoricalReadOnly = clockMode === "historical";
	const anchorDate =
		clockMode === "historical" && clockAsOfDate ? clockAsOfDate : (clockLiveDate ?? shanghaiTodayIso());

	const [accountId, setAccountId] = useState(initialAccountId ?? "");
	const [comparePaperAccountId, setComparePaperAccountId] = useState("");
	const [compareStrategyId, setCompareStrategyId] = useState("");
	const [benchmarkIndexCode, setBenchmarkIndexCode] = useState("");
	const [periodPreset, setPeriodPreset] = useState<PeriodPreset>(initialStartDate ? "custom" : "week");
	const [startDate, setStartDate] = useState(initialStartDate ?? isoDateOffset(anchorDate, -7));
	const [endDate, setEndDate] = useState(initialEndDate ?? anchorDate);
	const [selectedLegId, setSelectedLegId] = useState<ExecutionAlphaLegId | null>(null);
	const [selectedTradeId, setSelectedTradeId] = useState<string | null>(null);
	const [selectedCalendarDate, setSelectedCalendarDate] = useState<string | null>(null);
	const [expandedPlanId, setExpandedPlanId] = useState<string | null>(initialExpandedPlanId ?? null);
	const [calendarYm, setCalendarYm] = useState(() => {
		const [y, m] = (initialEndDate ?? anchorDate).split("-");
		return { year: Number(y) || 2026, month: Number(m) || 12 };
	});

	// React immediately to global QueryClock rollback/mode change: clamp dates & clear stale selections
	const prevClockSigRef = useRef(`${clockMode}|${clockAsOfDate ?? ""}`);
	useEffect(() => {
		const nextSig = `${clockMode}|${clockAsOfDate ?? ""}`;
		if (nextSig === prevClockSigRef.current) return;
		prevClockSigRef.current = nextSig;
		setSelectedLegId(null);
		setSelectedTradeId(null);
		setSelectedCalendarDate(null);
		setExpandedPlanId(null);
		if (clockMode === "historical" && clockAsOfDate) {
			setEndDate(clockAsOfDate);
			setStartDate((prev) => (prev > clockAsOfDate ? isoDateOffset(clockAsOfDate, -7) : prev));
			const [y, m] = clockAsOfDate.split("-");
			setCalendarYm({ year: Number(y) || 2026, month: Number(m) || 12 });
		} else if (clockMode === "live" && clockLiveDate) {
			setEndDate(clockLiveDate);
			setStartDate(isoDateOffset(clockLiveDate, -7));
			const [y, m] = clockLiveDate.split("-");
			setCalendarYm({ year: Number(y) || 2026, month: Number(m) || 12 });
		}
	}, [clockAsOfDate, clockLiveDate, clockMode]);

	const accountsQuery = useQuery({
		queryKey: tradingKeys.manualAccounts(),
		queryFn: fetchManualAccounts,
	});
	const paperAccountsQuery = useQuery({
		queryKey: tradingKeys.paperAccounts(),
		queryFn: fetchPaperAccounts,
	});

	const allAccountOptions = useMemo(
		() => [
			...(accountsQuery.data ?? []).map((acc) => ({
				accountId: acc.account_id,
				accountName: acc.account_name,
				kind: "manual" as const,
			})),
			...(paperAccountsQuery.data ?? []).map((acc) => ({
				accountId: acc.account_id,
				accountName: acc.account_name,
				kind: "paper" as const,
			})),
		],
		[accountsQuery.data, paperAccountsQuery.data],
	);

	const effectiveAccountId =
		accountId ||
		(initialAccountKind === "paper" ? paperAccountsQuery.data?.[0]?.account_id : accountsQuery.data?.[0]?.account_id) ||
		allAccountOptions[0]?.accountId ||
		"";

	const activeAccountKind: "manual" | "paper" =
		allAccountOptions.find((item) => item.accountId === effectiveAccountId)?.kind ?? initialAccountKind ?? "manual";

	const applyPreset = (preset: PeriodPreset) => {
		setPeriodPreset(preset);
		if (preset === "week") {
			setStartDate(isoDateOffset(anchorDate, -7));
			setEndDate(anchorDate);
		} else if (preset === "month") {
			setStartDate(isoDateOffset(anchorDate, -30));
			setEndDate(anchorDate);
		} else if (preset === "quarter") {
			setStartDate(isoDateOffset(anchorDate, -90));
			setEndDate(anchorDate);
		}
	};

	const cockpitQuery = useQuery({
		queryKey: [
			...reviewCockpitKeys.cockpit({
				accountId: effectiveAccountId,
				startDate,
				endDate,
				paperAccountId: comparePaperAccountId || undefined,
				strategyId: compareStrategyId || undefined,
				benchmarkIndexCode: benchmarkIndexCode || undefined,
			}),
			clockMode,
			clockAsOfDate ?? "",
		] as const,
		queryFn: () =>
			fetchReviewCockpit({
				accountId: effectiveAccountId,
				startDate,
				endDate,
				paperAccountId: comparePaperAccountId || undefined,
				strategyId: compareStrategyId || undefined,
				benchmarkIndexCode: benchmarkIndexCode || undefined,
			}),
		enabled: Boolean(effectiveAccountId && startDate && endDate),
	});

	const tradesQuery = useQuery({
		queryKey: [
			...reviewCockpitKeys.trades({ accountId: effectiveAccountId, startDate, endDate }),
			clockMode,
			clockAsOfDate ?? "",
		] as const,
		queryFn: () => fetchReviewTrades({ accountId: effectiveAccountId, startDate, endDate, includeOverlays: true }),
		enabled: Boolean(effectiveAccountId && startDate && endDate),
	});

	const tagStatsQuery = useQuery({
		queryKey: [
			...reviewCockpitKeys.tagStats({ accountId: effectiveAccountId, startDate, endDate }),
			clockMode,
			clockAsOfDate ?? "",
		] as const,
		queryFn: () => fetchReviewTagStats({ accountId: effectiveAccountId, startDate, endDate }),
		enabled: Boolean(effectiveAccountId && startDate && endDate),
	});

	const calendarQuery = useQuery({
		queryKey: [
			...reviewCockpitKeys.calendar({
				accountId: effectiveAccountId,
				year: calendarYm.year,
				month: calendarYm.month,
			}),
			clockMode,
			clockAsOfDate ?? "",
		] as const,
		queryFn: () =>
			fetchReviewCalendar({
				accountId: effectiveAccountId,
				year: calendarYm.year,
				month: calendarYm.month,
			}),
		enabled: Boolean(effectiveAccountId),
	});

	// §1.3 / local-134: On initial load, automatically expand the FIRST confirmed_deviation plan!
	const planDeviations = cockpitQuery.data?.plan_deviations ?? [];
	useEffect(() => {
		if (planDeviations.length === 0) return;
		const firstDeviation = planDeviations.find((p) => p.status === "confirmed_deviation") ?? planDeviations[0];
		if (firstDeviation) {
			setExpandedPlanId((prev) =>
				prev && planDeviations.some((p) => p.plan_id === prev) ? prev : firstDeviation.plan_id,
			);
		}
	}, [planDeviations]);

	const allTrades = tradesQuery.data?.trades ?? [];
	const filteredTrades = useMemo(() => {
		if (!selectedLegId || !cockpitQuery.data) return allTrades;
		const leg = cockpitQuery.data.alpha_waterfall?.legs.find((l) => l.leg_id === selectedLegId);
		if (!leg) return allTrades;
		if (leg.linked_trade_ids.length === 0) return [];
		const idSet = new Set(leg.linked_trade_ids);
		return allTrades.filter((t) => idSet.has(t.trade_id));
	}, [allTrades, cockpitQuery.data, selectedLegId]);

	const activeTrade = useMemo(
		() => allTrades.find((t) => t.trade_id === selectedTradeId) ?? null,
		[allTrades, selectedTradeId],
	);
	const activeOverlayBundle = useMemo(() => {
		if (!activeTrade || !tradesQuery.data) return null;
		return tradesQuery.data.overlays_by_instrument.find((b) => b.instrument_id === activeTrade.instrument_id) ?? null;
	}, [activeTrade, tradesQuery.data]);

	const selectedDayCell = useMemo(
		() =>
			selectedCalendarDate
				? (calendarQuery.data?.days.find((d) => d.trade_date === selectedCalendarDate) ?? null)
				: null,
		[calendarQuery.data?.days, selectedCalendarDate],
	);
	const selectedDayTrades = useMemo(
		() =>
			selectedCalendarDate
				? allTrades.filter((t) => t.entry_date === selectedCalendarDate || t.exit_date === selectedCalendarDate)
				: [],
		[allTrades, selectedCalendarDate],
	);

	const tagColumns = useMemo<readonly DittoTableColumn<TagExpectancyRowResponse>[]>(
		() => [
			{
				id: "tag",
				header: "结构 / 纪律标签",
				sticky: true,
				alwaysVisible: true,
				sortable: true,
				accessor: (r) => r.tag,
				render: (r) => (
					<span className="inline-flex items-center gap-1.5 font-medium text-(--color-foreground)">
						{r.tag}
						{r.is_discipline_violation && (
							<span className="rounded-xs bg-(--risk-critical-bg) px-1 text-xs text-(--risk-critical-fg)">违纪</span>
						)}
					</span>
				),
			},
			{
				id: "trade_count",
				header: "笔数",
				numeric: true,
				sortable: true,
				accessor: (r) => r.trade_count,
				render: (r) => String(r.trade_count),
			},
			{
				id: "win_rate",
				header: "胜率",
				numeric: true,
				sortable: true,
				accessor: (r) => r.win_rate,
				render: (r) => `${(r.win_rate * 100).toFixed(1)}%`,
			},
			{
				id: "payoff_ratio",
				header: "盈亏比",
				numeric: true,
				render: (r) => (r.payoff_ratio !== null ? r.payoff_ratio.toFixed(2) : "—"),
			},
			{
				id: "r_sample_count",
				header: "有效 1R 样本",
				numeric: true,
				render: (r) => String(r.r_sample_count),
			},
			{
				id: "expectancy_r",
				header: "期望 R 倍数",
				numeric: true,
				sortable: true,
				accessor: (r) => r.expectancy_r ?? -Infinity,
				render: (r) =>
					r.expectancy_r !== null ? `${r.expectancy_r >= 0 ? "+" : ""}${r.expectancy_r.toFixed(2)}R` : "—",
			},
			{
				id: "avg_mae_r",
				header: "均值 MAE(R)",
				numeric: true,
				render: (r) => (r.avg_mae_r !== null ? `${r.avg_mae_r.toFixed(2)}R` : "—"),
			},
			{
				id: "avg_mfe_r",
				header: "均值 MFE(R)",
				numeric: true,
				render: (r) => (r.avg_mfe_r !== null ? `${r.avg_mfe_r.toFixed(2)}R` : "—"),
			},
		],
		[],
	);

	const tradeColumns = useMemo<readonly DittoTableColumn<TradeReplayMetricsResponse>[]>(
		() => [
			{
				id: "ticker",
				header: "标的",
				sticky: true,
				alwaysVisible: true,
				sortable: true,
				accessor: (t) => t.ts_code,
				render: (t) => (
					<span className="font-data font-medium text-(--color-foreground)">
						{t.ts_code} {t.name}
					</span>
				),
			},
			{
				id: "dates",
				header: "入 / 离场日",
				render: (t) => (
					<span className="font-data text-xs text-(--color-foreground-secondary)">
						{t.entry_date} → {t.exit_date ?? "持仓"}
					</span>
				),
			},
			{
				id: "net_pnl",
				header: "净损益",
				numeric: true,
				sortable: true,
				accessor: (t) => t.net_pnl,
				render: (t) => (
					<span className={t.net_pnl > 0 ? "text-(--market-up-fg)" : t.net_pnl < 0 ? "text-(--market-down-fg)" : ""}>
						{fmtSignedMoney(t.net_pnl)}
					</span>
				),
			},
			{
				id: "realized_r",
				header: "实际 R",
				numeric: true,
				render: (t) => (t.realized_r !== null ? `${t.realized_r >= 0 ? "+" : ""}${t.realized_r.toFixed(2)}R` : "—"),
			},
			{
				id: "mae_mfe",
				header: "MAE / MFE",
				numeric: true,
				render: (t) => `${fmtSignedPct(t.mae_pct)} / ${fmtSignedPct(t.mfe_pct)}`,
			},
			{
				id: "tags",
				header: "标签",
				render: (t) => (
					<div className="flex flex-wrap gap-1">
						{t.tags.map((tag) => (
							<span
								key={tag}
								className="rounded-xs border border-(--color-border-subtle) bg-(--color-surface-strip) px-1.5 py-0.5 text-xs text-(--color-foreground-secondary)"
							>
								{tag}
							</span>
						))}
					</div>
				),
			},
			{
				id: "replay",
				header: "K 线回放",
				alwaysVisible: true,
				render: (t) => (
					<Button
						size="sm"
						variant="secondary"
						data-testid={`review-replay-btn-${t.trade_id}`}
						onClick={() => setSelectedTradeId(t.trade_id)}
					>
						K 线回放
					</Button>
				),
			},
		],
		[],
	);

	const cockpit = cockpitQuery.data;
	const cash = cockpit?.cash_identity;

	const instrumentLabelMap = useMemo(() => {
		const map = new Map<number, ReviewInstrumentLabel>();
		for (const [idStr, info] of Object.entries(instrumentLabelsById)) {
			const id = Number(idStr);
			if (Number.isFinite(id)) map.set(id, info);
		}
		for (const item of cockpit?.top_contributors ?? []) {
			if (item.ts_code || item.name) {
				map.set(item.instrument_id, { tsCode: item.ts_code, name: item.name });
			}
		}
		for (const trade of allTrades) {
			if (trade.ts_code || trade.name) {
				map.set(trade.instrument_id, { tsCode: trade.ts_code, name: trade.name });
			}
		}
		return map;
	}, [allTrades, cockpit?.top_contributors, instrumentLabelsById]);

	const paperAccountOptions = paperAccountsQuery.data ?? [];
	const isComparable = Boolean(cockpit?.comparability?.is_comparable && cockpit?.alpha_waterfall);
	const vetoCoverageText =
		cockpit?.comparability && cockpit.comparability.veto_total_count > 0
			? `否决反事实覆盖 ${cockpit.comparability.veto_evaluated_count} / ${cockpit.comparability.veto_total_count}`
			: undefined;

	return (
		<div data-testid="review-cockpit-page" className="grid gap-(--density-gutter) p-(--density-panel-padding)">
			{/* Fixed top review selector & PIT export bar */}
			<header
				data-info-level="l1"
				data-info-unit="portfolio-review-header"
				className="flex flex-wrap items-center justify-between gap-3 border-b border-(--color-border-subtle) pb-3"
			>
				<div>
					<div className="flex flex-wrap items-center gap-2">
						<span
							className={`inline-block h-2.5 w-2.5 rounded-full ${
								activeAccountKind === "paper" ? "bg-(--chart-combo-paper)" : "bg-(--chart-combo-manual)"
							}`}
							aria-hidden="true"
						/>
						<h1 className="text-lg font-semibold text-(--color-foreground)">
							深度复盘驾驶舱 · 量化 × PA / ICT / 威科夫
						</h1>
						{isHistoricalReadOnly && (
							<span
								data-testid="review-historical-readonly-badge"
								className="rounded-(--radius-sm) border border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) px-2 py-0.5 text-xs font-medium text-(--risk-medium-fg)"
							>
								历史快照只读（≤ {clockAsOfDate}）
							</span>
						)}
					</div>
					<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
						资金变化恒等式 + 8 步闭合执行 Alpha 瀑布 + Carino 多期 Brinson 归因 + 精确 1R 标签统计 + 月度纪律日历与 K
						线回放。
					</p>
				</div>
				<div className="flex flex-wrap items-center gap-2 text-xs">
					<select
						aria-label="复盘账户"
						value={effectiveAccountId}
						onChange={(e) => setAccountId(e.currentTarget.value)}
						className={INPUT_CLASS}
					>
						<option value="">选择账户</option>
						{allAccountOptions.map((acc) => (
							<option key={`${acc.kind}:${acc.accountId}`} value={acc.accountId}>
								{acc.kind === "paper" ? "Paper" : "Manual"} · {acc.accountName}
							</option>
						))}
					</select>
					<select
						aria-label="对照 Paper 账户"
						value={comparePaperAccountId}
						onChange={(e) => setComparePaperAccountId(e.currentTarget.value)}
						className={INPUT_CLASS}
					>
						<option value="">对照 Paper：未指定</option>
						{paperAccountOptions.map((acc) => (
							<option key={acc.account_id} value={acc.account_id}>
								Paper · {acc.account_name}
							</option>
						))}
					</select>
					<select
						aria-label="对照 Model 策略"
						value={compareStrategyId}
						onChange={(e) => setCompareStrategyId(e.currentTarget.value)}
						className={INPUT_CLASS}
					>
						<option value="">对照策略：未指定</option>
						{strategyOptions.map((opt) => (
							<option key={opt.strategyId} value={opt.strategyId}>
								Model · {opt.name}
							</option>
						))}
					</select>
					<select
						aria-label="Brinson 基准指数"
						value={benchmarkIndexCode}
						onChange={(e) => setBenchmarkIndexCode(e.currentTarget.value)}
						className={INPUT_CLASS}
					>
						{BENCHMARK_INDEX_OPTIONS.map((opt) => (
							<option key={opt.code || "auto"} value={opt.code}>
								{opt.label}
							</option>
						))}
					</select>
					<div className="inline-flex overflow-hidden rounded-(--radius-sm) border border-(--color-border-subtle)">
						{(
							[
								["week", "周"],
								["month", "月"],
								["quarter", "季"],
								["custom", "自定义"],
							] as const
						).map(([key, label]) => (
							<button
								key={key}
								type="button"
								aria-pressed={periodPreset === key}
								onClick={() => applyPreset(key)}
								className={`px-2.5 py-1 text-xs ${
									periodPreset === key
										? "bg-(--color-interaction-active-bg) text-(--color-foreground)"
										: "bg-(--color-surface-1) text-(--color-foreground-secondary)"
								}`}
							>
								{label}
							</button>
						))}
					</div>
					<input
						aria-label="复盘开始日期"
						type="date"
						max={isHistoricalReadOnly && clockAsOfDate ? clockAsOfDate : undefined}
						value={startDate}
						onChange={(e) => {
							setPeriodPreset("custom");
							const raw = e.currentTarget.value;
							const clamped = isHistoricalReadOnly && clockAsOfDate && raw > clockAsOfDate ? clockAsOfDate : raw;
							setStartDate(clamped);
						}}
						className={INPUT_CLASS}
					/>
					<input
						aria-label="复盘结束日期"
						type="date"
						max={isHistoricalReadOnly && clockAsOfDate ? clockAsOfDate : undefined}
						value={endDate}
						onChange={(e) => {
							setPeriodPreset("custom");
							const raw = e.currentTarget.value;
							const clamped = isHistoricalReadOnly && clockAsOfDate && raw > clockAsOfDate ? clockAsOfDate : raw;
							setEndDate(clamped);
						}}
						className={INPUT_CLASS}
					/>
					{cockpit && (
						<>
							<Button
								size="sm"
								variant="secondary"
								data-testid="review-export-md"
								onClick={() =>
									triggerBlobDownload(
										`ditto-review-${effectiveAccountId}-${startDate}-${endDate}.md`,
										new Blob(
											[
												buildReviewMarkdown({
													accountId: effectiveAccountId,
													startDate,
													endDate,
													cockpit,
													tagRows: tagStatsQuery.data?.rows ?? [],
												}),
											],
											{ type: "text/markdown;charset=utf-8" },
										),
									)
								}
							>
								导出 Markdown
							</Button>
							<Button
								size="sm"
								variant="secondary"
								data-testid="review-export-csv"
								onClick={() =>
									triggerBlobDownload(
										`ditto-review-trades-${effectiveAccountId}-${startDate}-${endDate}.csv`,
										new Blob([buildTradesCsv(effectiveAccountId, startDate, endDate, allTrades)], {
											type: "text/csv;charset=utf-8",
										}),
									)
								}
							>
								导出 CSV
							</Button>
							<Button
								size="sm"
								variant="secondary"
								data-testid="review-export-png"
								onClick={() => exportSummaryPng({ accountId: effectiveAccountId, startDate, endDate, cockpit })}
							>
								导出 PNG
							</Button>
						</>
					)}
				</div>
			</header>

			{!effectiveAccountId ? (
				<div className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-6 text-center text-xs text-(--color-foreground-secondary)">
					请先在{" "}
					<Link
						to="/portfolio/accounts"
						search={{ tab: "manual", account_id: undefined, session_id: undefined }}
						className="text-(--color-accent) underline"
					>
						三账户账本
					</Link>{" "}
					创建一个 Manual 实盘账户后再查看复盘驾驶舱。
				</div>
			) : cockpitQuery.isLoading ? (
				<div className="rounded-(--radius-md) border border-(--color-border-subtle) p-6 text-center text-xs text-(--color-foreground-secondary)">
					正在聚合资金恒等式、四腿执行 Alpha 与 Brinson 归因…
				</div>
			) : cockpitQuery.isError || !cockpit || !cash ? (
				<div
					role="alert"
					className="rounded-(--radius-md) border border-(--risk-critical-fg) p-4 text-xs text-(--risk-critical-fg)"
				>
					复盘数据加载失败：{String(cockpitQuery.error)}
				</div>
			) : (
				<>
					{/* Upper row: Left Weekly Review B Capital Bar A + Right 4-Leg Execution Alpha Waterfall */}
					<div className="grid gap-3 xl:grid-cols-[minmax(320px,0.95fr)_minmax(0,1.45fr)]">
						<section
							aria-label="资金变化与核账恒等式"
							data-testid="review-cash-identity"
							className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 space-y-3"
						>
							<div className="flex items-baseline justify-between border-b border-(--color-border-subtle) pb-2">
								<div>
									<h2 className="text-sm font-semibold text-(--color-foreground)">资金变化与核账恒等式</h2>
									<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
										外部净入金保持中性色，严禁混为投资收益；点击分项直达核账流水。
									</p>
								</div>
								<span className="font-data text-xs text-(--color-foreground-secondary)">
									{cockpit.start_date} ~ {cockpit.end_date}
								</span>
							</div>

							{/* 24px Primary Readout: Total Asset Change */}
							<div>
								<p className="text-xs text-(--color-foreground-secondary)">总资产变化</p>
								<p
									data-testid="review-total-change"
									className="mt-1 font-data text-2xl font-semibold tabular-nums text-(--color-foreground)"
								>
									{fmtSignedMoney(cash.total_change)}{" "}
									<span className="text-xs font-normal text-(--color-foreground-secondary)">元</span>
								</p>
								{cash.is_zero_change && (
									<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
										正负分项相抵，净变化为 0 元（仍完整展示各带符号分项）。
									</p>
								)}
							</div>

							{/* Signed capital breakdown rows (NO 100% stacked bar!) */}
							<div className="divide-y divide-(--color-border-subtle) rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) text-xs">
								<Link
									to="/portfolio/accounts"
									search={{
										tab: activeAccountKind,
										account_id: effectiveAccountId,
										session_id: undefined,
										return_to: "review",
										review_start: startDate,
										review_end: endDate,
										review_account_id: effectiveAccountId,
										review_account_kind: activeAccountKind,
										review_plan_id: expandedPlanId ?? undefined,
									}}
									className="flex items-center justify-between px-3 py-2 hover:bg-(--color-interaction-hover-subtle-bg)"
								>
									<span className="text-(--color-foreground-secondary)">外部净入金（绩效中性）</span>
									<span
										data-testid="review-net-inflow"
										className="font-data font-medium tabular-nums text-(--color-foreground)"
									>
										{fmtSignedMoney(cash.net_external_inflow)} 元 →
									</span>
								</Link>
								<Link
									to="/portfolio/accounts"
									search={{
										tab: activeAccountKind,
										account_id: effectiveAccountId,
										session_id: undefined,
										return_to: "review",
										review_start: startDate,
										review_end: endDate,
										review_account_id: effectiveAccountId,
										review_account_kind: activeAccountKind,
										review_plan_id: expandedPlanId ?? undefined,
									}}
									className="flex items-center justify-between px-3 py-2 hover:bg-(--color-interaction-hover-subtle-bg)"
								>
									<span className="text-(--color-foreground-secondary)">扣费后投资损益</span>
									<span
										data-testid="review-net-pnl"
										className={`font-data font-medium tabular-nums ${
											cash.net_pnl_after_fees > 0
												? "text-(--market-up-fg)"
												: cash.net_pnl_after_fees < 0
													? "text-(--market-down-fg)"
													: "text-(--color-foreground)"
										}`}
									>
										{fmtSignedMoney(cash.net_pnl_after_fees)} 元 →
									</span>
								</Link>
								<div className="flex items-center justify-between px-3 py-2">
									<span className="text-(--color-foreground-secondary)">期初 → 期末权益</span>
									<span className="font-data tabular-nums text-(--color-foreground)">
										{fmtMoney(cash.opening_equity)} → {fmtMoney(cash.ending_equity)} 元
									</span>
								</div>
								{(!cash.reconciles || Math.abs(cash.discrepancy) > 0.01) && (
									<div
										data-testid="review-cash-discrepancy"
										className="flex items-center justify-between bg-(--risk-medium-bg) px-3 py-2 text-(--risk-medium-fg)"
									>
										<span>待解释差额</span>
										<span className="font-data font-semibold tabular-nums">{fmtSignedMoney(cash.discrepancy)} 元</span>
									</div>
								)}
							</div>

							<p
								data-testid="review-cash-equation"
								className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2 font-data text-xs tabular-nums text-(--color-foreground)"
							>
								期初 {fmtMoney(cash.opening_equity)} + 净入金 {fmtSignedMoney(cash.net_external_inflow)} + 扣费后损益{" "}
								{fmtSignedMoney(cash.net_pnl_after_fees)} = 期末 {fmtMoney(cash.ending_equity)}
							</p>
						</section>

						{isComparable && cockpit.alpha_waterfall ? (
							<ExecutionAlphaWaterfall
								modelReturn={cockpit.alpha_waterfall.model_return}
								paperReturn={cockpit.alpha_waterfall.paper_return}
								manualReturn={cockpit.alpha_waterfall.manual_return}
								identityError={cockpit.alpha_waterfall.identity_error}
								modelBasis={cockpit.comparability.model_basis}
								vetoCounterfactualRule={cockpit.comparability.veto_counterfactual_rule}
								vetoCoverageText={vetoCoverageText}
								selectedLegId={selectedLegId}
								onSelectLeg={setSelectedLegId}
								steps={(cockpit.alpha_waterfall.steps ?? []).map((step) => ({
									stepIndex: step.step_index,
									stepId: step.step_id,
									stepKind: step.step_kind,
									label: step.label,
									startValue: step.start_value,
									endValue: step.end_value,
									deltaReturn: step.delta_return,
									linkedTradeIds: step.linked_trade_ids,
									linkedVetoIds: step.linked_veto_ids,
									detailNote: step.detail_note,
								}))}
								legs={cockpit.alpha_waterfall.legs.map((leg) => ({
									legId: leg.leg_id,
									label: leg.label,
									deltaReturn: leg.delta_return,
									linkedTradeIds: leg.linked_trade_ids,
									linkedVetoIds: leg.linked_veto_ids,
									detailNote: leg.detail_note,
								}))}
							/>
						) : (
							<section
								data-testid="execution-alpha-waterfall-incomparable"
								className="space-y-3 rounded-(--radius-md) border border-(--risk-medium-fg)/40 bg-(--color-surface-1) p-3 text-xs"
							>
								<div>
									<h3 className="text-sm font-semibold text-(--color-foreground)">
										暂不展示三轨执行 Alpha 瀑布（缺少独立对照）
									</h3>
									<p className="mt-1 text-(--color-foreground-secondary)">
										严禁静默以 Manual 冒充 Paper 或以 Paper 冒充 Model 伪造 0.00%
										对平结论；以下资金恒等式、盈亏贡献、分段收益与标签统计均保持正常展示。
									</p>
								</div>
								{(cockpit.comparability?.missing_comparators ?? []).length > 0 && (
									<div className="flex flex-wrap gap-1.5">
										<span className="text-(--color-foreground-secondary)">当前缺失对照项：</span>
										{cockpit.comparability.missing_comparators.map((item) => (
											<span
												key={item}
												className="rounded-(--radius-sm) border border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) px-1.5 py-0.5 text-(--risk-medium-fg)"
											>
												{MISSING_COMPARATOR_LABELS[item] ?? item}
											</span>
										))}
									</div>
								)}
								<div className="flex flex-wrap items-center gap-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
									<span className="font-medium text-(--color-foreground)">立即绑定独立三轨对照：</span>
									<select
										aria-label="绑定对照 Paper 账户"
										value={comparePaperAccountId}
										onChange={(e) => setComparePaperAccountId(e.currentTarget.value)}
										className={INPUT_CLASS}
									>
										<option value="">选择 Paper 模拟账户</option>
										{paperAccountOptions.map((acc) => (
											<option key={acc.account_id} value={acc.account_id}>
												Paper · {acc.account_name}
											</option>
										))}
									</select>
									<select
										aria-label="绑定对照 Model 策略"
										value={compareStrategyId}
										onChange={(e) => setCompareStrategyId(e.currentTarget.value)}
										className={INPUT_CLASS}
									>
										<option value="">选择 Model 策略</option>
										{strategyOptions.map((opt) => (
											<option key={opt.strategyId} value={opt.strategyId}>
												Model · {opt.name}
											</option>
										))}
									</select>
								</div>
							</section>
						)}
					</div>

					{/* Middle row: Brinson + Top-10 Contributors + Tag Expectancy */}
					<div className="grid gap-3 xl:grid-cols-[minmax(0,1.4fr)_minmax(280px,0.8fr)]">
						<BrinsonAttributionChart
							portfolioReturn={cockpit.brinson.portfolio_return}
							benchmarkReturn={cockpit.brinson.benchmark_return}
							excessReturn={cockpit.brinson.excess_return}
							totalAllocation={cockpit.brinson.total_allocation}
							totalSelection={cockpit.brinson.total_selection}
							totalInteraction={cockpit.brinson.total_interaction}
							residualError={cockpit.brinson.residual_error}
							benchmarkIndexCode={cockpit.brinson.benchmark_index_code}
							benchmarkCaliber={cockpit.brinson.benchmark_caliber}
							benchmarkFallbackReason={cockpit.brinson.benchmark_fallback_reason}
							buckets={cockpit.brinson.buckets.map((b) => ({
								bucket: b.bucket,
								avgPortfolioWeight: b.avg_portfolio_weight,
								avgBenchmarkWeight: b.avg_benchmark_weight,
								portfolioReturn: b.portfolio_return,
								benchmarkReturn: b.benchmark_return,
								allocationEffect: b.allocation_effect,
								selectionEffect: b.selection_effect,
								interactionEffect: b.interaction_effect,
								totalEffect: b.total_effect,
							}))}
						/>

						<section
							aria-label="Top-10 盈亏贡献榜"
							className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 space-y-2"
						>
							<h3 className="text-sm font-semibold text-(--color-foreground)">Top-10 盈亏贡献榜</h3>
							{cockpit.top_contributors.length === 0 ? (
								<p className="py-4 text-xs text-(--color-foreground-secondary)">当前期间暂无个股贡献样本。</p>
							) : (
								<div className="space-y-1.5">
									{(() => {
										const maxAbs = Math.max(1, ...cockpit.top_contributors.map((item) => Math.abs(item.pnl_amount)));
										return cockpit.top_contributors.slice(0, 10).map((item) => (
											<div
												key={item.instrument_id}
												className="grid grid-cols-[minmax(0,1fr)_120px_76px] items-center gap-2 text-xs"
											>
												<span className="truncate text-(--color-foreground)">
													<span className="font-data">{item.ts_code}</span> {item.name}
												</span>
												<ContributionBar
													value={item.pnl_amount}
													maxAbsValue={maxAbs}
													label={`${item.name} 盈亏贡献 ${fmtSignedMoney(item.pnl_amount)} 元`}
												/>
												<span
													className={`text-right font-data tabular-nums ${
														item.pnl_amount > 0
															? "text-(--market-up-fg)"
															: item.pnl_amount < 0
																? "text-(--market-down-fg)"
																: "text-(--color-foreground-secondary)"
													}`}
												>
													{fmtSignedMoney(item.pnl_amount)}
												</span>
											</div>
										));
									})()}
								</div>
							)}
						</section>
					</div>

					{/* PA/ICT/Wyckoff Tag Expectancy Matrix (strictly over risk_1r > 0) */}
					<section aria-label="PA/ICT/威科夫标签 1R 期望矩阵" className="space-y-2">
						<div className="flex items-baseline justify-between">
							<h2 className="text-sm font-semibold text-(--color-foreground)">
								PA / ICT / 威科夫与纪律标签胜率期望矩阵（基于精确 1R 分母）
							</h2>
							<span className="font-data text-xs text-(--color-foreground-secondary)">
								总成交 {cockpit.trade_count} 笔 · 有效 1R 样本 {cockpit.r_sample_count} 笔
							</span>
						</div>
						<DittoTable
							tableId="review-tag-expectancy"
							caption="标签胜率与 1R 期望矩阵"
							tableAriaLabel="标签胜率与 1R 期望矩阵"
							rows={tagStatsQuery.data?.rows ?? []}
							columns={tagColumns}
							getRowKey={(r) => r.tag}
							showPresetBar={false}
							emptyMessage="当前周期尚无已打标签成交；可在 Manual 录单或今日信号流中勾选 PA/ICT/威科夫标签。"
						/>
					</section>

					{/* Bottom row: Monthly Calendar + Deviation-First Plans */}
					<div className="grid gap-3 xl:grid-cols-[minmax(0,1.25fr)_minmax(320px,0.95fr)]">
						<div className="space-y-2">
							<MonthlyPnlCalendarHeatmap
								year={calendarYm.year}
								month={calendarYm.month}
								days={(calendarQuery.data?.days ?? []).map((d) => ({
									tradeDate: d.trade_date,
									realizedPnl: d.realized_pnl,
									totalPnl: d.total_pnl,
									fillCount: d.fill_count,
									structureTagCount: d.structure_tag_count,
									disciplineViolationCount: d.discipline_violation_count,
									planCount: d.plan_count,
									hasReviewNote: d.has_review_note,
									tags: d.tags,
								}))}
								selectedDate={selectedCalendarDate}
								onSelectDate={setSelectedCalendarDate}
								onChangeMonth={(year, month) => setCalendarYm({ year, month })}
							/>
							{selectedCalendarDate && (
								<div
									data-testid="review-calendar-day-detail"
									className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-3 text-xs space-y-1"
								>
									<p className="font-semibold text-(--color-foreground)">{selectedCalendarDate} 当日明细</p>
									{selectedDayCell ? (
										<p className="font-data text-(--color-foreground-secondary)">
											当日损益 {fmtSignedMoney(selectedDayCell.total_pnl)} 元 · 成交 {selectedDayCell.fill_count} 笔 ·
											计划 {selectedDayCell.plan_count} 条 · 标签 {selectedDayCell.tags.join("、") || "无"}
										</p>
									) : (
										<p className="text-(--color-foreground-secondary)">该自然日无成交或复盘笔记。</p>
									)}
									{selectedDayTrades.length > 0 && (
										<div className="flex flex-wrap gap-1.5 pt-1">
											{selectedDayTrades.map((t) => (
												<button
													key={t.trade_id}
													type="button"
													onClick={() => setSelectedTradeId(t.trade_id)}
													className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-0.5 text-xs text-(--color-accent) hover:underline"
												>
													回放 {t.ts_code} ({fmtSignedMoney(t.net_pnl)})
												</button>
											))}
										</div>
									)}
								</div>
							)}
						</div>

						{/* Deviation-first Next-Day Plan Comparison (local-134) */}
						<section
							aria-label="偏差优先计划与理由对照"
							data-testid="review-plan-deviations"
							className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 space-y-2"
						>
							<h3 className="text-sm font-semibold text-(--color-foreground)">
								次日计划对照（首次优先展开已确认偏差）
							</h3>
							{planDeviations.length === 0 ? (
								<p className="py-4 text-xs text-(--color-foreground-secondary)">当前周期该账户暂无关联次日计划。</p>
							) : (
								<div className="space-y-2">
									{planDeviations.map((item: PlanDeviationItemResponse) => {
										const isExpanded = expandedPlanId === item.plan_id;
										// §1.2: waiting_as_planned uses neutral steady styling (NEVER warning red/yellow fill!).
										const badgeClass =
											item.status === "confirmed_deviation"
												? "border-(--brand-accent) bg-(--color-interaction-active-bg) text-(--color-foreground)"
												: item.status === "waiting_as_planned"
													? "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)"
													: "border-(--color-border-subtle) bg-(--color-surface-1) text-(--color-foreground-secondary)";
										const statusLabel =
											item.status === "confirmed_deviation"
												? "已确认偏差"
												: item.status === "waiting_as_planned"
													? "按计划等待 · 未行动理由"
													: "未关联记录（缺流水）";

										return (
											<article
												key={item.plan_id}
												data-testid={`review-plan-${item.plan_id}`}
												data-plan-status={item.status}
												data-expanded={isExpanded ? "true" : "false"}
												className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1)"
											>
												<button
													type="button"
													aria-expanded={isExpanded}
													onClick={() => setExpandedPlanId(isExpanded ? null : item.plan_id)}
													className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-xs hover:bg-(--color-interaction-hover-subtle-bg) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
												>
													{(() => {
														const resolved = instrumentLabelMap.get(item.instrument_id);
														return (
															<span className="text-(--color-foreground)" title={`内部标的编号 ${item.instrument_id}`}>
																{resolved ? (
																	<>
																		<span className="font-medium">{resolved.name}</span>{" "}
																		<span className="font-data text-(--color-foreground-secondary)">
																			{resolved.tsCode}
																		</span>
																	</>
																) : (
																	<span className="font-medium">标的 {item.instrument_id}</span>
																)}
																<span className="ml-2 font-data text-(--color-foreground-secondary)">
																	计划日 {item.observation_date}
																</span>
															</span>
														);
													})()}
													<span className={`rounded-(--radius-sm) border px-1.5 py-0.5 text-xs ${badgeClass}`}>
														{statusLabel}
													</span>
												</button>
												{isExpanded && (
													<div className="space-y-1.5 border-t border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2 text-xs">
														<p className="text-(--color-foreground)">
															<strong>原计划与本人理由：</strong>
															{item.plan_text}
														</p>
														<p className="text-(--color-foreground-secondary)">
															<strong>核对说明：</strong>
															{item.status_note}
														</p>
														{item.matched_event_ids.length > 0 && (
															<p className="font-data text-(--color-foreground-secondary)">
																关联账本分录：{item.matched_event_ids.join("、")}
															</p>
														)}
													</div>
												)}
											</article>
										);
									})}
								</div>
							)}
						</section>
					</div>

					{/* In-place slide-out K-line Trade Replay Drawer */}
					{activeTrade && (
						<TradeReplayDrawer
							key={activeTrade.trade_id}
							trade={activeTrade}
							overlayBundle={activeOverlayBundle}
							onClose={() => setSelectedTradeId(null)}
						/>
					)}

					{/* Trades Table linked with Waterfall cross-filter */}
					<section aria-label="周期逐笔交易复盘表" className="space-y-2">
						<div className="flex flex-wrap items-center justify-between gap-2">
							<h2 className="text-sm font-semibold text-(--color-foreground)">
								逐笔交易 MAE / MFE 与精确 1R 明细（{filteredTrades.length} 笔）
							</h2>
							{selectedLegId && (
								<button
									type="button"
									onClick={() => setSelectedLegId(null)}
									className="rounded-(--radius-sm) border border-(--brand-accent) px-2 py-0.5 text-xs text-(--color-foreground)"
								>
									当前按瀑布腿「{selectedLegId}」过滤 · 点击清除
								</button>
							)}
						</div>
						<DittoTable
							tableId="review-trades-table"
							caption="周期逐笔交易复盘表"
							tableAriaLabel="周期逐笔交易复盘表"
							rows={filteredTrades}
							columns={tradeColumns}
							getRowKey={(t) => t.trade_id}
							showPresetBar={false}
							emptyMessage="当前筛选条件下暂无已闭环或持仓交易明细。"
						/>
					</section>
				</>
			)}
		</div>
	);
}
