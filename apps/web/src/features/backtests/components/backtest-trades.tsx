import { useMutation } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { OverlayFactList, PageActionOverlay } from "@/components/domain/page-action-overlay";
import { StatusBadge } from "@/components/status/status-badge/status-badge";
import { Button } from "@/components/ui/button";
import { describeApiError } from "@/lib/api-error-text";
import { instrumentDisplayLabel } from "@/lib/instrument-label";
import { fetchAllBacktestTrades, fetchBacktestReport } from "../api/backtests";
import { useBacktestAudit, useBacktestRun, useBacktestTrades } from "../hooks";
import { downloadTextBlob } from "../lib/download";
import { toTradesCsv } from "../lib/trades-csv";
import type { BacktestAuditRecord, BacktestTradeRecord } from "../types";
import { isBacktestInProgress } from "../types";

export interface BacktestTradesProps {
	readonly jobId: string;
	readonly runMode?: "follow" | "snapshot";
	readonly onOpenQuickChart?: (trade: BacktestTradeRecord) => void;
}

const SIDE: Record<string, { readonly label: string; readonly variant: "trade" | "risk" }> = {
	buy: { label: "买入", variant: "trade" },
	long: { label: "做多", variant: "trade" },
	sell: { label: "卖出", variant: "risk" },
	short: { label: "做空", variant: "risk" },
};

function sideOf(direction: string): { readonly label: string; readonly variant: "trade" | "risk" | "default" } {
	return SIDE[direction.toLowerCase()] ?? { label: direction, variant: "default" };
}

function tradeRowKey(trade: BacktestTradeRecord): string {
	return `${trade.instrumentId}:${trade.tradeDate}:${trade.entryDate}:${trade.exitDate}:${trade.quantity}`;
}

