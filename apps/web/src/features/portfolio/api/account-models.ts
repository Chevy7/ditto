export type ManualBusinessEventType =
	| "opening_cash"
	| "opening_position"
	| "buy"
	| "sell"
	| "deposit"
	| "withdrawal"
	| "fee"
	| "tax"
	| "interest"
	| "dividend"
	| "transfer_in"
	| "transfer_out"
	| "split"
	| "merge"
	| "other_corporate_action";

export type ManualAccountEventType = ManualBusinessEventType | "reversal" | "correction";

export type ManualFlowPosition = "start_of_day" | "end_of_day" | "intraday";

export interface CreateManualAccountRequest {
	account_id: string;
	currency: "CNY";
	name: string;
	opened_at: string;
}

export interface ManualEventRequest {
	actor: string;
	attachment_refs: string[];
	event_type: ManualBusinessEventType;
	external_reference?: string | null;
	fees: number | string;
	gross_amount: number | string;
	idempotency_key: string;
	instrument_id?: number | null;
	net_cash?: number | string | null;
	note: string;
	price: number | string;
	quantity: number | string;
	settlement_date: string;
	tax: number | string;
	trade_date: string;
	flow_position?: ManualFlowPosition | null;
	planned_entry?: number | string | null;
	planned_stop?: number | string | null;
	planned_target?: number | string | null;
	risk_1r?: number | string | null;
	tags?: string[] | null;
	signal_id?: string | null;
	executed_at?: string | null;
}

export interface CorrectManualEventRequest {
	corrects_event_id: string;
	replacement: ManualEventRequest;
}

export interface ReverseManualEventRequest {
	actor: string;
	idempotency_key: string;
	note: string;
	reverses_event_id: string;
	settlement_date: string;
	trade_date: string;
}

export interface ManualAccount {
	readonly account_id: string;
	readonly currency: "CNY";
	readonly kind: "manual";
	readonly name: string;
	readonly opened_at: string;
}

export interface ManualAccountEvent {
	readonly account_id: string;
	readonly account_kind: "manual";
	readonly actor: string;
	readonly attachment_refs: readonly string[];
	readonly corrects_event_id: string | null;
	readonly currency: "CNY";
	readonly event_hash: string;
	readonly event_id: string;
	readonly event_type: ManualAccountEventType;
	readonly executed_at?: string | null;
	readonly external_reference: string | null;
	readonly fees: string;
	readonly flow_position: ManualFlowPosition | null;
	readonly gross_amount: string;
	readonly idempotency_key: string;
	readonly instrument_id: number | null;
	readonly net_cash: string;
	readonly note: string;
	readonly price: string;
	readonly quantity: string;
	readonly recorded_at: string;
	readonly replacement_event_type: ManualBusinessEventType | null;
	readonly reverses_event_id: string | null;
	readonly settlement_date: string;
	readonly source: "manual_entry" | "file_import";
	readonly tax: string;
	readonly trade_date: string;
	readonly planned_entry?: string | null;
	readonly planned_stop?: string | null;
	readonly planned_target?: string | null;
	readonly risk_1r?: string | null;
	readonly tags?: readonly string[];
	readonly signal_id?: string | null;
}

export interface AccountCashSnapshot {
	readonly available: string;
	readonly frozen: string;
	readonly settled: string;
	readonly total: string;
}

export interface AccountPositionSnapshot {
	readonly available_quantity: string;
	readonly average_cost: string;
	readonly instrument_id: number;
	readonly last_price: string;
	readonly market_value: string;
	readonly quantity: string;
	readonly realized_pnl: string;
	readonly total_fees: string;
	readonly unrealized_pnl: string;
}

export interface ManualPortfolioSnapshot {
	readonly account_id: string;
	readonly account_kind: "manual";
	readonly as_of: string;
	readonly cash: AccountCashSnapshot;
	readonly currency: "CNY";
	readonly event_count: number;
	readonly ledger_hash: string;
	readonly positions: readonly AccountPositionSnapshot[];
	readonly realized_pnl: string;
	readonly total_fees: string;
	readonly total_value: string;
	readonly unrealized_pnl: string;
	readonly valuation_complete: boolean;
}

export interface ManualLedgerRevision {
	readonly event_count: number;
	readonly ledger_hash: string;
}

/**
 * 现金构成与来源分解（票 771）：外部资金流、独立费税、利息分红与交易净现金流
 * 分列合计并与账本快照现金对拍；投资损益不属于任何现金来源桶。
 */
