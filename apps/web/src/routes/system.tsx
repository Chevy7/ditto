import { createFileRoute, Outlet } from "@tanstack/react-router";

export const Route = createFileRoute("/system")({
	component: SystemLayout,
});

function SystemLayout() {
	return <Outlet />;
}
