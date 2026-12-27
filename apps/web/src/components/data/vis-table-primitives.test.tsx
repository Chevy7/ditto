import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
	FatTailHistogram,
	MaeMfeScatterPlot,
	RankTrajectoryCell,
	resolveVerticalLabelPositions,
	ShareConservationBar,
	StopDistanceBullet,
	ZeroAxisContributionBar,
} from "./index";

describe("V15 vis-primitives & table-primitives", () => {
	it("resolveVerticalLabelPositions enforces minGap, bottom pull-back, and even overflow distribution (B8)", () => {
		expect(
			resolveVerticalLabelPositions([{ desiredY: 30 }, { desiredY: 80 }], { minY: 26, maxY: 114, minGap: 13 }),
		).toEqual([30, 80]);
		expect(
			resolveVerticalLabelPositions([{ desiredY: 110 }, { desiredY: 111 }, { desiredY: 112 }], {
				minY: 26,
				maxY: 114,
				minGap: 13,
				overflowMode: "even",
			}),
		).toEqual([88, 101, 114]);
		expect(
			resolveVerticalLabelPositions([{ desiredY: 10 }, { desiredY: 11 }, { desiredY: 12 }, { desiredY: 13 }], {
				minY: 0,
				maxY: 30,
				minGap: 20,
				overflowMode: "even",
			}),
		).toEqual([0, 10, 20, 30]);
	});

	it("renders FatTailHistogram with VaR/CVaR markers and keyboard roving focus", () => {
		const sample = [-0.032, -0.025, -0.018, -0.012, -0.005, 0.001, 0.004, 0.008, 0.014, 0.021, 0.029];
		render(<FatTailHistogram returns={sample} var95={-0.021} cvar99={-0.03} cornishFisherVar95={-0.024} />);
		expect(screen.getByTestId("fat-tail-histogram")).toBeInTheDocument();
		const firstBar = screen.getByTestId("fat-tail-bin-0");
		fireEvent.keyDown(firstBar, { key: "ArrowRight" });
		expect(screen.getByTestId("fat-tail-histogram-readout")).toBeInTheDocument();
	});

	it("renders MaeMfeScatterPlot and selects points on click and ArrowRight", () => {
		const onSelect = vi.fn();
		render(
			<MaeMfeScatterPlot
				onSelectPoint={onSelect}
				points={[
					{ id: "t1", label: "中芯国际", maePct: 1.2, mfePct: 3.4, rMultiple: 1.5 },
					{ id: "t2", label: "韦尔股份", maePct: 2.8, mfePct: 0.9, rMultiple: -0.8 },
				]}
			/>,
		);
		const first = screen.getByTestId("mae-mfe-point-t1");
		const second = screen.getByTestId("mae-mfe-point-t2");
		first.focus();
		expect(onSelect).not.toHaveBeenCalled();
		fireEvent.keyDown(first, { key: "ArrowRight" });
		expect(second).toHaveFocus();
		expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({ id: "t2" }), second);
		onSelect.mockClear();
		first.focus();
		expect(onSelect).not.toHaveBeenCalled();
		fireEvent.keyDown(first, { key: "Enter" });
		expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({ id: "t1" }), first);
		fireEvent.click(second);
		expect(onSelect).toHaveBeenLastCalledWith(expect.objectContaining({ id: "t2" }), second);
	});

	it("renders all 4 table micro-primitives cleanly", () => {
		const { container } = render(
			<div>
				<ZeroAxisContributionBar value={5568} maxAbs={6000} label="+¥5,568" />
				<RankTrajectoryCell previousRank={14} currentRank={1} buyLineK1={10} exitLineK2={30} />
				<StopDistanceBullet distancePct={2.7} />
				<ShareConservationBar plannedShares={700} bookedShares={300} confirmedPendingShares={200} draftShares={100} />
			</div>,
		);
		expect(container.querySelector('[data-slot="zero-axis-contribution-bar"]')).not.toBeNull();
		expect(container.querySelector('[data-slot="rank-trajectory-cell"][data-crossing="enter"]')).not.toBeNull();
		expect(container.querySelector('[data-slot="stop-distance-bullet"][data-status="warn"]')).not.toBeNull();
		expect(container.querySelector('[data-slot="share-conservation-bar"]')).not.toBeNull();
	});
});
