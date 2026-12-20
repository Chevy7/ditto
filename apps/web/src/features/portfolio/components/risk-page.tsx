import { useQuery } from "@tanstack/react-query";
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import {
	batchSimulateSignals,
	formatPlanProgressShort,
	type SignalPlanDetailResponse,
	signalPlanKeys,
} from "@/api/signal-plans";
import { DittoTable, type DittoTableColumn, ShareConservationScale } from "@/components/data";
import { HistoricalIndependentBanner } from "@/components/domain";
import { useQueryClockStore } from "@/features/shell";
import { useSignalPlansProgress } from "@/hooks/use-signal-plans-progress";
import { shanghaiTodayIso } from "@/lib/format-market";
import {
	CONSOLIDATED_MANUAL_ACCOUNT_ID,
	fetchManualAccounts,
	isConsolidatedManualAccountId,
} from "../api/manual-accounts";
import { tradingKeys } from "../api/query-keys";
import {
	type ExposureBarItemResponse,
	type FactorHealthLightResponse,
	fetchPortfolioRiskOverview,
	type PortfolioRiskScenarioRecomputeResponse,
	riskV2Keys,
	type ScenarioTradeDraftRequest,
} from "../api/risk-v2";

const LazyRiskCorrelationLiquidityPanel = lazy(() =>
	import("./risk-correlation-liquidity-panel").then((module) => ({
		default: module.RiskCorrelationLiquidityPanel,
	})),
);

const LazyRiskScenarioRecomputePanel = lazy(() =>
	import("./risk-scenario-recompute-panel").then((module) => ({
		default: module.RiskScenarioRecomputePanel,
	})),
);

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 font-data text-xs text-(--color-foreground) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

const EVALUATION_BADGE: Readonly<
	Record<
		FactorHealthLightResponse["evaluation_status"],
		{ readonly label: string; readonly symbol: string; readonly cls: string }
	>
> = {
	healthy: {
		label: "健康 Healthy",
		symbol: "●",
		cls: "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)",
	},
	warning: {
		label: "衰减预警 Degrading",
		symbol: "▲",
		cls: "border-(--model-degrading-fg)/40 bg-(--model-degrading-bg) text-(--model-degrading-fg)",
	},
	decay: {
		label: "失效 Broken",
		symbol: "■",
		cls: "border-(--model-invalid-fg)/40 bg-(--model-invalid-bg) text-(--model-invalid-fg)",
	},
	insufficient_sample: {
		label: "样本不足 · 暂不评价长期状态",
		symbol: "○",
		cls: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)",
	},
};

const ACCOUNT_STATE_COPY: Readonly<
	Record<
		"missing_account" | "empty_positions" | "insufficient_history" | "ready",
		{ readonly title: string; readonly detail: string; readonly tone: string }
	>
> = {
	missing_account: {
		title: "账户不存在 · 风险指标不可计算",
		detail: "未检测到可用实盘账户，现金占比、集中度与全部尾险指标均不可计算，请先前往「三账户账本」创建实盘账户。",
		tone: "border-(--risk-medium-fg)/50 bg-(--risk-medium-bg) text-(--risk-medium-fg)",
	},
	empty_positions: {
		title: "真实空仓（0 只持仓）· 尾险不可计算",
		detail: "当前评估日账户持有 0 只标的，组合波动率、最大回撤与 95% 日 VaR 均不可计算，已诚实标为 —。",
		tone: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)",
	},
	insufficient_history: {
		title: "账户历史实绩样本不足 · 区分实绩与现仓回推估算",
		detail:
			"账户历史净值观测天数不足以稳定计算实绩最大回撤（已标为 —）；下方单列「现仓回推 120 日模拟尾险」仅供静态敞口参考。",
		tone: "border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) text-(--risk-medium-fg)",
	},
	ready: {
		title: "实盘持仓与历史实绩就绪",
		detail: "账户历史实绩最大回撤与现仓回推 120 日模拟尾险已分列展示。",
		tone: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)",
	},
};

function fmtRatePctOrDash(val: number | null | undefined, digits = 2): string {
	return val !== null && val !== undefined && Number.isFinite(val) ? `${(val * 100).toFixed(digits)}%` : "—";
}

function fmtOpt(val: number | null, digits = 3): string {
	return val !== null ? val.toFixed(digits) : "—";
}

