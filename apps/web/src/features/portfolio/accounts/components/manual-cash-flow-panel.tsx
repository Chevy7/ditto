import type { CashFlowDecomposition } from "../../api/manual-accounts";

function formatMoney(value: string): string {
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(parsed);
}

/** 分解行的方向值：正负号显式呈现，便于人工对拍（票 771）。 */
function formatSigned(value: string): string {
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	const formatted = new Intl.NumberFormat("zh-CN", {
		minimumFractionDigits: 2,
		maximumFractionDigits: 2,
	}).format(Math.abs(parsed));
	if (parsed === 0) return formatted;
	return `${parsed < 0 ? "-" : "+"}${formatted}`;
}

/**
 * 资金构成与来源（票 771）。
 *
 * 全部分解数字来自服务端账本读模型（同一份事件重放），前端不重算金融规则：
 * 期初现金 + 外部资金流入 − 外部流出 − 独立费税 + 利息 + 分红 + 交易净现金流
 * = 推导期末现金，与账本快照现金对拍；投资损益单列展示，不属于现金来源。
 */
export function ManualCashFlowPanel({
	decomposition,
	realizedPnl,
	unrealizedPnl,
}: {
	readonly decomposition: CashFlowDecomposition;
	readonly realizedPnl: string;
	readonly unrealizedPnl: string | null;
}) {
	const rows = [
		{ label: "期初现金", value: formatMoney(decomposition.opening_cash) },
		{ label: "外部资金流入（存入）", value: formatSigned(decomposition.external_inflows) },
		{ label: "外部资金流出（取出）", value: formatSigned(decomposition.external_outflows) },
		{ label: "独立费用事件", value: formatSigned(decomposition.fees) },
		{ label: "独立税费事件", value: formatSigned(decomposition.taxes) },
		{ label: "利息", value: formatSigned(decomposition.interest) },
		{ label: "分红", value: formatSigned(decomposition.dividends) },
		{ label: "交易净现金流（买入-卖出）", value: formatSigned(decomposition.trade_net_cash) },
		{
			label: "证券过户（期初持仓/转入/转出）",
			value: `${decomposition.security_transfer_count} 笔 · 现金影响 0`,
		},
		{
			label: "公司行动（拆分/合并）",
			value: `${decomposition.corporate_action_count} 笔 · 不产生交易损益`,
		},
	] as const;
	return (
		<section
			aria-label="资金构成与来源"
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)"
		>
			<header className="flex items-center justify-between gap-3 border-b border-(--color-border-subtle) px-4 py-3">
				<div>
					<h2 className="text-sm font-semibold text-(--color-foreground)">资金构成与来源</h2>
					<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
						自建账起全周期现金来源（顶部 7
						项核账按所选区间切片，建账首笔资金在区间内记为净入金）；入金与分红不重复计作投资收益
					</p>
				</div>
				<span
					className={`shrink-0 rounded-full px-2 py-0.5 text-xs ${decomposition.reconciles ? "bg-(--color-status-healthy-bg) text-(--color-status-healthy-fg)" : "bg-(--color-risk-warning-bg) text-(--color-risk-warning-fg)"}`}
				>
					{decomposition.reconciles ? "现金构成对平" : "现金构成不一致"}
				</span>
			</header>
			<div className="grid gap-4 p-4 lg:grid-cols-2">
				<dl className="text-xs">
					{rows.map((row) => (
						<div
							key={row.label}
							className="flex items-center justify-between gap-3 border-b border-(--color-border-subtle) py-1.5 last:border-b-0"
						>
							<dt className="text-(--color-foreground-secondary)">{row.label}</dt>
							<dd className="font-data tabular-nums text-(--color-foreground)">{row.value}</dd>
						</div>
					))}
					<div className="flex items-center justify-between gap-3 border-t-2 border-(--color-border-subtle) py-1.5">
						<dt className="font-medium text-(--color-foreground)">推导期末现金（以上合计）</dt>
						<dd className="font-data font-semibold tabular-nums text-(--color-foreground)">
							{formatMoney(decomposition.derived_cash_total)}
						</dd>
					</div>
					<div className="flex items-center justify-between gap-3 py-1.5">
						<dt className="font-medium text-(--color-foreground)">账面现金（账本快照）</dt>
						<dd className="font-data font-semibold tabular-nums text-(--color-foreground)">
							{formatMoney(decomposition.snapshot_cash_total)}
						</dd>
					</div>
				</dl>
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-3">
					<p className="text-xs font-semibold text-(--color-foreground)">投资损益（单列，不属于现金来源）</p>
					<dl className="mt-2 space-y-1.5 text-xs">
						<div className="flex items-center justify-between gap-3">
							<dt className="text-(--color-foreground-secondary)">已实现损益</dt>
							<dd className="font-data tabular-nums text-(--color-foreground)">{formatMoney(realizedPnl)}</dd>
						</div>
						<div className="flex items-center justify-between gap-3">
							<dt className="text-(--color-foreground-secondary)">未实现损益</dt>
							<dd className="font-data tabular-nums text-(--color-foreground)">
								{unrealizedPnl === null ? "未估值" : formatMoney(unrealizedPnl)}
							</dd>
						</div>
					</dl>
					<p className="mt-3 text-xs leading-5 text-(--color-foreground-tertiary)">
						入金与取出只改变现金来源，不计入投资损益；分红与利息作为现金收入单列，不重复计入收益；
						证券过户与拆分合并不制造交易损益。
					</p>
				</div>
			</div>
		</section>
	);
}
