/**
 * Zero-dependency fixed-point decimal arithmetic (`BigInt` backed, scale = 1e6)
 * for client-side quantitative what-if (`◇ 试算`) calculations: prices, shares,
 * notional value, 1R stop-loss risk, exposure ratio, and A-share lot rounding.
 *
 * Eliminates IEEE-754 floating-point drift (e.g. `96.45 * 1600`, `1.10% - 1.00%`,
 * `0.1 + 0.2`) so simulated numbers reconcile identically with backend decimal ledgers.
 */

const SCALE_DIGITS = 6;
const SCALE = 1_000_000n;

function pow10(n: number): bigint {
	let result = 1n;
	for (let i = 0; i < n; i += 1) {
		result *= 10n;
	}
	return result;
}

function divRoundHalfUp(numerator: bigint, denominator: bigint): bigint {
	if (denominator === 0n) return 0n;
	const negative = numerator < 0n !== denominator < 0n;
	const absNum = numerator < 0n ? -numerator : numerator;
	const absDen = denominator < 0n ? -denominator : denominator;
	const quotient = absNum / absDen;
	const remainder = absNum % absDen;
	const rounded = remainder * 2n >= absDen ? quotient + 1n : quotient;
	return negative ? -rounded : rounded;
}

export class QuantDecimal {
	/** Scaled integer representing `value * 10^6`. */
	readonly scaled: bigint;

	private constructor(scaled: bigint) {
		this.scaled = scaled;
	}

	static readonly ZERO = new QuantDecimal(0n);
	static readonly ONE = new QuantDecimal(SCALE);

	static from(input: number | string | QuantDecimal | null | undefined): QuantDecimal {
		if (input instanceof QuantDecimal) return input;
		if (input === null || input === undefined) return QuantDecimal.ZERO;
		if (typeof input === "number") {
			if (!Number.isFinite(input)) return QuantDecimal.ZERO;
			// Use fixed 8-digit string to avoid scientific notation & capture exact decimals.
			return QuantDecimal.parseString(input.toFixed(8));
		}
		const trimmed = input.trim().replaceAll(",", "");
		if (!trimmed) return QuantDecimal.ZERO;
		return QuantDecimal.parseString(trimmed);
	}

	private static parseString(raw: string): QuantDecimal {
		const normalized = raw.trim();
		const match = /^([+-]?)(\d+)(?:\.(\d*))?$/u.exec(normalized);
		if (!match) {
			const fallback = Number(normalized);
			if (!Number.isFinite(fallback)) return QuantDecimal.ZERO;
			return QuantDecimal.parseString(fallback.toFixed(8));
		}
		const sign = match[1] === "-" ? -1n : 1n;
		const intPart = BigInt(match[2] ?? "0");
		const fracRaw = match[3] ?? "";
		let scaledFrac: bigint;
		if (fracRaw.length <= SCALE_DIGITS) {
			scaledFrac = BigInt(fracRaw.padEnd(SCALE_DIGITS, "0"));
		} else {
			const kept = BigInt(fracRaw.slice(0, SCALE_DIGITS));
			const nextDigit = Number(fracRaw[SCALE_DIGITS] ?? "0");
			scaledFrac = nextDigit >= 5 ? kept + 1n : kept;
		}
		return new QuantDecimal(sign * (intPart * SCALE + scaledFrac));
	}

	add(other: number | string | QuantDecimal): QuantDecimal {
		return new QuantDecimal(this.scaled + QuantDecimal.from(other).scaled);
	}

	sub(other: number | string | QuantDecimal): QuantDecimal {
		return new QuantDecimal(this.scaled - QuantDecimal.from(other).scaled);
	}

	mul(other: number | string | QuantDecimal): QuantDecimal {
		const rhs = QuantDecimal.from(other);
		return new QuantDecimal(divRoundHalfUp(this.scaled * rhs.scaled, SCALE));
	}

	div(other: number | string | QuantDecimal): QuantDecimal {
		const rhs = QuantDecimal.from(other);
		if (rhs.scaled === 0n) return QuantDecimal.ZERO;
		return new QuantDecimal(divRoundHalfUp(this.scaled * SCALE, rhs.scaled));
	}

	abs(): QuantDecimal {
		return this.scaled < 0n ? new QuantDecimal(-this.scaled) : this;
	}

