import { useQuery } from "@tanstack/react-query";
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import { DittoTable, type DittoTableColumn, ShareConservationScale } from "@/components/data";
import { HistoricalIndependentBanner } from "@/components/domain";
import { FilterDrawerTrigger, HairlineBand, HairlineBandCell, WorkspaceSplitLayout } from "@/components/layout";
import { SegmentedControl } from "@/components/ui/segmented-control";
import {
	batchSimulateSignals,
	formatPlanProgressShort,
	type SignalPlanDetailResponse,
	signalPlanKeys,
	useSignalPlansProgress,
} from "@/entities/account";
import { useQueryClockStore } from "@/features/shell";
import { shanghaiTodayIso } from "@/lib/format-market";
import {
	CONSOLIDATED_MANUAL_ACCOUNT_ID,
	fetchManualAccounts,
	isConsolidatedManualAccountId,
} from "../api/manual-accounts";
import { tradingKeys } from "../api/query-keys";
import {
	type FactorHealthLightResponse,
	fetchPortfolioRiskOverview,
	type PortfolioRiskScenarioRecomputeResponse,
	riskKeys,
	type ScenarioTradeDraftRequest,
} from "../api/risk";
import {
	ACCOUNT_STATE_COPY,
	buildRiskConstraintRows,
	EVALUATION_BADGE,
	fmtOpt,
	fmtRatePctOrDash,
	fmtRiskMoney,
	RISK_SCENARIO_OPTIONS,
	type RiskScenarioMode,
} from "../model/risk-view-model";
import { RiskExposureRuler } from "./risk-exposure-ruler";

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
	"h-7 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 font-data text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

const FACTOR_HEALTH_COLUMNS: readonly DittoTableColumn<FactorHealthLightResponse>[] = [
	{
		id: "factor",
		header: "活跃因子",
		sticky: true,
		alwaysVisible: true,
		render: (row) => (
			<div className="flex flex-col">
				<span className="font-data font-medium text-(--text-primary)">{row.factor_name}</span>
				<span className="text-xs text-(--text-tertiary)">{row.strategy_id}</span>
			</div>
		),
	},
	{
		id: "status",
		header: "健康状态",
		alwaysVisible: true,
		render: (row) => {
			const badge = EVALUATION_BADGE[row.evaluation_status] ?? EVALUATION_BADGE.insufficient_sample;
			return (
				<span
					data-testid={`factor-health-${row.strategy_id}-${row.factor_name}`}
					className={`inline-flex items-center gap-1 rounded-(--radius-2) border px-1.5 py-0.5 text-xs font-medium ${badge.cls}`}
				>
					<span aria-hidden="true">{badge.symbol}</span>
					{badge.label}
				</span>
			);
		},
	},
	{
		id: "ic60",
		header: "60d IC",
		numeric: true,
		render: (row) => fmtOpt(row.rolling_ic_60d),
	},
	{
		id: "samples",
		header: "有效样本",
		numeric: true,
		render: (row) => (
			<span className="font-tabular">
				{row.valid_days} / {row.target_window_days} 日
			</span>
		),
	},
];

export interface RiskPageProps {
	readonly initialPlanId?: string | undefined;
	readonly initialAccountId?: string | undefined;
	readonly initialDraftShares?: number | undefined;
	readonly initialDraftPrice?: number | undefined;
	readonly initialScenarioMode?: RiskScenarioMode | undefined;
	readonly onScenarioModeChange?: ((mode: RiskScenarioMode) => void) | undefined;
}

/**
 * V15 Portfolio Risk & Incremental Constraints Workbench (`/portfolio/risk`):
 * - Flat 62/38 `WorkspaceSplitLayout` with zero nested rounded cards
 * - Left 62%: 48px header, HairlineBand figures, 4-row constraint check table,
 *   same-origin comparison, 0–50% horizontal industry exposure ruler with 30% limit tick,
 *   bottom 3-cell stress strip, and on-demand scenario covariance VaR panel
 * - Right 38%: Top-3 correlated pairs, 120d pairwise correlation matrix, 10% ADV DTL,
 *   and active factor health lights with honest sample denominators.
 */
