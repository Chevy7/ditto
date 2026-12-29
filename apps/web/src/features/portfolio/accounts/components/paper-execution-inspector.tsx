import { type ReactNode, useMemo } from "react";
import { IdentityText } from "@/components/ui/identity-text";
import type { LiveQuoteItemResponse } from "@/entities/instrument";
import type { PaperAccountLedger, PaperExecutionReceipt, PaperSessionRead } from "../../api/paper-accounts";
import { formatQuantity } from "./manual-account-positions-table";
import { formatPaperMoney, isOperatorGivenSource } from "./paper-order-composer";

export function PaperMetric({
	label,
	value,
	detail,
}: {
	readonly label: string;
	readonly value: string;
	readonly detail?: ReactNode;
}) {
	return (
		<div className="min-w-0">
			<p className="text-xs text-(--text-tertiary)">{label}</p>
			<p className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--text-primary)">{value}</p>
			{detail && <p className="mt-0.5 truncate text-xs text-(--text-tertiary)">{detail}</p>}
		</div>
	);
}

export function PaperSessionHealth({
	data,
	governedEtf,
	strategyHandoff,
}: {
	readonly data: PaperSessionRead;
	readonly governedEtf: boolean;
	readonly strategyHandoff: boolean;
}) {
	const reconciliation = data.latest_reconciliation;
	const filled = data.executions.filter((execution) => execution.fill).length;
	return (
		<section className="space-y-2 border-y border-(--border-subtle) py-2.5">
			<div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
				<PaperMetric
					label="会话状态"
					value={data.session.status.toUpperCase()}
					detail={`revision ${data.session.revision}`}
				/>
				<PaperMetric
					label="订单 / 成交"
					value={`${data.executions.length} / ${filled}`}
					detail={data.session.trade_date}
				/>
				<PaperMetric
					label="日终对账"
					value={reconciliation ? (reconciliation.balanced ? "日终已平衡" : "日终不平衡") : "尚未执行"}
					detail={reconciliation?.checksum ? <IdentityText value={reconciliation.checksum} /> : "需要显式运行"}
				/>
				<PaperMetric label="策略" value={data.session.strategy_id} detail={data.session.session_id} />
			</div>
			<p className="text-xs leading-5 text-(--text-secondary)">
				{governedEtf
					? "本会话由 ETF 配置交接链创建，执行由受管复核以行情快照写入；人工条件模拟订单对其 fail-closed。"
					: strategyHandoff
						? "本会话由策略交接链创建并绑定已发布策略版本；订单仍为人工条件模拟，成交与账本读数未经行情核验。"
						: "全部订单为人工条件模拟，成交与账本读数是模拟撮合产物，未经行情核验。"}
			</p>
		</section>
	);
}

export function PaperExecutionList({
	executions,
	governedEtf,
	selectedId,
	onSelect,
}: {
	readonly executions: readonly PaperExecutionReceipt[];
	readonly governedEtf: boolean;
	readonly selectedId?: string | undefined;
	readonly onSelect: (id: string) => void;
}) {
	const operatorCount = executions.filter((execution) => isOperatorGivenSource(execution.market_source)).length;
	const summary =
		executions.length === 0
			? "尚无执行记录；逐单来源将按回执 market.source 标注。"
			: operatorCount === executions.length
				? "成交与账本事实为模拟撮合产物，未经行情核验。"
				: operatorCount === 0
					? "执行以受管行情快照写入；来源与口径见各执行证据哈希。"
					: "本会话存在人工给定与受管行情快照混合来源；逐单血统见各行标注。";

	return (
		<section className="space-y-2 border-t border-(--border-subtle) pt-3">
			<header>
				<div className="flex items-center justify-between">
					<div className="flex items-center gap-2">
						<h2 className="text-sm font-semibold text-(--text-primary)">订单与成交</h2>
						<span className={`text-xs ${governedEtf ? "text-(--text-secondary)" : "text-(--status-warn-fg)"}`}>
							{governedEtf ? "ETF 受管交接" : "人工条件模拟"}
						</span>
					</div>
					<span className="font-data text-xs text-(--text-tertiary)">{executions.length}</span>
				</div>
				<p className="mt-0.5 text-xs text-(--text-tertiary)">{summary}</p>
			</header>
			<div className="divide-y divide-(--border-subtle) border-t border-(--border-subtle)">
				{executions.map((execution) => (
					<button
						type="button"
						key={execution.execution_id}
						onClick={() => onSelect(execution.execution_id)}
						className={`grid w-full grid-cols-[minmax(0,1fr)_auto] gap-3 px-2 py-2.5 text-left hover:bg-(--color-interaction-hover-subtle-bg) ${
							selectedId === execution.execution_id ? "bg-(--surface-canvas)" : ""
						}`}
					>
						<div className="min-w-0">
							<p className="truncate font-data text-xs font-semibold text-(--text-primary)">{execution.order_id}</p>
							<p className="mt-0.5 text-xs text-(--text-tertiary)">
								{execution.fill
									? `${execution.fill.direction.toUpperCase()} ${execution.fill.quantity} @ ${execution.fill.fill_price}`
									: (execution.reason ?? "无成交")}
							</p>
							<span
								className={`mt-0.5 inline-block font-data text-xs break-all ${
									isOperatorGivenSource(execution.market_source) ? "text-(--status-warn-fg)" : "text-(--text-secondary)"
								}`}
							>
								{isOperatorGivenSource(execution.market_source)
									? "人工给定 operator-snapshot"
									: `行情源 ${execution.market_source}`}
							</span>
						</div>
						<span
							className={`self-start font-data text-xs ${execution.fill ? "text-(--status-ok-fg)" : "text-(--status-warn-fg)"}`}
						>
							{execution.reality_status}
						</span>
					</button>
				))}
				{executions.length === 0 && <p className="py-4 text-center text-xs text-(--text-tertiary)">尚无模拟订单</p>}
			</div>
		</section>
	);
}

