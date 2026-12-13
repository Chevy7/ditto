import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CorrelationMatrixGrid } from "./correlation-matrix-grid";
import { DeviationBar } from "./deviation-bar";
import { MonthlyReturnMatrix } from "./monthly-return-matrix";
import { StageProgressBar } from "./stage-progress-bar";
import { StatHeatmapGrid, statHeatBucket } from "./stat-heatmap-grid";

describe("Semantic data visualization primitives (Batch 2B)", () => {
	it("maps statistical diverging buckets strictly with exact 0 -> zero and null -> none", () => {
		expect(statHeatBucket(null, 1)).toBe("none");
		expect(statHeatBucket(Number.NaN, 1)).toBe("none");
		expect(statHeatBucket(0, 1)).toBe("zero");
		expect(statHeatBucket(0.05, 0.1)).toBe("pos-3");
		expect(statHeatBucket(0.1, 0.1)).toBe("pos-5");
		expect(statHeatBucket(-0.08, 0.1)).toBe("neg-4");
	});

	it("supports full keyboard roving focus and cell selection on StatHeatmapGrid", () => {
		const onSelect = vi.fn();
		render(
			<StatHeatmapGrid
				title="2D 参数高原热图"
				ariaLabel="2D 参数高原热图"
				rowLabels={["w=10", "w=20"]}
				colLabels={["k=5", "k=10"]}
				cells={[
					[
						{ value: 0.5, detail: "Sharpe 0.50" },
						{ value: 0, detail: "Sharpe 0.00" },
					],
					[
						{ value: -0.4, detail: "Sharpe -0.40" },
						{ value: null, detail: "缺失" },
					],
				]}
				activeCell={{ row: 0, col: 0 }}
				onSelectCell={onSelect}
				testId="sweep-grid"
			/>,
		);

		const cell00 = screen.getByTestId("sweep-grid-cell-0-0");
		const cell01 = screen.getByTestId("sweep-grid-cell-0-1");
		const cell11 = screen.getByTestId("sweep-grid-cell-1-1");

		expect(cell00).toHaveAttribute("data-heat", "pos-5");
		expect(cell01).toHaveAttribute("data-heat", "zero");
		expect(cell11).toHaveAttribute("data-heat", "none");

		fireEvent.focus(cell00);
		fireEvent.keyDown(cell00, { key: "ArrowRight" });
		expect(document.activeElement).toBe(cell01);
		fireEvent.keyDown(cell01, { key: "ArrowDown" });
		expect(document.activeElement).toBe(cell11);
		fireEvent.keyDown(cell11, { key: "Enter" });
		expect(onSelect).toHaveBeenCalledWith(1, 1, { value: null, detail: "缺失" });
		fireEvent.keyDown(cell11, { key: "ArrowLeft" });
		expect(document.activeElement).toBe(screen.getByTestId("sweep-grid-cell-1-0"));
		fireEvent.keyDown(screen.getByTestId("sweep-grid-cell-1-0"), { key: "ArrowUp" });
		expect(document.activeElement).toBe(cell00);
		fireEvent.keyDown(cell00, { key: "End" });
		expect(document.activeElement).toBe(cell01);
		fireEvent.keyDown(cell01, { key: "Home" });
		expect(document.activeElement).toBe(cell00);

		render(
			<StatHeatmapGrid
				title="空矩阵"
				ariaLabel="空矩阵"
				rowLabels={[]}
				colLabels={[]}
				cells={[]}
				testId="empty-grid"
			/>,
		);
		expect(screen.getByTestId("empty-grid")).toHaveTextContent("暂无可用矩阵数据");
	});

	it("clamps focusedCell and readout cleanly when StatHeatmapGrid shrinks dimensions", () => {
		const { rerender } = render(
			<StatHeatmapGrid
				title="缩容热图"
				ariaLabel="缩容热图"
				rowLabels={["r0", "r1", "r2"]}
				colLabels={["c0", "c1", "c2"]}
				cells={[
					[{ value: 0.1 }, { value: 0.2 }, { value: 0.3 }],
					[{ value: 0.4 }, { value: 0.5 }, { value: 0.6 }],
					[{ value: 0.7 }, { value: 0.8 }, { value: 0.9 }],
				]}
				testId="shrink-grid"
			/>,
		);
		fireEvent.focus(screen.getByTestId("shrink-grid-cell-2-2"));

		rerender(
			<StatHeatmapGrid
				title="缩容热图"
				ariaLabel="缩容热图"
				rowLabels={["r0", "r1"]}
				colLabels={["c0", "c1"]}
				cells={[
					[{ value: 0.1 }, { value: 0.2 }],
					[{ value: 0.4 }, { value: 0.5 }],
				]}
				testId="shrink-grid"
			/>,
		);
		expect(screen.getByTestId("shrink-grid-cell-1-1")).toHaveAttribute("tabindex", "0");
		expect(screen.getByTestId("shrink-grid-readout").textContent).not.toContain("undefined");
	});

	it("highlights high-collinearity factor pairs in CorrelationMatrixGrid", () => {
		render(
			<CorrelationMatrixGrid
				factorNames={["mom20", "mom60", "vol20"]}
				matrix={[
					[1, 0.84, -0.22],
					[0.84, 1, -0.18],
					[-0.22, -0.18, 1],
				]}
				nDates={244}
			/>,
		);
		expect(screen.getByText(/发现 1 对高共线因子/u)).toBeInTheDocument();
		expect(screen.getByTestId("correlation-matrix-grid-cell-0-1")).toHaveAttribute("data-highlighted", "true");
	});

	it("renders MonthlyReturnMatrix with signed percentages, missing hatch, and YTD", () => {
		render(
			<MonthlyReturnMatrix
				rows={[
					{
						year: 2024,
						months: { "1": 3.45, "2": -1.25, "3": 0, "4": null },
						ytdPct: 2.15,
					},
				]}
			/>,
		);
		expect(screen.getByText("+3.45%")).toBeInTheDocument();
		expect(screen.getByText("−1.25%")).toBeInTheDocument();
		expect(screen.getByText("+2.15%")).toBeInTheDocument();
		fireEvent.click(screen.getByRole("button", { name: "+3.45%" }));
		expect(screen.getByText(/2024 年 1月：\+3.45%/u)).toBeInTheDocument();
	});

	it("renders DeviationBar SVG bars and StageProgressBar with cancel button", () => {
		const onCancel = vi.fn();
		render(
			<>
				<DeviationBar
					title="申万一级行业偏离"
					items={[
						{ label: "电子", topWeight: 0.24, universeWeight: 0.12, deviation: 0.12 },
						{ label: "银行", topWeight: 0.02, universeWeight: 0.1, deviation: -0.08 },
					]}
					testId="industry-dev"
				/>
				<StageProgressBar
					title="Track 2 写实回测"
					currentStage="simulating_days"
					progressPct={62}
					detailText="150 / 244 交易日"
					cancellable
					onCancel={onCancel}
					testId="track2-progress"
				/>
			</>,
		);
		expect(screen.getByText("+12.0 pp")).toBeInTheDocument();
		expect(screen.getByText("−8.0 pp")).toBeInTheDocument();
		expect(screen.getByRole("progressbar", { name: "Track 2 写实回测" })).toHaveAttribute("aria-valuenow", "62");
		fireEvent.click(screen.getByTestId("track2-progress-cancel"));
		expect(onCancel).toHaveBeenCalledTimes(1);
	});
});
