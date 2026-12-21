import { SignalsPage, type SignalsViewMode } from "@/features/portfolio";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

export function PortfolioSignalsWorkflow({
	initialViewMode = "verify",
	onViewModeChange,
}: {
	readonly initialViewMode?: SignalsViewMode;
	readonly onViewModeChange?: (mode: SignalsViewMode) => void;
} = {}) {
	return (
		<SignalsPage
			initialViewMode={initialViewMode}
			{...(onViewModeChange ? { onViewModeChange } : {})}
			renderQuickChartSplit={({ children, open, target, onClose, returnFocusEl }) => (
				<LinkedQuickChartWorkflow open={open} target={target} onClose={onClose} returnFocusEl={returnFocusEl}>
					{children}
				</LinkedQuickChartWorkflow>
			)}
		/>
	);
}
