export interface BacktestRun {
	readonly runId: string;
	readonly strategyId: string;
	readonly strategyName?: string | null;
	readonly strategyVersion: string;
	readonly mode: string;
	readonly engineTrack?: "track1" | "track2" | null;
	readonly specHash?: string | null;
	readonly status: string;
	readonly startedAt: string;
	readonly completedAt: string;
	readonly startDate?: string | null;
	readonly endDate?: string | null;
	readonly errorMessage: string;
	readonly parentRunId: string;
	readonly benchmarkReturn: number | null;
	readonly annualizedReturn?: number | null;
	readonly sharpeRatio?: number | null;
	readonly maxDrawdown?: number | null;
	readonly turnover?: number | null;
	readonly totalCost?: number | null;
	readonly progressPct: number;
	readonly currentStep: string;
	readonly completedDays: number;
	readonly totalDays: number;
	readonly reportState?: "available" | "missing" | "no_trades" | null;
	readonly frequencyIssue?: string | null;
	readonly reportAvailability?:
		| "ready"
		| "missing_nav_series"
		| "legacy_incompatible"
		| "corrupted_artifact"
		| "identity_mismatch"
		| "transient_read_error"
		| null;
	readonly missingArtifacts?: readonly string[];
	readonly rerunMode?: "reproduce" | "modified_rerun" | null;
}

const REPORT_AVAILABILITY_LABELS: Readonly<Record<string, string>> = {
	missing_nav_series: "缺净值序列",
	legacy_incompatible: "旧格式不兼容",
	corrupted_artifact: "制品损坏",
	identity_mismatch: "身份不符",
	transient_read_error: "临时读取失败",
};

export function backtestReportNotice(run: BacktestRun): string {
	const frequency =
		run.frequencyIssue === "monthly" ? "月频" : run.frequencyIssue === "weekly" ? "周频" : run.frequencyIssue;
	const missingReport = run.missingArtifacts?.includes("backtest_report.json");
	const availLabel = missingReport
		? run.missingArtifacts?.includes("nav.parquet")
			? "缺报告与净值序列"
			: "缺报告"
		: run.reportAvailability && run.reportAvailability !== "ready"
			? (REPORT_AVAILABILITY_LABELS[run.reportAvailability] ?? run.reportAvailability)
			: null;
	const missingDetail =
		run.missingArtifacts && run.missingArtifacts.length > 0 ? `（缺 ${run.missingArtifacts.join("、")}）` : "";
	return [
		frequency && `已证实调仓频率错配（原声明${frequency}）`,
		availLabel ? `${availLabel}${missingDetail}` : run.reportState === "missing" && "原报告缺失",
		!availLabel && run.reportState === "no_trades" && "报告完整，无成交",
	]
		.filter(Boolean)
		.join(" · ");
}

export function isBacktestInProgress(status: string | undefined): boolean {
	return status === "pending" || status === "running";
}

export interface BacktestAlphaStats {
	readonly annualizedReturn: number;
	readonly annualizedVolatility: number;
	readonly sharpeRatio: number;
	readonly sortinoRatio: number;
	readonly maxDrawdown: number;
	readonly maxDrawdownDurationDays: number;
	readonly calmarRatio: number;
	readonly informationRatio: number | null;
	readonly trackingError: number | null;
	readonly beta: number | null;
	readonly alphaAnnualized: number | null;
	readonly totalTurnover: number;
	readonly avgTurnoverPerRebalance: number;
	readonly totalFees: number;
	readonly totalSlippage?: number | null;
	readonly netReturnAfterCost: number;
	readonly costDrag: number;
}

export interface DrawdownAnatomyItem {
	readonly rank: number;
	readonly peakDate: string;
	readonly troughDate: string;
	readonly recoveryDate: string | null;
	readonly depthPct: number;
	readonly underwaterDays: number;
	readonly topDragInstrument: string | null;
}

export interface MonthlyReturnRow {
	readonly year: number;
	readonly months: Readonly<Record<string, number | null>>;
	readonly ytdPct: number;
}

export interface RollingMetricPoint {
	readonly tradeDate: string;
	readonly rollingSharpe60d: number | null;
	readonly rollingSharpe120d: number | null;
	readonly rollingBeta60d: number | null;
	readonly rollingExcess60dPct: number | null;
}

export interface RegimePerformanceRow {
	readonly regime: string;
	readonly days: number;
	readonly annualReturnPct: number;
	readonly annualVolatilityPct: number;
	readonly sharpe: number;
	readonly maxDrawdownPct: number;
	readonly winRatePct: number;
}

