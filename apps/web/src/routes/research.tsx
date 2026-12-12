import { createFileRoute, Outlet } from "@tanstack/react-router";

export const Route = createFileRoute("/research")({
	component: ResearchLayout,
	staticData: { title: "研究" },
});

/**
 * Research domain layout.
 * Persistent 36px sub-navigation is provided by WorkspaceShell's DomainSubNav
 * for all Research routes, ensuring zero orphan routes and consistent reachability.
 */
function ResearchLayout() {
	return (
		<div className="flex min-h-full flex-col">
			<div className="min-h-0 flex-1">
				<Outlet />
			</div>
		</div>
	);
}