	neg(): QuantDecimal {
		return new QuantDecimal(-this.scaled);
	}

	max(other: number | string | QuantDecimal): QuantDecimal {
		const rhs = QuantDecimal.from(other);
		return this.scaled >= rhs.scaled ? this : rhs;
	}

	min(other: number | string | QuantDecimal): QuantDecimal {
		const rhs = QuantDecimal.from(other);
		return this.scaled <= rhs.scaled ? this : rhs;
	}

	gt(other: number | string | QuantDecimal): boolean {
		return this.scaled > QuantDecimal.from(other).scaled;
	}

	gte(other: number | string | QuantDecimal): boolean {
		return this.scaled >= QuantDecimal.from(other).scaled;
	}

	lt(other: number | string | QuantDecimal): boolean {
		return this.scaled < QuantDecimal.from(other).scaled;
	}

	lte(other: number | string | QuantDecimal): boolean {
		return this.scaled <= QuantDecimal.from(other).scaled;
	}

	eq(other: number | string | QuantDecimal): boolean {
		return this.scaled === QuantDecimal.from(other).scaled;
	}

	isZero(): boolean {
		return this.scaled === 0n;
	}

	round(decimals = 2): QuantDecimal {
		const clamped = Math.max(0, Math.min(SCALE_DIGITS, Math.trunc(decimals)));
		const factor = pow10(SCALE_DIGITS - clamped);
		return new QuantDecimal(divRoundHalfUp(this.scaled, factor) * factor);
	}

	/** A rounded quotient can cross the next order boundary. */
	wholeUnitsAt(price: number | string | QuantDecimal): number {
		const unit = QuantDecimal.from(price);
		if (unit.scaled <= 0n || this.scaled <= 0n) return 0;
		return Number(this.scaled / unit.scaled);
	}

	floorToStep(step: number | string | QuantDecimal): QuantDecimal {
		const s = QuantDecimal.from(step);
		if (s.scaled <= 0n) return this;
		if (this.scaled >= 0n) {
			return new QuantDecimal((this.scaled / s.scaled) * s.scaled);
		}
		const absDiv = (-this.scaled + s.scaled - 1n) / s.scaled;
		return new QuantDecimal(-absDiv * s.scaled);
	}

	toNumber(): number {
		return Number(this.scaled) / Number(SCALE);
	}

	toFixed(decimals = 2): string {
		const clamped = Math.max(0, Math.min(SCALE_DIGITS, Math.trunc(decimals)));
		const rounded = this.round(clamped);
		const negative = rounded.scaled < 0n;
		const absScaled = negative ? -rounded.scaled : rounded.scaled;
		const intPart = absScaled / SCALE;
		if (clamped === 0) {
			return `${negative && intPart > 0n ? "-" : ""}${intPart.toString()}`;
		}
		const fracDigits = (absScaled % SCALE).toString().padStart(SCALE_DIGITS, "0").slice(0, clamped);
		return `${negative && absScaled > 0n ? "-" : ""}${intPart.toString()}.${fracDigits}`;
	}
}

export interface PreTradeRiskSimulation {
	readonly notional: QuantDecimal;
	readonly riskPerShare: QuantDecimal;
	readonly stopLossRisk: QuantDecimal;
	readonly riskRatio: QuantDecimal;
	readonly riskPct: QuantDecimal;
	readonly maxAllowedShares: number;
	readonly budgetCny: QuantDecimal;
	readonly excessRiskCny: QuantDecimal;
	readonly isOverBudget: boolean;
}

/**
 * Deterministic fixed-point 1R pre-trade simulation for A-share equities & ETFs.
 * Uses board-aware minimum & increment rules (STAR 200+1, BSE 100+1, Main/ChiNext/ETF 100+100).
 */
