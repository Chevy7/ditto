import { IdentityText } from "@/components/ui/identity-text";
import type { BacktestReport } from "../types";

const money = (value: number) => value.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 4 });

const paidRightsStage = {
	registered: "登记完成",
	declined: "放弃认购",
	no_whole_shares: "无可认购整股",
	paid: "已缴款",
	allocated: "已获配",
} as const;

export function BacktestCorporateActions({ report }: { readonly report: BacktestReport }) {
	const delisting = report.delistingValuation;
	return (
		<>
			{delisting ? (
				<details className="rounded-(--radius-md) border border-(--color-border-subtle) p-3 text-xs">
					<summary className="cursor-pointer font-medium">
						退市持仓估值 · {delisting.holdings.length} 只 · {money(delisting.retainedValue)} 元
					</summary>
					<p className="mt-2">
						截至 {delisting.asOf}，主净值沿用最后可核证估值。零残值假设下期末净值为 {money(delisting.navAtZeroResidual)}{" "}
						元。
					</p>
					{delisting.holdings.length > 0 ? (
						<ul className="mt-2 space-y-2">
							{delisting.holdings.map((holding) => (
								<li key={holding.instrumentId}>
									<p>
										{holding.ticker} · {holding.quantity} 股 × {money(holding.mark)} 元 = {money(holding.marketValue)}{" "}
										元
									</p>
									<p>
										退市 {holding.delistedOn} · 末次报价 {holding.lastQuoteDate} · 保留估值 {holding.valuationDate}
									</p>
									<p className="text-(--color-foreground-secondary)">
										<IdentityText value={holding.sourceSnapshotId} />
									</p>
								</li>
							))}
						</ul>
					) : null}
				</details>
			) : (
				<p className="text-xs text-(--color-foreground-secondary)">原报告未保存退市持仓估值披露。</p>
			)}
			{report.paidRights?.length ? (
				<details className="rounded-(--radius-md) border border-(--color-border-subtle) p-3 text-xs">
					<summary className="cursor-pointer font-medium">配股决策（{report.paidRights.length} 项）</summary>
					<ul className="mt-2 space-y-2">
						{report.paidRights.map((issue) => (
							<li key={issue.issueId}>
								<p>
									{issue.issueId} · {paidRightsStage[issue.stage]}
								</p>
								<p>
									{issue.recordDate} 登记 {issue.registeredQuantity} 股 · 可认 {issue.wholeShareQuota} 股 · 每股{" "}
									{money(issue.subscriptionPrice)} 元 · {issue.paymentDate} 缴款截止 · 实付 {money(issue.paidCash)} 元
								</p>
								{issue.allocationDate ? (
									<p>
										{issue.allocationDate} 获配 {issue.allottedQuantity} 股
									</p>
								) : null}
								{issue.sellableOn ? <p>{issue.sellableOn} 起可卖</p> : null}
								{issue.sourceSnapshotIds.map((source) => (
									<p key={source} className="text-(--color-foreground-secondary)">
										<IdentityText value={source} />
									</p>
								))}
							</li>
						))}
					</ul>
				</details>
			) : null}
		</>
	);
}
