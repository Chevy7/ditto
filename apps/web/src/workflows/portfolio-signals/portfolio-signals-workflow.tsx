import { SignalsPage } from "@/features/portfolio";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

export function PortfolioSignalsWorkflow() {
	return (
		<SignalsPage
			renderQuickChartSplit={({ children, open, target, onClose, returnFocusEl }) => (
				<LinkedQuickChartWorkflow open={open} target={target} onClose={onClose} returnFocusEl={returnFocusEl}>
					{children}
				</LinkedQuickChartWorkflow>
			)}
		/>
	);
}
