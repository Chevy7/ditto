import { DittoTable, type DittoTableColumn } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { ContextSection } from "@/components/domain/context-section";
import { ErrorState } from "@/lib/error-boundary";
import { formatCnyCompact, formatDecimalPctNumber, formatPct, formatSignedPct } from "@/lib/format-market";
import { useInstrumentDetail, useInstrumentFundamentals, useInstrumentRiskProfile } from "../hooks";

interface InstrumentFundamentalsViewProps {
	readonly id: string;
	readonly observeDate?: string | undefined;
}

export function InstrumentFundamentalsView({ id, observeDate }: InstrumentFundamentalsViewProps) {
	const detailQuery = useInstrumentDetail(id);
	const riskQuery = useInstrumentRiskProfile(id, 30, observeDate);
	const fundamentalsQuery = useInstrumentFundamentals(id, {
		observeDate,
		lookbackYears: 3,
		allowExperimentalData: true,
	});

	const rows = fundamentalsQuery.data ?? [];
	const risk = riskQuery.data;
	const shareFloatEvents = risk?.share_float_events ?? [];
	const holderTradeEvents = risk?.holder_trade_events ?? [];
	const repurchaseEvents = risk?.repurchase_events ?? [];
	const earningsEvents = risk?.earnings_events ?? [];

	return (
		<div data-testid="instrument-fundamentals-ttm" className="space-y-(--section-gap) p-(--density-panel-padding)">
			{/* PIT Financial TTM & Single-Quarter Indicators */}
			<ContextSection
				title="PIT 财务指标（单季 / TTM，按 f_ann_date 严格截断）"
				count={rows.length}
				data-info-level="l1"
				data-info-unit="instrument-fundamentals-ttm"
			>
				{fundamentalsQuery.isLoading ? (
					<LoadingSkeleton variant="table" rows={5} />
				) : fundamentalsQuery.isError ? (
					<ErrorState
						title="PIT 财务指标读取失败"
						description={fundamentalsQuery.error instanceof Error ? fundamentalsQuery.error.message : "未知错误"}
						onRetry={() => void fundamentalsQuery.refetch()}
					/>
				) : rows.length === 0 ? (
					<p className="p-4 text-xs text-(--color-foreground-tertiary)">
						当前 QueryClock 截至日内暂无可见 PIT 财务指标记录（ETF 或尚未覆盖财务报表的标的按无记录如实展示）。
					</p>
				) : (
					<DittoTable
						tableId="instrument-fundamentals-ttm"
						caption="PIT 财务指标"
						tableAriaLabel="PIT 财务指标"
						rows={rows.slice(0, 12)}
						columns={
							[
								{
									id: "endDate",
									header: "报告期",
									sticky: true,
									alwaysVisible: true,
									sortable: true,
									sortKey: "endDate",
									render: (r) => <span className="font-data font-medium text-(--color-foreground)">{r.endDate}</span>,
								},
								{
									id: "annDate",
									header: "公告可知日",
									sortable: true,
									sortKey: "annDate",
									render: (r) => <span className="font-data text-(--color-foreground-secondary)">{r.annDate}</span>,
								},
								{
									id: "roe",
									header: "ROE (%)",
									numeric: true,
									sortable: true,
									sortKey: "roe",
									render: (r) => formatDecimalPctNumber(r.roe),
								},
								{
									id: "grossMargin",
									header: "毛利率 (%)",
									numeric: true,
									sortable: true,
									sortKey: "grossMargin",
									render: (r) => formatDecimalPctNumber(r.grossMargin),
								},
								{
									id: "revenueYoy",
									header: "营收同比 (%)",
									numeric: true,
									sortable: true,
									sortKey: "revenueYoy",
									render: (r) => formatDecimalPctNumber(r.revenueYoy),
								},
								{
									id: "netProfitYoy",
									header: "净利同比 (%)",
									numeric: true,
									sortable: true,
									sortKey: "netProfitYoy",
									render: (r) => formatDecimalPctNumber(r.netProfitYoy),
								},
								{
									id: "profitDedt",
									header: "扣非净利",
									numeric: true,
									sortable: true,
									sortKey: "profitDedt",
									render: (r) => formatCnyCompact(r.profitDedt),
								},
								{
									id: "fcff",
									header: "自由现金流 (FCFF)",
									numeric: true,
									sortable: true,
									sortKey: "fcff",
									render: (r) => formatCnyCompact(r.fcff),
								},
							] satisfies readonly DittoTableColumn<(typeof rows)[number]>[]
						}
						getRowKey={(r) => r.key}
						showPresetBar={false}
					/>
				)}
			</ContextSection>

			{/* Structured 30-Day Events Table (Share Float / Holder Trade / Repurchase / Earnings) */}
			<ContextSection
				title="结构化事件表（解禁 · 增减持 · 回购 · 业绩预告/快报）"
				data-info-level="l2"
				data-info-unit="instrument-structured-events"
			>
				{riskQuery.isLoading ? (
					<LoadingSkeleton variant="table" rows={3} />
				) : riskQuery.isError ? (
					<ErrorState
						title="结构化事件档案读取失败"
						description={riskQuery.error instanceof Error ? riskQuery.error.message : "未知错误"}
						onRetry={() => void riskQuery.refetch()}
					/>
				) : !risk ? (
					<p className="p-4 text-xs text-(--color-foreground-tertiary)">当前时点暂无结构化事件记录。</p>
				) : (
					<div className="grid grid-cols-1 gap-4 p-3 lg:grid-cols-3">
						<div className="space-y-1.5">
							<h3 className="text-xs font-medium text-(--color-foreground)">限售解禁（{shareFloatEvents.length}）</h3>
							{shareFloatEvents.length === 0 ? (
								<p className="text-xs text-(--color-foreground-tertiary)">近 {risk.window_days} 日无解禁记录</p>
							) : (
								<ul className="divide-y divide-(--color-border-subtle) text-xs">
									{shareFloatEvents.map((ev) => (
										<li
											key={`${ev.ann_date}-${ev.float_date}-${ev.holder_name}`}
											className="flex justify-between gap-2 py-1.5"
										>
											<span className="text-(--color-foreground)">{ev.holder_name}</span>
											<span className="font-data text-(--color-foreground-secondary)">
												解禁 {ev.float_date} · {formatPct(ev.float_ratio)}
											</span>
										</li>
									))}
								</ul>
							)}
						</div>

						<div className="space-y-1.5">
							<h3 className="text-xs font-medium text-(--color-foreground)">
								增减持与回购（{holderTradeEvents.length + repurchaseEvents.length}）
							</h3>
							{holderTradeEvents.length + repurchaseEvents.length === 0 ? (
								<p className="text-xs text-(--color-foreground-tertiary)">近 {risk.window_days} 日无增减持或回购</p>
							) : (
								<ul className="divide-y divide-(--color-border-subtle) text-xs">
									{holderTradeEvents.map((ev) => {
										const stage = ev.trade_stage ?? "actual";
										const dirLabel = ev.in_de === "DE" ? "减持" : ev.in_de === "IN" ? "增持" : ev.in_de;
										const stageLabel =
											stage === "plan"
												? `${dirLabel}计划`
												: stage === "plan_summary"
													? `${dirLabel}汇总`
													: `实际${dirLabel}`;
										return (
											<li
												key={`${ev.ann_date}:${ev.holder_name}:${ev.in_de}:${ev.begin_date ?? "na"}:${ev.close_date ?? "na"}:${stage}`}
												className="flex justify-between gap-2 py-1.5"
											>
												<span className="inline-flex flex-wrap items-center gap-1.5 text-(--color-foreground)">
													<span>{ev.holder_name}</span>
													<span className="rounded-(--radius-2) border border-(--color-border) bg-(--color-surface-1) px-1 py-0.5 text-xs font-medium text-(--color-foreground-secondary)">
														{stageLabel}
													</span>
												</span>
												<span className="font-data text-(--color-foreground-secondary)">
													公告 {ev.ann_date}
													{ev.close_date ? ` · 截至 ${ev.close_date}` : ""} · {formatPct(ev.change_ratio)}
												</span>
											</li>
										);
									})}
									{repurchaseEvents.map((ev) => (
										<li
											key={`${ev.ann_date}-${ev.proc}-${ev.amount ?? 0}`}
											className="flex justify-between gap-2 py-1.5"
										>
											<span className="text-(--color-foreground)">股份回购（{ev.proc}）</span>
											<span className="font-data text-(--color-foreground-secondary)">
												公告 {ev.ann_date} · {formatCnyCompact(ev.amount)}
											</span>
										</li>
									))}
								</ul>
							)}
						</div>

						<div className="space-y-1.5">
							<h3 className="text-xs font-medium text-(--color-foreground)">
								业绩预告与快报（{earningsEvents.length}）
							</h3>
							{earningsEvents.length === 0 ? (
								<p className="text-xs text-(--color-foreground-tertiary)">近 {risk.window_days} 日无业绩预告或快报</p>
							) : (
								<ul className="divide-y divide-(--color-border-subtle) text-xs">
									{earningsEvents.map((ev) => (
										<li
											key={`${ev.ann_date}-${ev.event_type}-${ev.end_date ?? ""}`}
											className="flex justify-between gap-2 py-1.5"
										>
											<span className="text-(--color-foreground)">
												{ev.event_type === "forecast" ? "业绩预告" : "业绩快报"}
												{ev.summary ? ` · ${ev.summary}` : ""}
											</span>
											<span className="font-data text-(--color-foreground-secondary)">
												公告 {ev.ann_date}
												{ev.p_change_min !== null && ev.p_change_min !== undefined
													? ` · ${formatSignedPct(ev.p_change_min, 1)}~${formatSignedPct(ev.p_change_max ?? ev.p_change_min, 1)}`
													: ""}
											</span>
										</li>
									))}
								</ul>
							)}
						</div>
					</div>
				)}
			</ContextSection>

			{/* Compact Identity Archive (replaces old duplicate overview tab) */}
			{detailQuery.data && (
				<ContextSection title="标的身份与交易规则档案" data-info-level="l3" data-info-unit="instrument-profile">
					<dl className="grid grid-cols-2 gap-px bg-(--color-border-subtle) text-xs sm:grid-cols-4">
						{[
							["内部 ID", String(detailQuery.data.instrument_id)],
							["裸代码", detailQuery.data.ticker],
							["交易所", detailQuery.data.exchange],
							["上市日期", detailQuery.data.list_date ?? "未报告"],
							[
								"交收周期",
								risk?.settlement_cycle !== null && risk?.settlement_cycle !== undefined
									? `T+${risk.settlement_cycle}`
									: "—",
							],
							[
								"涨跌幅限制",
								risk?.limit_pct !== null && risk?.limit_pct !== undefined
									? `${(risk.limit_pct * 100).toFixed(0)}%`
									: "—",
							],
							["复权状态", risk?.adj_status ?? "OK"],
							["风险评级", risk?.risk_level ?? "normal"],
						].map(([label, value]) => (
							<div key={label} className="bg-(--color-surface-1) px-3 py-2">
								<dt className="text-(--color-foreground-tertiary)">{label}</dt>
								<dd className="mt-0.5 font-data font-medium text-(--color-foreground)">{value}</dd>
							</div>
						))}
					</dl>
				</ContextSection>
			)}
		</div>
	);
}
