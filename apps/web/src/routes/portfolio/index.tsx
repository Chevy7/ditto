import { createFileRoute, redirect } from "@tanstack/react-router";

export const Route = createFileRoute("/portfolio/")({
	beforeLoad: () => {
		throw redirect({
			to: "/portfolio/accounts",
			search: { tab: "manual", account_id: undefined, session_id: undefined },
		});
	},
	staticData: { title: "组合工作台" },
});
