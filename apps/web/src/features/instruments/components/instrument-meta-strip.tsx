import { Link } from "@tanstack/react-router";
import { type ReactNode, useEffect, useMemo, useState } from "react";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { StatusBadge } from "@/components/status/status-badge/status-badge";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { formatPlanProgressShort } from "@/entities/account";
import { resolvePricePrecision, useLiveQuotes } from "@/entities/instrument";
import { ErrorState } from "@/lib/error-boundary";
import {
	formatCnyCompact,
	formatPct,
	formatSignedPct,
	pctDirectionClass,
	splitCurrencyParts,
} from "@/lib/format-market";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { useInstrumentDetail, useInstrumentRiskProfile } from "../hooks";
import { useActiveQueryClockKey } from "../hooks/use-instrument-workspace";
import {
	formatHolderTradeInterval,
	formatHolderTradeStageLabel,
	holderTradeEventKey,
} from "../lib/holder-trade-format";
import { repurchaseDisclosures } from "../model/repurchase-disclosures";
import { instrumentUnlocks } from "../model/share-unlocks";

const LOADING_METRIC_IDS = ["identity", "status", "asset", "listed"] as const;

type RiskDetailCategory = "share_float" | "holder_trade" | "earnings" | null;

import { type InstrumentPlanSource, useInstrumentPlan } from "../hooks/use-instrument-plan";

interface AnomalyGroup {
	readonly key: string;
	readonly ruleCode: string;
	readonly reason: string;
	readonly minDate: string | null;
	readonly maxDate: string | null;
	readonly count: number;
}

function groupOpenAnomalies(
	anomalies: readonly {
		readonly rule_code: string;
		readonly reason: string;
		readonly trade_date?: string | null | undefined;
	}[],
): readonly AnomalyGroup[] {
	const map = new Map<
		string,
		{ ruleCode: string; reason: string; minDate: string | null; maxDate: string | null; count: number }
	>();
	for (const item of anomalies) {
		const key = `${item.rule_code}||${item.reason}`;
		const date = item.trade_date?.slice(0, 10) ?? null;
		const existing = map.get(key);
		if (!existing) {
			map.set(key, { ruleCode: item.rule_code, reason: item.reason, minDate: date, maxDate: date, count: 1 });
			continue;
		}
		existing.count += 1;
		if (date) {
			if (!existing.minDate || date < existing.minDate) existing.minDate = date;
			if (!existing.maxDate || date > existing.maxDate) existing.maxDate = date;
		}
	}
	return [...map.entries()].map(([key, value]) => ({ key, ...value })).sort((a, b) => b.count - a.count);
}

function shortMd(iso: string | null | undefined): string {
	if (!iso) return "—";
	const m = /^\d{4}-(\d{2}-\d{2})/.exec(iso.trim());
	return m?.[1] ?? iso.slice(0, 10);
}

interface InstrumentMetaStripProps extends InstrumentPlanSource {
	readonly id: string;
	readonly trailingActions?: ReactNode | undefined;
	readonly activeObjectMode?: "tomorrow_candidate" | "today_plan" | undefined;
	readonly hideBareQuote?: boolean | undefined;
}