export function PaperFillInspector({ execution }: { readonly execution?: PaperExecutionReceipt | undefined }) {
	if (!execution) {
		return (
			<p className="border-t border-(--border-subtle) pt-3 text-xs text-(--text-tertiary)">选择一笔执行查看证据</p>
		);
	}
	const fill = execution.fill;
	const operatorGiven = isOperatorGivenSource(execution.market_source);
	return (
		<section className="space-y-3 border-t border-(--border-subtle) pt-3 text-xs">
			<header>
				<h2 className="text-sm font-semibold text-(--text-primary)">成交假设与快照血缘</h2>
				<p className="mt-0.5 break-all font-data text-xs text-(--text-tertiary)">
					<IdentityText value={execution.request_hash} />
				</p>
				<p className="mt-1 leading-5 text-(--text-secondary)">
					{operatorGiven
						? "快照与规则为人工给定（operator-snapshot · 人工条件模拟）；以下哈希是模拟撮合证据，未经行情核验。"
						: `本执行快照与规则来自受管行情源 ${execution.market_source}（非人工给定）；以下哈希是撮合证据。`}
				</p>
			</header>
			{fill ? (
				<>
					<div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
						<PaperMetric label="参考 / 成交" value={`${fill.reference_price} / ${fill.fill_price}`} />
						<PaperMetric label="滑点" value={formatPaperMoney(fill.slippage)} />
						<PaperMetric
							label="佣金 / 过户费"
							value={`${formatPaperMoney(fill.commission)} / ${formatPaperMoney(fill.transfer_fee)}`}
						/>
						<PaperMetric
							label="税费 / 总成本"
							value={`${formatPaperMoney(fill.tax)} / ${formatPaperMoney(fill.total_cost)}`}
						/>
					</div>
					<dl className="grid gap-1.5 font-data text-xs sm:grid-cols-2">
						{[
							["行情来源", execution.market_source],
							["撮合假设", fill.assumption_hash],
							["行情快照", fill.market_snapshot_hash],
							["行情血缘", fill.market_lineage_hash],
							["账本事件", execution.ledger_event_id ?? "未入账"],
						].map(([label, value]) => (
							<div key={label} className="border-l border-(--border-subtle) pl-2">
								<dt className="text-(--text-tertiary)">{label}</dt>
								<dd className="break-all text-(--text-secondary)">{value ? <IdentityText value={value} /> : value}</dd>
							</div>
						))}
					</dl>
				</>
			) : (
				<div>
					<p className="font-medium text-(--status-warn-fg)">未生成成交</p>
					<p className="mt-1 font-data text-(--text-secondary)">{execution.reason ?? "撮合未成交"}</p>
					<p className="mt-1 text-(--text-tertiary)">
						失败或推迟会保留执行记录，但不会伪造 Fill 或账本事件{operatorGiven ? "；结果未经行情核验。" : "。"}
					</p>
				</div>
			)}
		</section>
	);
}

