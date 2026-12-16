import { createFileRoute } from "@tanstack/react-router";
import { SystemSettingsWorkflow } from "@/workflows/system-settings";

export const Route = createFileRoute("/system/settings")({
	component: SystemSettingsWorkflow,
	staticData: { title: "System Settings" },
});
