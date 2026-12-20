import type { components, operations } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import {
	type HistoryComparison,
	LEG_ABSENT_REASON,
	type ModelHistory,
	sameInstant,
	sameSnapshotSet,
} from "./account-models";

export type PortfolioComparisonIdentity = operations["portfolio_get_comparison"]["parameters"]["query"];
export type PortfolioScenarioRequest = components["schemas"]["PortfolioScenarioBody"];
export type PortfolioComparison = components["schemas"]["PortfolioComparisonResponse"];
export type PortfolioScenarioPreview = components["schemas"]["PortfolioScenarioPreviewResponse"];
export type ModelHistoryIdentity = operations["portfolio_get_model_history"]["parameters"]["query"];
export type HistoryComparisonIdentity = operations["portfolio_get_history_comparison"]["parameters"]["query"];
export type { HistoryComparison, ModelHistory } from "./account-models";

function assertComparisonIdentity(identity: PortfolioComparisonIdentity, comparison: PortfolioComparison): void {
	if (comparison.strategy_id !== identity.strategy_id) throw new Error("comparison strategy_id mismatch");
	if (comparison.as_of !== identity.as_of) throw new Error("comparison as_of mismatch");
	if (!sameSnapshotSet(comparison.data_version_ids, identity.data_version_ids)) {
		throw new Error("comparison data version mismatch");
	}
	if (identity.valuation_snapshot_id && comparison.valuation_snapshot_id !== identity.valuation_snapshot_id) {
		throw new Error("comparison valuation snapshot mismatch");
	}
}

export async function fetchPortfolioComparison(identity: PortfolioComparisonIdentity): Promise<PortfolioComparison> {
	const comparison = await apiClient.get("/api/v1/portfolio/comparison", {
		params: { query: identity },
	});
	assertComparisonIdentity(identity, comparison);
	return comparison;
}

export async function fetchModelHistory(identity: ModelHistoryIdentity): Promise<ModelHistory> {
	const result = (await apiClient.get("/api/v1/portfolio/model-history", {
		params: { query: identity },
	})) as unknown as ModelHistory;
	if (!Array.isArray(result.targets) || !Array.isArray(result.points)) {
		throw new Error("model history payload malformed");
	}
	if (!result.result_id.startsWith("model-history:sha256:")) {
		throw new Error("model-history:sha256: prefix required");
	}
	if (
		result.strategy_id !== identity.strategy_id ||
		result.start_date !== identity.start_date ||
		result.end_date !== identity.end_date ||
		!sameSnapshotSet(result.data_version_ids, identity.data_version_ids) ||
		Number(result.initial_capital) !== Number(identity.initial_capital) ||
		!sameInstant(result.knowledge_cutoff, identity.knowledge_cutoff) ||
		!sameInstant(result.publication_cutoff, identity.publication_cutoff)
	) {
		throw new Error("model history identity mismatch");
	}
	return result;
}