export function PaperDriftAttribution({ executions }: { readonly executions: readonly PaperExecutionReceipt[] }) {
	const figures = useMemo(() => {
		const fills = executions.flatMap((execution) => (execution.fill ? [execution.fill] : []));
		return {
			notFilled: executions.length - fills.length,
			slippage: fills.reduce((sum, fill) => sum + fill.slippage, 0),
			cost: fills.reduce((sum, fill) => sum + fill.total_cost, 0),
			tax: fills.reduce((sum, fill) => sum + fill.tax, 0),
		};
	}, [executions]);

	return (
		<section data-slot="paper-drift" className="space-y-2 border-t border-(--border-subtle) pt-3 text-xs">
			<h2 className="text-sm font-semibold text-(--text-primary)">执行偏差归因</h2>
			<p className="text-(--text-tertiary)">
				先解释 Model 意图进入 Paper 后的执行损耗；正式持仓权重 drift 由统一比较视图提供。
			</p>
			<div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
				<PaperMetric label="未成交" value={`${figures.notFilled} 笔未成交 / 推迟`} />
				<PaperMetric label="总滑点" value={formatPaperMoney(figures.slippage)} />
				<PaperMetric label="费用" value={formatPaperMoney(figures.cost - figures.tax)} />
				<PaperMetric label="税费" value={formatPaperMoney(figures.tax)} />
			</div>
			<p className="text-(--text-secondary)">Model → Paper 权重差：等待 PortfolioComparisonView；当前不从 UI 推断。</p>
		</section>
	);
}

export function PaperHoldingsSection({
	ledger,
	liveQuotesActive,
	liveQuotesFetching,
	quoteByInstrumentId,
}: {
	readonly ledger: PaperAccountLedger;
	readonly liveQuotesActive: boolean;
	readonly liveQuotesFetching: boolean;
	readonly quoteByInstrumentId: ReadonlyMap<number, LiveQuoteItemResponse>;
}) {
	return (
		<section
			aria-label="模拟账户持仓"
			data-testid="paper-holdings-section"
			className="space-y-2 border-t border-(--border-subtle) pt-3"
		>
			<header className="flex flex-wrap items-center justify-between gap-2">
				<div className="flex items-center gap-2">
					<h2 className="text-sm font-semibold text-(--text-primary)">模拟账户持仓</h2>
					{liveQuotesActive && (
						<span
							data-testid="paper-live-reference-badge"
							className="rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 text-xs font-medium text-(--brand-accent-stamp-fg)"
						>
							盘中实时参考{liveQuotesFetching ? " · 刷新中" : ""}
						</span>
					)}
				</div>
				<span className="font-data text-xs text-(--text-tertiary)">{ledger.snapshot.positions.length} 只</span>
			</header>
			{ledger.snapshot.positions.length === 0 ? (
				<p className="text-xs text-(--text-tertiary)">当前模拟账户暂无持仓。</p>
			) : (
				<div className="overflow-x-auto">
					<table className="w-full border-collapse text-left text-xs">
						<thead>
							<tr className="border-b border-(--border-subtle) text-(--text-tertiary)">
								<th className="py-1.5 pr-3 font-medium">标的编号</th>
								<th className="py-1.5 pr-3 text-right font-medium">数量 / 可用</th>
								<th className="py-1.5 pr-3 text-right font-medium">成本 / 估值</th>
								<th className="py-1.5 text-right font-medium">市值</th>
							</tr>
						</thead>
						<tbody className="divide-y divide-(--border-subtle) font-data tabular-nums">
							{ledger.snapshot.positions.map((pos) => {
								const live = liveQuotesActive ? quoteByInstrumentId.get(pos.instrument_id) : undefined;
								return (
									<tr key={pos.instrument_id}>
										<td className="py-2 pr-3 font-semibold text-(--text-primary)">{pos.instrument_id}</td>
										<td className="py-2 pr-3 text-right text-(--text-secondary)">
											{formatQuantity(pos.quantity)} / {formatQuantity(pos.available_quantity)} 股
										</td>
										<td className="py-2 pr-3 text-right">
											<div className="flex flex-col items-end">
												<span className="text-(--text-primary)">
													{pos.average_cost} / {pos.last_price}
												</span>
												{live && (
													<span
														data-testid={`paper-position-live-${pos.instrument_id}`}
														className="text-xs text-(--brand-accent)"
													>
														实时 {live.last_price.toFixed(2)}
													</span>
												)}
											</div>
										</td>
										<td className="py-2 text-right text-(--text-primary)">{formatPaperMoney(pos.market_value)}</td>
									</tr>
								);
							})}
						</tbody>
					</table>
				</div>
			)}
			<div className="grid grid-cols-3 gap-3 border-t border-(--border-subtle) pt-2.5">
				<PaperMetric label="总资产" value={formatPaperMoney(ledger.snapshot.total_value)} />
				<PaperMetric label="可用现金" value={formatPaperMoney(ledger.snapshot.cash.available)} />
				<PaperMetric label="累计成本" value={formatPaperMoney(ledger.snapshot.total_fees)} />
			</div>
			<p className="break-all font-data text-xs text-(--text-tertiary)">
				<IdentityText value={ledger.snapshot.ledger_hash} />
			</p>
		</section>
	);
}
