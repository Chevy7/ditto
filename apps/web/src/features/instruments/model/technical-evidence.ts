import type { TechnicalAnalysisSnapshot } from "../api/technical-analysis";

export type TechnicalResearchEvidence = {
	readonly instrumentId: string;
	readonly observeDate: string;
	readonly snapshotId: string;
};

/** A failed refresh may leave an older snapshot in cache. Only bind a settled result to its own clock. */
export function technicalResearchEvidence({
	instrumentId,
	observeDate,
	identityReady,
	settled,
	reading,
}: {
	readonly instrumentId: string;
	readonly observeDate: string | null;
	readonly identityReady: boolean;
	readonly settled: boolean;
	readonly reading: TechnicalAnalysisSnapshot | undefined;
}): TechnicalResearchEvidence | null {
	if (
		!identityReady ||
		!settled ||
		!observeDate ||
		!reading?.snapshot_id ||
		reading.instrument_id !== Number(instrumentId) ||
		reading.status === "blocked"
	)
		return null;
	return { instrumentId, observeDate, snapshotId: reading.snapshot_id };
}
