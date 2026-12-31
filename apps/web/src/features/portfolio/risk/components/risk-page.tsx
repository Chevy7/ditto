import { useQuery } from "@tanstack/react-query";
import { Link, useRouter } from "@tanstack/react-router";
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import { readFailure } from "@/api/operation-result";
import { DittoTable, type DittoTableColumn, ShareConservationScale } from "@/components/data";
import { HistoricalIndependentBanner } from "@/components/domain";
import { FilterDrawerTrigger, HairlineBand, HairlineBandCell, WorkspaceSplitLayout } from "@/components/layout";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { SegmentedControl } from "@/components/ui/segmented-control";
import {
	type BatchSimulateResponse,
	formatPlanProgressShort,
	indexSignalPlans,
	type SignalPlanDetailResponse,
	signalPackageQuery,
	useSignalPlansProgress,
} from "@/entities/account";
import { type DecisionContextAnomaly, type QueryClockPhase, useQueryClockStore } from "@/entities/query-clock";
import { returnThroughHistory, useNavigationTrailStore } from "@/features/navigation";
import { describeApiError } from "@/lib/api-error-text";
import { ActionDiagnostic } from "@/lib/error-boundary";
import { shanghaiTodayIso } from "@/lib/format-market";
import { useManualTarget } from "../../accounts/hooks/use-manual-account-choice";
import { CONSOLIDATED_MANUAL_ACCOUNT_ID, isConsolidatedManualAccountId } from "../../api/manual-accounts";
import type {
	FactorHealthLightResponse,
	PortfolioRiskOverviewResponse,
	ScenarioTradeDraftRequest,
} from "../../api/risk";
import { signalComparison, signalReceiptFromHref } from "../../signals/model/signal-receipt";
import {
	buildRiskConstraintRows,
	EVALUATION_BADGE,
	fmtOpt,
	fmtRatePctOrDash,
	fmtRiskMoney,
	RISK_SCENARIO_OPTIONS,
	type RiskScenarioMode,
	riskEvidence,
	riskPlanQuantity,
	riskPlanTrade,
} from "../model/risk-view-model";
import { HistoricalRiskMismatch, riskQueries } from "../queries/risk-queries";
import { RiskExposureRuler } from "./risk-exposure-ruler";
import { RiskTailSection } from "./risk-tail-section";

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
					className={`inline-flex items-center gap-1 rounded-(--radius-2) border px-1.5 py-0.5 text-sm font-medium ${badge.cls}`}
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
	readonly initialSignalDate?: string | undefined;
	readonly initialAsOfDate?: string | undefined;
	readonly initialPhase?: QueryClockPhase | undefined;
	readonly initialGeneration?: number | undefined;
	readonly initialExecutionDate?: string | undefined;
	readonly initialBasisCloseDate?: string | undefined;
	readonly initialPlanVersion?: number | undefined;
	readonly initialDraftShares?: number | undefined;
	readonly initialDraftPrice?: number | undefined;
	readonly initialScenarioMode?: RiskScenarioMode | undefined;
	readonly contextAnomalies?: readonly DecisionContextAnomaly[] | undefined;
	readonly returnTo?: string | undefined;
	readonly onSelectPlan?:
		| ((
				plan: SignalPlanDetailResponse,
				clock: { asOf: string; phase: QueryClockPhase; generation: number | undefined; returnTo: string | undefined },
		  ) => void)
		| undefined;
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
export function RiskPage(props: RiskPageProps = {}) {
	const source = useMemo(() => signalReceiptFromHref(props.returnTo), [props.returnTo]);
	if (
		source === null ||
		(source?.historical &&
			(source.date !== props.initialAsOfDate ||
				source.phase !== props.initialPhase ||
				source.generation !== props.initialGeneration))
	) {
		return (
			<div role="alert" className="p-4 text-sm">
				来源信号回执无效或与风险估值时点、行情代际不符，已暂停试算。
				<a className="underline" href="/portfolio/signals">
					返回信号页重新选择
				</a>
			</div>
		);
	}
	return <RiskWorkspace {...props} historicalSource={source?.historical === true} />;
}