export interface CashFlowDecomposition {
	readonly opening_cash: string;
	readonly external_inflows: string;
	readonly external_outflows: string;
	readonly fees: string;
	readonly taxes: string;
	readonly interest: string;
	readonly dividends: string;
	readonly trade_net_cash: string;
	readonly security_transfer_count: number;
	readonly corporate_action_count: number;
	readonly derived_cash_total: string;
	readonly snapshot_cash_total: string;
	readonly reconciles: boolean;
}

export interface ManualAccountLedger {
	readonly account: ManualAccount;
	readonly cash_flow: CashFlowDecomposition;
	readonly events: readonly ManualAccountEvent[];
	readonly ledger_revision: ManualLedgerRevision;
	readonly snapshot: ManualPortfolioSnapshot;
}

export interface ManualHistoryQuality {
	readonly code: string;
	readonly detail: string;
}

export interface ManualHistoryPoint {
	readonly on_date: string;
	readonly valuation_instant: string;
	readonly total_value: string | null;
	readonly cash: string | null;
	readonly external_flow: string;
	readonly period_return: string | null;
	readonly cumulative_return: string | null;
	readonly segment_id: number | null;
	readonly price_time: string | null;
	readonly stale: boolean;
	readonly source_snapshot_ids: readonly string[];
	readonly quality: readonly ManualHistoryQuality[];
}

export type ManualHistoryClosedReason =
	| "range_end"
	| "loss_to_zero"
	| "full_withdrawal"
	| "valuation_gap"
	| "negative_equity";

export interface ManualHistorySegment {
	readonly segment_id: number;
	readonly start_date: string;
	readonly end_date: string;
	readonly start_value: string;
	readonly end_value: string;
	readonly linked_return: string | null;
	readonly closed_reason: ManualHistoryClosedReason;
	readonly quality: readonly ManualHistoryQuality[];
}

export interface ManualAccountHistory {
	readonly data_version_ids: readonly string[];
	readonly data_limitations: readonly string[];
	readonly result_id: string;
	readonly account_id: string;
	readonly currency: "CNY";
	readonly start_date: string;
	readonly end_date: string;
	readonly knowledge_cutoff: string;
	readonly publication_cutoff: string;
	readonly source_snapshot_ids: readonly string[];
	readonly ledger_revision: ManualLedgerRevision;
	readonly method: string;
	readonly valuation_policy_version: string;
	readonly points: readonly ManualHistoryPoint[];
	readonly segments: readonly ManualHistorySegment[];
	readonly risk: AccountRisk;
}

export interface ManualHistoryQueryIdentity {
	readonly start_date: string;
	readonly end_date: string;
	readonly as_of_date?: string;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE";
	readonly knowledge_cutoff?: string;
	readonly publication_cutoff?: string;
	readonly data_version_ids: readonly string[];
	readonly ledger_event_count: number;
	readonly ledger_hash: string;
}

/** PAPER history shares the exact wire shape; its query identity also pins the session. */
export type PaperAccountHistory = ManualAccountHistory;
export type PaperHistoryQueryIdentity = ManualHistoryQueryIdentity & {
	readonly session_id: string;
};

/** One segment's server-derived risk metrics; null means not computable（票 777）. */
export interface AccountRiskSegment {
	readonly segment_id: number;
	readonly start_date: string;
	readonly end_date: string;
	readonly point_count: number;
	/** Length of the initial contiguous known chain that index metrics cover. */
	readonly chain_point_count: number;
	readonly return_count: number;
	readonly annualized_volatility: string | null;
	readonly max_drawdown: string | null;
	readonly max_drawdown_peak_date: string | null;
	readonly max_drawdown_trough_date: string | null;
	readonly window_return: string | null;
}

/** Honest risk summary over one history window（票 777）; decimal fractions. */
export interface AccountRisk {
	readonly risk_policy_version: string;
	readonly point_count: number;
	readonly valued_point_count: number;
	readonly gap_day_count: number;
	readonly gap_day_ratio: string | null;
	readonly segment_count: number;
	readonly window_twr: string | null;
	readonly window_twr_reason: string | null;
	readonly segments: readonly AccountRiskSegment[];
}

export interface ModelHistoryTarget {
	readonly signal_date: string;
	readonly artifact_id: string;
	readonly checksum: string;
}

