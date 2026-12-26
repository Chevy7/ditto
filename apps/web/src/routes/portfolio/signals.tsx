import { createFileRoute } from "@tanstack/react-router";
import { SignalsPage, type SignalsViewMode } from "@/features/portfolio";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

export interface SignalsRouteSearch {
	readonly mode?: SignalsViewMode;
	readonly signal_id?: string;
	readonly account_id?: string;
	readonly signal_date?: string;
}

function parseMode(val: unknown): SignalsViewMode | undefined {
	return val === "browse" || val === "verify" || val === "batch" ? val : undefined;
}

export const Route = createFileRoute("/portfolio/signals")({
	validateSearch: (search: Record<string, unknown>): SignalsRouteSearch => {
		const mode = parseMode(search["mode"]);
		const id = search["signal_id"];
		const account = search["account_id"];
		const date = search["signal_date"];
		return {
			...(mode ? { mode } : {}),
			...(typeof id === "string" &&
			id.trim() &&
			typeof account === "string" &&
			account.trim() &&
			typeof date === "string" &&
			isValidIsoCalendarDate(date)
				? { signal_id: id, signal_date: date, account_id: account }
				: {}),
		};
	},
	component: SignalsRouteComponent,
});

function SignalsRouteComponent() {
	const search = Route.useSearch();
	const navigate = Route.useNavigate();
	return (
		<SignalsPage
			key={JSON.stringify([search.signal_date, search.signal_id, search.account_id])}
			receipt={
				search.signal_id && search.signal_date && search.account_id
					? { signalId: search.signal_id, signalDate: search.signal_date, accountId: search.account_id }
					: undefined
			}
			initialViewMode={search.mode ?? "verify"}
			onViewModeChange={(mode) => {
				void navigate({
					search: (prev: SignalsRouteSearch) => ({ ...prev, mode }),
					replace: true,
				});
			}}
			renderQuickChartSplit={({ children, open, target, onClose, returnFocusEl }) => (
				<LinkedQuickChartWorkflow open={open} target={target} onClose={onClose} returnFocusEl={returnFocusEl}>
					{children}
				</LinkedQuickChartWorkflow>
			)}
		/>
	);
}
