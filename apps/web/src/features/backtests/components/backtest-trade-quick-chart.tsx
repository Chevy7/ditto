import type { ReactNode } from "react";
import type { CockpitMarker, CockpitPriceZone } from "@/components/chart";
import type { BacktestTradeRecord } from "../types";

export interface BacktestTradeQuickChartTarget {
	readonly instrumentId: number;
	readonly ticker: string;
	readonly name: string;
	readonly observeDate: string;
	readonly markers: readonly CockpitMarker[];
	readonly priceZones: readonly CockpitPriceZone[];
	readonly initialFocusTime: number;
	readonly extraPanels: ReactNode;
}

function isoToUnix(iso: string): number {
	return Math.floor(Date.parse(`${iso}T00:00:00Z`) / 1000);
}

export function BacktestTradeQuickChartMeta({ trade }: { readonly trade: BacktestTradeRecord }) {
	return (
		<div
			data-testid="backtest-trade-quick-chart-meta"
			className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5 text-xs"
		>
			<div className="mb-1 font-semibold text-(--color-foreground)">成交盈亏与费用拆分</div>
			<dl className="grid grid-cols-2 gap-x-4 gap-y-1 font-data tabular-nums sm:grid-cols-3">
				<div>
					<dt className="text-(--color-foreground-secondary)">净盈亏 (PnL)</dt>
					<dd className={trade.pnl >= 0 ? "text-(--color-market-up)" : "text-(--color-market-down)"}>
						{trade.pnl > 0 ? "+" : trade.pnl < 0 ? "−" : ""}
						{Math.abs(trade.pnl).toFixed(2)}
					</dd>
				</div>
				<div>
					<dt className="text-(--color-foreground-secondary)">方向 × 数量</dt>
					<dd>
						{trade.direction} × {trade.quantity.toLocaleString("en-US")}
					</dd>
				</div>
				<div>
					<dt className="text-(--color-foreground-secondary)">佣金 / 税费 / 滑点</dt>
					<dd>
						{trade.commission != null ? trade.commission.toFixed(2) : "—"} /{" "}
						{trade.stampDuty != null ? trade.stampDuty.toFixed(2) : "—"} /{" "}
						{trade.slippage != null ? trade.slippage.toFixed(2) : "—"}
					</dd>
				</div>
			</dl>
		</div>
	);
}

export function buildBacktestTradeQuickChartTarget(trade: BacktestTradeRecord): BacktestTradeQuickChartTarget {
	const entryTime = isoToUnix(trade.entryDate);
	const exitTime = isoToUnix(trade.exitDate);
	const lowPrice = Math.min(trade.entryPrice, trade.exitPrice);
	const highPrice = Math.max(trade.entryPrice, trade.exitPrice);
	const markers: CockpitMarker[] = [
		{
			id: `buy-${trade.instrumentId}-${trade.entryDate}`,
			time: entryTime,
			direction: "buy",
			label: `买入 @${trade.entryPrice.toFixed(2)}`,
		},
		{
			id: `sell-${trade.instrumentId}-${trade.exitDate}`,
			time: exitTime,
			direction: "sell",
			label: `卖出 @${trade.exitPrice.toFixed(2)}`,
		},
	];
	const priceZones: CockpitPriceZone[] = [
		{
			id: `zone-${trade.instrumentId}-${trade.entryDate}`,
			from: Math.min(entryTime, exitTime),
			to: Math.max(entryTime, exitTime),
			lowPrice,
			highPrice,
			color: trade.pnl >= 0 ? "var(--chart-series-up)" : "var(--chart-series-down)",
			label: `持仓区间 ${lowPrice.toFixed(2)}–${highPrice.toFixed(2)}`,
		},
	];
	return {
		instrumentId: trade.instrumentId,
		ticker: trade.symbol ?? `#${trade.instrumentId}`,
		name: `回测成交 ${trade.entryDate} → ${trade.exitDate}`,
		observeDate: trade.exitDate,
		markers,
		priceZones,
		initialFocusTime: entryTime,
		extraPanels: <BacktestTradeQuickChartMeta trade={trade} />,
	};
}