export interface ModelHistory {
	readonly data_version_ids: readonly string[];
	readonly data_limitations: readonly string[];
	readonly result_id: string;
	readonly strategy_id: string;
	readonly currency: "CNY";
	readonly start_date: string;
	readonly end_date: string;
	readonly initial_capital: string;
	readonly knowledge_cutoff: string;
	readonly publication_cutoff: string;
	readonly empty_reason: string | null;
	readonly targets: readonly ModelHistoryTarget[];
	readonly method: string;
	readonly valuation_policy_version: string;
	readonly points: readonly ManualHistoryPoint[];
	readonly segments: readonly ManualHistorySegment[];
	readonly risk: AccountRisk;
}

export type ComparisonLegKind = "model" | "paper" | "manual";

/** Leg kinds carrying values; since 票 777 absent legs stay out of run rows. */
export type PartialLegRecord<Value> = Readonly<Partial<Record<ComparisonLegKind, Value>>>;

/** Leg-card empty_reason marking a kind the request left out（票 777）. */
export const LEG_ABSENT_REASON = "leg_not_declared";

export interface AccountCatalogEntry {
	readonly account_id: string;
	readonly account_kind: string;
	readonly account_name: string;
	readonly currency: "CNY";
	readonly opened_at: string;
	readonly auto_follow?: boolean | undefined;
	readonly bound_strategy_id?: string | null | undefined;
	readonly bound_strategy_name?: string | null | undefined;
	readonly latest_session_id?: string | null | undefined;
	readonly latest_session_status?: string | null | undefined;
	readonly latest_session_trade_date?: string | null | undefined;
	readonly ledger_event_count?: number | undefined;
	readonly ledger_hash?: string | null | undefined;
	readonly price_mode?: string | null | undefined;
}

export interface PaperSessionCatalogEntry {
	readonly session_id: string;
	readonly account_id: string;
	readonly strategy_id: string;
	readonly trade_date: string;
	readonly status: "created" | "running" | "paused";
	readonly revision: number;
	readonly created_at: string;
	readonly updated_at: string;
}

export interface HistoryComparisonLeg {
	readonly kind: ComparisonLegKind;
	readonly result_id: string;
	readonly currency: "CNY";
	readonly empty_reason: string | null;
	readonly point_count: number;
	readonly valued_point_count: number;
	readonly gap_count: number;
	readonly segment_count: number;
	readonly first_valued_date: string | null;
	readonly last_valued_date: string | null;
	readonly ledger_revision: ManualLedgerRevision | null;
	readonly target_count: number | null;
}

export interface HistoryComparisonRunPoint {
	readonly on_date: string;
	readonly growth: PartialLegRecord<string>;
	readonly assets: PartialLegRecord<string>;
}

export interface HistoryComparisonRun {
	readonly start_date: string;
	readonly end_date: string;
	readonly point_count: number;
	readonly points: readonly HistoryComparisonRunPoint[];
	readonly window_returns: PartialLegRecord<string | null>;
}

export type HistoryComparisonStatus = "comparable" | "single_common_point" | "incomparable";

export interface HistoryComparisonBenchmarkPoint {
	readonly on_date: string;
	readonly growth: string | null;
}

export interface HistoryComparisonBenchmarkRun {
	readonly start_date: string;
	readonly end_date: string;
	readonly window_return: string | null;
	readonly points: readonly HistoryComparisonBenchmarkPoint[];
}

export interface HistoryComparisonBenchmark {
	readonly symbol: string;
	readonly type: "price";
	readonly currency: "CNY";
	readonly empty_reason: string | null;
	readonly runs: readonly HistoryComparisonBenchmarkRun[];
}

export interface HistoryComparison {
	readonly data_version_ids: readonly string[];
	readonly data_limitations: readonly string[];
	readonly result_id: string;
	readonly strategy_id: string;
	readonly paper_account_id: string;
	readonly paper_session_id: string;
	readonly manual_account_id: string;
	readonly model_initial_capital: string;
	readonly currency: "CNY";
	readonly method: string;
	readonly valuation_policy_version: string;
	readonly comparison_policy_version: string;
	readonly status: HistoryComparisonStatus;
	readonly empty_reason: string | null;
	readonly start_date: string;
	readonly end_date: string;
	readonly knowledge_cutoff: string;
	readonly publication_cutoff: string;
	readonly runs: readonly HistoryComparisonRun[];
	readonly legs: readonly HistoryComparisonLeg[];
	readonly benchmark: HistoryComparisonBenchmark | null;
}

