import { useMemo } from "react";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { ContextSection } from "@/components/domain/context-section";
import { ErrorState } from "@/lib/error-boundary";
import { useInstrumentDetail, useInstrumentFundamentals, useInstrumentRiskProfile } from "../hooks";

interface InstrumentFundamentalsViewProps {
	readonly id: string;
	readonly observeDate?: string | undefined;
}

function defaultShanghaiToday(): string {
	const now = new Date(Date.now() + 8 * 60 * 60 * 1000);
	return now.toISOString().slice(0, 10);
}

function readCell(row: Record<string, unknown>, keys: readonly string[]): unknown {
	for (const key of keys) {
		const val = row[key];
		if (val !== undefined && val !== null) return val;
	}
	return null;
}

function formatNum(value: unknown, digits = 2): string {
	if (typeof value === "number" && Number.isFinite(value)) return value.toFixed(digits);
	if (typeof value === "string" && value.trim().length > 0) {
		const n = Number(value);
		return Number.isFinite(n) ? n.toFixed(digits) : value;
	}
	return "—";
}

function formatBillion(value: unknown): string {
	if (typeof value !== "number" || !Number.isFinite(value)) return "—";
	if (Math.abs(value) >= 1e8) return `${(value / 1e8).toFixed(2)}亿`;
	if (Math.abs(value) >= 1e4) return `${(value / 1e4).toFixed(1)}万`;
	return value.toFixed(0);
}

export function InstrumentFundamentalsView({ id, observeDate }: InstrumentFundamentalsViewProps) {
	const endDate = observeDate ?? defaultShanghaiToday();
	const startDate = useMemo(() => {
		const year = Number(endDate.slice(0, 4));
		return Number.isFinite(year) ? `${year - 3}${endDate.slice(4)}` : "2023-01-01";
	}, [endDate]);

	const detailQuery = useInstrumentDetail(id);
	const riskQuery = useInstrumentRiskProfile(id, 30);
	const fundamentalsQuery = useInstrumentFundamentals(id, {
		startDate,
		endDate,
		allowExperimentalData: true,
	});

	const rows = (fundamentalsQuery.data?.rows ?? []) as readonly Record<string, unknown>[];
	const risk = riskQuery.data;
	const shareFloatEvents = risk?.share_float_events ?? [];
	const holderTradeEvents = risk?.holder_trade_events ?? [];
	const repurchaseEvents = risk?.repurchase_events ?? [];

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
					<div className="overflow-x-auto">
						<table className="w-full border-collapse text-xs">
							<thead>
								<tr className="h-(--density-header-height) border-b border-(--color-border) bg-(--color-surface-strip) text-(--color-foreground-tertiary)">
									<th scope="col" className="px-3 py-1.5 text-left font-medium">
										报告期
									</th>
									<th scope="col" className="px-3 py-1.5 text-left font-medium">
										公告可知日
									</th>
									<th scope="col" className="px-3 py-1.5 text-right font-medium">
										ROE (%)
									</th>
									<th scope="col" className="px-3 py-1.5 text-right font-medium">
										毛利率 (%)
									</th>
									<th scope="col" className="px-3 py-1.5 text-right font-medium">
										营收同比 (%)
									</th>
									<th scope="col" className="px-3 py-1.5 text-right font-medium">
										净利同比 (%)
									</th>
									<th scope="col" className="px-3 py-1.5 text-right font-medium">
										扣非净利
									</th>
									<th scope="col" className="px-3 py-1.5 text-right font-medium">
										自由现金流 (FCFF)
									</th>
								</tr>
							</thead>
							<tbody>
								{rows.slice(0, 12).map((row) => {
									const end = String(readCell(row, ["end_date", "report_date"]) ?? "—");
									const ann = String(readCell(row, ["f_ann_date", "ann_date", "available_date"]) ?? "—");
									const rowKey = `${end}-${ann}-${String(readCell(row, ["profit_dedt", "roe", "fcff"]) ?? "na")}`;
									return (
										<tr
											key={rowKey}
											className="h-(--density-row-height) border-b border-(--color-border-subtle) hover:bg-(--color-interaction-hover-subtle-bg)"
										>
											<td className="px-3 py-1.5 font-data font-medium text-(--color-foreground)">{end}</td>
											<td className="px-3 py-1.5 font-data text-(--color-foreground-secondary)">{ann}</td>
											<td className="px-3 py-1.5 text-right font-data">
												{formatNum(readCell(row, ["roe_ttm", "roe", "roe_q", "roe_dt"]))}
											</td>
											<td className="px-3 py-1.5 text-right font-data">
												{formatNum(readCell(row, ["gross_margin", "grossprofit_margin"]))}
											</td>
											<td className="px-3 py-1.5 text-right font-data">
												{formatNum(readCell(row, ["revenue_yoy_q", "or_yoy"]))}
											</td>
											<td className="px-3 py-1.5 text-right font-data">
												{formatNum(
													readCell(row, ["net_profit_yoy_q", "netprofit_yoy", "q_profit_yoy", "dt_netprofit_yoy"]),
												)}
											</td>
											<td className="px-3 py-1.5 text-right font-data">
												{formatBillion(
													readCell(row, ["profit_dedt_ttm", "profit_dedt_q", "profit_dedt", "net_profit_dedt"]),
												)}
											</td>
											<td className="px-3 py-1.5 text-right font-data">
												{formatBillion(readCell(row, ["fcff_ttm", "fcff_q", "fcff"]))}
											</td>
										</tr>
									);
								})}
							</tbody>
						</table>
					</div>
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
				) : !risk ? (
					<p className="p-4 text-xs text-(--color-foreground-tertiary)">事件档案不可用。</p>
				) : (
					<div className="grid grid-cols-1 gap-4 p-3 lg:grid-cols-2">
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
												解禁 {ev.float_date} · {ev.float_ratio ? `${(ev.float_ratio * 100).toFixed(2)}%` : "—"}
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
									{holderTradeEvents.map((ev) => (
										<li
											key={`${ev.ann_date}-${ev.holder_name}-${ev.in_de}`}
											className="flex justify-between gap-2 py-1.5"
										>
											<span className="text-(--color-foreground)">
												{ev.holder_name}（{ev.in_de === "DE" ? "减持" : ev.in_de === "IN" ? "增持" : ev.in_de}）
											</span>
											<span className="font-data text-(--color-foreground-secondary)">
												公告 {ev.ann_date} · {ev.change_ratio ? `${(ev.change_ratio * 100).toFixed(2)}%` : "—"}
											</span>
										</li>
									))}
									{repurchaseEvents.map((ev) => (
										<li
											key={`${ev.ann_date}-${ev.proc}-${ev.amount ?? 0}`}
											className="flex justify-between gap-2 py-1.5"
										>
											<span className="text-(--color-foreground)">股份回购（{ev.proc}）</span>
											<span className="font-data text-(--color-foreground-secondary)">
												公告 {ev.ann_date} · {formatBillion(ev.amount)}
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