function RiskWorkspace({
	historicalSource,
	initialPlanId,
	initialAccountId,
	initialSignalDate,
	initialAsOfDate,
	initialPhase,
	initialGeneration,
	initialExecutionDate,
	initialBasisCloseDate,
	initialPlanVersion,
	initialDraftShares,
	initialDraftPrice,
	initialScenarioMode = "single",
	contextAnomalies = [],
	returnTo,
	onScenarioModeChange,
	onSelectPlan,
}: RiskPageProps & { readonly historicalSource: boolean }) {
	const shellMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockLiveDate = useQueryClockStore((s) => s.liveDate);

	const clockPhase = useQueryClockStore((s) => s.phase);
	const livePhase = useQueryClockStore((s) => s.livePhase);
	const valuationDate = initialAsOfDate ?? initialSignalDate;
	const lockedBasisDate = initialBasisCloseDate;
	const latestLiveDate = clockLiveDate ?? shanghaiTodayIso();
	const [isRevaluedLatest, setIsRevaluedLatest] = useState(false);
	const pinnedReceipt = historicalSource && !isRevaluedLatest;
	const clockMode = pinnedReceipt ? "historical" : shellMode;
	const isHistoricalReadOnly = clockMode === "historical";
	const snapshotDate = pinnedReceipt && shellMode === "live" ? (valuationDate ?? null) : clockAsOfDate;

	const [asOfDate, setAsOfDate] = useState(
		() => valuationDate ?? (clockMode === "historical" && clockAsOfDate ? clockAsOfDate : latestLiveDate),
	);
	const [followSnapshot, setFollowSnapshot] = useState(false);
	const phase = isRevaluedLatest ? livePhase : followSnapshot ? clockPhase : (initialPhase ?? clockPhase);
	const generation = isRevaluedLatest ? undefined : initialGeneration;
	const isBasisOlderThanLive = Boolean(
		valuationDate &&
			shellMode === "live" &&
			(valuationDate < latestLiveDate ||
				(valuationDate === latestLiveDate && initialPhase === "PRE_OPEN" && livePhase === "POST_CLOSE")),
	);
	const canRevalueLatest = historicalSource
		? !!clockLiveDate &&
			shellMode === "live" &&
			(isBasisOlderThanLive || (valuationDate === clockLiveDate && initialPhase === livePhase))
		: isBasisOlderThanLive;
	const beyondSnapshot =
		shellMode === "historical" &&
		clockAsOfDate != null &&
		(asOfDate > clockAsOfDate || (asOfDate === clockAsOfDate && phase === "POST_CLOSE" && clockPhase === "PRE_OPEN"));
	const isRiskContextReadOnly = isHistoricalReadOnly || isBasisOlderThanLive || isRevaluedLatest;
	const [isConsolidatedManual, setConsolidated] = useState(isConsolidatedManualAccountId(initialAccountId));
	const [selectedPlanId, setSelectedPlanId] = useState<string | null>(initialPlanId ?? null);
	const [acceptedPlanVersion, setAcceptedPlanVersion] = useState<number | null>(null);
	const [scenarioMode, setScenarioModeState] = useState<RiskScenarioMode>(initialScenarioMode);
	const [advancedOpen, setAdvancedOpen] = useState<boolean>(false);

	useEffect(() => {
		setScenarioModeState(initialScenarioMode);
	}, [initialScenarioMode]);

	const handleScenarioModeChange = (next: RiskScenarioMode) => {
		setScenarioModeState(next);
		onScenarioModeChange?.(next);
	};

	const effectiveClockDate = shellMode === "historical" ? (clockAsOfDate ?? "") : (clockLiveDate ?? "");
	const prevClockSigRef = useRef(`${shellMode}|${effectiveClockDate}|${clockPhase}`);
	useEffect(() => {
		const prevSig = prevClockSigRef.current;
		const nextSig = `${shellMode}|${effectiveClockDate}|${clockPhase}`;
		if (nextSig === prevSig) return;
		prevClockSigRef.current = nextSig;
		// Initial liveDate hydration (live| -> live|D) or locked historical basis date must not clobber explicit URL dates.
		if (prevSig.startsWith("live||") && shellMode === "live" && valuationDate) return;
		if (valuationDate) {
			setFollowSnapshot(!historicalSource && shellMode === "historical" && clockAsOfDate === valuationDate);
			if (shellMode === "historical") {
				setIsRevaluedLatest(false);
				setAsOfDate(valuationDate);
			}
			return;
		}
		if (effectiveClockDate) {
			setIsRevaluedLatest(false);
			setAsOfDate(effectiveClockDate);
		}
	}, [shellMode, effectiveClockDate, valuationDate, clockPhase, historicalSource, clockAsOfDate]);

	const accountsQuery = useQuery(riskQueries.manualAccounts());
	const originalOwnerMissing =
		(initialPlanId && !initialAccountId) || contextAnomalies.some((a) => a.field === "account_id");
	const account = useManualTarget(
		originalOwnerMissing ? null : isConsolidatedManualAccountId(initialAccountId) ? undefined : initialAccountId,
		accountsQuery.data,
	);
	const effectiveAccountId = isConsolidatedManual ? CONSOLIDATED_MANUAL_ACCOUNT_ID : account.selected?.account_id;
	const readyAccount = isConsolidatedManual || (accountsQuery.isSuccess && !account.issue);

	const [original, setOriginal] = useState<{
		overview: PortfolioRiskOverviewResponse;
		plan: SignalPlanDetailResponse;
		comparison: BatchSimulateResponse;
	} | null>(null);
	const restored =
		!isHistoricalReadOnly &&
		!isRevaluedLatest &&
		!beyondSnapshot &&
		original &&
		original.plan.plan_id === selectedPlanId &&
		original.plan.account_id === effectiveAccountId &&
		original.overview.as_of_date === asOfDate &&
		original.overview.phase === phase
			? original
			: null;
	const riskQuery = useQuery(
		riskQueries.overview({
			asOfDate,
			phase,
			generation,
			enabled: readyAccount && !beyondSnapshot && !restored,
			accountId: effectiveAccountId,
			consolidatedManual: isConsolidatedManual,
			clockMode,
			clockAsOfDate: snapshotDate,
		}),
	);

	// A disabled query may still hold a cached post-close response for this date.
	const overview =
		readyAccount && !beyondSnapshot
			? (restored?.overview ?? (riskQuery.isSuccess ? riskQuery.data : undefined))
			: undefined;

	const { plans, query: plansQuery } = useSignalPlansProgress({
		accountId: isConsolidatedManual ? undefined : effectiveAccountId,
		enabled: Boolean(
			!restored &&
				overview &&
				overview.account_state !== "missing_account" &&
				effectiveAccountId &&
				!isConsolidatedManual &&
				!beyondSnapshot,
		),
		isReopening: isHistoricalReadOnly,
		valuation: { asOfDate, phase, historical: isHistoricalReadOnly, ledgerHash: overview?.ledger_hash },
	});
	const plansReady = Boolean(
		restored ||
			(overview && plansQuery.isSuccess && plansQuery.fetchStatus === "idle" && riskQuery.fetchStatus === "idle"),
	);
	const selectPlan = (plan: SignalPlanDetailResponse, nextReturnTo?: string) => {
		if (onSelectPlan)
			onSelectPlan(plan, {
				asOf: asOfDate,
				phase,
				generation: overview?.lake_generation_id,
				returnTo: nextReturnTo ?? (historicalSource && isRevaluedLatest ? undefined : returnTo),
			});
		else setSelectedPlanId(plan.plan_id);
	};
	const activePlans = useMemo(
		() => (!plansReady || isConsolidatedManual ? [] : plans.filter((p) => p.status !== "vetoed")),
		[isConsolidatedManual, plans, plansReady],
	);
	const pendingPlans = activePlans.filter(
		(p) => p.progress.actionable_remaining_shares > 0 || p.progress.confirmed_pending_shares > 0,
	);
	const focusedPlan: SignalPlanDetailResponse | null = useMemo(() => {
		if (restored) return restored.plan;
		if (selectedPlanId) {
			// C1.1/R02/R09: Never fall back to activePlans[0] when explicit plan_id is missing/mismatched.
			return activePlans.find((p) => p.plan_id === selectedPlanId) ?? null;
		}
		return null;
	}, [activePlans, selectedPlanId, restored]);
	const missingExplicitPlan = Boolean(selectedPlanId && !focusedPlan && plansReady);
	const planConflict =
		focusedPlan &&
		(focusedPlan.account_id !== effectiveAccountId ||
			(focusedPlan.plan_id === initialPlanId &&
				((initialSignalDate && focusedPlan.signal_date !== initialSignalDate) ||
					(initialBasisCloseDate && focusedPlan.basis_close_date !== initialBasisCloseDate) ||
					(initialExecutionDate && focusedPlan.earliest_executable_date !== initialExecutionDate))));
	const basisDate = focusedPlan?.basis_close_date ?? lockedBasisDate;
	const stalePlanVersion = Boolean(
		focusedPlan &&
			focusedPlan.plan_id === initialPlanId &&
			initialPlanVersion != null &&
			acceptedPlanVersion !== focusedPlan.plan_version &&
			focusedPlan.plan_version !== initialPlanVersion,
	);

	const router = useRouter({ warn: false });
	const sourcePlan =
		focusedPlan && !planConflict && !stalePlanVersion && !beyondSnapshot && !riskQuery.isError
			? focusedPlan
			: undefined;
	const sourceSignals = useQuery(
		signalPackageQuery({
			signalDate: sourcePlan?.signal_date ?? "",
			manualAccountId: sourcePlan?.account_id,
			clockMode,
			clockAsOfDate: asOfDate,
			phase,
		}),
	);
	const sourcePlanNames = useMemo(
		() =>
			sourcePlan &&
			sourceSignals.isSuccess &&
			!sourceSignals.isFetching &&
			sourceSignals.data.lake_generation_id === overview?.lake_generation_id
				? indexSignalPlans(sourceSignals.data.signals, restored ? [sourcePlan] : activePlans).byPlan
				: undefined,
		[
			sourcePlan,
			sourceSignals.data,
			sourceSignals.isSuccess,
			sourceSignals.isFetching,
			overview?.lake_generation_id,
			activePlans,
			restored,
		],
	);
	const verifiedSignal = sourcePlan ? sourcePlanNames?.get(sourcePlan.plan_id) : undefined;
	const comparisonPlan =
		verifiedSignal && sourcePlan ? { ...sourcePlan, signal_id: verifiedSignal.signal_id } : focusedPlan;
	const compareSearch =
		plansReady &&
		!planConflict &&
		!stalePlanVersion &&
		!contextAnomalies.length &&
		!isRevaluedLatest &&
		!beyondSnapshot &&
		!riskQuery.isError
			? signalComparison(returnTo, comparisonPlan, overview)
			: null;
	const useLinkDraft = focusedPlan?.plan_id === initialPlanId && acceptedPlanVersion === null;
	const trade =
		scenarioMode === "single" && focusedPlan && !planConflict && !stalePlanVersion && !contextAnomalies.length
			? riskPlanTrade(
					focusedPlan,
					useLinkDraft ? initialDraftShares : undefined,
					useLinkDraft ? initialDraftPrice : undefined,
				)
			: null;
	const defaultDraftTrade: ScenarioTradeDraftRequest | null =
		trade && focusedPlan && trade.shares > 0 && trade.price > 0
			? {
					instrument_id: focusedPlan.instrument_id,
					side: focusedPlan.side,
					amount_cny: Number((trade.shares * trade.price).toFixed(2)),
				}
			: null;

	const scenarioContextKey = `${clockMode}|${effectiveAccountId ?? ""}|${asOfDate}|${phase}|${overview?.lake_generation_id}|${focusedPlan?.plan_id ?? ""}|${focusedPlan?.plan_version}|${overview?.ledger_hash}|${scenarioMode}|${trade?.shares}|${trade?.price}`;

	const startingCashForCompare = useMemo(() => {
		if (!overview || overview.account_state === "missing_account") return 0;
		if (overview.available_cash_cny != null && Number.isFinite(overview.available_cash_cny)) {
			return Number(overview.available_cash_cny);
		}
		return 0;
	}, [overview]);

	const totalEquityForCompare =
		overview && overview.account_state !== "missing_account" && overview.total_equity != null
			? overview.total_equity
			: 0;
	const hasBookedLegs = (focusedPlan?.progress.booked_shares ?? 0) > 0;

	const sameOriginQuery = useQuery(
		riskQueries.sameOriginComparison({
			clockMode,
			effectiveAccountId,
			asOfDate,
			phase,
			generation: overview?.lake_generation_id,
			ledgerHash: overview?.ledger_hash,
			focusedPlan,
			trade,
			startingCashForCompare,
			totalEquityForCompare,
			hasBookedLegs,
			enabled: Boolean(
				scenarioMode === "single" &&
					!restored &&
					focusedPlan &&
					overview &&
					overview.account_state !== "missing_account" &&
					!stalePlanVersion &&
					!beyondSnapshot &&
					!planConflict &&
					contextAnomalies.length === 0,
			),
		}),
	);

	const showPlan =
		!!focusedPlan &&
		!stalePlanVersion &&
		!planConflict &&
		!contextAnomalies.length &&
		scenarioMode === "single" &&
		!beyondSnapshot;
	const sameOrigin = showPlan
		? (restored?.comparison ??
			(plansReady && sameOriginQuery.fetchStatus === "idle" && sameOriginQuery.isSuccess
				? sameOriginQuery.data
				: undefined))
		: undefined;
	const selectedRisk = sameOrigin?.single_position_risks?.find((r) => r.instrument_id === focusedPlan?.instrument_id);
	const selectedSector = selectedRisk?.industry;
	const sectorEvidence =
		overview?.is_valuation_complete !== false &&
		sameOrigin?.is_valuation_complete &&
		selectedSector &&
		selectedSector !== "Unclassified" &&
		selectedSector !== "未分类"
			? sameOrigin?.industry_exposures.find((s) => s.industry === selectedSector)
			: undefined;
	const noPositions = overview?.account_state === "missing_account" || overview?.account_state === "empty_positions";
	const constraintRows = useMemo(() => {
		if (!overview) return [];
		const scenCash =
			overview?.is_valuation_complete !== false &&
			sameOrigin?.is_valuation_complete &&
			sameOrigin.same_origin_comparison &&
			totalEquityForCompare > 0
				? sameOrigin.same_origin_comparison.this_leg_scenario.ending_cash / totalEquityForCompare
				: null;
		const scenSector = sectorEvidence
			? (sameOrigin?.same_origin_comparison?.this_leg_scenario.industry_weight_after ?? null)
			: null;
		return buildRiskConstraintRows({
			overview,
			scenarioCashWeight: scenCash,
			scenarioIndustryWeight: scenSector,
			focusSector: showPlan ? (sectorEvidence ?? null) : undefined,
		});
	}, [overview, sameOrigin, totalEquityForCompare, sectorEvidence, showPlan]);

	const overviewFacts = overview ? (
		<>
			{/* Balance and inception history */}
			{/* Honest Account State Ribbon */}
			{(() => {
				const stateMeta = riskEvidence(overview);
				return (
					<div
						data-testid="risk-account-state-banner"
						data-account-state={overview.account_state}
						className={`flex flex-wrap items-center justify-between gap-2 border-b px-4 py-2 text-xs ${stateMeta.tone}`}
					>
						<div>
							<span className="font-semibold">{stateMeta.title}</span>
							<span className="ml-2">{stateMeta.detail}</span>
						</div>
						{overview.account_state === "missing_account" && (
							<div className="flex flex-wrap items-center gap-2">
								{router ? (
									<Link
										to="/portfolio/accounts"
										search={{ tab: "manual", onboarding: "1" as const }}
										data-testid="risk-missing-account-create-cta"
										className="rounded border border-(--border-default) bg-(--action-primary-bg) px-2.5 py-0.5 font-medium text-(--action-primary-fg) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
									>
										创建或选择手工账户
									</Link>
								) : (
									<a
										href="/portfolio/accounts?tab=manual&onboarding=1"
										data-testid="risk-missing-account-create-cta"
										className="rounded border border-(--border-default) bg-(--action-primary-bg) px-2.5 py-0.5 font-medium text-(--action-primary-fg) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
									>
										创建或选择手工账户
									</a>
								)}
								{router ? (
									<>
										<Link to="/markets" className="text-(--text-link) underline underline-offset-2">
											市场全景
										</Link>
										<Link to="/markets/screener" className="text-(--text-link) underline underline-offset-2">
											选股器
										</Link>
										<Link to="/research/factors" className="text-(--text-link) underline underline-offset-2">
											因子研究
										</Link>
									</>
								) : (
									<>
										<a href="/markets" className="text-(--text-link) underline underline-offset-2">
											市场全景
										</a>
										<a href="/markets/screener" className="text-(--text-link) underline underline-offset-2">
											选股器
										</a>
										<a href="/research/factors" className="text-(--text-link) underline underline-offset-2">
											因子研究
										</a>
									</>
								)}
							</div>
						)}
					</div>
				);
			})()}
			{/* Single Flat HairlineBand for Primary Account Figures */}
			<HairlineBand className="grid-cols-2 sm:grid-cols-3 lg:grid-cols-6">
				<HairlineBandCell label={overview.is_valuation_complete === false ? "可用现金（已核）" : "总权益"}>
					<span className="font-tabular text-base font-semibold text-(--text-primary)">
						{overview.account_state === "missing_account"
							? "—"
							: overview.is_valuation_complete === false
								? overview.available_cash_cny != null
									? `¥${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 }).format(overview.available_cash_cny)}`
									: "待核"
								: overview.total_equity != null
									? `¥${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(overview.total_equity)}`
									: "待核"}
					</span>
				</HairlineBandCell>
				<HairlineBandCell label="现金占比">
					<span className="font-tabular text-base font-semibold text-(--text-primary)">
						{overview.account_state === "missing_account" || overview.is_valuation_complete === false
							? "待核"
							: fmtRatePctOrDash(overview.cash_weight, 1)}
					</span>
				</HairlineBandCell>
				<HairlineBandCell label="持仓标的">
					<span className="font-tabular text-base font-semibold text-(--text-primary)">
						{overview.account_state === "missing_account" ? "—" : `${overview.position_count} 只`}
					</span>
				</HairlineBandCell>
				<HairlineBandCell label="Top-1 / Top-5">
					<span className="font-tabular text-sm font-semibold text-(--text-primary)">
						{noPositions || overview.top1_weight == null || overview.top5_weight == null
							? overview.is_valuation_complete === false
								? "待核"
								: "—"
							: `${(overview.top1_weight * 100).toFixed(1)}% / ${(overview.top5_weight * 100).toFixed(1)}%`}
					</span>
				</HairlineBandCell>
				<HairlineBandCell label="HHI 集中度">
					<span className="font-tabular text-base font-semibold text-(--text-primary)">
						{noPositions || overview.hhi == null
							? overview.is_valuation_complete === false
								? "待核"
								: "—"
							: overview.hhi.toFixed(3)}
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
						{fmtRatePctOrDash(riskEvidence(overview).drawdown, 2)}
					</span>
					<span className="font-tabular text-sm text-(--text-tertiary)">
						观测 {overview.realized_account_observation_days} / {overview.realized_drawdown_min_days ?? 20} 日
					</span>
				</HairlineBandCell>
			</HairlineBand>
		</>
	) : null;
	const exposureRulers = overview ? (
		<>
			{/* V15 Horizontal Exposure Rulers (0%–50% with 30% limit tick & ADV liquidation days) */}
			<RiskExposureRuler
				title="申万一级行业暴露标尺"
				items={overview.industry_exposures}
				unclassifiedCount={overview.unclassified_industry_count}
				unclassifiedWeight={overview.unclassified_industry_weight}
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
		</>
	) : null;

	const factorHealth = overview ? (
		<section aria-label="实盘激活因子滚动 IC 衰减健康灯" className="space-y-1.5 px-4 py-2.5">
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
	) : null;
	const leftPane = (
		<div className="flex min-h-full flex-col bg-(--surface-panel-base)">
			<HistoricalIndependentBanner isHistorical={isHistoricalReadOnly} asOfDate={snapshotDate} />
			{contextAnomalies.length > 0 && (
				<div
					role="alert"
					data-testid="risk-context-anomaly-banner"
					className="border-b border-(--status-danger-fg)/40 bg-(--status-danger-bg) px-4 py-2 text-xs text-(--status-danger-fg)"
				>
					<span className="font-semibold">来源上下文异常：</span>
					{contextAnomalies.map((a) => a.message).join("；")}
					{returnTo && (
						<a
							href={returnTo}
							onClick={(event) => {
								if (
									!event.metaKey &&
									!event.ctrlKey &&
									!event.shiftKey &&
									!event.altKey &&
									returnThroughHistory("/portfolio/signals")
								)
									event.preventDefault();
							}}
							className="ml-2 underline underline-offset-2"
						>
							返回来源页
						</a>
					)}
				</div>
			)}
			{valuationDate && (
				<div
					data-testid="risk-basis-revaluation-banner"
					className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) bg-(--surface-strip) px-4 py-2 text-xs text-(--text-secondary)"
				>
					<span>
						{restored && "原回执 · 只读 · "}
						{basisDate && `依据 ${basisDate} 收盘 · `}
						{(focusedPlan?.signal_date ?? initialSignalDate) &&
							`信号 ${focusedPlan?.signal_date ?? initialSignalDate} · `}
						{(focusedPlan?.earliest_executable_date ?? initialExecutionDate) &&
							`最早执行 ${focusedPlan?.earliest_executable_date ?? initialExecutionDate} · `}
						{isRevaluedLatest ? `按 ${asOfDate} 重估` : `估值 ${asOfDate}`} · {phase === "PRE_OPEN" ? "盘前" : "盘后"}
						{overview?.lake_generation_id != null && ` · 行情代际 ${overview.lake_generation_id}`}
					</span>
					{router && compareSearch && focusedPlan && (
						<Link
							to="/portfolio/signals"
							data-testid="risk-compare-basket"
							className="inline-flex min-h-6 items-center text-(--text-link) underline"
							search={{ ...compareSearch, returnTo: router.state.location.href }}
							onClick={(event: React.MouseEvent<HTMLAnchorElement>) => {
								if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
								useNavigationTrailStore.getState().pushFrame({
									route: "/portfolio/risk",
									search: router.state.location.search,
									destination: "/portfolio/signals",
									label: "组合风险",
									focusSelector: '[data-testid="risk-compare-basket"]',
									accountId: focusedPlan.account_id,
									planId: focusedPlan.plan_id,
									planVersion: focusedPlan.plan_version,
								});
							}}
						>
							逐笔比较
						</Link>
					)}
					{returnTo && !contextAnomalies.length && (
						<a
							className="text-(--text-link) underline"
							href={returnTo}
							onClick={(event) => {
								if (
									!event.metaKey &&
									!event.ctrlKey &&
									!event.shiftKey &&
									!event.altKey &&
									returnThroughHistory("/portfolio/signals")
								)
									event.preventDefault();
							}}
						>
							返回来源页
						</a>
					)}
					{isRevaluedLatest ? (
						<button
							type="button"
							data-testid="risk-restore-basis-btn"
							onClick={() => {
								setIsRevaluedLatest(false);
								setAsOfDate(valuationDate);
							}}
							className="rounded border border-(--border-default) bg-(--surface-panel-base) px-2 py-0.5 font-medium text-(--text-primary) hover:bg-(--interaction-hover-subtle-bg)"
						>
							切回 {valuationDate}
						</button>
					) : (
						<button
							type="button"
							data-testid="risk-revalue-latest-btn"
							hidden={!canRevalueLatest}
							onClick={() => {
								if (overview && focusedPlan && sameOrigin?.same_origin_comparison)
									setOriginal({ overview, plan: focusedPlan, comparison: sameOrigin });
								setIsRevaluedLatest(true);
								setAsOfDate(latestLiveDate);
							}}
							className="rounded border border-(--brand-accent) bg-(--brand-accent-subtle) px-2 py-0.5 font-medium text-(--brand-accent-stamp-fg) hover:bg-(--interaction-selected-bg)"
						>
							按最新行情重估
						</button>
					)}
				</div>
			)}

			{beyondSnapshot ? (
				<p role="alert">估值时点超出当前历史快照，请返回信号页重新选择。</p>
			) : !isConsolidatedManual && accountsQuery.isError ? (
				<p role="alert" className="p-3">
					实盘目录暂不可用。{" "}
					<button type="button" className="min-h-6 underline" onClick={() => void accountsQuery.refetch()}>
						重试读取实盘目录
					</button>
				</p>
			) : !isConsolidatedManual && account.issue ? (
				<p role="alert" className="p-3">
					{account.issue}
				</p>
			) : !readyAccount || (!restored && riskQuery.isLoading) ? (
				<div className="p-6 text-center text-xs text-(--text-secondary)">正在计算实盘风险暴露与活跃因子滚动 IC…</div>
			) : (!restored && riskQuery.isError) || !overview ? (
				<div role="alert" className="p-(--density-panel-padding) text-xs text-(--status-danger-fg)">
					风险总览
					{riskQuery.error instanceof HistoricalRiskMismatch ? riskQuery.error.message : readFailure(riskQuery.error)}{" "}
					<button
						type="button"
						className="underline underline-offset-2 mr-2"
						disabled={riskQuery.isFetching}
						onClick={() => void riskQuery.refetch()}
					>
						重试风险总览
					</button>
					<ActionDiagnostic operation="risk" error={riskQuery.error} />
				</div>
			) : (
				<>
					{!isConsolidatedManual &&
						effectiveAccountId &&
						overview.account_state !== "missing_account" &&
						!plansReady &&
						(plansQuery.isError ? (
							<p role="alert" className="p-3">
								计划未更新，{describeApiError(plansQuery.error)}{" "}
								<button
									type="button"
									onClick={() => {
										void riskQuery.refetch();
										void plansQuery.refetch();
									}}
								>
									重新读取账户与计划
								</button>
							</p>
						) : (
							<p role="status" className="p-3">
								正在更新账户和计划…
							</p>
						))}
					{planConflict && <p role="alert">账户或日期与计划回执不符，已暂停试算。请返回信号页核对。</p>}
					{scenarioMode === "single" && !selectedPlanId && activePlans.length > 0 && (
						<div className="flex flex-wrap gap-2 p-2 text-sm">
							独立试算 · 可选择原计划
							{!restored &&
								activePlans.map((plan) => (
									<button type="button" key={plan.plan_id} onClick={() => selectPlan(plan)}>
										{plan.signal_date} · #{plan.instrument_id} · {riskPlanQuantity(plan)}
									</button>
								))}
						</div>
					)}
					{missingExplicitPlan && (
						<div
							role="alert"
							data-testid="risk-missing-explicit-plan"
							className="border-b border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-4 py-2 text-xs text-(--status-warn-fg)"
						>
							未找到指定计划 {selectedPlanId}
							（可能已失效或不属于当前账户/日期），已停止回退至其他计划；请返回信号页重新选择。
						</div>
					)}
					{stalePlanVersion && focusedPlan && (
						<div
							role="alert"
							data-testid="risk-stale-plan-version"
							className="flex flex-wrap items-center justify-between gap-2 border-b border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-4 py-2 text-xs text-(--status-warn-fg)"
						>
							<span>
								链接计划版本 v{initialPlanVersion} 已过期（当前最新为 v{focusedPlan.plan_version}
								），已暂停同源试算；请核对最新进度后同步。
							</span>
							<div className="flex flex-wrap items-center gap-2">
								{effectiveAccountId &&
									(router ? (
										<Link
											to="/portfolio/accounts"
											search={{ tab: "manual", account_id: effectiveAccountId, session_id: undefined }}
											className="text-(--text-link) underline underline-offset-2"
										>
											查看新账
										</Link>
									) : (
										<a
											href={`/portfolio/accounts?tab=manual&account_id=${encodeURIComponent(effectiveAccountId)}`}
											className="text-(--text-link) underline underline-offset-2"
										>
											查看新账
										</a>
									))}
								<button
									type="button"
									data-testid="risk-accept-latest-plan-version-btn"
									className="rounded border border-(--status-warn-fg)/50 px-2 py-0.5 font-medium hover:bg-(--status-warn-fg)/10"
									onClick={() => {
										let nextReturnTo = returnTo;
										if (returnTo?.startsWith("/portfolio/signals?")) {
											const qIdx = returnTo.indexOf("?");
											const params = new URLSearchParams(returnTo.slice(qIdx + 1));
											if (params.get("plan_id") === focusedPlan.plan_id) {
												params.set("plan_version", String(focusedPlan.plan_version));
												nextReturnTo = `${returnTo.slice(0, qIdx)}?${params.toString()}`;
											}
										}
										setAcceptedPlanVersion(focusedPlan.plan_version);
										if (onSelectPlan) selectPlan(focusedPlan, nextReturnTo);
									}}
								>
									采用最新版本 v{focusedPlan.plan_version}
								</button>
							</div>
						</div>
					)}

					{scenarioMode === "all_pending" && (
						<section data-testid="risk-pending-scope" className="border-b border-(--border-subtle) px-4 py-2 text-sm">
							<h2 className="font-semibold">账户待办 · 当前估值日 {asOfDate}</h2>
							<p>下表仅核查当前持仓。请在信号页勾选计划，试算整组现金与执行顺序。</p>
							{isConsolidatedManual ? (
								<p>请选择单个账户查看待办。</p>
							) : restored ? (
								<p>原快照仅保留原笔计划。</p>
							) : !plansReady ? (
								<p>待办清单尚未核实。</p>
							) : pendingPlans.length === 0 ? (
								<p>没有待登记或可安排的计划。</p>
							) : (
								pendingPlans.map((plan) => (
									<p key={plan.plan_id}>
										{plan.signal_date} · {sourcePlanNames?.get(plan.plan_id)?.name ?? plan.instrument_id} ·{" "}
										{plan.side === "buy" ? "买入" : "卖出"} · 待登 {plan.progress.confirmed_pending_shares} 股 · 可安排{" "}
										{plan.progress.actionable_remaining_shares} 股
									</p>
								))
							)}
						</section>
					)}
					{focusedPlan && showPlan && (
						<section
							aria-label="同一起点组合风险互斥对比"
							data-testid="risk-same-origin-section"
							className="space-y-1.5 border-b border-(--border-subtle) px-4 py-2 text-sm"
						>
							<div className="flex flex-wrap items-center justify-between gap-2">
								<div>
									<h2 className="ditto-sec-title text-(--text-primary)">
										<span data-testid="risk-focus" className="text-2xl font-semibold text-(--text-primary)">
											{verifiedSignal
												? `${verifiedSignal.name} ${verifiedSignal.ticker}`
												: `证券待解析 #${focusedPlan.instrument_id}`}{" "}
											· {riskPlanQuantity(focusedPlan)}
										</span>
									</h2>
									<p className="font-tabular text-(--text-tertiary)">
										{focusedPlan.signal_date} · 原计划 {focusedPlan.planned_shares} 股 · v{focusedPlan.plan_version} ·{" "}
										{formatPlanProgressShort(focusedPlan.progress)}
									</p>
								</div>
								<div className="flex flex-wrap items-center gap-1.5">
									{!restored &&
										activePlans.map((plan) => (
											<button
												key={plan.plan_id}
												type="button"
												aria-pressed={plan.plan_id === focusedPlan.plan_id}
												onClick={() => selectPlan(plan)}
												className={`rounded-(--radius-2) border px-2 py-0.5 font-tabular text-xs ${
													plan.plan_id === focusedPlan.plan_id
														? "border-(--brand-accent) bg-(--interaction-selected-bg) font-medium text-(--text-primary)"
														: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary)"
												}`}
											>
												{sourcePlanNames?.get(plan.plan_id)?.name ?? `#${plan.instrument_id}`} ·{" "}
												{riskPlanQuantity(plan)}
											</button>
										))}
								</div>
							</div>

							<ShareConservationScale
								plannedShares={focusedPlan.progress.planned_shares}
								bookedShares={focusedPlan.progress.booked_shares}
								stoppedShares={focusedPlan.progress.stopped_remaining_shares}
								confirmedPendingShares={focusedPlan.progress.confirmed_pending_shares}
							/>

							{sameOriginQuery.isFetching && <p role="status">正在核对计划和现金…</p>}
							{!restored && sameOriginQuery.isError && (
								<p role="alert">
									试算未更新，{describeApiError(sameOriginQuery.error)}{" "}
									<button
										type="button"
										onClick={() => {
											void plansQuery.refetch();
											void riskQuery.refetch();
											void sameOriginQuery.refetch();
										}}
									>
										重新核对
									</button>
								</p>
							)}
							{sameOrigin?.same_origin_comparison && (
								<>
									<div className="flex flex-wrap items-center justify-between gap-2 border-y border-(--border-subtle)/60 py-1.5">
										<div data-testid="risk-starting-cash-basis" className="font-tabular text-(--text-primary)">
											共同现金起点：¥{fmtRiskMoney(sameOrigin.same_origin_comparison.starting_cash)}{" "}
											<span className="ml-1 rounded-(--radius-2) bg-(--surface-canvas) px-1.5 py-0.5 font-sans text-(--text-secondary)">
												{sameOrigin.same_origin_comparison.cash_basis === "includes_booked" ? "含已登记" : "登记前起点"}
											</span>
										</div>
										<div
											data-testid="risk-uncomputed-honesty-badges"
											className="flex flex-wrap items-center gap-2 text-(--text-secondary)"
										>
											<span>
												VaR：
												{sameOrigin.var_status !== "uncomputed" ? "已重算" : "未重算"}
											</span>
											<span>
												压力测试：
												{sameOrigin.stress_status !== "uncomputed" ? "已重算" : "未重算"}
											</span>
										</div>
									</div>

									<div data-testid="risk-mutually-exclusive-compare" className="space-y-1.5">
										<p className="text-(--text-tertiary)">仅做本笔与整笔做完互斥，起点相同，不可相加。</p>
										<div className="grid divide-y divide-(--border-subtle) border-t border-(--border-subtle)/60 sm:grid-cols-2 sm:divide-x sm:divide-y-0">
											<div data-testid="risk-scenario-this-leg" className="space-y-1 py-2 pr-3 font-tabular">
												<div className="font-sans font-semibold text-(--text-primary)">
													{sameOrigin.same_origin_comparison.this_leg_scenario.label}
												</div>
												<div className="text-(--text-secondary)">
													现金变动：
													{sameOrigin.same_origin_comparison.this_leg_scenario.cash_delta >= 0 ? "+" : ""}¥
													{fmtRiskMoney(sameOrigin.same_origin_comparison.this_leg_scenario.cash_delta)} · 后余额 ¥
													<strong className="text-xl text-(--text-primary)">
														{fmtRiskMoney(sameOrigin.same_origin_comparison.this_leg_scenario.ending_cash)}
													</strong>
												</div>
												<div className="text-(--text-tertiary)">
													{sectorEvidence
														? `${sectorEvidence.industry}拟占 ${(sameOrigin.same_origin_comparison.this_leg_scenario.industry_weight_after * 100).toFixed(1)}%`
														: "行业权重待核"}
												</div>
											</div>
											<div data-testid="risk-scenario-whole-plan" className="space-y-1 py-2 sm:pl-3 font-tabular">
												<div className="font-sans font-semibold text-(--text-primary)">
													{sameOrigin.same_origin_comparison.whole_plan_scenario.label}
												</div>
												<div className="text-(--text-secondary)">
													现金变动：
													{sameOrigin.same_origin_comparison.whole_plan_scenario.cash_delta >= 0 ? "+" : ""}¥
													{fmtRiskMoney(sameOrigin.same_origin_comparison.whole_plan_scenario.cash_delta)} · 后余额 ¥
													<strong className="text-xl text-(--text-primary)">
														{fmtRiskMoney(sameOrigin.same_origin_comparison.whole_plan_scenario.ending_cash)}
													</strong>
												</div>
												<div className="text-(--text-tertiary)">
													{sectorEvidence
														? `${sectorEvidence.industry}拟占 ${(sameOrigin.same_origin_comparison.whole_plan_scenario.industry_weight_after * 100).toFixed(1)}%`
														: "行业权重待核"}
												</div>
											</div>
										</div>
									</div>
								</>
							)}
						</section>
					)}

					{overview.is_valuation_complete === false && overview.account_state !== "missing_account" && (
						<p
							role="status"
							data-testid="risk-missing-valuation-banner"
							className="bg-(--status-warn-bg) px-4 py-1.5 text-sm text-(--status-warn-fg)"
						>
							部分持仓缺收盘价
							{overview.missing_price_instruments.length > 0
								? `（${overview.missing_price_instruments.join("、")}）`
								: ""}
							。已核现金与持仓数量保留可读，单票 / 行业 / 尾险结论均已暂停（待核）。
						</p>
					)}
					{!showPlan && overviewFacts}
					{/* 4-Row Constraint Check Table (`● 当前 | ◇ 情景 | 约束 | 结论`) */}
					<section aria-label="组合硬约束核查表" className="border-b border-(--border-subtle) px-4 py-3 text-sm">
						<div className="mb-2 flex items-center justify-between gap-2">
							<h2 className="ditto-sec-title text-(--text-primary)">核心风险约束核查</h2>
							<span className="font-tabular text-(--text-tertiary)">● 当前{showPlan ? " · ◇ 情景" : ""}</span>
						</div>
						<table className="w-full border-collapse font-tabular">
							<thead>
								<tr className="border-b border-(--border-subtle) text-right text-(--text-tertiary)">
									<th className="py-1.5 pr-2 text-left font-normal">约束维度</th>
									<th className="px-2 py-1.5 font-normal">● 当前</th>
									{showPlan && <th className="px-2 py-1.5 font-normal">◇ 情景</th>}
									<th className="px-2 py-1.5 font-normal">约束阈值</th>
									<th className="py-1.5 pl-2 font-normal">结论</th>
								</tr>
							</thead>
							<tbody className="divide-y divide-(--border-subtle)/60">
								{constraintRows.map((row) => (
									<tr key={row.id} className="text-right">
										<td className="py-1.5 pr-2 text-left font-sans font-medium text-(--text-primary)">{row.label}</td>
										<td className="px-2 py-1.5 text-(--text-primary)">{row.currentText}</td>
										{showPlan && <td className="px-2 py-1.5 text-(--text-secondary)">{row.scenarioText}</td>}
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

					{showPlan && overviewFacts}
					{!showPlan && (
						<>
							{exposureRulers}
							{factorHealth}
						</>
					)}
					{/* On-Demand Scenario Covariance VaR & 3-Tier Macro Stress Recompute */}
					{!restored && overview.account_state !== "missing_account" && advancedOpen && (
						<div className="border-b border-(--border-subtle) p-(--density-panel-padding)">
							<Suspense
								fallback={
									<div className="p-(--density-panel-padding) text-center text-xs text-(--text-secondary)">
										正在加载情景协方差 VaR 重算模块…
									</div>
								}
							>
								<LazyRiskScenarioRecomputePanel
									key={scenarioContextKey}
									phase={phase}
									generation={overview.lake_generation_id}
									ledgerHash={overview.ledger_hash}
									accountId={effectiveAccountId}
									asOfDate={asOfDate}
									defaultDraftTrade={defaultDraftTrade}
								/>
							</Suspense>
						</div>
					)}
				</>
			)}
		</div>
	);

	const holdingDetails =
		overview &&
		(overview.correlation_matrix_120d || overview.liquidity_days_to_liquidate ? (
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
		) : overview.account_state === "missing_valuation" ? (
			<div data-testid="risk-liquidity-holdings" className="px-4 py-3 text-xs text-(--text-secondary)">
				部分持仓缺收盘价，单标的与行业流动性退清天数暂停估算（待核）。
			</div>
		) : null);
	const rightPane = overview ? (
		<div className="flex min-h-full flex-col divide-y divide-(--border-subtle) bg-(--surface-canvas)">
			{showPlan && (
				<>
					<h2 className="ditto-sec-title px-4 pt-3">组合证据 · 现有持仓</h2>
					{exposureRulers}
				</>
			)}
			<RiskTailSection overview={overview} />
			{showPlan ? (
				<details key={focusedPlan?.plan_id}>
					<summary className="cursor-pointer px-4 py-2 text-sm font-medium text-(--text-primary) hover:text-(--text-link)">
						组合明细 · {(overview.correlation_matrix_120d?.instrument_ids.length ?? 0) >= 2 && "相关性 · "}
						退清{" "}
						{overview.liquidity_days_to_liquidate
							? `${overview.liquidity_days_to_liquidate.holdings.length} 只`
							: "待核"}
						{" · "}因子健康 {overview.factor_health.length} 项
					</summary>
					{holdingDetails}
					{factorHealth}
				</details>
			) : (
				holdingDetails
			)}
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
					<h1 className="ditto-page-title font-semibold text-(--text-primary)">组合风险与增量约束</h1>
					{isConsolidatedManual && (
						<span
							data-testid="risk-consolidated-readonly-badge"
							className="rounded-(--radius-2) border border-(--chart-combo-manual)/50 bg-(--surface-canvas) px-1.5 py-0.5 text-xs font-medium text-(--chart-combo-manual)"
						>
							全部实盘合并 · 只读聚合 (ALL_MANUAL)
						</span>
					)}
					{(isHistoricalReadOnly || (isRiskContextReadOnly && lockedBasisDate)) && (
						<span
							data-testid="risk-historical-readonly-badge"
							className="rounded-(--radius-2) border border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) px-1.5 py-0.5 text-xs font-medium text-(--risk-medium-fg)"
						>
							{isHistoricalReadOnly
								? `历史快照只读（≤ ${snapshotDate}）`
								: isRevaluedLatest
									? `重估只读（依据 ${lockedBasisDate}）`
									: `计划依据只读（${lockedBasisDate}）`}
						</span>
					)}
				</div>

				<div className="flex flex-wrap items-center gap-2 text-sm">
					<div className="inline-flex items-center gap-1 text-(--text-tertiary)">
						<span>评估日</span>
						<DittoDateInput
							ariaLabel="风险评估日"
							disabled={Boolean(valuationDate)}
							max={isHistoricalReadOnly && clockAsOfDate ? clockAsOfDate : undefined}
							value={asOfDate}
							onChange={(raw) => {
								const clamped = isHistoricalReadOnly && clockAsOfDate && raw > clockAsOfDate ? clockAsOfDate : raw;
								setAsOfDate(clamped);
							}}
						/>
					</div>
					<select
						aria-label="评估账户"
						value={effectiveAccountId ?? ""}
						onChange={(e) => {
							const id = e.currentTarget.value;
							const all = isConsolidatedManualAccountId(id);
							setConsolidated(all);
							if (!all) account.select(id || null);
						}}
						className={INPUT_CLASS}
					>
						<option value="">选择实盘账户</option>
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
						onClick={() => setConsolidated(!isConsolidatedManual)}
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
					{!restored && (
						<FilterDrawerTrigger
							label="高级尾险与情景试算"
							active={advancedOpen}
							onClick={() => setAdvancedOpen((v) => !v)}
							testId="risk-advanced-recompute-toggle"
						/>
					)}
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
