import type { ReactElement } from "react";
import {
	type InstrumentHubSearch,
	type InstrumentHubTab,
	InstrumentHubPage as InstrumentHubView,
	type InstrumentTechnicalSlotProps,
	InstrumentTechnicalView,
} from "@/features/instruments";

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