export function InstrumentMetaStrip({
	id,
	observeDate,
	trailingActions,
	activeObjectMode,
	hideBareQuote = false,
	...source
}: InstrumentMetaStripProps) {
	const query = useInstrumentDetail(id);
	const riskQuery = useInstrumentRiskProfile(id, 30, observeDate);
	const { mode: clockMode, asOfDate: clockAsOfDate } = useActiveQueryClockKey();
	const numericId = Number(id);
	const validNumericId = Number.isInteger(numericId) && numericId > 0;
	const liveQuotes = useLiveQuotes({
		instrumentIds: validNumericId ? [numericId] : [],
		clockMode,
		asOfDate: clockMode === "historical" ? clockAsOfDate : null,
		enabled: validNumericId,
	});
	const liveQuote = validNumericId ? liveQuotes.quoteByInstrumentId.get(numericId) : undefined;
	const { syncedPlan } = useInstrumentPlan(numericId, { ...source, observeDate });
	const [expandedCategory, setExpandedCategory] = useState<RiskDetailCategory>(null);
	const [anomalyDrawerOpen, setAnomalyDrawerOpen] = useState(false);
	const [anomalySearch, setAnomalySearch] = useState("");

	// Reset expanded risk drawer whenever route $id or observeDate changes.
	useEffect(() => {
		void id;
		void observeDate;
		setExpandedCategory(null);
		setAnomalyDrawerOpen(false);
		setAnomalySearch("");
	}, [id, observeDate]);

	// Escape closes the open anomaly disclosure BEFORE popping the route (local-240 M03).
	useEffect(() => {
		if (!anomalyDrawerOpen) return;
		return attachGlobalShortcuts({
			priority: "default",
			onEscape: () => {
				setAnomalyDrawerOpen(false);
				return true;
			},
		});
	}, [anomalyDrawerOpen]);

	const rawOpenAnomalies = riskQuery.data?.open_dq_anomalies ?? [];
	const groupedAnomalies = useMemo(() => groupOpenAnomalies(rawOpenAnomalies), [rawOpenAnomalies]);
	const filteredAnomalies = useMemo(() => {
		const q = anomalySearch.trim().toLowerCase();
		if (!q) return rawOpenAnomalies;
		return rawOpenAnomalies.filter((a) => `${a.trade_date ?? ""} ${a.rule_code} ${a.reason}`.toLowerCase().includes(q));
	}, [anomalySearch, rawOpenAnomalies]);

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

	const { rows: shareFloatEvents, summary: unlockSummary } = instrumentUnlocks(risk?.share_float_events ?? []);
	const holderTradeEvents = risk?.holder_trade_events ?? [];
	const repurchaseEvents = risk?.repurchase_events ?? [];
	const earningsEvents = risk?.earnings_events ?? [];
	const openAnomalies = risk?.open_dq_anomalies ?? [];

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

	const livePrice =
		liveQuote?.last_price != null && Number.isFinite(liveQuote.last_price) && liveQuote.last_price > 0
			? liveQuote.last_price
			: null;
	const displayPrice =
		livePrice ??
		(risk?.latest_close != null && Number.isFinite(risk.latest_close) && risk.latest_close > 0
			? risk.latest_close
			: null);
	const displayChangePct =
		livePrice !== null && liveQuote?.change_rate != null && Number.isFinite(liveQuote.change_rate)
			? liveQuote.change_rate
			: null;
	const pricePrecision = resolvePricePrecision({
		priceIncrement: instrument.price_increment,
		assetClass: instrument.asset_class,
	});
	const displayPriceParts =
		displayPrice !== null ? splitCurrencyParts(displayPrice, { digits: pricePrecision.precision }) : null;
	const hidePlanProgressInB2 =
		activeObjectMode === "tomorrow_candidate" ||
		(source.source === "screener" && !source.planId && activeObjectMode !== "today_plan");
	const priceDateLabel =
		livePrice !== null ? "盘中参考" : risk?.latest_trade_date ? `${shortMd(risk.latest_trade_date)} 收盘` : "收盘";
	const showPriceBadge =
		Boolean(displayPriceParts) && (!hideBareQuote || Boolean(risk?.latest_trade_date) || livePrice !== null);

	return (
		<div className="flex flex-col">
			{/* Compact Row 1: Identity + Price + Status + Master Popover + Inline Risk Pills + Trailing Tabs/Actions */}
			<div className="hairline-band flex min-h-7 flex-nowrap items-center gap-x-2.5 overflow-x-auto whitespace-nowrap px-3 py-0">
				<div className="flex shrink-0 items-baseline gap-2">
					<h1 className="ditto-page-title font-semibold leading-tight text-(--color-foreground)">{instrument.name}</h1>
					<span className="font-data text-xs text-(--color-foreground-tertiary)">
						{instrument.ticker} · {instrument.exchange}
					</span>
				</div>

				{showPriceBadge && displayPriceParts && (
					<div
						data-testid="instrument-meta-price"
						className={`flex shrink-0 items-baseline gap-1.5 font-data tabular-nums ${pctDirectionClass(displayChangePct)}`}
					>
						{livePrice === null && <span className="text-xs text-(--text-secondary)">{priceDateLabel}</span>}
						<span className="text-lg font-semibold leading-none">
							<span className="num-currency">¥</span>
							{displayPriceParts.integer}
							<span className="num-decimal">{displayPriceParts.decimal}</span>
						</span>
						{displayChangePct !== null && (
							<span className="text-xs font-medium">{formatSignedPct(displayChangePct)}</span>
						)}
						{liveQuotes.isActive && livePrice !== null && (
							<span className="rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 text-xs font-medium text-(--brand-accent-stamp-fg)">
								盘中
							</span>
						)}
					</div>
				)}

				<StatusBadge
					variant={instrument.is_active ? "healthy" : "warning"}
					label={
						!instrument.is_active
							? "停牌 / 非活跃"
							: liveQuotes.isActive && livePrice !== null
								? "正常上市 · 盘中"
								: "正常上市"
					}
					size="sm"
				/>
				{syncedPlan && !hidePlanProgressInB2 && (
					<span
						data-testid="instrument-meta-plan-progress"
						className="shrink-0 rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-2 py-0.5 font-data text-xs font-medium text-(--brand-accent-stamp-fg)"
					>
						{syncedPlan.signal_date.slice(5)} 计划 · {formatPlanProgressShort(syncedPlan.progress)}
					</span>
				)}

				<Popover>
					<PopoverTrigger
						data-testid="instrument-master-popover-trigger"
						className="h-6 shrink-0 rounded-(--radius-2) border border-(--color-border-subtle) px-2 text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg) hover:text-(--color-foreground)"
					>
						主档
					</PopoverTrigger>
					<PopoverContent align="start" className="w-60 space-y-1.5 text-xs">
						<div className="font-semibold text-(--color-foreground)">标的主档信息</div>
						<dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
							<dt className="text-(--color-foreground-tertiary)">资产类别</dt>
							<dd className="font-data text-(--color-foreground)">{instrument.asset_class}</dd>
							<dt className="text-(--color-foreground-tertiary)">交易所</dt>
							<dd className="font-data text-(--color-foreground)">{instrument.exchange}</dd>
							<dt className="text-(--color-foreground-tertiary)">上市日期</dt>
							<dd className="font-data text-(--color-foreground)">{instrument.list_date ?? "未报告"}</dd>
							<dt className="text-(--color-foreground-tertiary)">最小变动价位</dt>
							<dd className="font-data text-(--color-foreground)">{String(instrument.price_increment ?? "0.01")}</dd>
						</dl>
					</PopoverContent>
				</Popover>

				{/* Cross-border QDII NAV Lag & Premium Badge */}
				{hasQdiiLag && (
					<div
						data-testid="instrument-qdii-lag-badge"
						className="inline-flex shrink-0 items-center gap-1.5 rounded-(--radius-sm) border border-(--border-warning) bg-(--feedback-banner-warning-bg) px-2 py-0.5 text-xs"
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

				{/* Inline 30-Day Structured Risk-Minefield Pills */}
				{risk && (
					<div
						data-testid="instrument-risk-pills"
						className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap text-xs"
					>
						{shareFloatEvents.length > 0 && (
							<button
								type="button"
								data-testid="risk-pill-share-float"
								aria-expanded={expandedCategory === "share_float"}
								onClick={() => toggleCategory("share_float")}
								className="inline-flex items-center gap-1 rounded-(--radius-sm) border border-(--border-warning) bg-(--feedback-banner-warning-bg) px-1.5 py-0.5 text-xs text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
							>
								<span className="font-medium text-(--text-warning)">解禁 {shareFloatEvents.length}</span>
								<span className="font-data text-(--color-foreground-secondary)">{unlockSummary}</span>
							</button>
						)}

						{holderAndBuybackCount > 0 && (
							<button
								type="button"
								data-testid="risk-pill-holder-trade"
								aria-expanded={expandedCategory === "holder_trade"}
								onClick={() => toggleCategory("holder_trade")}
								className="inline-flex items-center gap-1 rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-1.5 py-0.5 text-xs text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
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
								className="inline-flex items-center gap-1 rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-1.5 py-0.5 text-xs text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
							>
								<span className="font-medium">业绩披露 {earningsEvents.length}</span>
								<span className="font-data text-(--color-foreground-tertiary)">公告 {earningsEvents[0]?.ann_date}</span>
							</button>
						)}

						{!hasAnyMinefield && risk.data_available && (
							<span
								data-testid="risk-pills-clear"
								title={`近 ${risk.window_days} 日无解禁 / 减持 / 业绩异常排雷事件`}
								className="text-xs text-(--color-foreground-tertiary)"
							>
								排雷 0
							</span>
						)}
					</div>
				)}

				{trailingActions && <div className="ml-auto flex shrink-0 items-center gap-2">{trailingActions}</div>}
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
									key={`${ev.announcement}-${ev.date}-${ev.holder}`}
									className="flex flex-wrap justify-between gap-2 py-1.5"
								>
									<span>
										<strong className="text-(--color-foreground)">{ev.holder}</strong> · {ev.shareType}
									</span>
									<span className="font-data text-(--color-foreground-secondary)">
										公告 {ev.announcement} · 解禁日 {ev.date} · {ev.shares} 股（
										{ev.ratio}）
									</span>
								</div>
							))}
						</div>
					)}

					{expandedCategory === "holder_trade" && (
						<div className="divide-y divide-(--color-border-subtle)">
							{holderTradeEvents.map((ev) => {
								const intervalText = formatHolderTradeInterval(ev);
								return (
									<div key={holderTradeEventKey(ev)} className="flex flex-wrap justify-between gap-2 py-1.5">
										<span className="inline-flex flex-wrap items-center gap-1.5">
											<strong className="text-(--color-foreground)">{ev.holder_name}</strong>
											<span className="rounded-(--radius-2) border border-(--color-border) bg-(--color-surface-1) px-1.5 py-0.5 text-xs font-medium text-(--color-foreground-secondary)">
												{formatHolderTradeStageLabel(ev)}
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
							{repurchaseDisclosures(repurchaseEvents).map((ev) => (
								<div key={ev.key} className="flex flex-wrap justify-between gap-2 py-1.5">
									<span>
										<strong className="text-(--color-foreground)">股份回购</strong>（{ev.stage}）
									</span>
									<span className="font-data text-(--color-foreground-secondary)">{ev.detail}</span>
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

			{/* Compact Single-Line Collapsible Adjustment Quarantine Banner (local-240 M03) */}
			{isQuarantined && (
				<div
					role="status"
					data-testid="instrument-quarantine-banner"
					className="border-t border-(--border-warning) bg-(--feedback-banner-warning-bg) px-3 py-1.5 text-xs"
				>
					<div className="flex flex-wrap items-center justify-between gap-2">
						<div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5">
							<span className="shrink-0 font-medium text-(--text-warning)">
								复权异常已隔离
								{openAnomalies.length > 0 ? `（${openAnomalies.length} 条）` : ""}
							</span>
							<span className="truncate text-(--color-foreground-secondary)" data-testid="quarantine-compact-summary">
								{groupedAnomalies.length > 0
									? groupedAnomalies
											.slice(0, 2)
											.map((g) => {
												const range =
													g.minDate && g.maxDate
														? g.minDate === g.maxDate
															? shortMd(g.minDate)
															: `${shortMd(g.minDate)}–${shortMd(g.maxDate)}`
														: "日期待核";
												return `[${g.ruleCode}] ${g.reason} · ${range} · ${g.count}条`;
											})
											.join("；") +
										(groupedAnomalies.length > 2 ? ` 等 ${groupedAnomalies.length} 组` : "") +
										" · 默认因子/回测已隔离，仍可核对原始价 K 线"
									: (risk?.quarantine_reasons ?? []).join("；") ||
										"默认因子与回测查询已自动隔离该标的，仍可核对原始价 K 线。"}
							</span>
						</div>
						<div className="flex shrink-0 items-center gap-2">
							{openAnomalies.length > 0 && (
								<button
									type="button"
									aria-expanded={anomalyDrawerOpen}
									data-testid="quarantine-anomaly-toggle"
									onClick={() => setAnomalyDrawerOpen((open) => !open)}
									className="rounded-(--radius-sm) border border-(--border-warning) bg-(--color-surface-1) px-2 py-0.5 font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
								>
									{anomalyDrawerOpen ? "收起异常明细 (Esc)" : `展开原文 (${openAnomalies.length})`}
								</button>
							)}
							<Link
								to="/system"
								className="shrink-0 rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-2 py-0.5 font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
							>
								查看系统隔离表 →
							</Link>
						</div>
					</div>

					{anomalyDrawerOpen && openAnomalies.length > 0 && (
						<div
							data-testid="quarantine-anomaly-drawer"
							className="mt-2 space-y-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5"
						>
							<div className="flex flex-wrap items-center justify-between gap-2">
								<input
									type="search"
									aria-label="检索异常原文"
									data-testid="quarantine-anomaly-search"
									placeholder="按日期、规则码或原因检索…"
									value={anomalySearch}
									onChange={(e) => setAnomalySearch(e.currentTarget.value)}
									className="h-7 min-w-56 flex-1 rounded-(--radius-2) border border-(--color-border-subtle) bg-(--surface-panel-base) px-2 font-data text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
								/>
								<span className="font-data text-(--color-foreground-tertiary)">
									显示 {filteredAnomalies.length} / {openAnomalies.length} 条
								</span>
							</div>
							<ul className="max-h-48 divide-y divide-(--border-subtle) overflow-y-auto font-data text-(--color-foreground-secondary)">
								{filteredAnomalies.map((a) => (
									<li key={a.anomaly_id} className="py-1">
										<span className="text-(--text-primary)">{a.trade_date ?? "—"}</span> [{a.rule_code}] {a.reason}
									</li>
								))}
							</ul>
						</div>
					)}
				</div>
			)}
		</div>
	);
}
