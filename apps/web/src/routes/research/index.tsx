import { createFileRoute, redirect } from "@tanstack/react-router";

export const Route = createFileRoute("/research/")({
	beforeLoad: () => {
		throw redirect({ to: "/research/factors" });
	},
	staticData: { title: "研究工作区" },
});
