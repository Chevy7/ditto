import { Link } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { formatPlanProgressShort } from "@/api/signal-plans";
import { Metric } from "@/components/data/metric";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { StatusBadge } from "@/components/status/status-badge/status-badge";
import { useQueryClockStore } from "@/features/shell";
import { useLiveQuotes } from "@/hooks/use-live-quotes";
import { useSignalPlansProgress } from "@/hooks/use-signal-plans-progress";
import { ErrorState } from "@/lib/error-boundary";
import {
	formatCnyCompact,
	formatPct,
	formatSignedPct,
	pctDirectionClass,
	splitCurrencyParts,
} from "@/lib/format-market";
import { useInstrumentDetail, useInstrumentRiskProfile } from "../hooks";

const LOADING_METRIC_IDS = ["identity", "status", "asset", "listed"] as const;

type RiskDetailCategory = "share_float" | "holder_trade" | "earnings" | null;

interface InstrumentMetaStripProps {
	readonly id: string;
	readonly observeDate?: string | undefined;
}

export function InstrumentMetaStrip({ id, observeDate }: InstrumentMetaStripProps) {
	const query = useInstrumentDetail(id);
	const riskQuery = useInstrumentRiskProfile(id, 30, observeDate);
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const numericId = Number(id);
	const validNumericId = Number.isInteger(numericId) && numericId > 0;
	const liveQuotes = useLiveQuotes({
		instrumentIds: validNumericId ? [numericId] : [],
		clockMode,
		asOfDate: clockMode === "historical" ? clockAsOfDate : null,
		enabled: validNumericId,
	});
	const liveQuote = validNumericId ? liveQuotes.quoteByInstrumentId.get(numericId) : undefined;
	const planProgress = useSignalPlansProgress({
		instrumentId: validNumericId ? numericId : undefined,
		enabled: validNumericId,
	});
	const syncedPlan = validNumericId ? planProgress.byInstrumentId.get(numericId) : undefined;
	const [expandedCategory, setExpandedCategory] = useState<RiskDetailCategory>(null);

	// Reset expanded risk drawer whenever route $id or observeDate changes.
	useEffect(() => {
		void id;
		void observeDate;
		setExpandedCategory(null);
	}, [id, observeDate]);

	if (query.isLoading) {
		return (
			<div className="flex gap-4 px-4 py-3">
				{LOADING_METRIC_IDS.map((metricId) => (
					<LoadingSkeleton key={metricId} variant="metric" className="flex-1" />
				))}
			</div>
		);
	}
	if (query.isError) return <ErrorState onRetry={() => void query.refetch()} />;
	if (!query.data) {
		return <div className="px-4 py-5 text-sm text-(--color-foreground-tertiary)">标的 ID 无效或身份不可用</div>;
	}

	const instrument = query.data;
	const risk = riskQuery.data;

	const shareFloatEvents = risk?.share_float_events ?? [];
	const holderTradeEvents = risk?.holder_trade_events ?? [];
	const repurchaseEvents = risk?.repurchase_events ?? [];
	const earningsEvents = risk?.earnings_events ?? [];
	const openAnomalies = risk?.open_dq_anomalies ?? [];

	const totalUnlockRatio = shareFloatEvents.reduce((sum, ev) => sum + (ev.float_ratio ?? 0), 0);
	const holderAndBuybackCount = holderTradeEvents.length + repurchaseEvents.length;
	const hasAnyMinefield = shareFloatEvents.length > 0 || holderAndBuybackCount > 0 || earningsEvents.length > 0;

	const isQuarantined =
		Boolean(risk?.is_quarantined) || risk?.adj_status === "SUSPECT_JUMP" || openAnomalies.length > 0;

	const isEtf = instrument.asset_class === "etf";
	const qdiiLagDays = risk?.nav_lag_days ?? 0;
	const hasQdiiLag = isEtf && (qdiiLagDays > 0 || Boolean(risk?.nav_as_of_date));
	const effectivePremium = qdiiLagDays > 0 ? risk?.lagged_premium_rate : risk?.nav_premium_rate;

	const toggleCategory = (category: Exclude<RiskDetailCategory, null>) => {
		setExpandedCategory((prev) => (prev === category ? null : category));
	};

	const displayPrice =
		liveQuote?.last_price != null && Number.isFinite(liveQuote.last_price) && liveQuote.last_price > 0
			? liveQuote.last_price
			: risk?.latest_close != null && Number.isFinite(risk.latest_close) && risk.latest_close > 0
				? risk.latest_close
				: null;
	const displayChangePct =
		liveQuote?.change_pct != null && Number.isFinite(liveQuote.change_pct) ? liveQuote.change_pct / 100 : null;
	const displayPriceParts = displayPrice !== null ? splitCurrencyParts(displayPrice, { digits: 2 }) : null;

	return (
		<div className="flex flex-col">
			{/* Compact Row 1: Identity + Live/Close Price + %chg + Core Metadata + QDII Badge (no raw internal ID) */}
			<div className="hairline-band flex flex-wrap items-center gap-x-5 gap-y-1.5 px-4 py-2">
				<div className="flex items-baseline gap-2.5">
					<h1 className="text-base font-semibold leading-tight text-(--color-foreground)">{instrument.name}</h1>
					<span className="font-data text-xs text-(--color-foreground-tertiary)">
						{instrument.ticker} · {instrument.exchange}
					</span>
				</div>

				{displayPriceParts && (
					<div
						data-testid="instrument-meta-price"
						className={`flex items-baseline gap-2 font-data tabular-nums ${pctDirectionClass(displayChangePct)}`}
					>
						<span className="text-lg font-semibold leading-none">
							<span className="num-currency">¥</span>
							{displayPriceParts.integer}
							<span className="num-decimal">{displayPriceParts.decimal}</span>
						</span>
						{displayChangePct !== null && (
							<span className="text-xs font-medium">{formatSignedPct(displayChangePct)}</span>
						)}
						{liveQuotes.isActive && liveQuote && (
							<span className="rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 text-xs font-medium text-(--brand-accent-stamp-fg)">
								盘中
							</span>
						)}
					</div>
				)}

				<StatusBadge
					variant={instrument.is_active ? "healthy" : "warning"}
					label={instrument.is_active ? "交易中" : "停牌 / 非活跃"}
					size="sm"
				/>
				{syncedPlan && (
					<span
						data-testid="instrument-meta-plan-progress"
						className="rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-2 py-0.5 font-data text-xs font-medium text-(--brand-accent-stamp-fg)"
					>
						今日计划 · {formatPlanProgressShort(syncedPlan.progress)}
					</span>
				)}
				<div className="flex flex-1 flex-wrap items-center gap-x-5 gap-y-1 text-xs">
					<Metric variant="strip" label="资产类别" value={instrument.asset_class} />
					<Metric variant="strip" label="交易所" value={instrument.exchange} />
					<Metric variant="strip" label="上市日期" value={instrument.list_date ?? "未报告"} />
				</div>

				{/* Cross-border QDII NAV Lag & Premium Badge */}
				{hasQdiiLag && (
					<div
						data-testid="instrument-qdii-lag-badge"
						className="inline-flex flex-wrap items-center gap-2 rounded-(--radius-sm) border border-(--border-warning) bg-(--feedback-banner-warning-bg) px-2 py-0.5 text-xs"
					>
						<span className="font-medium text-(--text-warning)">
							{qdiiLagDays > 0 ? `QDII 滞后 T-${qdiiLagDays}` : "ETF 净值"}
						</span>
						{risk?.nav_as_of_date && (
							<span className="font-data text-(--color-foreground-secondary)">净值日 {risk.nav_as_of_date}</span>
						)}
						{effectivePremium !== null && effectivePremium !== undefined && (
							<span className="font-data text-(--color-foreground)">折溢价 {formatSignedPct(effectivePremium)}</span>
						)}
					</div>
				)}
			</div>

			{/* Fail-Closed Risk Profile Error Notice (never silently look clean when risk API fails!) */}
			{riskQuery.isError && (
				<div
					role="alert"
					data-testid="instrument-risk-error"
					className="flex flex-wrap items-center justify-between gap-2 border-t border-(--border-warning) bg-(--feedback-banner-warning-bg) px-4 py-2 text-xs text-(--text-warning)"
				>
					<span>排雷与复权隔离档案加载失败，请勿视为无风险或未隔离。</span>
					<button
						type="button"
						onClick={() => void riskQuery.refetch()}
						className="rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-2 py-0.5 font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
					>
						重试排雷档案
					</button>
				</div>
			)}

			{/* Compact Row 2: 30-Day Structured Risk-Minefield Pills Strip */}
			{risk && (
				<div
					data-testid="instrument-risk-pills"
					className="flex flex-wrap items-center gap-2 border-b border-(--color-border-subtle) bg-(--color-surface-strip) px-4 py-1 text-xs"
				>
					<span className="text-(--color-foreground-tertiary)">近 {risk.window_days} 日排雷：</span>

					{shareFloatEvents.length > 0 && (
						<button
							type="button"
							data-testid="risk-pill-share-float"
							aria-expanded={expandedCategory === "share_float"}
							onClick={() => toggleCategory("share_float")}
							className="inline-flex items-center gap-1.5 rounded-(--radius-sm) border border-(--border-warning) bg-(--feedback-banner-warning-bg) px-2 py-0.5 text-xs text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
						>
							<span className="font-medium text-(--text-warning)">解禁 {shareFloatEvents.length}</span>
							<span className="font-data text-(--color-foreground-secondary)">
								占比 {formatPct(totalUnlockRatio)} · 公告 {shareFloatEvents[0]?.ann_date}
							</span>
						</button>
					)}

					{holderAndBuybackCount > 0 && (
						<button
							type="button"
							data-testid="risk-pill-holder-trade"
							aria-expanded={expandedCategory === "holder_trade"}
							onClick={() => toggleCategory("holder_trade")}
							className="inline-flex items-center gap-1.5 rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-2 py-0.5 text-xs text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
						>
							<span className="font-medium">
								增减持 {holderTradeEvents.length} / 回购 {repurchaseEvents.length}
							</span>
							<span className="font-data text-(--color-foreground-tertiary)">
								公告 {holderTradeEvents[0]?.ann_date ?? repurchaseEvents[0]?.ann_date}
							</span>
						</button>
					)}

					{earningsEvents.length > 0 && (
						<button
							type="button"
							data-testid="risk-pill-earnings"
							aria-expanded={expandedCategory === "earnings"}
							onClick={() => toggleCategory("earnings")}
							className="inline-flex items-center gap-1.5 rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-2 py-0.5 text-xs text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
						>
							<span className="font-medium">业绩披露 {earningsEvents.length}</span>
							<span className="font-data text-(--color-foreground-tertiary)">公告 {earningsEvents[0]?.ann_date}</span>
						</button>
					)}

					{!hasAnyMinefield && risk.data_available && (
						<span data-testid="risk-pills-clear" className="text-(--color-foreground-tertiary)">
							近 {risk.window_days} 日无解禁 / 减持 / 业绩异常排雷事件
						</span>
					)}
				</div>
			)}

			{/* Expanded Structured Event Details Panel */}
			{risk && expandedCategory && (
				<div
					data-testid="risk-minefield-detail"
					className="border-t border-(--color-border-subtle) bg-(--color-surface-muted) px-4 py-3 text-xs"
				>
					<div className="mb-2 flex items-center justify-between gap-2">
						<strong className="text-(--color-foreground)">
							{expandedCategory === "share_float"
								? "限售解禁结构化明细"
								: expandedCategory === "holder_trade"
									? "大股东增减持与回购明细"
									: "业绩预告 / 快报披露明细"}
						</strong>
						<button
							type="button"
							onClick={() => setExpandedCategory(null)}
							className="text-(--color-foreground-tertiary) underline underline-offset-2 hover:text-(--color-foreground)"
						>
							收起
						</button>
					</div>

					{expandedCategory === "share_float" && (
						<div className="divide-y divide-(--color-border-subtle)">
							{shareFloatEvents.map((ev) => (
								<div
									key={`${ev.ann_date}-${ev.float_date}-${ev.holder_name}`}
									className="flex flex-wrap justify-between gap-2 py-1.5"
								>
									<span>
										<strong className="text-(--color-foreground)">{ev.holder_name}</strong> · {ev.share_type}
									</span>
									<span className="font-data text-(--color-foreground-secondary)">
										公告 {ev.ann_date} · 解禁日 {ev.float_date} · {formatCnyCompact(ev.float_share)} 股（
										{formatPct(ev.float_ratio)}）
									</span>
								</div>
							))}
						</div>
					)}

					{expandedCategory === "holder_trade" && (
						<div className="divide-y divide-(--color-border-subtle)">
							{holderTradeEvents.map((ev) => {
								const stage = ev.trade_stage ?? "actual";
								const dirLabel = ev.in_de === "DE" ? "减持" : ev.in_de === "IN" ? "增持" : ev.in_de;
								const stageLabel =
									stage === "plan"
										? `${dirLabel}计划`
										: stage === "plan_summary"
											? `${dirLabel}汇总`
											: `实际${dirLabel}`;
								const intervalText = ev.close_date
									? ev.begin_date
										? `${ev.begin_date}~${ev.close_date}`
										: `截至 ${ev.close_date}`
									: null;
								return (
									<div
										key={`${ev.ann_date}:${ev.holder_name}:${ev.in_de}:${ev.begin_date ?? "na"}:${ev.close_date ?? "na"}:${stage}`}
										className="flex flex-wrap justify-between gap-2 py-1.5"
									>
										<span className="inline-flex flex-wrap items-center gap-1.5">
											<strong className="text-(--color-foreground)">{ev.holder_name}</strong>
											<span className="rounded-(--radius-2) border border-(--color-border) bg-(--color-surface-1) px-1.5 py-0.5 text-xs font-medium text-(--color-foreground-secondary)">
												{stageLabel}
											</span>
											{intervalText && (
												<span className="font-data text-(--color-foreground-tertiary)">{intervalText}</span>
											)}
										</span>
										<span className="font-data text-(--color-foreground-secondary)">
											公告 {ev.ann_date} · 变动 {formatCnyCompact(ev.change_vol)} 股（{formatPct(ev.change_ratio)}）
											{ev.avg_price ? ` · 均价 ${ev.avg_price.toFixed(2)}` : ""}
										</span>
									</div>
								);
							})}
							{repurchaseEvents.map((ev) => (
								<div
									key={`${ev.ann_date}-${ev.proc}-${ev.amount ?? 0}`}
									className="flex flex-wrap justify-between gap-2 py-1.5"
								>
									<span>
										<strong className="text-(--color-foreground)">股份回购</strong>（{ev.proc}）
									</span>
									<span className="font-data text-(--color-foreground-secondary)">
										公告 {ev.ann_date} · 金额 {formatCnyCompact(ev.amount)} 元 · 数量 {formatCnyCompact(ev.vol)} 股
									</span>
								</div>
							))}
						</div>
					)}

					{expandedCategory === "earnings" && (
						<div className="divide-y divide-(--color-border-subtle)">
							{earningsEvents.map((ev) => (
								<div
									key={`${ev.ann_date}-${ev.event_type}-${ev.end_date ?? ""}`}
									className="flex flex-wrap justify-between gap-2 py-1.5"
								>
									<span>
										<strong className="text-(--color-foreground)">
											{ev.event_type === "forecast" ? "业绩预告" : "业绩快报"}
										</strong>
										{ev.summary ? ` · ${ev.summary}` : ""}
									</span>
									<span className="font-data text-(--color-foreground-secondary)">
										公告 {ev.ann_date} · 报告期 {ev.end_date ?? "—"}
										{ev.p_change_min !== null && ev.p_change_min !== undefined
											? ` · 净利变动 ${formatSignedPct(ev.p_change_min, 1)} ~ ${formatSignedPct(ev.p_change_max ?? ev.p_change_min, 1)}`
											: ""}
									</span>
								</div>
							))}
						</div>
					)}
				</div>
			)}

			{/* Non-Blocking Adjustment Quarantine Disclosure Banner */}
			{isQuarantined && (
				<div
					role="status"
					data-testid="instrument-quarantine-banner"
					className="flex flex-wrap items-center justify-between gap-3 border-t border-(--border-warning) bg-(--feedback-banner-warning-bg) px-4 py-2 text-xs"
				>
					<div className="space-y-0.5">
						<p className="font-medium text-(--text-warning)">
							复权异常隔离披露（adj_status: {risk?.adj_status ?? "SUSPECT_JUMP"}）
						</p>
						<p className="text-(--color-foreground-secondary)">
							{openAnomalies.length > 0
								? openAnomalies.map((a) => `${a.trade_date ?? "—"} [${a.rule_code}] ${a.reason}`).join("；")
								: (risk?.quarantine_reasons ?? []).join("；") ||
									"检测到复权因子异常，默认因子与回测查询已自动隔离该标的。"}
						</p>
					</div>
					<Link
						to="/system"
						className="shrink-0 rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-2.5 py-1 font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
					>
						查看系统隔离表 →
					</Link>
				</div>
			)}
		</div>
	);
}
