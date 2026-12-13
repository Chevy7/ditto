import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { FactorQuickChartSelection } from "@/features/research";
import type { LinkedQuickChartTarget } from "@/workflows/quick-chart";
import { FactorLabWorkflow } from "./factor-lab-workflow";

const SAMPLE_SELECTION: FactorQuickChartSelection = {
	instrumentId: 510300,
	tsCode: "510300.SH",
	name: "沪深300ETF",
	factorValue: 1.425,
	industry: "宽基ETF",
	circMv: 120_000_000_000,
	close: 4.12,
	pctChange: 0.015,
	latestDate: "2024-11-15",
};

vi.mock("@/features/research", () => ({
	FactorLabPage: ({
		onOpenQuickChart,
	}: {
		readonly onOpenQuickChart?: (selection: FactorQuickChartSelection) => void;
	}) => (
		<button type="button" onClick={() => onOpenQuickChart?.(SAMPLE_SELECTION)}>
			触发因子快图
		</button>
	),
}));

vi.mock("@/workflows/quick-chart", () => ({
	LinkedQuickChartWorkflow: ({
		open,
		target,
		onClose,
		children,
	}: {
		readonly open: boolean;
		readonly target: LinkedQuickChartTarget | null;
		readonly onClose: () => void;
		readonly children: React.ReactNode;
	}) => (
		<div>
			{children}
			{open && target && (
				<div data-testid="factor-quick-chart-mock">
					<span>{target.ticker}</span>
					{target.extraPanels}
					<button type="button" onClick={onClose}>
						关闭因子快图
					</button>
				</div>
			)}
		</div>
	),
}));

describe("FactorLabWorkflow", () => {
	it("opens LinkedQuickChartWorkflow with factor score and risk capsule panel", () => {
		render(<FactorLabWorkflow initialFactor="mom20" initialPreset="etf-slope-r2" initialTab="scratchpad" />);
		fireEvent.click(screen.getByRole("button", { name: "触发因子快图" }));

		expect(screen.getByTestId("factor-quick-chart-mock")).toBeInTheDocument();
		expect(screen.getByTestId("factor-quick-chart-risk-panel")).toHaveTextContent("+1.425");
		expect(screen.getByTestId("factor-quick-chart-risk-panel")).toHaveTextContent("宽基ETF");
		expect(screen.getByTestId("factor-quick-chart-risk-panel")).toHaveTextContent("1200.0 亿");

		fireEvent.click(screen.getByRole("button", { name: "关闭因子快图" }));
		expect(screen.queryByTestId("factor-quick-chart-mock")).not.toBeInTheDocument();
	});
});
