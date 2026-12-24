import { createFileRoute } from "@tanstack/react-router";
import {
	InstrumentHubPage,
	type InstrumentHubSearch,
	parseInstrumentSearch,
	serializeInstrumentSearch,
} from "@/features/instruments";

export { parseInstrumentSearch, serializeInstrumentSearch };

function InstrumentRoute() {
	const search = Route.useSearch();
	const navigate = Route.useNavigate();
	return (
		<InstrumentHubPage
			search={search}
			onTabChange={(nextTab) => {
				void navigate({
					search: (prev: InstrumentHubSearch) => serializeInstrumentSearch(prev, nextTab) as InstrumentHubSearch,
				});
			}}
		/>
	);
}

export const Route = createFileRoute("/instruments/$id")({
	validateSearch: parseInstrumentSearch,
	component: InstrumentRoute,
});