export function RiskPage({
	initialPlanId,
	initialAccountId,
	initialDraftShares,
	initialDraftPrice,
	initialScenarioMode = "single",
	onScenarioModeChange,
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
	const [scenarioMode, setScenarioModeState] = useState<RiskScenarioMode>(initialScenarioMode);
	const [advancedOpen, setAdvancedOpen] = useState<boolean>(Boolean(initialPlanId));
	const [recomputedScenario, setRecomputedScenario] = useState<PortfolioRiskScenarioRecomputeResponse | null>(null);

	useEffect(() => {
		setScenarioModeState(initialScenarioMode);
	}, [initialScenarioMode]);

	const handleScenarioModeChange = (next: RiskScenarioMode) => {
		setScenarioModeState(next);
		onScenarioModeChange?.(next);
	};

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
			...riskKeys.overview(asOfDate, effectiveAccountId, isConsolidatedManual),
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

	const noPositions = overview?.account_state === "missing_account" || overview?.account_state === "empty_positions";
	const constraintRows = useMemo(() => {
		if (!overview) return [];
		const scenCash =
			recomputedScenario?.scenario?.cash_weight ??
			(sameOriginQuery.data?.same_origin_comparison && totalEquityForCompare > 0
				? sameOriginQuery.data.same_origin_comparison.this_leg_scenario.ending_cash / totalEquityForCompare
				: null);
		const scenSector = sameOriginQuery.data?.same_origin_comparison?.this_leg_scenario.industry_weight_after ?? null;
		return buildRiskConstraintRows({
			overview,
			scenarioCashWeight: scenCash,
			scenarioIndustryWeight: scenSector,
		});
	}, [overview, recomputedScenario?.scenario?.cash_weight, sameOriginQuery.data, totalEquityForCompare]);

	const stressShocks = recomputedScenario?.scenario?.stress_shocks ?? recomputedScenario?.baseline?.stress_shocks ?? [];
	const mildShock = stressShocks.find((s) => s.tier_id === "mild");
	const moderateShock = stressShocks.find((s) => s.tier_id === "moderate");
	const extremeShock = stressShocks.find((s) => s.tier_id === "extreme");

	const leftPane = (
		<div className="flex min-h-full flex-col bg-(--surface-panel-base)">
			<HistoricalIndependentBanner isHistorical={isHistoricalReadOnly} asOfDate={clockAsOfDate} />

			{riskQuery.isLoading ? (
				<div className="p-6 text-center text-xs text-(--text-secondary)">正在计算实盘风险暴露与活跃因子滚动 IC…</div>
			) : riskQuery.isError || !overview ? (
				<div role="alert" className="p-(--density-panel-padding) text-xs text-(--risk-critical-fg)">
					风险总览加载失败：{String(riskQuery.error)}
				</div>
			) : (
				<>
					{/* Honest Account State Ribbon */}
					{(() => {
						const stateMeta = ACCOUNT_STATE_COPY[overview.account_state];
						return (
							<div
								data-testid="risk-account-state-banner"
								data-account-state={overview.account_state}
								className={`border-b px-4 py-2 text-xs ${stateMeta.tone}`}
							>
								<span className="font-semibold">{stateMeta.title}</span>
								<span className="ml-2">{stateMeta.detail}</span>
							</div>
						);
					})()}

					{/* Single Flat HairlineBand for Primary Account Figures */}
					<HairlineBand className="grid-cols-2 sm:grid-cols-3 lg:grid-cols-6">
						<HairlineBandCell label="总权益">
							<span className="font-tabular text-base font-semibold text-(--text-primary)">
								{overview.account_state === "missing_account"
									? "—"
									: `¥${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(overview.total_equity)}`}
							</span>
						</HairlineBandCell>
						<HairlineBandCell label="现金占比">
							<span className="font-tabular text-base font-semibold text-(--text-primary)">
								{overview.account_state === "missing_account" ? "—" : fmtRatePctOrDash(overview.cash_weight, 1)}
							</span>
						</HairlineBandCell>
						<HairlineBandCell label="持仓标的">
							<span className="font-tabular text-base font-semibold text-(--text-primary)">
								{overview.account_state === "missing_account" ? "—" : `${overview.position_count} 只`}
							</span>
						</HairlineBandCell>
						<HairlineBandCell label="Top-1 / Top-5">
							<span className="font-tabular text-sm font-semibold text-(--text-primary)">
								{noPositions
									? "—"
									: `${(overview.top1_weight * 100).toFixed(1)}% / ${(overview.top5_weight * 100).toFixed(1)}%`}
							</span>
						</HairlineBandCell>
						<HairlineBandCell label="HHI 集中度">
							<span className="font-tabular text-base font-semibold text-(--text-primary)">
								{noPositions ? "—" : overview.hhi.toFixed(3)}
							</span>
						</HairlineBandCell>
						<HairlineBandCell
							label={
								<span>
									历史最大回撤<span className="sr-only">（账户历史实绩最大回撤）</span>
								</span>
							}
							testId="risk-realized-drawdown"
						>
							<span className="font-tabular text-base font-semibold text-(--text-primary)">
								{fmtRatePctOrDash(overview.realized_account_max_drawdown_rate, 2)}
							</span>
							<span className="font-tabular text-xs text-(--text-tertiary)">
								观测 {overview.realized_account_observation_days} 日
							</span>
						</HairlineBandCell>
					</HairlineBand>

					{/* 4-Row Constraint Check Table (`● 当前 | ◇ 情景 | 约束 | 结论`) */}
					<section aria-label="组合硬约束核查表" className="border-b border-(--border-subtle) px-4 py-3 text-xs">
						<div className="mb-2 flex items-center justify-between gap-2">
							<h2 className="ditto-sec-title text-(--text-primary)">核心风险约束核查</h2>
							<span className="font-tabular text-(--text-tertiary)">● 当前 · ◇ 情景</span>
						</div>
						<table className="w-full border-collapse font-tabular">
							<thead>
								<tr className="border-b border-(--border-subtle) text-right text-(--text-tertiary)">
									<th className="py-1.5 pr-2 text-left font-normal">约束维度</th>
									<th className="px-2 py-1.5 font-normal">● 当前</th>
									<th className="px-2 py-1.5 font-normal">◇ 情景</th>
									<th className="px-2 py-1.5 font-normal">约束阈值</th>
									<th className="py-1.5 pl-2 font-normal">结论</th>
								</tr>
							</thead>
							<tbody className="divide-y divide-(--border-subtle)/60">
								{constraintRows.map((row) => (
									<tr key={row.id} className="text-right">
										<td className="py-1.5 pr-2 text-left font-sans font-medium text-(--text-primary)">{row.label}</td>
										<td className="px-2 py-1.5 text-(--text-primary)">{row.currentText}</td>
										<td className="px-2 py-1.5 text-(--text-secondary)">{row.scenarioText}</td>
										<td className="px-2 py-1.5 text-(--text-tertiary)">{row.limitText}</td>
										<td className="py-1.5 pl-2 font-sans">
											<span
												className={
													row.status === "breach"
														? "font-semibold text-(--status-danger-fg)"
														: row.status === "warn"
															? "font-medium text-(--status-warn-fg)"
															: row.status === "ok"
																? "text-(--status-ok-fg)"
																: "text-(--text-tertiary)"
												}
											>
												{row.verdictText}
											</span>
										</td>
									</tr>
								))}
							</tbody>
						</table>
					</section>

					{/* Honest 120d Simulated Tail Risk Summary (single clean line when 0 samples; hairline strip when ready) */}
					{(() => {
						const sim = overview.current_holdings_simulated_120d_risk;
						return (
							<section
								aria-label="现仓回推 120 日模拟尾险"
								data-testid="risk-simulated-120d"
								className="border-b border-(--border-subtle) px-4 py-3 text-xs"
							>
								<div className="flex flex-wrap items-baseline justify-between gap-2">
									<h2 className="ditto-sec-title text-(--text-primary)">
										现仓回推 {sim.window_days} 日模拟尾险（静态持仓历史估算）
									</h2>
									<span className="font-tabular text-(--text-tertiary)">
										样本 {sim.sample_days} / {sim.window_days} 日
									</span>
								</div>
								{sim.sample_days === 0 ? (
									<p className="mt-1.5 text-(--text-tertiary)">
										样本不足（0/{sim.window_days} 日），暂不展示 120 日模拟尾险与肥尾分位。
									</p>
								) : (
									<div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-2 border-t border-(--border-subtle)/60 pt-2 font-tabular sm:grid-cols-3 lg:grid-cols-6">
										<div>
											<div className="font-sans text-(--text-tertiary)">模拟最大回撤</div>
											<div className="font-semibold text-(--text-primary)">
												{fmtRatePctOrDash(sim.max_drawdown_rate, 2)}
											</div>
										</div>
										<div>
											<div className="font-sans text-(--text-tertiary)">年化波动率</div>
											<div className="font-semibold text-(--text-primary)">
												{fmtRatePctOrDash(sim.annualized_volatility_rate, 2)}
											</div>
										</div>
										<div>
											<div className="font-sans text-(--text-tertiary)">95% VaR / CVaR</div>
											<div data-testid="risk-fat-tail-cvar95" className="font-semibold text-(--text-primary)">
												{fmtRatePctOrDash(sim.var_95_daily_rate, 2)} / {fmtRatePctOrDash(sim.cvar_95_daily_rate, 2)}
											</div>
										</div>
										<div>
											<div className="font-sans text-(--text-tertiary)">99% VaR / CVaR</div>
											<div data-testid="risk-fat-tail-cvar99" className="font-semibold text-(--text-primary)">
												{fmtRatePctOrDash(sim.var_99_daily_rate, 2)} / {fmtRatePctOrDash(sim.cvar_99_daily_rate, 2)}
											</div>
										</div>
										<div>
											<div className="font-sans text-(--text-tertiary)">Cornish-Fisher VaR</div>
											<div data-testid="risk-fat-tail-cf-var" className="font-semibold text-(--text-primary)">
												{fmtRatePctOrDash(sim.cornish_fisher_var_95_rate, 2)}
											</div>
										</div>
										<div>
											<div className="font-sans text-(--text-tertiary)">偏度 / 超额峰度</div>
											<div data-testid="risk-fat-tail-moments" className="font-semibold text-(--text-primary)">
												{sim.return_skewness != null ? sim.return_skewness.toFixed(2) : "—"} /{" "}
												{sim.return_excess_kurtosis != null ? sim.return_excess_kurtosis.toFixed(2) : "—"}
											</div>
										</div>
									</div>
								)}

								{(overview.crowding_alerts?.length ?? 0) > 0 && (
									<div
										data-testid="risk-crowding-alerts"
										className="mt-2.5 space-y-1 border-t border-(--border-subtle)/60 pt-2"
									>
										{(overview.crowding_alerts ?? []).map((alert) => (
											<div
												key={`${alert.code}-${alert.title}`}
												className={
													alert.severity === "critical" ? "text-(--risk-critical-fg)" : "text-(--status-warn-fg)"
												}
											>
												<span className="font-semibold">{alert.title}：</span>
												<span>{alert.detail}</span>
											</div>
										))}
									</div>
								)}
							</section>
						);
					})()}

					{/* Same-Starting-Point Mutually Exclusive Execution Plan Comparison */}
					{focusedPlan && scenarioMode !== "current" && (
						<section
							aria-label="同一起点组合风险互斥对比"
							data-testid="risk-same-origin-section"
							className="space-y-2.5 border-b border-(--border-subtle) px-4 py-3 text-xs"
						>
							<div className="flex flex-wrap items-center justify-between gap-2">
								<div>
									<h2 className="ditto-sec-title text-(--text-primary)">
										同一起点执行计划对比 · 本笔 vs 整笔（含本笔）
									</h2>
									<p className="font-tabular text-(--text-tertiary)">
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
											className={`rounded-(--radius-2) border px-2 py-0.5 font-tabular text-xs ${
												plan.plan_id === focusedPlan.plan_id
													? "border-(--brand-accent) bg-(--interaction-selected-bg) font-medium text-(--text-primary)"
													: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary)"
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
									<div className="flex flex-wrap items-center justify-between gap-2 border-y border-(--border-subtle)/60 py-1.5">
										<div data-testid="risk-starting-cash-basis" className="font-tabular text-(--text-primary)">
											共同现金起点：¥{fmtRiskMoney(sameOriginQuery.data.same_origin_comparison.starting_cash)}{" "}
											<span className="ml-1 rounded-(--radius-2) bg-(--surface-canvas) px-1.5 py-0.5 font-sans text-(--text-secondary)">
												{sameOriginQuery.data.same_origin_comparison.cash_basis === "includes_booked"
													? "含已登记"
													: "登记前起点"}
											</span>
										</div>
										<div
											data-testid="risk-uncomputed-honesty-badges"
											className="flex flex-wrap items-center gap-2 text-(--text-secondary)"
										>
											<span>
												VaR：
												{recomputedScenario?.status === "computed" || sameOriginQuery.data.var_status !== "uncomputed"
													? "已重算"
													: "未重算"}
											</span>
											<span>
												压力测试：
												{recomputedScenario?.status === "computed" ||
												sameOriginQuery.data.stress_status !== "uncomputed"
													? "已重算"
													: "未重算"}
											</span>
										</div>
									</div>

									<div data-testid="risk-mutually-exclusive-compare" className="space-y-1.5">
										<p className="text-(--text-tertiary)">
											以下两情景共用同一起点，互斥不可相加（对比「仅做本笔」与「整笔做完」）：
										</p>
										<div className="grid divide-y divide-(--border-subtle) border-t border-(--border-subtle)/60 sm:grid-cols-2 sm:divide-x sm:divide-y-0">
											<div data-testid="risk-scenario-this-leg" className="space-y-1 py-2 pr-3 font-tabular">
												<div className="font-sans font-semibold text-(--text-primary)">
													{sameOriginQuery.data.same_origin_comparison.this_leg_scenario.label}
												</div>
												<div className="text-(--text-secondary)">
													现金变动：
													{sameOriginQuery.data.same_origin_comparison.this_leg_scenario.cash_delta >= 0 ? "+" : ""}¥
													{fmtRiskMoney(sameOriginQuery.data.same_origin_comparison.this_leg_scenario.cash_delta)} ·
													后余额 ¥
													{fmtRiskMoney(sameOriginQuery.data.same_origin_comparison.this_leg_scenario.ending_cash)}
												</div>
												<div className="text-(--text-tertiary)">
													行业拟占：
													{(
														sameOriginQuery.data.same_origin_comparison.this_leg_scenario.industry_weight_after * 100
													).toFixed(1)}
													%
												</div>
											</div>
											<div data-testid="risk-scenario-whole-plan" className="space-y-1 py-2 sm:pl-3 font-tabular">
												<div className="font-sans font-semibold text-(--text-primary)">
													{sameOriginQuery.data.same_origin_comparison.whole_plan_scenario.label}
												</div>
												<div className="text-(--text-secondary)">
													现金变动：
													{sameOriginQuery.data.same_origin_comparison.whole_plan_scenario.cash_delta >= 0 ? "+" : ""}¥
													{fmtRiskMoney(sameOriginQuery.data.same_origin_comparison.whole_plan_scenario.cash_delta)} ·
													后余额 ¥
													{fmtRiskMoney(sameOriginQuery.data.same_origin_comparison.whole_plan_scenario.ending_cash)}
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

					{/* V15 Horizontal Exposure Rulers (0%–50% with 30% limit tick & ADV liquidation days) */}
					<RiskExposureRuler
						title="申万一级行业暴露标尺"
						items={overview.industry_exposures}
						liquidityByIndustry={overview.liquidity_days_to_liquidate?.by_industry}
						holdingsLiquidity={overview.liquidity_days_to_liquidate?.holdings}
					/>
					{overview.market_cap_exposures.length > 0 && (
						<RiskExposureRuler
							title="市值分层暴露（亿元 RMB 口径）"
							items={overview.market_cap_exposures}
							limitPct={60}
							scaleMaxPct={100}
						/>
					)}

					{/* On-Demand Scenario Covariance VaR & 3-Tier Macro Stress Recompute */}
					{overview.account_state !== "missing_account" && (advancedOpen || focusedPlan) && (
						<div className="border-b border-(--border-subtle) p-(--density-panel-padding)">
							<Suspense
								fallback={
									<div className="p-(--density-panel-padding) text-center text-xs text-(--text-secondary)">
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
						</div>
					)}

					{/* Bottom 3-Cell Macro Stress HairlineBand */}
					<HairlineBand className="mt-auto grid-cols-1 sm:grid-cols-3">
						<HairlineBandCell label="压力 · 沪深300 −5%">
							<span className="font-tabular text-sm font-semibold text-(--text-primary)">
								{mildShock ? fmtRatePctOrDash(mildShock.estimated_return_rate, 2) : "未重算"}
							</span>
							<span className="font-tabular text-xs text-(--text-tertiary)">
								{mildShock
									? `约 ¥${Math.round(mildShock.estimated_pnl_cny).toLocaleString("en-US")}`
									: "点击高级试算重算"}
							</span>
						</HairlineBandCell>
						<HairlineBandCell label="压力 · 主仓行业 −10%">
							<span className="font-tabular text-sm font-semibold text-(--text-primary)">
								{moderateShock ? fmtRatePctOrDash(moderateShock.estimated_return_rate, 2) : "未重算"}
							</span>
							<span className="font-tabular text-xs text-(--text-tertiary)">
								{moderateShock
									? `约 ¥${Math.round(moderateShock.estimated_pnl_cny).toLocaleString("en-US")}`
									: "温和/中度冲击"}
							</span>
						</HairlineBandCell>
						<HairlineBandCell label="极端股灾 −20% / 尾部压力">
							<span className="font-tabular text-sm font-semibold text-(--text-primary)">
								{extremeShock ? fmtRatePctOrDash(extremeShock.estimated_return_rate, 2) : "未重算"}
							</span>
							<span className="font-tabular text-xs text-(--text-tertiary)">
								{extremeShock
									? `约 ¥${Math.round(extremeShock.estimated_pnl_cny).toLocaleString("en-US")}`
									: "协方差模型估算"}
							</span>
						</HairlineBandCell>
					</HairlineBand>
				</>
			)}
		</div>
	);

	const rightPane = overview ? (
		<div className="flex min-h-full flex-col divide-y divide-(--border-subtle) bg-(--surface-canvas)">
			{(overview.correlation_matrix_120d || overview.liquidity_days_to_liquidate) && (
				<Suspense
					fallback={
						<div className="p-(--density-panel-padding) text-center text-xs text-(--text-secondary)">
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

			<section aria-label="实盘激活因子滚动 IC 衰减健康灯" className="space-y-2 px-4 py-3.5">
				<h2 className="ditto-sec-title text-(--text-primary)">激活因子健康（滚动 Rank IC）</h2>
				<DittoTable
					tableId="risk-factor-health"
					caption="激活因子滚动 IC 健康灯"
					tableAriaLabel="激活因子滚动 IC 健康灯"
					rows={overview.factor_health}
					columns={FACTOR_HEALTH_COLUMNS}
					getRowKey={(r) => `${r.strategy_id}:${r.factor_name}`}
					showPresetBar={false}
					emptyMessage="当前暂无 Active 策略因子样本；激活策略后自动追踪滚动 Rank IC 衰减。"
				/>
			</section>
		</div>
	) : undefined;

	return (
		<div data-testid="portfolio-risk-v2-page" className="flex h-full min-h-0 flex-col bg-(--surface-panel-base)">
			<header
				data-info-level="l1"
				data-info-unit="portfolio-risk-header"
				className="flex min-h-[48px] shrink-0 flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) px-4 py-2"
			>
				<div className="flex flex-wrap items-baseline gap-2.5">
					<h1 className="text-xl font-semibold text-(--text-primary)">组合风险与增量约束</h1>
					{isConsolidatedManual && (
						<span
							data-testid="risk-consolidated-readonly-badge"
							className="rounded-(--radius-2) border border-(--chart-combo-manual)/50 bg-(--surface-canvas) px-1.5 py-0.5 text-xs font-medium text-(--chart-combo-manual)"
						>
							全部实盘合并 · 只读聚合 (ALL_MANUAL)
						</span>
					)}
					{isHistoricalReadOnly && (
						<span
							data-testid="risk-historical-readonly-badge"
							className="rounded-(--radius-2) border border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) px-1.5 py-0.5 text-xs font-medium text-(--risk-medium-fg)"
						>
							历史快照只读（≤ {clockAsOfDate}）
						</span>
					)}
				</div>

				<div className="flex flex-wrap items-center gap-2 text-xs">
					<label className="inline-flex items-center gap-1 text-(--text-tertiary)">
						<span>评估日</span>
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
						className={`h-7 rounded-(--radius-3) border px-2 text-xs font-medium transition-colors ${
							isConsolidatedManual
								? "border-(--chart-combo-manual) bg-(--interaction-selected-bg) text-(--text-primary)"
								: "border-(--border-subtle) bg-(--surface-panel-base) text-(--text-secondary) hover:text-(--text-primary)"
						}`}
					>
						全部实盘合并 (ALL_MANUAL)
					</button>
					<SegmentedControl<RiskScenarioMode>
						ariaLabel="情景视角"
						size="xs"
						value={scenarioMode}
						onValueChange={handleScenarioModeChange}
						options={RISK_SCENARIO_OPTIONS}
					/>
					<FilterDrawerTrigger
						label="高级尾险与情景试算"
						active={advancedOpen}
						onClick={() => setAdvancedOpen((v) => !v)}
						testId="risk-advanced-recompute-toggle"
					/>
				</div>
			</header>

			<div className="min-h-0 flex-1">
				<WorkspaceSplitLayout
					splitColumns="minmax(0, 62fr) minmax(0, 38fr)"
					left={leftPane}
					right={rightPane}
					leftHint="点击行业标尺展开持仓 · 切换情景查看增量约束"
					rightHint="120 日相关性热力图与 10% ADV 退清瓶颈"
				/>
			</div>
		</div>
	);
}
