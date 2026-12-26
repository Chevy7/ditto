import { createFileRoute } from "@tanstack/react-router";
import { parseSignalSearch, SignalsPage, type SignalsRouteSearch, signalReceipt } from "@/features/portfolio";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

export const Route = createFileRoute("/portfolio/signals")({
	validateSearch: parseSignalSearch,
	component: SignalsRouteComponent,
});

function SignalsRouteComponent() {
	const search = Route.useSearch();
	const navigate = Route.useNavigate();
	if (search.invalid && !search.signal_id)
		return (
			<div role="alert" className="space-y-2 p-4 text-sm">
				<p>来源缺少完整的信号、账户或日期，无法恢复原笔。</p>
				<button
					type="button"
					className="min-h-6 text-(--text-link) underline"
					onClick={() => void navigate({ search: {}, replace: true })}
				>
					重新选择信号
				</button>
			</div>
		);
	return (
		<SignalsPage
			key={JSON.stringify([
				search.signal_date,
				search.signal_id,
				search.account_id,
				search.plan_id,
				search.plan_version,
				search.returnTo,
				search.as_of_date,
				search.phase,
				search.historical,
				search.lake_generation_id,
				search.invalid,
				search.strategy,
				search.netted,
				search.auction,
				search.basket,
				search.review_key,
				search.queue_count,
				search.queue_preview,
			])}
			receipt={signalReceipt(search)}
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