export function BacktestTrades({ jobId, runMode = "follow", onOpenQuickChart }: BacktestTradesProps) {
	const [offset, setOffset] = useState(0);
	const [activeKey, setActiveKey] = useState<string | null>(null);
	const runQuery = useBacktestRun(jobId, runMode);
	const run = runQuery.data;
	const running = isBacktestInProgress(run?.status);
	const query = useBacktestTrades(jobId, offset, !!run && !running && run.reportState !== "missing");
	const auditQuery = useBacktestAudit(jobId);
	const [selected, setSelected] = useState<BacktestTradeRecord | null>(null);
	const partial = run?.status === "failed" || run?.status === "cancelled";

	const exportTrades = useMutation({
		mutationFn: async (total: number) => {
			const [trades, report] = await Promise.all([
				fetchAllBacktestTrades(jobId, total),
				run?.status === "completed" || run?.reportState === "available" || run?.reportState === "no_trades"
					? fetchBacktestReport(jobId)
					: undefined,
			]);
			return toTradesCsv(jobId, trades, partial, report);
		},
		onSuccess: (csv) => downloadTextBlob(csv, `${jobId}-trades.csv`),
	});

	const evidenceRows = useMemo(() => {
		if (!selected) return [];
		const rows = auditQuery.data ?? [];
		const dates = new Set([selected.entryDate, selected.exitDate, selected.tradeDate]);
		return rows.filter((row) => row.instrumentId === selected.instrumentId && dates.has(row.tradeDate));
	}, [auditQuery.data, selected]);

	const columns = useMemo<readonly DittoTableColumn<BacktestTradeRecord>[]>(
		() => [
			{
				id: "instrument",
				header: "标的",
				alwaysVisible: true,
				sortable: true,
				accessor: (t) => instrumentDisplayLabel(t.instrumentId, t.symbol),
				render: (trade) => (
					<div>
						<p className="font-medium text-(--color-foreground)">
							{instrumentDisplayLabel(trade.instrumentId, trade.symbol)}
						</p>
						<p className="font-data text-xs text-(--color-foreground-secondary)">{trade.tradeDate}</p>
					</div>
				),
			},
			{
				id: "direction",
				header: "方向",
				sortable: true,
				sortKey: "direction",
				render: (trade) => (
					<StatusBadge variant={sideOf(trade.direction).variant} label={sideOf(trade.direction).label} size="sm" />
				),
			},
			{
				id: "entryExit",
				header: "入场 → 出场",
				render: (trade) => (
					<div className="font-data text-(--color-foreground-secondary) tabular-nums">
						<p>
							{trade.entryDate} @ {trade.entryPrice.toFixed(2)}
						</p>
						<p>
							{trade.exitDate} @ {trade.exitPrice.toFixed(2)}
						</p>
					</div>
				),
			},
			{
				id: "quantity",
				header: "数量",
				numeric: true,
				sortable: true,
				sortKey: "quantity",
				render: (trade) => <span className="font-data tabular-nums">{trade.quantity.toLocaleString("en-US")}</span>,
			},
			{
				id: "pnl",
				header: "盈亏",
				numeric: true,
				alwaysVisible: true,
				sortable: true,
				sortKey: "pnl",
				render: (trade) => {
					// 市场涨跌色与系统健康色严格物理隔离（附显式 +/− 双编码）
					const toneClass =
						trade.pnl > 0
							? "text-(--color-market-up)"
							: trade.pnl < 0
								? "text-(--color-market-down)"
								: "text-(--color-market-flat)";
					const sign = trade.pnl > 0 ? "+" : trade.pnl < 0 ? "−" : "";
					return (
						<span className={`font-data tabular-nums ${toneClass}`}>
							{sign}
							{Math.abs(trade.pnl).toLocaleString("en-US", {
								minimumFractionDigits: 3,
								maximumFractionDigits: 3,
							})}
						</span>
					);
				},
			},
			{
				id: "actions",
				header: "证据 / K 线",
				alwaysVisible: true,
				render: (trade) => (
					<div className="flex items-center justify-end gap-1.5">
						{onOpenQuickChart && (
							<button
								type="button"
								data-testid={`trade-quick-chart-${trade.instrumentId}-${trade.entryDate}`}
								onClick={(e) => {
									e.stopPropagation();
									setActiveKey(tradeRowKey(trade));
									onOpenQuickChart(trade);
								}}
								className="rounded-md border border-(--color-border) px-2 py-1 text-xs text-(--color-foreground-secondary) hover:border-(--brand-accent) hover:text-(--brand-accent)"
							>
								K 线
							</button>
						)}
						<button
							type="button"
							data-testid={`trade-evidence-${trade.instrumentId}-${trade.entryDate}`}
							onClick={(e) => {
								e.stopPropagation();
								setSelected(trade);
							}}
							className="rounded-md border border-(--color-border-primary) px-2 py-1 text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
						>
							查证据
						</button>
					</div>
				),
			},
		],
		[onOpenQuickChart],
	);

	if (query.isLoading || runQuery.isLoading) return <LoadingSkeleton variant="table" rows={8} />;
	if (running)
		return (
			<p role="status" className="p-4 text-xs text-(--color-foreground-secondary)">
				成交记录将在回测报告保存后可读。
			</p>
		);
	if (run?.reportState === "missing")
		return <p className="p-4 text-xs text-(--color-foreground-secondary)">留存报告不可用，成交记录无法读取。</p>;
	if (query.error) {
		const message = describeApiError(query.error);
		return (
			<div className="rounded-(--radius-md) border border-(--color-led-danger) bg-(--color-surface-1) p-4 text-xs">
				<p role="alert" className="text-(--color-led-danger)">
					{message}
				</p>
				<Button size="sm" variant="outline" className="mt-3" onClick={() => void query.refetch()}>
					重试成交记录
				</Button>
			</div>
		);
	}
	const {
		trades,
		total,
		limit,
		offset: displayedOffset,
	} = query.data ?? { trades: [], total: 0, limit: 20, offset: 0 };

	return (
		<section className="space-y-2">
			<div className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2 text-xs">
				<div className="flex flex-wrap items-center gap-2">
					{total > 0 && (
						<span aria-live="polite">
							{partial ? "已保存前缀 · " : ""}显示 {displayedOffset + 1}–{displayedOffset + trades.length} / {total}{" "}
							笔已平仓交易
						</span>
					)}
					{onOpenQuickChart && (
						<span className="text-(--color-foreground-secondary)">· J/K 切换行，Space 联动 K 线分屏</span>
					)}
				</div>
				<div className="flex flex-wrap items-center gap-2">
					{total > limit && (
						<>
							<Button
								type="button"
								size="xs"
								variant="outline"
								disabled={offset === 0 || query.isPlaceholderData}
								onClick={() => setOffset(offset - limit)}
							>
								上一页
							</Button>
							<Button
								type="button"
								size="xs"
								variant="outline"
								disabled={offset + limit >= total || query.isPlaceholderData}
								onClick={() => setOffset(offset + limit)}
							>
								下一页
							</Button>
						</>
					)}
					<Button
						type="button"
						size="xs"
						variant="outline"
						disabled={total === 0 || exportTrades.isPending}
						onClick={() => exportTrades.mutate(total)}
					>
						{exportTrades.isPending ? "正在导出…" : "导出全部已平仓交易 CSV"}
					</Button>
				</div>
				{exportTrades.error && (
					<p role="alert" className="w-full text-xs text-(--color-led-danger)">
						{describeApiError(exportTrades.error)}
					</p>
				)}
			</div>

			<DittoTable
				tableId={`backtest-trades-${jobId}`}
				tableTestId="backtest-trades-table"
				caption="已平仓成交明细"
				rows={trades}
				columns={columns}
				getRowKey={tradeRowKey}
				activeRowKey={activeKey}
				onActiveRowChange={(row) => setActiveKey(tradeRowKey(row))}
				onToggleQuickChart={(row) => {
					setActiveKey(tradeRowKey(row));
					onOpenQuickChart?.(row);
				}}
				getRowAttributes={() => ({
					"data-info-level": "l2",
					"data-info-unit": "trade-record",
				})}
				emptyMessage={run?.status === "completed" ? "当前运行没有已平仓交易。" : "没有已发布的平仓交易记录。"}
			/>

			<TradeEvidenceDrawer
				asOf={runQuery.data?.completedAt || runQuery.data?.startedAt || ""}
				evidenceLoading={auditQuery.isLoading}
				evidenceRows={evidenceRows}
				onClose={() => setSelected(null)}
				runId={jobId}
				trade={selected}
			/>
		</section>
	);
}

