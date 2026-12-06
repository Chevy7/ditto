import { Button } from "@/components/ui/button";
import { downloadTextBlob } from "../lib/download";
import { toYearlyCsv } from "../lib/yearly-csv";
import type { BacktestReport, BacktestYearlyRow } from "../types";

const money = (value: number) => value.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const signedPct = (value: number) => `${value.toFixed(2)}%`;

/**
 * 年度表现表：消费报告响应的 yearly_performance 派生字段，
 * 与 CSV 导出同一读取结果（同值）；不在客户端重算任何财务口径。
 */
export function BacktestYearlyTable({
	jobId,
	rows,
	report,
	droppedRows = 0,
}: {
	readonly jobId: string;
	readonly rows: readonly BacktestYearlyRow[] | null;
	readonly report?: BacktestReport;
	readonly droppedRows?: number;
}) {
	if (rows === null) {
		return (
			<section className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4">
				<h3 className="text-sm font-semibold text-(--color-foreground)">年度表现</h3>
				<p className="mt-1 text-xs text-(--color-foreground-tertiary)">本运行没有可按年汇总的净值产物。</p>
			</section>
		);
	}
	if (rows.length === 0) {
		return (
			<section className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4">
				<h3 className="text-sm font-semibold text-(--color-foreground)">年度表现</h3>
				<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
					{droppedRows > 0
						? `${droppedRows} 个年度行的净值端点非正，已跳过；本次读取没有可展示的年度汇总行。`
						: "本次运行没有跨年净值点，无年度汇总行。"}
				</p>
			</section>
		);
	}
	return (
		<section
			data-info-level="l2"
			data-info-unit="backtest-yearly-performance"
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div>
					<h3 className="text-sm font-semibold text-(--color-foreground)">年度表现</h3>
					<p className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
						按日历年度派生：期初锚点（首年为初始资金、其后为上年末净值）、年末净值、年度收益、
						年内最大回撤、成交笔数与费用合计。与已保存运行产物同源，读取时派生，不在本页重算。
					</p>
				</div>
				<Button
					type="button"
					size="xs"
					variant="outline"
					onClick={() => downloadTextBlob(toYearlyCsv(jobId, rows, report), `${jobId}-yearly.csv`)}
				>
					导出年度 CSV
				</Button>
			</div>
			{/* biome-ignore lint/a11y/noNoninteractiveTabindex: keyboard users must be able to scroll this wide table horizontally. */}
			<section className="mt-3 overflow-x-auto" aria-label="年度表现滚动区域" tabIndex={0}>
				<table aria-label="年度表现" className="w-full whitespace-nowrap text-xs">
					<thead>
						<tr className="text-(--color-foreground-tertiary)">
							<th scope="col" className="p-2 text-left font-medium">
								年度
							</th>
							<th scope="col" className="p-2 text-right font-medium">
								期初净值
							</th>
							<th scope="col" className="p-2 text-right font-medium">
								期末净值
							</th>
							<th scope="col" className="p-2 text-right font-medium">
								年度收益
							</th>
							<th scope="col" className="p-2 text-right font-medium">
								年内最大回撤
							</th>
							<th scope="col" className="p-2 text-right font-medium">
								成交笔数
							</th>
							<th scope="col" className="p-2 text-right font-medium">
								费用合计（元）
							</th>
						</tr>
					</thead>
					<tbody className="font-data">
						{rows.map((row) => (
							<tr key={row.year} className="border-t border-(--color-border-subtle)">
								<td className="p-2 text-left">{row.year}</td>
								<td className="p-2 text-right">{row.startNav.toFixed(4)}</td>
								<td className="p-2 text-right">{row.endNav.toFixed(4)}</td>
								<td className="p-2 text-right">{signedPct(row.periodReturnPct)}</td>
								<td className="p-2 text-right">{signedPct(row.maxDrawdownPct)}</td>
								<td className="p-2 text-right">{row.tradeCount}</td>
								<td className="p-2 text-right">{money(row.totalFees)}</td>
							</tr>
						))}
					</tbody>
				</table>
			</section>
			<p className="mt-2 text-xs text-(--color-foreground-tertiary)">
				{rows.length} 个年度行；CSV 导出与上表同值（同一读取结果，保留原值精度）。
			</p>
			{droppedRows > 0 && (
				<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
					另有 {droppedRows} 个年度行因净值端点非正（缺失或 ≤ 0）被跳过，未纳入上表与导出。
				</p>
			)}
		</section>
	);
}
