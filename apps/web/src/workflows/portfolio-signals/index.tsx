import { SignalsPage, type SignalsPageProps } from "@/features/portfolio";
import { useSystemDataHealth } from "@/features/system";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

export function PortfolioSignalsWorkflow(props: Omit<SignalsPageProps, "signalHealth" | "renderQuickChartSplit">) {
	const health = useSystemDataHealth();
	return (
		<SignalsPage
			{...props}
			signalHealth={health.isSuccess ? health.data : undefined}
			renderQuickChartSplit={({ children, open, target, onClose, returnFocusEl }) => (
				<LinkedQuickChartWorkflow open={open} target={target} onClose={onClose} returnFocusEl={returnFocusEl}>
					{children}
				</LinkedQuickChartWorkflow>
			)}
		/>
	);
}