export interface CapacityCurvePoint {
	readonly capitalCny: number;
	readonly annualReturnPct: number;
	readonly sharpe: number;
	readonly maxDrawdownPct: number;
	readonly costDragPct: number;
	readonly advCappedOrders: number;
}

export interface TearsheetAnalytics {
	readonly topDrawdowns: readonly DrawdownAnatomyItem[];
	readonly monthlyReturns: readonly MonthlyReturnRow[];
	readonly rollingMetrics: readonly RollingMetricPoint[];
	readonly regimePerformance: readonly RegimePerformanceRow[];
	readonly capacityCurve: readonly CapacityCurvePoint[];
}

export interface BacktestCostConfigInput {
	readonly commissionRate: number;
	readonly commissionMin: number;
	readonly stampDutyRate: number;
	readonly slippageBps: number;
	readonly impactModel: "none" | "volume_share" | "square_root";
	readonly impactY?: number | null;
	readonly maxAdvParticipation?: number | null;
	readonly priceMode?: "close" | "next_open" | "next_vwap" | null;
}

export interface BacktestTradeStats {
	readonly totalTrades: number;
	readonly longTrades: number;
	readonly shortTrades: number;
	readonly winTrades: number;
	readonly lossTrades: number;
	/** Percentage points, matching the engine: 58.33 means 58.33%. */
	readonly winRate: number;
	readonly profitFactor: number | null;
	readonly avgWin: number;
	readonly avgLoss: number;
	readonly avgWinLossRatio: number | null;
	readonly maxConsecutiveWins: number;
	readonly maxConsecutiveLosses: number;
	readonly avgHoldingDays: number;
	readonly medianHoldingDays: number;
	readonly bestTrade: number;
	readonly worstTrade: number;
	readonly avgTradeReturnPct: number;
}

export interface BacktestFeeStatement {
	readonly currency: "CNY";
	readonly policy: string;
	readonly rulesObservedAt: string;
	readonly sourceRef: string;
	readonly finalCash: number | null;
	readonly fills: readonly {
		readonly fillId: string;
		readonly orderId: string;
		readonly instrumentId: number;
		readonly symbol: string;
		readonly tradeDate: string;
		readonly direction: "buy" | "sell";
		readonly quantity: number;
		readonly price: number;
		readonly commission: number;
		readonly stampDuty: number;
		readonly transferFee: number;
		readonly totalFee: number;
		readonly schedule: {
			readonly instrumentId: number;
			readonly asOfDate: string;
			readonly commissionRate: number;
			readonly minCommission: number;
			readonly stampDutyRate: number;
			readonly transferFeeRate: number;
			readonly transferFeePerShare: number;
		};
	}[];
}

export interface BacktestDividendStatement {
	readonly currency: "CNY";
	readonly policy: string;
	readonly conversions: readonly {
		readonly eventId: string;
		readonly symbol: string;
		readonly source: string;
		readonly announcement: string;
		readonly effective: string;
		readonly ratio: number;
		readonly roundingNote: string;
		readonly instrumentId: number;
	}[];
	readonly events: readonly {
		readonly eventId: string;
		readonly assetClass: "stock" | "etf";
		readonly symbol: string;
		readonly source: string;
		readonly announcement: string;
		readonly record: string;
		readonly ex: string;
		readonly pay: string | null;
		readonly shareRatio: number;
		readonly listing: string | null;
		readonly taxableShareIncome: number;
		readonly shareTaxBasis: string;
		readonly grossPerShare: number;
		readonly quantity: number;
	}[];
	readonly entries: readonly {
		readonly acquired: string;
		readonly eventId: string;
		readonly day: string;
		readonly kind: string;
		readonly amount: number;
		readonly quantity: number;
	}[];
	readonly balances: readonly {
		readonly positions: readonly {
			readonly instrumentId: number;
			readonly quantity: number;
			readonly availableQuantity: number;
			readonly averageCost: number;
			readonly marketValue: number;
			readonly totalCost: number;
			readonly lockedQuantity: number;
			readonly symbol: string;
		}[];
		readonly day: string;
		readonly cash: number;
		readonly available: number;
		readonly receivable: number;
		readonly tax: number;
		readonly market: number;
		readonly nav: number;
	}[];
}

export interface BacktestYearlyRow {
	readonly year: number;
	readonly startNav: number;
	readonly endNav: number;
	readonly periodReturnPct: number;
	readonly maxDrawdownPct: number;
	readonly tradeCount: number;
	readonly totalFees: number;
}

