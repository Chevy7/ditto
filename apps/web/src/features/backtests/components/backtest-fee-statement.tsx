import { DittoTable, type DittoTableColumn } from "@/components/data";
import type { BacktestFeeStatement } from "../types";

const money = (value: number) => value.toLocaleString("zh-CN", { maximumFractionDigits: 6 });

type FeeFillRow = BacktestFeeStatement["fills"][number];

const FEE_COLUMNS: readonly DittoTableColumn<FeeFillRow>[] = [
	{
		id: "dateSymbol",
		header: "日期 / 标的",
		sticky: true,
		alwaysVisible: true,
		sortable: true,
		accessor: (fill) => `${fill.tradeDate}-${fill.symbol}`,
		render: (fill) => (
			<span className="font-data">
				{fill.tradeDate}
				<br />
				{fill.symbol}
			</span>
		),
	},
	{
		id: "sideQty",
		header: "方向 / 数量（股或份）",
		sortKey: "quantity",
		render: (fill) => (
			<span className="font-data">
				{fill.direction === "buy" ? "买入" : "卖出"} / {fill.quantity}
			</span>
		),
	},
	{
		id: "price",
		header: "成交价（元）",
		numeric: true,
		sortable: true,
		sortKey: "price",
		render: (fill) => money(fill.price),
	},
	{
		id: "commission",
		header: "佣金（元）",
		numeric: true,
		sortable: true,
		sortKey: "commission",
		render: (fill) => money(fill.commission),
	},
	{
		id: "stampDuty",
		header: "印花税（元）",
		numeric: true,
		sortable: true,
		sortKey: "stampDuty",
		render: (fill) => money(fill.stampDuty),
	},
	{
		id: "transferFee",
		header: "过户费（元）",
		numeric: true,
		sortable: true,
		sortKey: "transferFee",
		render: (fill) => money(fill.transferFee),
	},
	{
		id: "totalFee",
		header: "合计（元）",
		numeric: true,
		sortable: true,
		sortKey: "totalFee",
		render: (fill) => money(fill.totalFee),
	},
	{
		id: "schedule",
		header: "采用费率",
		render: (fill) => (
			<details>
				<summary className="cursor-pointer">{fill.schedule.asOfDate} 起</summary>
				<p>
					佣金 {fill.schedule.commissionRate}，最低 {fill.schedule.minCommission} 元/笔
				</p>
				<p>卖出印花税 {fill.schedule.stampDutyRate}</p>
				<p>
					过户费 {fill.schedule.transferFeeRate} × 成交金额 + {fill.schedule.transferFeePerShare} 元 × 股数
				</p>
			</details>
		),
	},
];

export function BacktestFeeStatementView({
	statement,
}: {
	readonly statement: BacktestFeeStatement | null | undefined;
}) {
	if (!statement) return <p className="mb-3 text-xs text-(--color-foreground-secondary)">本报告未保存逐笔费用账单。</p>;
	return (
		<details className="mb-3 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs">
			<summary className="cursor-pointer rounded-(--radius-sm) font-medium focus-visible:outline-2 focus-visible:outline-offset-4">
				逐笔费用账单（{statement.fills.length} 笔）
			</summary>
			<p className="my-3 text-(--color-foreground-secondary)">{statement.policy}</p>
			<p className="mb-3">
				人民币元（CNY），展示至多 6 位小数，导出保留原值。期末现金：
				{statement.finalCash === null ? "未记录" : money(statement.finalCash)} 元。规则核对日：
				{statement.rulesObservedAt}。
			</p>
			{statement.fills.length === 0 ? (
				<p>本次运行没有实际成交。</p>
			) : (
				// biome-ignore lint/a11y/noNoninteractiveTabindex: keyboard users must be able to scroll this wide bill horizontally.
				<section className="overflow-x-auto" aria-label="逐笔费用账单滚动区域" tabIndex={0}>
					<DittoTable
						tableId="backtest-fee-statement"
						caption="逐笔费用账单"
						tableAriaLabel="逐笔费用账单"
						rows={statement.fills}
						columns={FEE_COLUMNS}
						getRowKey={(fill) => fill.fillId}
						showPresetBar={false}
					/>
				</section>
			)}
		</details>
	);
}
