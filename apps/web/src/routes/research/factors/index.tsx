import { createFileRoute } from "@tanstack/react-router";
import { parseFactorLabRouteSearch } from "@/lib/recent-research";
import { FactorLabWorkflow } from "@/workflows/factor-lab";

export const Route = createFileRoute("/research/factors/")({
	validateSearch: parseFactorLabRouteSearch,
	component: FactorLabRouteComponent,
	staticData: { title: "因子实验室" },
});

function FactorLabRouteComponent() {
	const { factor, preset, tab, resume } = Route.useSearch();
	return (
		<FactorLabWorkflow
			{...(factor !== undefined ? { initialFactor: factor } : {})}
			{...(preset !== undefined ? { initialPreset: preset } : {})}
			{...(tab !== undefined ? { initialTab: tab } : {})}
			{...(resume === "1" ? { resumeFromRecent: true } : {})}
		/>
	);
}
