import { hashKey } from "@tanstack/react-query";
import { ApiError, diagnosticRequestId, isRejectedWrite } from "@/api/errors";
import { apiErrorDetail } from "@/lib/api-error-text";
import { hasDraftRevision, type StrategySpecResponse } from "../api/strategy";

type Spec = StrategySpecResponse;
type Block = "universe" | "alpha" | "regime" | "allocation" | "execution";

export interface PendingDraft {
	readonly draft: unknown;
	readonly editable: Spec | null;
}

export function sameDraft(a: Spec, b: Spec) {
	return (
		hasDraftRevision(a) &&
		b.state === "draft" &&
		a.strategy_id === b.strategy_id &&
		a.version === b.version &&
		a.spec_hash === b.spec_hash
	);
}

function record(value: unknown): value is Record<string, unknown> {
	return !!value && typeof value === "object" && !Array.isArray(value);
}

const toggle = (v: unknown) => typeof v === "boolean";
const optionalNumber = (v: unknown) => v === null || Number.isFinite(v);
const choice =
	(...values: string[]) =>
	(v: unknown) =>
		typeof v === "string" && values.includes(v);
type Control = (value: unknown) => boolean;

// A local draft may change only inputs offered by the editor. Compare other
// fields (including masks, filter rules and factor metadata) to the live base.
function editedBlock<T extends Record<string, unknown>>(
	value: unknown,
	base: T,
	controls: Partial<Record<keyof T, Control>>,
): value is T {
	if (!record(value)) return false;
	for (const field of Object.keys(base)) {
		if (!Object.hasOwn(value, field)) return false;
	}
	const fields: Readonly<Record<string, Control | undefined>> = controls;
	for (const [key, item] of Object.entries(value)) {
		const validate: Control | undefined = Object.hasOwn(fields, key) ? fields[key] : undefined;
		if (validate ? !validate(item) : !Object.hasOwn(base, key) || hashKey([item]) !== hashKey([base[key]]))
			return false;
	}
	return true;
}

function editableBlocks(
	draft: Record<string, unknown>,
	base: Spec,
): draft is Record<string, unknown> & Pick<Spec, Block> {
	const factors = (items: unknown) =>
		Array.isArray(items) &&
		items.length === base.alpha.factors.length &&
		base.alpha.factors.every((factor, i) =>
			editedBlock(items[i], factor, items.length === 1 ? { expression: (v) => typeof v === "string" } : {}),
		);
	return (
		editedBlock(draft["universe"], base.universe, {
			asset_class: choice("stock", "etf"),
			min_listing_days: Number.isSafeInteger,
			min_adv_20d: Number.isFinite,
			exclude_st: toggle,
			exclude_suspended: toggle,
			exclude_one_word_limit: toggle,
			exclude_recent_unlock_30d: toggle,
			exclude_recent_holder_reduce_30d: toggle,
			exclude_recent_earnings_loss_30d: toggle,
		}) &&
		editedBlock(draft["alpha"], base.alpha, {
			factors,
			composite_expression: (v) => typeof v === "string",
			combine_method: choice("equal_weight", "ic_weighted", "ic_ir_weighted"),
			standardize: choice("zscore", "rank", "none"),
			top_k: Number.isSafeInteger,
			neutralize_industry: toggle,
			neutralize_size: toggle,
		}) &&
		editedBlock(draft["regime"], base.regime, {
			macro_regime_filter: choice("none", "risk_on_only", "defensive_cash"),
			breadth_min_ratio: optionalNumber,
			trailing_stop_rate: optionalNumber,
			april_small_cap_empty: toggle,
			trailing_stop_mode: choice("none", "hwm_pct", "atr_multiple"),
			trailing_stop_value: optionalNumber,
			target_vol_annual: optionalNumber,
			defensive_asset_instrument_id: (v) => v === null || Number.isSafeInteger(v),
		}) &&
		editedBlock(draft["allocation"], base.allocation, {
			allocation_method: choice(
				"equal_weight",
				"inverse_vol",
				"score_weight",
				"risk_parity",
				"cvxpy_turnover_penalized",
				"cvxpy_cvar",
				"cvxpy_risk_parity",
			),
			rebalance_freq: choice("daily", "weekly", "monthly"),
			max_single_weight: Number.isFinite,
			enter_rank: Number.isSafeInteger,
			exit_rank: Number.isSafeInteger,
			turnover_penalty_lambda: optionalNumber,
			max_industry_weight: optionalNumber,
		}) &&
		editedBlock(draft["execution"], base.execution, {
			price_mode: choice("next_open", "next_vwap", "close"),
			commission_rate: Number.isFinite,
			stamp_duty_rate: Number.isFinite,
			transfer_fee_rate: Number.isFinite,
			base_slippage_bps: Number.isFinite,
			impact_y: Number.isFinite,
			max_adv_participation: Number.isFinite,
		})
	);
}