function ExposureList({
	title,
	items,
}: {
	readonly title: string;
	readonly items: readonly ExposureBarItemResponse[];
}) {
	return (
		<section
			aria-label={title}
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 space-y-2"
		>
			<h2 className="text-sm font-semibold text-(--color-foreground)">{title}</h2>
			{items.length === 0 ? (
				<p className="py-4 text-xs text-(--color-foreground-secondary)">当前评估日暂无持仓暴露。</p>
			) : (
				<div className="space-y-2">
					{items.map((item) => {
						const pct = Math.max(0, Math.min(100, item.weight * 100));
						return (
							<div key={item.label} className="space-y-1 text-xs">
								<div className="flex items-center justify-between gap-2">
									<span className="truncate font-medium text-(--color-foreground)">
										{item.label}（{item.position_count} 只）
									</span>
									<span className="font-data tabular-nums text-(--color-foreground-secondary)">
										{(item.weight * 100).toFixed(1)}% · ¥
										{new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(item.market_value)}
									</span>
								</div>
								<svg
									viewBox="0 0 100 6"
									preserveAspectRatio="none"
									className="h-1.5 w-full rounded-xs"
									aria-hidden="true"
								>
									<rect x={0} y={0} width={100} height={6} fill="var(--risk-gauge-track)" />
									<rect x={0} y={0} width={pct} height={6} fill="var(--brand-accent)" />
								</svg>
							</div>
						);
					})}
				</div>
			)}
		</section>
	);
}

const FACTOR_HEALTH_COLUMNS: readonly DittoTableColumn<FactorHealthLightResponse>[] = [
	{
		id: "factor",
		header: "活跃策略 / Block 2 因子",
		sticky: true,
		alwaysVisible: true,
		render: (row) => (
			<div className="flex flex-col">
				<span className="font-data font-medium text-(--color-foreground)">{row.factor_name}</span>
				<span className="text-xs text-(--color-foreground-secondary)">{row.strategy_id}</span>
			</div>
		),
	},
	{
		id: "status",
		header: "IC 衰减健康灯",
		alwaysVisible: true,
		render: (row) => {
			const badge = EVALUATION_BADGE[row.evaluation_status] ?? EVALUATION_BADGE.insufficient_sample;
			return (
				<span
					data-testid={`factor-health-${row.strategy_id}-${row.factor_name}`}
					className={`inline-flex items-center gap-1 rounded-(--radius-sm) border px-2 py-0.5 text-xs font-medium ${badge.cls}`}
				>
					<span aria-hidden="true">{badge.symbol}</span>
					{badge.label}
				</span>
			);
		},
	},
	{
		id: "ic20",
		header: "20d Rank IC",
		numeric: true,
		render: (row) => fmtOpt(row.rolling_ic_20d),
	},
	{
		id: "ic60",
		header: "60d Rank IC",
		numeric: true,
		render: (row) => fmtOpt(row.rolling_ic_60d),
	},
	{
		id: "ic252",
		header: "252d Rank IC",
		numeric: true,
		render: (row) => fmtOpt(row.rolling_ic_252d),
	},
	{
		id: "icir60",
		header: "60d ICIR",
		numeric: true,
		render: (row) => fmtOpt(row.icir_60d, 2),
	},
	{
		id: "decay",
		header: "60d / 252d 衰减比",
		numeric: true,
		render: (row) =>
			row.decay_ratio_60d_vs_252d !== null ? `${(row.decay_ratio_60d_vs_252d * 100).toFixed(0)}%` : "—",
	},
	{
		id: "samples",
		header: "有效样本 / 目标窗口",
		numeric: true,
		render: (row) => (
			<span className="font-data tabular-nums">
				{row.valid_days} / {row.target_window_days} 日
				{row.evaluation_status === "insufficient_sample" ? " · 暂不评价" : ""}
			</span>
		),
	},
];

export interface RiskPageProps {
	readonly initialPlanId?: string | undefined;
	readonly initialAccountId?: string | undefined;
	readonly initialDraftShares?: number | undefined;
	readonly initialDraftPrice?: number | undefined;
}

function fmtMoney(val: number): string {
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(val);
}

/**
 * Live Portfolio Risk Center v2 (/portfolio/risk):
 * Real concentration, SW L1 & market-cap exposure, tail risk, active factor IC decay health lights,
 * and V15 same-starting-point mutually exclusive "本笔 vs 整笔（含本笔）" execution plan comparison.
 */
