import type { components } from "@/api/generated/schema";
import type { DataLineageSummaryViewModel } from "@/components/data";

export type DataLineageSummaryDto = components["schemas"]["DataLineageSummaryResponse"];

export function mapDataLineageDtoToViewModel(
	raw: DataLineageSummaryDto | null | undefined,
): DataLineageSummaryViewModel | null {
	if (!raw) return null;
	return {
		alignedBusinessDate: raw.aligned_business_date ?? null,
		maxLakeGenerationId: raw.max_lake_generation_id,
		referencedDatasetCount: raw.referenced_dataset_count,
		authorityTiers: raw.authority_tiers ?? [],
		emergencyProvenanceDatasets: raw.emergency_provenance_datasets ?? [],
		emergencyProvenanceSources: raw.emergency_provenance_sources ?? [],
		degradedDatasets: raw.degraded_datasets ?? [],
		hasCoreDegradation: Boolean(raw.has_core_degradation),
		macroCarryForwardDays: raw.macro_carry_forward_days ?? null,
	};
}