export interface BacktestDelistingValuation {
	readonly asOf: string;
	readonly retainedValue: number;
	readonly navAtZeroResidual: number;
	readonly holdings: readonly {
		readonly instrumentId: number;
		readonly ticker: string;
		readonly delistedOn: string;
		readonly lastQuoteDate: string;
		readonly valuationDate: string;
		readonly quantity: number;
		readonly mark: number;
		readonly marketValue: number;
		readonly sourceSnapshotId: string;
	}[];
}

export interface BacktestPaidRightsDecision {
	readonly issueId: string;
	readonly recordDate: string;
	readonly paymentDate: string;
	readonly policy: "subscribe" | "decline" | null;
	readonly stage: "registered" | "declined" | "no_whole_shares" | "paid" | "allocated";
	readonly registeredQuantity: number;
	readonly wholeShareQuota: number;
	readonly subscriptionPrice: number;
	readonly paidCash: number;
	readonly allottedQuantity: number;
	readonly allocationDate: string | null;
	readonly sellableOn: string | null;
	readonly sourceSnapshotIds: readonly string[];
}

export interface BacktestRunCoverage {
	readonly requestedStart: string | null;
	readonly requestedEnd: string | null;
	readonly effectiveStart: string | null;
	readonly effectiveEnd: string | null;
	readonly actualStart: string | null;
	readonly actualEnd: string | null;
	readonly plannedDays: number | null;
	readonly completedDays: number | null;
	readonly plannedSessions: readonly string[] | null;
	readonly lastTrustedNav: number | null;
	readonly warmupSessions: number | null;
	readonly warmupStart: string | null;
	readonly plannedDecisions: number | null;
	readonly effectiveDecisions: number | null;
	readonly dataVersion: string | null;
	readonly cutoff: string | null;
	readonly discardedSessions: readonly string[] | null;
	readonly terminalStatus: string;
	readonly stopReason: string | null;
	readonly limitations: readonly string[];
}

export interface BacktestReport {
	readonly artifactCreatedAt?: string | null;
	readonly benchmarkInstrumentId?: number | null;
	readonly coverage?: BacktestRunCoverage | null;
	readonly decisionCoverage?:
		| readonly {
				readonly date: string;
				readonly targetCount: number;
				readonly requestedTopK: number | null;
				readonly rankedCount: number | null;
				readonly selectedCount: number | null;
		  }[]
		| null;
	readonly orderGaps?:
		| readonly {
				readonly date: string;
				readonly orderId: string;
				readonly instrumentId: number;
				readonly reason: string;
				readonly canRetry: boolean;
		  }[]
		| null;
	readonly skippedSessions?: readonly string[] | null;
	readonly financialCoverage?: BacktestRequest["financialCoverage"];
	readonly benchmarkGap?: {
		readonly benchmarkId: number;
		readonly benchmarkTicker: string | null;
		readonly missingDates: readonly string[];
	} | null;
	readonly benchmarkStatus?: "complete" | "unavailable" | "not_configured" | null;
	readonly runId: string;
	readonly periodStart: string;
	readonly periodEnd: string;
	readonly initialCash: number;
	readonly finalNav: number;
	readonly delistingValuation?: BacktestDelistingValuation | null;
	readonly paidRights?: readonly BacktestPaidRightsDecision[];
	readonly dividendStatement?: BacktestDividendStatement | null;
	readonly feeStatement?: BacktestFeeStatement | null;
	readonly rebalanceFreq: string;
	/** 产出报告的回测引擎版本；null = 旧报告未记录。 */
	readonly engineVersion: string | null;
	readonly alphaStats: BacktestAlphaStats | null;
	readonly tradeStats: BacktestTradeStats | null;
	/** 读取时由服务端从已保存产物派生；null = 无净值产物，不在客户端重算。 */
	readonly yearlyPerformance: readonly BacktestYearlyRow[] | null;
	/** 年度表现中因净值端点非正被降级跳过的行数；其余行仍如实渲染。 */
	readonly yearlyDroppedRows: number;
	readonly usageContext: BacktestUsageContext | null;
	readonly strategyPromotion: Readonly<Record<string, unknown>> | null;
	readonly pitPolicy: Readonly<Record<string, unknown>> | null;
	readonly tearsheetAnalytics?: TearsheetAnalytics | null;
	readonly trialCount?: number | null;
	readonly dsr?: number | null;
	readonly pbo?: number | null;
}

export interface BacktestUsageContext {
	readonly intendedUse: string;
	readonly historicalAvailability: string;
	readonly samplePool: string;
	readonly inputInstrumentIds: readonly number[];
	readonly limitations: readonly string[];
}

