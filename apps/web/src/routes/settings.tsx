import { createFileRoute, redirect } from "@tanstack/react-router";

// Legacy bookmark target: the settings page lives under /system.
export const Route = createFileRoute("/settings")({
	beforeLoad: () => {
		throw redirect({ to: "/system/settings" });
	},
});