function TradeEvidenceDrawer({
	asOf,
	evidenceLoading,
	evidenceRows,
	onClose,
	runId,
	trade,
}: {
	readonly asOf: string;
	readonly evidenceLoading: boolean;
	readonly evidenceRows: readonly BacktestAuditRecord[];
	readonly onClose: () => void;
	readonly runId: string;
	readonly trade: BacktestTradeRecord | null;
}) {
	if (!trade) return null;
	const drillHref = (date: string, direction: "buy" | "sell"): string => {
		const params = new URLSearchParams({
			tab: "chart",
			focusDate: date,
			drillRunId: runId,
			drillAsOf: asOf,
			drillDirection: direction,
		});
		return `/instruments/${trade.instrumentId}?${params.toString()}`;
	};
	return (
		<PageActionOverlay
			open
			kind="drawer"
			title="成交证据下钻"
			description="该笔成交的精确身份、执行前审计证据与 K 线定位入口。"
			onClose={onClose}
		>
			<OverlayFactList
				facts={[
					[
						"标的",
						trade.symbol ? `${trade.symbol}（#${trade.instrumentId}）` : instrumentDisplayLabel(trade.instrumentId),
					],
					["方向", sideOf(trade.direction).label],
					["入场", `${trade.entryDate} @ ${trade.entryPrice.toFixed(4)}`],
					["出场", `${trade.exitDate} @ ${trade.exitPrice.toFixed(4)}`],
					["数量", trade.quantity.toLocaleString("en-US")],
					[
						"盈亏",
						`${trade.pnl > 0 ? "+" : trade.pnl < 0 ? "−" : ""}${Math.abs(trade.pnl).toLocaleString("en-US", { minimumFractionDigits: 3, maximumFractionDigits: 3 })}`,
					],
					["口径时点", asOf || "未报告"],
				]}
			/>
			<section className="rounded-(--radius-md) border border-(--color-border-subtle) p-3">
				<h3 className="text-xs font-semibold tracking-[0.06em] text-(--color-foreground-secondary)">事前审计证据</h3>
				<p className="mt-1 text-xs text-(--color-foreground-secondary)">按标的 + 成交/进出场日期过滤运行审计记录。</p>
				{evidenceLoading ? (
					<p className="mt-2 text-xs text-(--color-foreground-secondary)">正在加载审计…</p>
				) : evidenceRows.length === 0 ? (
					<p className="mt-2 text-xs text-(--color-foreground-secondary)">该成交时点无事前审计记录。</p>
				) : (
					<ul className="mt-2 space-y-2" data-testid="trade-evidence-rows">
						{evidenceRows.map((row) => (
							<li
								key={row.id}
								className="rounded-(--radius-sm) bg-(--color-surface-strip) p-2 font-data text-xs leading-5"
							>
								#{row.id} · {row.tradeDate} · {String(row.payload["direction"] ?? "—")} ×{" "}
								{String(row.payload["final_quantity"] ?? "—")}（{String(row.payload["decision"] ?? "—")}）
							</li>
						))}
					</ul>
				)}
			</section>
			<div className="flex flex-wrap gap-2">
				<a
					href={drillHref(trade.entryDate, "buy")}
					data-testid={`drill-link-buy-${trade.instrumentId}-${trade.entryDate}`}
					className="rounded-(--radius-sm) bg-(--action-primary-bg) px-3 py-2 text-xs font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover)"
				>
					K 线定位 · 买入（{trade.entryDate}）
				</a>
				<a
					href={drillHref(trade.exitDate, "sell")}
					data-testid={`drill-link-sell-${trade.instrumentId}-${trade.entryDate}`}
					className="rounded-(--radius-sm) border border-(--color-border-primary) px-3 py-2 text-xs font-medium text-(--color-foreground-secondary)"
				>
					K 线定位 · 卖出（{trade.exitDate}）
				</a>
			</div>
		</PageActionOverlay>
	);
}
