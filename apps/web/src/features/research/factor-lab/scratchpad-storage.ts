import type { AssetClassParam, CombineMethodParam, StrategyBlock2Draft } from "../api/factor-lab";

export const SCRATCHPAD_STORAGE_KEY = "ditto.factor-lab-scratchpad.v1";
export const STRATEGY_BLOCK2_DRAFT_STORAGE_KEY = "ditto.strategy-block2-draft.v1";
export const MAX_SCRATCHPAD_ENTRIES = 20;

export interface ScratchpadEntry {
	readonly id: string;
	readonly timestamp: string;
	readonly expression: string;
	readonly assetClass: AssetClassParam;
	readonly holdingPeriod: number;
	readonly meanRankIc: number;
	readonly icIr: number;
	readonly longOnlyNetExcessAnnual: number;
	readonly avgTopTurnover: number;
	readonly elapsedMs: number;
}

function isValidCombineMethod(value: unknown): value is CombineMethodParam {
	return value === "equal_weight" || value === "icir_weighted" || value === "sequential_orthogonalize";
}

function isValidAssetClass(value: unknown): value is AssetClassParam {
	return value === "stock" || value === "etf";
}

export function loadScratchpadHistory(): readonly ScratchpadEntry[] {
	if (typeof window === "undefined") return [];
	try {
		const raw = window.localStorage.getItem(SCRATCHPAD_STORAGE_KEY);
		if (!raw) return [];
		const parsed = JSON.parse(raw) as unknown;
		if (!Array.isArray(parsed)) return [];
		return parsed
			.filter((item): item is ScratchpadEntry => {
				if (typeof item !== "object" || item === null) return false;
				const rec = item as Record<string, unknown>;
				return (
					typeof rec["id"] === "string" &&
					typeof rec["expression"] === "string" &&
					isValidAssetClass(rec["assetClass"]) &&
					typeof rec["holdingPeriod"] === "number"
				);
			})
			.slice(0, MAX_SCRATCHPAD_ENTRIES);
	} catch {
		return [];
	}
}

export function pushScratchpadEntry(entry: ScratchpadEntry): readonly ScratchpadEntry[] {
	const existing = loadScratchpadHistory();
	const next = [entry, ...existing.filter((item) => item.id !== entry.id)].slice(0, MAX_SCRATCHPAD_ENTRIES);
	if (typeof window !== "undefined") {
		try {
			window.localStorage.setItem(SCRATCHPAD_STORAGE_KEY, JSON.stringify(next));
		} catch {
			// Ignore storage quota errors.
		}
	}
	return next;
}

export function saveStrategyBlock2Draft(draft: StrategyBlock2Draft): void {
	if (typeof window === "undefined") return;
	try {
		window.localStorage.setItem(STRATEGY_BLOCK2_DRAFT_STORAGE_KEY, JSON.stringify(draft));
	} catch {
		// Ignore storage quota errors.
	}
}

export function readStrategyBlock2Draft(): StrategyBlock2Draft | null {
	if (typeof window === "undefined") return null;
	try {
		const raw = window.localStorage.getItem(STRATEGY_BLOCK2_DRAFT_STORAGE_KEY);
		if (!raw) return null;
		const parsed = JSON.parse(raw) as unknown;
		if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
		const rec = parsed as Record<string, unknown>;
		if (
			!isValidCombineMethod(rec["combineMethod"]) ||
			!isValidAssetClass(rec["assetClass"]) ||
			typeof rec["holdingPeriod"] !== "number" ||
			typeof rec["compositeExpression"] !== "string" ||
			!Array.isArray(rec["factors"])
		) {
			return null;
		}
		const factors = rec["factors"].filter(
			(f): f is { readonly name: string; readonly expression: string; readonly weight: number } =>
				typeof f === "object" &&
				f !== null &&
				typeof (f as Record<string, unknown>)["name"] === "string" &&
				typeof (f as Record<string, unknown>)["expression"] === "string" &&
				typeof (f as Record<string, unknown>)["weight"] === "number",
		);
		return {
			combineMethod: rec["combineMethod"],
			assetClass: rec["assetClass"],
			holdingPeriod: rec["holdingPeriod"],
			compositeExpression: rec["compositeExpression"],
			factors,
		};
	} catch {
		return null;
	}
}
