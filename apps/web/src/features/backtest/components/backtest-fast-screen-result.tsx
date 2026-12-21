import { MacroMiniChart, MonthlyReturnMatrix } from "@/components/data";
import { Button } from "@/components/ui/button";
import type { FastScreenResult } from "../api/dual-speed";

export interface BacktestFastScreenResultProps {
	readonly result: FastScreenResult;
	readonly onClose: () => void;
}

export function BacktestFastScreenResult({ result, onClose }: BacktestFastScreenResultProps) {
	return (
		<section
			aria-label="Track 1 极速初筛结果"
			data-testid="track1-fast-screen-result"
			className="space-y-3 border-b border-(--border-subtle) pb-3 text-xs"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div className="flex flex-wrap items-center gap-3">
					<h2 className="font-semibold text-(--text-primary)">Track 1 初筛结果 · {result.strategyFamily}</h2>
					<span className="font-data tabular-nums text-(--text-secondary)">
						耗时 {(result.elapsedMs / 1000).toFixed(2)}s · 累计试验 {result.trialCount} 次 · DSR{" "}
						{(result.dsr.deflatedSharpeProb * 100).toFixed(1)}%
					</span>
				</div>
				<Button type="button" size="xs" variant="outline" onClick={onClose}>
					关闭初筛预览
				</Button>
			</div>
			<dl className="grid grid-cols-3 gap-2 border-y border-(--border-subtle) py-2 font-data tabular-nums sm:grid-cols-6">
				<div>
					<dt className="text-(--text-tertiary)">年化收益</dt>
					<dd className="mt-0.5 text-sm font-semibold">{result.annualReturnPct.toFixed(2)}%</dd>
				</div>
				<div>
					<dt className="text-(--text-tertiary)">夏普比率</dt>
					<dd className="mt-0.5 text-sm font-semibold">{result.sharpe.toFixed(2)}</dd>
				</div>
				<div>
					<dt className="text-(--text-tertiary)">最大回撤</dt>
					<dd className="mt-0.5 text-sm font-semibold">{result.maxDrawdownPct.toFixed(2)}%</dd>
				</div>
				<div>
					<dt className="text-(--text-tertiary)">卡玛比率</dt>
					<dd className="mt-0.5 text-sm font-semibold">{result.calmar.toFixed(2)}</dd>
				</div>
				<div>
					<dt className="text-(--text-tertiary)">费滑拖累</dt>
					<dd className="mt-0.5 text-sm font-semibold">{result.costDragPct.toFixed(2)}%</dd>
				</div>
				<div>
					<dt className="text-(--text-tertiary)">ADV截断/拒单</dt>
					<dd className="mt-0.5 text-sm font-semibold">
						{result.advCappedOrders} / {result.blockedOrders}
					</dd>
				</div>
			</dl>
			{result.navSeries.length > 0 && (
				<MacroMiniChart
					title={`Track 1 净值曲线 (${result.strategyFamily})`}
					ariaLabel="Track 1 极速初筛净值曲线"
					dates={result.navSeries.map((p) => p.tradeDate)}
					height={156}
					series={[
						{
							id: "fast-nav",
							label: result.strategyFamily,
							values: result.navSeries.map((p) => p.nav),
							color: "var(--chart-run-1)",
							lineStyle: "solid",
						},
					]}
				/>
			)}
			{result.tearsheet.monthlyReturns.length > 0 && (
				<MonthlyReturnMatrix rows={result.tearsheet.monthlyReturns} testId="track1-monthly-returns" />
			)}
		</section>
	);
}