export const legacyBacktestUsage: BacktestUsageContext = {
	intendedUse: "unclassified",
	historicalAvailability: "not_certified",
	samplePool: "unknown",
	inputInstrumentIds: [],
	limitations: [
		"旧报告未记录用途与样本池资格；严格历史可得性未认证。",
		"完成状态与 PIT fail_closed 策略均不构成来源认证；结果不自动授予策略晋级、信号启用或 Paper 授权。",
	],
};

export interface BacktestNavPoint {
	readonly tradeDate: string;
	readonly nav: number;
}

export interface BacktestBenchmark {
	readonly runId: string;
	readonly dates: readonly string[];
	readonly navs: readonly number[];
	readonly benchmarkReturn: number | null;
}

export interface BacktestTradeRecord {
	readonly tradeDate: string;
	readonly instrumentId: number;
	readonly symbol?: string | null;
	readonly direction: string;
	readonly entryDate: string;
	readonly exitDate: string;
	readonly entryPrice: number;
	readonly exitPrice: number;
	readonly quantity: number;
	readonly pnl: number;
	readonly commission?: number | null;
	readonly stampDuty?: number | null;
	readonly transferFee?: number | null;
	readonly slippage?: number | null;
	readonly totalFee?: number | null;
}

export interface BacktestAuditRecord {
	readonly id: number;
	readonly runId: string;
	readonly tradeDate: string;
	readonly recordType: string;
	readonly instrumentId: number | null;
	readonly payload: Readonly<Record<string, unknown>>;
	readonly createdAt: string;
}

export interface VerifiedRerun {
	readonly mode: "reproduce" | "modified_rerun";
	readonly generation: number;
	readonly fingerprint: string;
}

export interface BacktestRequest {
	readonly runId: string;
	readonly purpose: string;
	readonly startDate: string | null;
	readonly endDate: string | null;
	readonly effectiveStartDate?: string | null;
	readonly effectiveEndDate?: string | null;
	readonly discardedSessions?: readonly string[] | null;
	readonly initialCash: number | null;
	readonly universe: string;
	readonly inputStatus: string;
	readonly frozenAt: string;
	readonly dataVersionId: string | null;
	readonly clock: { readonly asOfDate: string; readonly phase: "PRE_OPEN" | "POST_CLOSE" } | null;
	readonly rerun: VerifiedRerun | null;
	readonly rerunReason: string;
	readonly dataGeneration: number | null;
	readonly comparisonRunId: string | null;
	readonly inputDifference?: string | null;
	readonly differenceOrigin?: "user" | "system" | "unverified";
	readonly reason: string;
	readonly members: readonly string[];
	readonly limitations: readonly string[];
	readonly financialCoverage: readonly {
		readonly decisionDate: string;
		readonly knowledgeCutoff: string;
		readonly members: number;
		readonly eligibleCandidates: number | null;
		readonly usable: number;
		readonly statementQualification: readonly string[];
	}[];
	readonly participationSummary: {
		readonly identity: string;
		readonly rows: number;
		readonly start: string | null;
		readonly end: string | null;
		readonly statuses: Readonly<Record<string, number>>;
	} | null;
	readonly sources: readonly {
		readonly dataset: string;
		readonly source: string;
		readonly snapshotId: string;
		readonly checksum: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly receivedAt: string;
		readonly observedAt: string;
		readonly rows: number;
		readonly verified: boolean;
		readonly canonicalChecksum: string | null;
		readonly isVerifiedEmpty: boolean;
		readonly ticker: string | null;
	}[];
	readonly issuerNotices: readonly {
		readonly dataset: string;
		readonly source: string;
		readonly snapshotId: string;
		readonly checksum: string;
		readonly receivedAt: string;
		readonly observedAt: string;
		readonly verified: boolean;
		readonly url: string;
		readonly knowledgeDate: string;
		readonly ticker: string | null;
		readonly treatment: string | null;
		readonly exDate: string | null;
		readonly recordDate: string | null;
		readonly providerListingDate: string | null;
		readonly providerShareRatio: number | null;
		readonly ordinaryHolderCash: number | null;
		readonly ordinaryHolderShareRatio: number | null;
		readonly referenceCash: number | null;
		readonly referenceShareRatio: number | null;
		readonly anchorDate: string | null;
		readonly anchorClose: number | null;
		readonly referenceClose: number | null;
	}[];
}

export interface ParticipationRow {
	readonly instrumentId: number;
	readonly symbol: string;
	readonly tradeDate: string;
	readonly status: string;
	readonly warmupAvailable: number;
	readonly warmupRequired: number;
	readonly evaluated: boolean;
	readonly executionRule: string | null;
}