export function RiskPage({
	initialPlanId,
	initialAccountId,
	initialDraftShares,
	initialDraftPrice,
}: RiskPageProps = {}) {
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockLiveDate = useQueryClockStore((s) => s.liveDate);
	const isHistoricalReadOnly = clockMode === "historical";
	const [asOfDate, setAsOfDate] = useState(() =>
		clockMode === "historical" && clockAsOfDate ? clockAsOfDate : (clockLiveDate ?? shanghaiTodayIso()),
	);
	const [accountId, setAccountId] = useState(initialAccountId ?? "");
	const [selectedPlanId, setSelectedPlanId] = useState<string | null>(initialPlanId ?? null);
	const [recomputedScenario, setRecomputedScenario] = useState<PortfolioRiskScenarioRecomputeResponse | null>(null);

	const prevClockSigRef = useRef(`${clockMode}|${clockAsOfDate ?? ""}`);
	useEffect(() => {
		const nextSig = `${clockMode}|${clockAsOfDate ?? ""}`;
		if (nextSig === prevClockSigRef.current) return;
		prevClockSigRef.current = nextSig;
		setRecomputedScenario(null);
		if (clockMode === "historical" && clockAsOfDate) {
			setAsOfDate(clockAsOfDate);
		} else if (clockMode === "live" && clockLiveDate) {
			setAsOfDate(clockLiveDate);
		}
	}, [clockAsOfDate, clockLiveDate, clockMode]);

	const accountsQuery = useQuery({
		queryKey: tradingKeys.manualAccounts(),
		queryFn: () => fetchManualAccounts(),
	});
	const isConsolidatedManual = isConsolidatedManualAccountId(accountId);
	const effectiveAccountId = isConsolidatedManual
		? CONSOLIDATED_MANUAL_ACCOUNT_ID
		: accountId || accountsQuery.data?.[0]?.account_id || undefined;

	const riskQuery = useQuery({
		queryKey: [
			...riskV2Keys.overview(asOfDate, effectiveAccountId, isConsolidatedManual),
			clockMode,
			clockAsOfDate ?? "",
		] as const,
		queryFn: () =>
			fetchPortfolioRiskOverview({
				asOfDate,
				accountId: effectiveAccountId,
				consolidatedManual: isConsolidatedManual,
			}),
		enabled: Boolean(asOfDate),
	});

	const rawOverview = riskQuery.data;
	const overview =
		rawOverview && isHistoricalReadOnly && clockAsOfDate && rawOverview.as_of_date > clockAsOfDate
			? undefined
			: rawOverview;

	const { plans } = useSignalPlansProgress({
		accountId: isConsolidatedManual ? undefined : effectiveAccountId,
		enabled: !isConsolidatedManual,
	});
	const activePlans = useMemo(
		() => (isConsolidatedManual ? [] : plans.filter((p) => p.status !== "vetoed")),
		[isConsolidatedManual, plans],
	);
	const focusedPlan: SignalPlanDetailResponse | null = useMemo(() => {
		if (selectedPlanId) {
			const matched = activePlans.find((p) => p.plan_id === selectedPlanId);
			if (matched) return matched;
		}
		return activePlans[0] ?? null;
	}, [activePlans, selectedPlanId]);

	const defaultDraftTrade = useMemo<ScenarioTradeDraftRequest | null>(() => {
		if (!focusedPlan) return null;
		const planPrice = Number(focusedPlan.plan_price) || 10;
		const draftShares =
			focusedPlan.plan_id === initialPlanId && initialDraftShares != null && initialDraftShares > 0
				? initialDraftShares
				: focusedPlan.progress.confirmed_pending_shares > 0
					? focusedPlan.progress.confirmed_pending_shares
					: Math.max(100, Math.min(focusedPlan.progress.remaining_shares, focusedPlan.progress.planned_shares));
		const draftPrice =
			focusedPlan.plan_id === initialPlanId && initialDraftPrice != null && initialDraftPrice > 0
				? initialDraftPrice
				: focusedPlan.confirmed_pending
					? Number(focusedPlan.confirmed_pending.price)
					: planPrice;
		const amount = Number((draftShares * draftPrice).toFixed(2));
		return {
			instrument_id: focusedPlan.instrument_id,
			side: focusedPlan.side,
			amount_cny: amount > 0 ? amount : null,
		};
	}, [focusedPlan, initialDraftPrice, initialDraftShares, initialPlanId]);

	const scenarioContextKey = `${effectiveAccountId ?? ""}|${asOfDate}|${focusedPlan?.plan_id ?? ""}`;
	const prevScenarioContextRef = useRef(scenarioContextKey);
	useEffect(() => {
		if (prevScenarioContextRef.current === scenarioContextKey) return;
		prevScenarioContextRef.current = scenarioContextKey;
		setRecomputedScenario(null);
	}, [scenarioContextKey]);

	const startingCashForCompare = useMemo(() => {
		if (!overview || overview.account_state === "missing_account") return 80_885;
		return Number((overview.total_equity * (overview.cash_weight ?? 0)).toFixed(2));
	}, [overview]);

	const totalEquityForCompare = overview && overview.total_equity > 0 ? overview.total_equity : 250_000;
	const hasBookedLegs = (focusedPlan?.progress.booked_shares ?? 0) > 0;

	const sameOriginQuery = useQuery({
		queryKey: [
			...signalPlanKeys.all,
			"risk-same-origin",
			effectiveAccountId ?? "",
			asOfDate,
			focusedPlan?.plan_id ?? "",
			focusedPlan?.progress.booked_shares ?? 0,
			focusedPlan?.progress.confirmed_pending_shares ?? 0,
			initialDraftShares ?? 0,
			initialDraftPrice ?? 0,
			startingCashForCompare,
			totalEquityForCompare,
		] as const,
		queryFn: () => {
			if (!focusedPlan) return null;
			const planPrice = Number(focusedPlan.plan_price) || 10;
			const remainingShares = focusedPlan.progress.remaining_shares;
			const draftShares =
				focusedPlan.progress.confirmed_pending_shares > 0 || remainingShares <= 0
					? null
					: focusedPlan.plan_id === initialPlanId && initialDraftShares != null && initialDraftShares > 0
						? Math.min(initialDraftShares, remainingShares)
						: remainingShares;
			const draftPrice =
				draftShares === null
					? null
					: focusedPlan.plan_id === initialPlanId && initialDraftPrice != null && initialDraftPrice > 0
						? initialDraftPrice
						: planPrice;
			return batchSimulateSignals({
				account_id: effectiveAccountId ?? null,
				as_of_date: asOfDate,
				starting_cash: startingCashForCompare,
				total_equity: totalEquityForCompare,
				starting_cash_includes_booked: hasBookedLegs,
				focus_plan_id: focusedPlan.plan_id,
				focus_instrument_id: focusedPlan.instrument_id,
				items: [
					{
						plan_id: focusedPlan.plan_id,
						instrument_id: focusedPlan.instrument_id,
						ticker: `#${focusedPlan.instrument_id}`,
						name: `计划 ${focusedPlan.plan_id}`,
						side: focusedPlan.side,
						planned_shares: focusedPlan.progress.planned_shares,
						booked_shares: focusedPlan.progress.booked_shares,
						confirmed_pending_shares: focusedPlan.progress.confirmed_pending_shares,
						confirmed_pending_price: focusedPlan.confirmed_pending ? Number(focusedPlan.confirmed_pending.price) : null,
						remaining_unconfirmed_shares: focusedPlan.progress.remaining_shares,
						draft_leg_shares: draftShares,
						draft_leg_price: draftPrice,
						plan_price: planPrice,
						stop_price: focusedPlan.stop_price != null ? Number(focusedPlan.stop_price) : null,
					},
				],
			});
		},
		enabled: Boolean(focusedPlan && overview),
		retry: false,
	});

	return (
		<div data-testid="portfolio-risk-v2-page" className="grid gap-(--density-gutter) p-(--density-panel-padding)">
			<header
				data-info-level="l1"
				data-info-unit="portfolio-risk-header"
				className="flex flex-wrap items-center justify-between gap-3 border-b border-(--color-border-subtle) pb-3"
			>
				<div>
					<div className="flex flex-wrap items-center gap-2">
						<h1 className="text-lg font-semibold text-(--color-foreground)">实盘风险中心 · 集中度与因子衰减监测</h1>
						{isConsolidatedManual && (
							<span
								data-testid="risk-consolidated-readonly-badge"
								className="rounded-(--radius-sm) border border-(--chart-combo-manual)/50 bg-(--color-surface-strip) px-2 py-0.5 text-xs font-medium text-(--chart-combo-manual)"
							>
								全部实盘合并 · 只读聚合 (ALL_MANUAL)
							</span>
						)}
						{isHistoricalReadOnly && (
							<span
								data-testid="risk-historical-readonly-badge"
								className="rounded-(--radius-sm) border border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) px-2 py-0.5 text-xs font-medium text-(--risk-medium-fg)"
							>
								历史快照只读（≤ {clockAsOfDate}）
							</span>
						)}
					</div>
					<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
						真实持仓 Top-N / HHI 集中度、申万一级行业与市值暴露、滚动回撤与尾险，以及 Active 策略因子滚动 IC
						衰减健康灯。
					</p>
				</div>
				<div className="flex flex-wrap items-center gap-2 text-xs">
					<label className="flex items-center gap-1.5 text-(--color-foreground-secondary)">
						评估日
						<input
							aria-label="风险评估日"
							type="date"
							max={isHistoricalReadOnly && clockAsOfDate ? clockAsOfDate : undefined}
							value={asOfDate}
							onChange={(e) => {
								const raw = e.currentTarget.value;
								const clamped = isHistoricalReadOnly && clockAsOfDate && raw > clockAsOfDate ? clockAsOfDate : raw;
								setAsOfDate(clamped);
							}}
							className={INPUT_CLASS}
						/>
					</label>
					<select
						aria-label="评估账户"
						value={effectiveAccountId ?? ""}
						onChange={(e) => setAccountId(e.currentTarget.value)}
						className={INPUT_CLASS}
					>
						<option value="">默认账户</option>
						<option value={CONSOLIDATED_MANUAL_ACCOUNT_ID}>全部实盘合并 (ALL_MANUAL)</option>
						{(accountsQuery.data ?? []).map((acc) => (
							<option key={acc.account_id} value={acc.account_id}>
								Manual · {acc.account_name}
							</option>
						))}
					</select>
					<button
						type="button"
						data-testid="risk-all-manual-toggle"
						aria-pressed={isConsolidatedManual}
						onClick={() =>
							setAccountId((prev) =>
								isConsolidatedManualAccountId(prev)
									? (accountsQuery.data?.[0]?.account_id ?? "")
									: CONSOLIDATED_MANUAL_ACCOUNT_ID,
							)
						}
						className={`rounded-(--radius-sm) border px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
							isConsolidatedManual
								? "border-(--chart-combo-manual) bg-(--color-interaction-active-bg) text-(--color-foreground)"
								: "border-(--color-border-subtle) bg-(--color-surface-1) text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
						}`}
					>
						全部实盘合并 (ALL_MANUAL)
					</button>
				</div>
			</header>

			<HistoricalIndependentBanner isHistorical={isHistoricalReadOnly} asOfDate={clockAsOfDate} />

			{riskQuery.isLoading ? (
				<div className="rounded-(--radius-md) border border-(--color-border-subtle) p-6 text-center text-xs text-(--color-foreground-secondary)">
					正在计算实盘风险暴露与活跃因子滚动 IC…
				</div>
			) : riskQuery.isError || !overview ? (
				<div
					role="alert"
					className="rounded-(--radius-md) border border-(--risk-critical-fg) p-4 text-xs text-(--risk-critical-fg)"
				>
					风险总览加载失败：{String(riskQuery.error)}
				</div>
			) : (
				<>
					{/* Explicit Account State Honesty Banner */}
					{(() => {
						const stateMeta = ACCOUNT_STATE_COPY[overview.account_state];
						const noPositions =
							overview.account_state === "missing_account" || overview.account_state === "empty_positions";
						const sim = overview.current_holdings_simulated_120d_risk;
						return (
							<>
								<div
									data-testid="risk-account-state-banner"
									data-account-state={overview.account_state}
									className={`rounded-(--radius-md) border px-3 py-2 text-xs ${stateMeta.tone}`}
								>
									<span className="font-semibold">{stateMeta.title}</span>
									<span className="ml-2">{stateMeta.detail}</span>
								</div>

								{/* Concentration & Realized Account Risk Strip */}
								<section
									aria-label="集中度与账户实绩指标"
									className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 text-xs"
								>
									<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5">
										<div className="text-(--color-foreground-secondary)">总权益</div>
										<div className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--color-foreground)">
											{overview.account_state === "missing_account"
												? "—"
												: `¥${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(overview.total_equity)}`}
										</div>
									</div>
									<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5">
										<div className="text-(--color-foreground-secondary)">现金占比</div>
										<div className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--color-foreground)">
											{overview.account_state === "missing_account" ? "—" : fmtRatePctOrDash(overview.cash_weight, 1)}
										</div>
									</div>
									<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5">
										<div className="text-(--color-foreground-secondary)">持仓标的</div>
										<div className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--color-foreground)">
											{overview.account_state === "missing_account" ? "—" : `${overview.position_count} 只`}
										</div>
									</div>
									<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5">
										<div className="text-(--color-foreground-secondary)">Top-1 / Top-5</div>
										<div className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--color-foreground)">
											{noPositions
												? "—"
												: `${(overview.top1_weight * 100).toFixed(1)}% / ${(overview.top5_weight * 100).toFixed(1)}%`}
										</div>
									</div>
									<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2.5">
										<div className="text-(--color-foreground-secondary)">HHI 集中度</div>
										<div className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--color-foreground)">
											{noPositions ? "—" : overview.hhi.toFixed(3)}
										</div>
									</div>
									<div
										data-testid="risk-realized-drawdown"
										className="rounded-(--radius-sm) border border-(--chart-combo-manual)/40 bg-(--color-surface-1) p-2.5"
									>
										<div className="text-(--color-foreground-secondary)">账户历史实绩最大回撤</div>
										<div className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--color-foreground)">
											{fmtRatePctOrDash(overview.realized_account_max_drawdown_rate, 2)}
										</div>
										<div className="mt-0.5 font-data text-xs text-(--color-foreground-tertiary)">
											实绩净值观测 {overview.realized_account_observation_days} 日
										</div>
									</div>
								</section>

								{/* Current Holdings Simulated 120d Tail Risk (strictly separated from realized drawdown) */}
								<section
									aria-label="现仓回推 120 日模拟尾险"
									data-testid="risk-simulated-120d"
									className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs"
								>
									<div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
										<h2 className="text-sm font-semibold text-(--color-foreground)">
											现仓回推 {sim.window_days} 日模拟尾险（静态持仓历史估算 · 非账户实绩）
										</h2>
										<span className="font-data text-(--color-foreground-secondary)">
											模拟样本 {sim.sample_days} / {sim.window_days} 日
										</span>
									</div>
									<div className="mt-2.5 grid gap-2 sm:grid-cols-3 lg:grid-cols-6">
										<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
											<div className="text-(--color-foreground-secondary)">现仓模拟最大回撤</div>
											<div className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--color-foreground)">
												{fmtRatePctOrDash(sim.max_drawdown_rate, 2)}
											</div>
										</div>
										<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
											<div className="text-(--color-foreground-secondary)">现仓模拟年化波动率</div>
											<div className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--color-foreground)">
												{fmtRatePctOrDash(sim.annualized_volatility_rate, 2)}
											</div>
										</div>
										<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
											<div className="text-(--color-foreground-secondary)">95% 日 VaR / CVaR (ES)</div>
											<div
												data-testid="risk-fat-tail-cvar95"
												className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--color-foreground)"
											>
												{fmtRatePctOrDash(sim.var_95_daily_rate, 2)} / {fmtRatePctOrDash(sim.cvar_95_daily_rate, 2)}
											</div>
										</div>
										<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
											<div className="text-(--color-foreground-secondary)">99% 极端 VaR / CVaR</div>
											<div
												data-testid="risk-fat-tail-cvar99"
												className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--color-foreground)"
											>
												{fmtRatePctOrDash(sim.var_99_daily_rate, 2)} / {fmtRatePctOrDash(sim.cvar_99_daily_rate, 2)}
											</div>
										</div>
										<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
											<div className="text-(--color-foreground-secondary)">Cornish-Fisher 肥尾 VaR</div>
											<div
												data-testid="risk-fat-tail-cf-var"
												className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--color-foreground)"
											>
												{fmtRatePctOrDash(sim.cornish_fisher_var_95_rate, 2)}
											</div>
										</div>
										<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2.5">
											<div className="text-(--color-foreground-secondary)">收益偏度 / 超额峰度</div>
											<div
												data-testid="risk-fat-tail-moments"
												className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--color-foreground)"
											>
												{sim.return_skewness != null ? sim.return_skewness.toFixed(2) : "—"} /{" "}
												{sim.return_excess_kurtosis != null ? sim.return_excess_kurtosis.toFixed(2) : "—"}
											</div>
										</div>
									</div>

									{(overview.crowding_alerts?.length ?? 0) > 0 && (
										<div
											data-testid="risk-crowding-alerts"
											className="mt-3 space-y-1.5 border-t border-(--color-border-subtle) pt-2.5"
										>
											<div className="text-xs font-semibold text-(--color-foreground)">
												肥尾与因子拥挤度预警 ({overview.crowding_alerts?.length ?? 0})
											</div>
											<ul className="space-y-1">
												{(overview.crowding_alerts ?? []).map((alert) => (
													<li
														key={`${alert.code}-${alert.title}`}
														className={`rounded-(--radius-sm) border px-2.5 py-1.5 text-xs ${
															alert.severity === "critical"
																? "border-(--risk-critical-fg)/40 bg-(--risk-critical-bg) text-(--risk-critical-fg)"
																: "border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) text-(--risk-medium-fg)"
														}`}
													>
														<span className="font-semibold">{alert.title}：</span>
														<span>{alert.detail}</span>
													</li>
												))}
											</ul>
										</div>
									)}
								</section>
							</>
						);
					})()}

					{/* V15 Same-Starting-Point Mutually Exclusive Plan Comparison (US 10 & 7-View Sync) */}
					{focusedPlan && (
						<section
							aria-label="同一起点组合风险互斥对比"
							data-testid="risk-same-origin-section"
							className="rounded-(--radius-md) border border-(--border-default) bg-(--surface-panel-base) p-3 text-xs space-y-3"
						>
							<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2">
								<div className="space-y-0.5">
									<h2 className="text-sm font-semibold text-(--text-primary)">
										同一起点执行计划对比 · 本笔 vs 整笔（含本笔）
									</h2>
									<p className="font-data text-xs text-(--text-secondary)">
										同步执行进度：{formatPlanProgressShort(focusedPlan.progress)}
									</p>
								</div>
								<div className="flex flex-wrap items-center gap-1.5">
									{activePlans.map((plan) => (
										<button
											key={plan.plan_id}
											type="button"
											aria-pressed={plan.plan_id === focusedPlan.plan_id}
											onClick={() => setSelectedPlanId(plan.plan_id)}
											className={`rounded-(--radius-3) border px-2 py-0.5 font-data text-xs transition-colors ${
												plan.plan_id === focusedPlan.plan_id
													? "border-(--brand-accent) bg-(--interaction-selected-bg) font-medium text-(--text-primary)"
													: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary) hover:bg-(--surface-hover)"
											}`}
										>
											#{plan.instrument_id} · {formatPlanProgressShort(plan.progress)}
										</button>
									))}
								</div>
							</div>

							<ShareConservationScale
								plannedShares={focusedPlan.progress.planned_shares}
								bookedShares={focusedPlan.progress.booked_shares}
								confirmedPendingShares={focusedPlan.progress.confirmed_pending_shares}
							/>

							{sameOriginQuery.data?.same_origin_comparison && (
								<>
									<div className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-strip) px-2.5 py-1.5">
										<div
											data-testid="risk-starting-cash-basis"
											className="font-data tabular-nums text-(--text-primary)"
										>
											共同现金起点：¥{fmtMoney(sameOriginQuery.data.same_origin_comparison.starting_cash)}{" "}
											<span
												className={`ml-1 rounded-(--radius-2) border px-1.5 py-0.5 font-sans text-xs font-medium ${
													sameOriginQuery.data.same_origin_comparison.cash_basis === "includes_booked"
														? "border-(--brand-accent)/50 bg-(--brand-accent-subtle) text-(--brand-accent-stamp-fg)"
														: "border-(--border-subtle) bg-(--surface-panel-base) text-(--text-secondary)"
												}`}
											>
												{sameOriginQuery.data.same_origin_comparison.cash_basis === "includes_booked"
													? "含已登记"
													: "登记前起点"}
											</span>
										</div>
										<div data-testid="risk-uncomputed-honesty-badges" className="flex flex-wrap items-center gap-1.5">
											<span className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 py-0.5 text-(--text-secondary)">
												VaR：
												{recomputedScenario?.status === "computed" || sameOriginQuery.data.var_status !== "uncomputed"
													? "已重算"
													: "未重算"}
											</span>
											<span className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 py-0.5 text-(--text-secondary)">
												压力测试：
												{recomputedScenario?.status === "computed" ||
												sameOriginQuery.data.stress_status !== "uncomputed"
													? "已重算"
													: "未重算"}
											</span>
										</div>
									</div>

									<div data-testid="risk-mutually-exclusive-compare" className="space-y-2">
										<p className="text-xs text-(--text-secondary)">
											以下两情景共用同一起点，互斥不可相加（用于对比「仅做本笔」与「整笔做完」的现金及行业集中度影响）：
										</p>
										<div className="grid gap-2.5 sm:grid-cols-2">
											<div
												data-testid="risk-scenario-this-leg"
												className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5 space-y-1 font-data tabular-nums"
											>
												<div className="font-sans font-semibold text-(--text-primary)">
													{sameOriginQuery.data.same_origin_comparison.this_leg_scenario.label}
												</div>
												<div className="text-(--text-secondary)">
													现金变动：
													{sameOriginQuery.data.same_origin_comparison.this_leg_scenario.cash_delta >= 0 ? "+" : ""}¥
													{fmtMoney(sameOriginQuery.data.same_origin_comparison.this_leg_scenario.cash_delta)}
												</div>
												<div className="text-(--text-primary)">
													情景后现金：¥
													{fmtMoney(sameOriginQuery.data.same_origin_comparison.this_leg_scenario.ending_cash)}
												</div>
												<div className="text-(--text-tertiary)">
													行业拟占：
													{(
														sameOriginQuery.data.same_origin_comparison.this_leg_scenario.industry_weight_after * 100
													).toFixed(1)}
													%
												</div>
											</div>
											<div
												data-testid="risk-scenario-whole-plan"
												className="rounded-(--radius-3) border border-(--brand-accent)/40 bg-(--surface-canvas) p-2.5 space-y-1 font-data tabular-nums"
											>
												<div className="font-sans font-semibold text-(--text-primary)">
													{sameOriginQuery.data.same_origin_comparison.whole_plan_scenario.label}
												</div>
												<div className="text-(--text-secondary)">
													现金变动：
													{sameOriginQuery.data.same_origin_comparison.whole_plan_scenario.cash_delta >= 0 ? "+" : ""}¥
													{fmtMoney(sameOriginQuery.data.same_origin_comparison.whole_plan_scenario.cash_delta)}
												</div>
												<div className="text-(--text-primary)">
													情景后现金：¥
													{fmtMoney(sameOriginQuery.data.same_origin_comparison.whole_plan_scenario.ending_cash)}
												</div>
												<div className="text-(--text-tertiary)">
													行业拟占：
													{(
														sameOriginQuery.data.same_origin_comparison.whole_plan_scenario.industry_weight_after * 100
													).toFixed(1)}
													%
												</div>
											</div>
										</div>
									</div>
								</>
							)}
						</section>
					)}

					{/* Stage N4 On-Demand Scenario Covariance VaR & 3-Tier Macro Stress Recompute (lazy-loaded) */}
					{overview.account_state !== "missing_account" && (
						<Suspense
							fallback={
								<div className="rounded-(--radius-md) border border-(--color-border-subtle) p-4 text-center text-xs text-(--color-foreground-secondary)">
									正在加载情景协方差 VaR 重算模块…
								</div>
							}
						>
							<LazyRiskScenarioRecomputePanel
								accountId={effectiveAccountId}
								asOfDate={asOfDate}
								defaultDraftTrade={defaultDraftTrade}
								result={recomputedScenario}
								onResultChange={setRecomputedScenario}
							/>
						</Suspense>
					)}

					{/* SW L1 Industry & Market-Cap Exposures */}
					<div className="grid gap-3 lg:grid-cols-2">
						<ExposureList title="申万一级行业暴露" items={overview.industry_exposures} />
						<ExposureList title="市值分层暴露（亿元 RMB 口径）" items={overview.market_cap_exposures} />
					</div>

					{/* Stage N4 120d Holdings Correlation Matrix & 10% ADV_20 Days-to-Liquidate (lazy-loaded) */}
					{(overview.correlation_matrix_120d || overview.liquidity_days_to_liquidate) && (
						<Suspense
							fallback={
								<div className="rounded-(--radius-md) border border-(--color-border-subtle) p-4 text-center text-xs text-(--color-foreground-secondary)">
									正在加载 120 日持仓相关性矩阵与流动性退清天数…
								</div>
							}
						>
							<LazyRiskCorrelationLiquidityPanel
								correlationMatrix={overview.correlation_matrix_120d}
								liquidity={overview.liquidity_days_to_liquidate}
							/>
						</Suspense>
					)}

					{/* Active Factor Rolling IC Decay Health Lights */}
					<section aria-label="实盘激活因子滚动 IC 衰减健康灯" className="space-y-2">
						<h2 className="text-sm font-semibold text-(--color-foreground)">
							实盘激活策略因子滚动 IC 衰减健康灯（20d / 60d / 252d）
						</h2>
						<DittoTable
							tableId="risk-v2-factor-health"
							caption="激活因子滚动 IC 健康灯"
							tableAriaLabel="激活因子滚动 IC 健康灯"
							rows={overview.factor_health}
							columns={FACTOR_HEALTH_COLUMNS}
							getRowKey={(r) => `${r.strategy_id}:${r.factor_name}`}
							showPresetBar={false}
							emptyMessage="当前暂无 Active 策略因子样本；激活 5 积木策略后自动追踪滚动 Rank IC 衰减。"
						/>
					</section>
				</>
			)}
		</div>
	);
}