export function simulatePreTrade1R(params: {
	readonly entryPrice: number | string;
	readonly stopPrice: number | string;
	readonly shares: number;
	readonly navCny: number | string;
	readonly maxRiskRatio?: number | string;
	readonly lotSize?: number;
	readonly buyStepQty?: number;
	readonly instrumentCode?: string | null | undefined;
	readonly board?: string | null | undefined;
}): PreTradeRiskSimulation {
	const rules =
		params.instrumentCode || params.board ? resolveBoardLotRules(params.instrumentCode, params.board) : null;
	const entry = QuantDecimal.from(params.entryPrice);
	const stop = QuantDecimal.from(params.stopPrice);
	const qty = QuantDecimal.from(Math.max(0, Math.trunc(params.shares)));
	const nav = QuantDecimal.from(params.navCny);
	const maxRatio = QuantDecimal.from(params.maxRiskRatio ?? 0.01);
	const minBuyQty = Math.max(1, Math.trunc(params.lotSize ?? rules?.minBuyQty ?? 100));
	const stepQty = Math.max(1, Math.trunc(params.buyStepQty ?? rules?.buyStepQty ?? minBuyQty));

	const notional = entry.mul(qty).round(2);
	const riskPerShare = entry.sub(stop).max(0);
	const stopLossRisk = riskPerShare.mul(qty).round(2);
	const riskRatio = nav.gt(0) ? stopLossRisk.div(nav) : QuantDecimal.ZERO;
	const riskPct = riskRatio.mul(100);
	const budgetCny = nav.mul(maxRatio).round(2);
	const excessRiskCny = stopLossRisk.sub(budgetCny).max(0).round(2);
	const isOverBudget = stopLossRisk.gt(budgetCny);

	let maxAllowedShares = 0;
	if (riskPerShare.gt(0) && budgetCny.gt(0)) {
		const rawMax = budgetCny.wholeUnitsAt(riskPerShare);
		maxAllowedShares = floorSharesToLot(rawMax, minBuyQty, stepQty);
	}

	return {
		notional,
		riskPerShare,
		stopLossRisk,
		riskRatio,
		riskPct,
		maxAllowedShares,
		budgetCny,
		excessRiskCny,
		isOverBudget,
	};
}

export interface BoardLotRules {
	readonly minBuyQty: number;
	readonly buyStepQty: number;
	readonly isStarBoard: boolean;
	readonly isBseBoard: boolean;
	readonly priceIncrement: number;
}

/**
 * Synchronous local preview mirror of `ditto_kernel.microstructure` lot & tick rules.
 * Authoritative sizing, risk checks, and orders always validate on the server.
 */
export function resolveBoardLotRules(instrumentCode?: string | null, board?: string | null): BoardLotRules {
	const code = (instrumentCode ?? "").trim().toUpperCase();
	const upperBoard = (board ?? "").trim().toUpperCase();
	const isConvertibleBond =
		upperBoard === "CB" || upperBoard === "BOND" || /^(?:11|12)\d{4}(?:\.(?:SH|SZ))?$/u.test(code);
	if (isConvertibleBond) {
		return { minBuyQty: 10, buyStepQty: 10, isStarBoard: false, isBseBoard: false, priceIncrement: 0.001 };
	}
	const isStarBoard = upperBoard === "STAR" || code.startsWith("688") || code.startsWith("689");
	const isBseBoard =
		upperBoard === "BSE" ||
		code.endsWith(".BJ") ||
		code.startsWith("8") ||
		code.startsWith("4") ||
		code.startsWith("920");
	const isEtf = upperBoard === "ETF" || /^(?:51|56|58|15|16)\d{4}(?:\.(?:SH|SZ))?$/u.test(code);
	if (isStarBoard) {
		return { minBuyQty: 200, buyStepQty: 1, isStarBoard: true, isBseBoard: false, priceIncrement: 0.01 };
	}
	if (isBseBoard) {
		return { minBuyQty: 100, buyStepQty: 1, isStarBoard: false, isBseBoard: true, priceIncrement: 0.01 };
	}
	return {
		minBuyQty: 100,
		buyStepQty: 100,
		isStarBoard: false,
		isBseBoard: false,
		priceIncrement: isEtf ? 0.001 : 0.01,
	};
}

/** Snap a buy share quantity using board minimum and increment (STAR 200+1, BSE 100+1, else 100+100). */
export function floorSharesToLot(shares: number, lotSize = 100, buyStepQty?: number): number {
	const minBuy = Math.max(1, Math.trunc(lotSize));
	const step = Math.max(1, Math.trunc(buyStepQty ?? minBuy));
	const safeShares = Math.max(0, Math.trunc(shares));
	if (safeShares < minBuy) return 0;
	return minBuy + Math.floor((safeShares - minBuy) / step) * step;
}