export interface ManualAccountReceipt {
	readonly account: ManualAccount;
	readonly event: ManualAccountEvent | null;
	readonly status: "created" | "replayed";
}

export interface CreatePaperAccountRequest {
	account_id: string;
	currency: "CNY";
	idempotency_key: string;
	initial_cash: number | string;
	name: string;
	opened_at: string;
	trade_date: string;
}

export interface CreatePaperSessionRequest {
	account_id: string;
	idempotency_key?: string | null;
	session_id?: string | null;
	start_immediately: boolean;
	strategy_id?: string | null;
	trade_date: string;
}

export interface PaperFillAssumptionRequest {
	assumption_id: string;
	reference_price_field: "open" | "close";
	slippage_bps: number;
	version: number;
}

export interface PaperMarketSnapshotRequest {
	amount: number;
	avg_volume_20d?: number | null;
	close: number;
	dataset_id: string;
	high: number;
	is_suspended: boolean;
	limit_down?: number | null;
	limit_up?: number | null;
	low: number;
	observed_at: string;
	open: number;
	prev_close: number;
	as_of_date?: string;
	phase?: "PRE_OPEN" | "POST_CLOSE";
	publication_cutoff?: string;
	source: string;
	source_snapshot_id: string;
	volume: number;
}

export interface PaperInstrumentRulesRequest {
	asset_class: string;
	board_segment: string;
	commission_rate: number;
	currency: "CNY";
	exchange: string;
	lifecycle_state: string;
	lot_size: number;
	min_order_quantity: number;
	min_commission: number;
	multiplier: number;
	price_limit_rate: number | null;
	settlement_cycle: number;
	stamp_duty_rate: number;
	tick_size: number;
	transfer_fee_rate: number;
}

export interface OperatePaperOrderRequest {
	assumption: PaperFillAssumptionRequest;
	decision_at: string;
	execution_at: string;
	idempotency_key: string;
	instrument_id: number;
	market: PaperMarketSnapshotRequest;
	order_id: string;
	order_type: "market" | "limit";
	price?: number | null;
	quantity: number;
	rules: PaperInstrumentRulesRequest;
	settlement_date: string;
	side: "buy" | "sell";
	trade_date: string;
}

export interface PausePaperSessionRequest {
	idempotency_key: string;
	reason: string;
}

export interface ReconcilePaperSessionRequest {
	idempotency_key: string;
}

export interface RecoverPaperSessionRequest {
	idempotency_key: string;
}

export interface PaperAccountIdentity {
	readonly account_id: string;
	readonly account_kind: "paper";
	readonly currency: "CNY";
	readonly name: string;
	readonly opened_at: string;
}

export interface PaperAccountReceipt {
	readonly account_id: string;
	readonly account_kind: "paper";
	readonly name: string;
	readonly opening_event_id: string | null;
	readonly status: "created" | "replayed";
}

export interface PaperLedgerEvent {
	readonly account_id: string;
	readonly account_kind: "paper";
	readonly actor: string;
	readonly currency: "CNY";
	readonly event_hash: string;
	readonly event_id: string;
	readonly event_type: string;
	readonly external_reference: string | null;
	readonly fees: string;
	readonly gross_amount: string;
	readonly idempotency_key: string;
	readonly instrument_id: number | null;
	readonly net_cash: string;
	readonly note: string;
	readonly price: string;
	readonly quantity: string;
	readonly recorded_at: string;
	readonly settlement_date: string;
	readonly source: "paper_engine";
	readonly tax: string;
	readonly trade_date: string;
}

export interface PaperPortfolioSnapshot {
	readonly account_id: string;
	readonly account_kind: "paper";
	readonly as_of: string;
	readonly cash: AccountCashSnapshot;
	readonly currency: "CNY";
	readonly event_count: number;
	readonly ledger_hash: string;
	readonly positions: readonly AccountPositionSnapshot[];
	readonly realized_pnl: string;
	readonly total_fees: string;
	readonly total_value: string;
	readonly unrealized_pnl: string;
	readonly valuation_complete: boolean;
}

export interface PaperAccountLedger {
	readonly account: PaperAccountIdentity;
	readonly events: readonly PaperLedgerEvent[];
	readonly snapshot: PaperPortfolioSnapshot;
}

