import type { ReactElement } from "react";
import {
	type InstrumentHubSearch,
	type InstrumentHubTab,
	InstrumentHubPage as InstrumentHubView,
	type InstrumentTechnicalDependencies,
	InstrumentTechnicalView as InstrumentTechnicalEvidenceView,
	type InstrumentTechnicalSlotProps,
} from "@/features/instruments";
import { getSelectionRun, selectionKeys } from "@/features/selection";

const technicalDependencies: InstrumentTechnicalDependencies = {
	getSelectionRun,
	selectionRunKey: selectionKeys.run,
};

/** Compose Instrument analysis with Selection; technical snapshots resolve server-side. */
export function InstrumentTechnicalView(props: InstrumentTechnicalSlotProps): ReactElement {
	return <InstrumentTechnicalEvidenceView {...props} dependencies={technicalDependencies} />;
}

function renderTechnical(props: InstrumentTechnicalSlotProps): ReactElement {
	return <InstrumentTechnicalView {...props} />;
}

/** Route-ready Instrument hub whose peer capability wiring stays above features. */
export function InstrumentHubPage({
	search = {},
	onTabChange,
}: {
	readonly search?: InstrumentHubSearch;
	readonly onTabChange?: (nextTab: InstrumentHubTab) => void;
}): ReactElement {
	return (
		<InstrumentHubView renderTechnical={renderTechnical} search={search} {...(onTabChange ? { onTabChange } : {})} />
	);
}