export async function fetchHistoryComparison(identity: HistoryComparisonIdentity): Promise<HistoryComparison> {
	const raw = (await apiClient.get("/api/v1/portfolio/history-comparison", {
		params: { query: identity },
	})) as unknown as HistoryComparison;
	const result: HistoryComparison = { ...raw, benchmark: raw.benchmark ?? null };
	if (!result.result_id.startsWith("history-comparison:sha256:")) {
		throw new Error("history-comparison:sha256: prefix required");
	}
	if (Number(result.model_initial_capital) !== Number(identity.model_initial_capital)) {
		throw new Error("history comparison model_initial_capital mismatch");
	}
	if (
		result.strategy_id !== (identity.strategy_id ?? "") ||
		result.paper_account_id !== (identity.paper_account_id ?? "") ||
		result.paper_session_id !== (identity.paper_session_id ?? "") ||
		result.manual_account_id !== (identity.manual_account_id ?? "") ||
		result.start_date !== identity.start_date ||
		result.end_date !== identity.end_date ||
		!sameSnapshotSet(result.data_version_ids, identity.data_version_ids) ||
		!sameInstant(result.knowledge_cutoff, identity.knowledge_cutoff) ||
		!sameInstant(result.publication_cutoff, identity.publication_cutoff)
	) {
		throw new Error("history comparison identity mismatch");
	}
	const declaredKinds = [
		...(identity.strategy_id ? (["model"] as const) : []),
		...(identity.paper_account_id ? (["paper"] as const) : []),
		...(identity.manual_account_id ? (["manual"] as const) : []),
	];
	if (result.legs.length !== 3) {
		throw new Error("history comparison legs count mismatch");
	}
	for (const kind of declaredKinds) {
		const leg = result.legs.find((item) => item.kind === kind);
		if (!leg?.result_id || leg.empty_reason === LEG_ABSENT_REASON) {
			throw new Error(`history comparison declared leg ${kind} missing`);
		}
	}
	if (identity.paper_ledger_hash) {
		const paperLeg = result.legs.find((item) => item.kind === "paper");
		if (
			paperLeg?.ledger_revision?.ledger_hash !== identity.paper_ledger_hash ||
			paperLeg?.ledger_revision?.event_count !== identity.paper_ledger_event_count
		) {
			throw new Error("paper leg ledger_revision mismatch");
		}
	}
	if (identity.manual_ledger_hash) {
		const manualLeg = result.legs.find((item) => item.kind === "manual");
		if (
			manualLeg?.ledger_revision?.ledger_hash !== identity.manual_ledger_hash ||
			manualLeg?.ledger_revision?.event_count !== identity.manual_ledger_event_count
		) {
			throw new Error("manual leg ledger_revision mismatch");
		}
	}
	for (const run of result.runs) {
		if (!Array.isArray(run.points)) throw new Error("history comparison run points malformed");
		for (const point of run.points) {
			for (const kind of declaredKinds) {
				if (point.growth[kind] === undefined) throw new Error(`missing growth entry for ${kind}`);
			}
		}
	}
	if (identity.benchmark_symbol) {
		const bm = result.benchmark;
		if (!bm) throw new Error("declared benchmark missing");
		if (bm.symbol !== identity.benchmark_symbol) throw new Error("benchmark symbol mismatch");
		if (bm.runs.length !== result.runs.length) {
			throw new Error("benchmark runs length must match comparison runs length");
		}
		for (let i = 0; i < bm.runs.length; i++) {
			const bmRun = bm.runs[i];
			const cmpRun = result.runs[i];
			if (!bmRun || !cmpRun || bmRun.start_date !== cmpRun.start_date || bmRun.end_date !== cmpRun.end_date) {
				throw new Error("benchmark run must match the comparison run bounds");
			}
			if (bmRun.points.length !== cmpRun.points.length) {
				throw new Error("benchmark run points length must match comparison run points length");
			}
			for (let j = 0; j < bmRun.points.length; j++) {
				const bmPt = bmRun.points[j];
				const cmpPt = cmpRun.points[j];
				if (!bmPt || !cmpPt || bmPt.on_date !== cmpPt.on_date) {
					throw new Error("benchmark point must align with the comparison run point");
				}
				if (bmPt.growth !== null && !Number.isFinite(Number(bmPt.growth))) {
					throw new Error("benchmark growth must be finite");
				}
			}
		}
	} else if (result.benchmark !== null) {
		throw new Error("unexpected benchmark on undeclared request");
	}
	return result;
}

export interface StrategyOption {
	readonly strategy_id: string;
	readonly name: string;
}

export async function fetchStrategyOptions(): Promise<readonly StrategyOption[]> {
	const payload = await apiClient.get("/api/v1/strategies/v3/specs");
	return payload.strategies.map((entry) => {
		if (typeof entry.name !== "string") throw new Error("strategy option name required");
		return {
			strategy_id: entry.strategy_id,
			name: entry.name,
		};
	});
}

function stripCanonicalPrefix(value: string): string {
	return value.startsWith("canonical:") ? value.slice("canonical:".length) : value;
}

export async function previewPortfolioScenario(request: PortfolioScenarioRequest): Promise<PortfolioScenarioPreview> {
	const preview = await apiClient.post("/api/v1/portfolio/scenario-previews", { body: request });
	if (!sameSnapshotSet(preview.data_version_ids, request.data_version_ids))
		throw new Error("scenario data version mismatch");
	if (preview.baseline_kind !== request.baseline_kind) throw new Error("scenario baseline mismatch");
	if (preview.risk.as_of !== request.as_of) throw new Error("scenario as_of mismatch");
	if (
		!sameSnapshotSet(
			preview.risk.source_snapshot_ids.map(stripCanonicalPrefix),
			request.data_version_ids.map(stripCanonicalPrefix),
		)
	) {
		throw new Error("scenario source snapshot mismatch");
	}
	if (request.valuation_snapshot_id && preview.risk.valuation_snapshot_id !== request.valuation_snapshot_id) {
		throw new Error("scenario valuation snapshot mismatch");
	}
	return preview;
}