export interface PaperSession {
	readonly account_id: string;
	readonly created_at: string;
	readonly pause_reason: string | null;
	readonly revision: number;
	readonly session_id: string;
	readonly status: "created" | "running" | "paused";
	readonly strategy_id: string;
	readonly trade_date: string;
	readonly updated_at: string;
}

export interface PaperFill {
	readonly assumption_hash: string;
	readonly commission: number;
	readonly direction: "buy" | "sell";
	readonly event_time: string;
	readonly fill_id: string;
	readonly fill_price: number;
	readonly instrument_id: number;
	readonly market_lineage_hash: string;
	readonly market_snapshot_hash: string;
	readonly order_id: string;
	readonly quantity: number;
	readonly reference_price: number;
	readonly settlement_date: string;
	readonly slippage: number;
	readonly tax: number;
	readonly total_cost: number;
	readonly trade_date: string;
	readonly transfer_fee: number;
}

export type PaperOrderStatus =
	| "new"
	| "submitted"
	| "partially_filled"
	| "filled"
	| "canceled"
	| "rejected"
	| "invalid";

export type PaperRealityStatus = "filled" | "deferred" | "rejected";

export interface PaperExecutionReceipt {
	readonly execution_id: string;
	readonly fill: PaperFill | null;
	readonly idempotency_key: string;
	readonly ledger_event_id: string | null;
	/** 逐单行情快照来源（票 local-005）：operator-snapshot=人工给定；其余=受管行情源。 */
	readonly market_source: string;
	readonly order_id: string;
	readonly order_status: PaperOrderStatus;
	readonly reality_status: PaperRealityStatus;
	readonly reason: string | null;
	readonly request_hash: string;
	readonly status: "created" | "replayed";
}

export interface PaperReconciliation {
	readonly balanced: boolean;
	readonly checksum: string;
	readonly fill_count: number;
	readonly ledger_fill_count: number;
	readonly order_count: number;
	readonly reconciled_at: string;
	readonly reconciliation_id: string;
	readonly session_id: string;
	readonly trade_date: string;
}

export interface PaperRecoverReceipt {
	readonly idempotency_key: string;
	readonly recovered_execution_count: number;
}

export interface PaperSessionCommandReceipt {
	readonly action: "create" | "start" | "pause";
	readonly session: PaperSession;
	readonly status: "created" | "replayed";
}

export interface PaperSessionRead {
	readonly executions: readonly PaperExecutionReceipt[];
	readonly latest_reconciliation: PaperReconciliation | null;
	readonly session: PaperSession;
}

/** 策略交接会话信号回放的单条建议订单（票 local-006）；仅为建议，执行仍走人工确认提交。 */
export interface PaperSignalSuggestion {
	readonly intent_id: string;
	readonly instrument_id: number;
	readonly direction: string;
	readonly target_weight: number;
	readonly current_weight: number;
	readonly delta_weight: number;
	readonly rounded_quantity: number | null;
	readonly lot_size: number | null;
	readonly reference_price: number | null;
	readonly cash_impact: number | null;
	readonly sizing_readiness: string | null;
	readonly sizing_reason: string | null;
}

export type PaperSignalSuggestionReason =
	| "ok"
	| "no_rebalance"
	| "signal_package_absent"
	| "package_integrity_invalid"
	| "package_ambiguous";

export interface PaperSignalSuggestions {
	readonly session_id: string;
	readonly strategy_id: string;
	readonly version: number;
	readonly signal_date: string;
	readonly reason: PaperSignalSuggestionReason;
	readonly package_artifact_id: string | null;
	readonly package_checksum: string | null;
	readonly suggestions: readonly PaperSignalSuggestion[];
}

export const CONSOLIDATED_MANUAL_ACCOUNT_ID = "ALL_MANUAL" as const;

export function isConsolidatedManualAccountId(accountId: string | null | undefined): boolean {
	return typeof accountId === "string" && accountId.trim() === CONSOLIDATED_MANUAL_ACCOUNT_ID;
}

export function sameSnapshotSet(left: readonly string[], right: readonly string[]): boolean {
	const sortedLeft = [...left].sort();
	const sortedRight = [...right].sort();
	return sortedLeft.length === sortedRight.length && sortedLeft.every((value, index) => value === sortedRight[index]);
}

export function sameInstant(left: string, right: string): boolean {
	const parsedLeft = Date.parse(left);
	const parsedRight = Date.parse(right);
	return Number.isFinite(parsedLeft) && parsedLeft === parsedRight;
}