export function pendingDraft(raw: unknown, base: Spec): PendingDraft | null {
	if (!record(raw) || !record(raw["draft"]) || raw["draft"]["strategy_id"] !== base.strategy_id) return null;
	const draft = raw["draft"];
	if (
		!hasDraftRevision(base) ||
		raw["baseVersion"] !== base.version ||
		raw["baseSpecHash"] !== base.spec_hash ||
		draft["state"] !== "draft" ||
		draft["version"] !== base.version ||
		draft["spec_hash"] !== base.spec_hash ||
		draft["name"] !== base.name ||
		draft["description"] !== base.description ||
		!editableBlocks(draft, base)
	)
		return { draft, editable: null };
	const { universe, alpha, regime, allocation, execution } = draft;
	// The editor changes both expressions together for one factor. A server
	// recipe may legitimately start with different expressions.
	const factor = alpha.factors[0];
	const original = base.alpha.factors[0];
	if (
		alpha.factors.length === 1 &&
		factor &&
		original &&
		factor.expression !== alpha.composite_expression &&
		(factor.expression !== original.expression || alpha.composite_expression !== base.alpha.composite_expression)
	)
		return { draft, editable: null };
	const editable = { ...base, universe, alpha, regime, allocation, execution };
	return hashKey([editable]) === hashKey([base]) ? null : { draft, editable };
}

// Match Python str.strip() for the DSL. It includes NEL and the four
// information separators and, unlike JS trim(), leaves a BOM untouched.
export function trimFormula(text: string) {
	const blank = (ch: string) => /\p{White_Space}/u.test(ch) || (ch >= "\u001c" && ch <= "\u001f");
	let start = 0;
	let end = text.length;
	while (start < end && blank(text.charAt(start))) start++;
	while (end > start && blank(text.charAt(end - 1))) end--;
	return text.slice(start, end);
}

// Match round(value, 10) in RegimeExitBlock. The only binary64 values in [0, 1]
// exactly halfway at ten decimal places are odd multiples of 1 / 2^11.
// For these ties Python picks the even neighbor and toFixed picks the upper.
function normalizedBreadth(value: number) {
	const halves = value * 2 ** 11;
	if (halves % 2 === 1) {
		const lower = Math.floor(value * 1e10);
		return (lower + (lower % 2)) / 1e10;
	}
	return Number(value.toFixed(10));
}

// Compare submitted values, not the key order of the JSON response. Match the
// service's trimming of DSL text and ten-digit precision for market breadth.
function content(spec: Spec) {
	const { name, description, universe, alpha, regime, allocation, execution } = spec;
	const breadth = regime.breadth_min_ratio;
	return hashKey([
		name,
		description,
		universe,
		{
			...alpha,
			composite_expression: trimFormula(alpha.composite_expression),
			factors: alpha.factors.map((f) => ({ ...f, expression: trimFormula(f.expression) })),
		},
		{ ...regime, breadth_min_ratio: typeof breadth === "number" ? normalizedBreadth(breadth) : breadth },
		allocation,
		execution,
	]);
}

export function matchesSavedDraft(base: Spec | undefined, submitted: Spec, receipt: Spec) {
	if (
		!base ||
		!sameDraft(base, submitted) ||
		!receipt ||
		!hasDraftRevision(receipt) ||
		receipt.strategy_id !== submitted.strategy_id ||
		receipt.version !== submitted.version ||
		!editableBlocks(receipt, submitted)
	)
		return false;
	const requested = content(submitted);
	return content(receipt) === requested && (receipt.spec_hash !== base.spec_hash || requested === content(base));
}

export function draftWriteMessage(error: unknown) {
	const id = diagnosticRequestId(error);
	const suffix = id ? " 请求 ID " + id : "";
	if (isRejectedWrite(error)) return "保存被拒绝，" + apiErrorDetail(error) + suffix;
	if (
		error instanceof ApiError ||
		error instanceof TypeError ||
		(error instanceof Error && error.name === "ApiTimeoutError")
	)
		return "保存结果待核对，请重新读取策略后核实。" + suffix;
	return apiErrorDetail(error);
}
