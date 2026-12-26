import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
	PriceRuler,
	RankCrossingLegend,
	RankCrossingPlot,
	ShareConservationScale,
	SharedZeroCashAxis,
	TriStateDecisionGlyph,
} from "./index";

describe("V15 Shared Visual Primitives", () => {
	describe("TriStateDecisionGlyph", () => {
		it("renders distinct pixel-aligned SVG glyphs and labels for planned, simulated, and booked states", () => {
			const { rerender } = render(<TriStateDecisionGlyph state="planned" label="计划" />);
			const planned = screen.getByTestId("tri-state-glyph-planned");
			expect(planned.querySelector('svg[data-icon="decision-plan"]')).not.toBeNull();
			expect(planned).toHaveTextContent("计划");
			expect(planned).not.toHaveTextContent("○");
			expect(planned).toHaveAttribute("data-decision-state", "planned");

			rerender(<TriStateDecisionGlyph state="simulated" label="试算" />);
			const simulated = screen.getByTestId("tri-state-glyph-simulated");
			expect(simulated.querySelector('svg[data-icon="decision-live"]')).not.toBeNull();
			expect(simulated).toHaveTextContent("试算");
			expect(simulated).not.toHaveTextContent("◇");

			rerender(<TriStateDecisionGlyph state="booked" label="已成事实" />);
			const booked = screen.getByTestId("tri-state-glyph-booked");
			expect(booked.querySelector('svg[data-icon="decision-booked"]')).not.toBeNull();
			expect(booked).toHaveTextContent("已成事实");
			expect(booked).not.toHaveTextContent("●");
		});
	});

	describe("ShareConservationScale", () => {
		it("renders exact 100-share conserved segments for booked, confirmed_pending, draft, and remaining", () => {
			const { container } = render(
				<ShareConservationScale
					plannedShares={700}
					bookedShares={300}
					confirmedPendingShares={200}
					draftShares={100}
				/>,
			);
			const svg = screen.getByRole("img", { name: /计划 700 股/ });
			expect(svg).toBeInTheDocument();
			expect(svg.getAttribute("aria-label")).toContain("已登记 300 股");
			expect(svg.getAttribute("aria-label")).toContain("待登记 200 股");
			expect(svg.getAttribute("aria-label")).toContain("拟填 100 股");
			expect(svg.getAttribute("aria-label")).toContain("余 100 股");

			expect(container.querySelectorAll('[data-segment-kind="booked"]')).toHaveLength(3);
			expect(container.querySelectorAll('[data-segment-kind="confirmed_pending"]')).toHaveLength(2);
			expect(container.querySelectorAll('[data-segment-kind="draft"]')).toHaveLength(1);
			expect(container.querySelectorAll('[data-segment-kind="remaining"]')).toHaveLength(1);
		});

		it("handles zero planned shares honestly without rendering NaN geometry", () => {
			render(<ShareConservationScale plannedShares={0} bookedShares={0} confirmedPendingShares={0} />);
			expect(screen.getByTestId("share-conservation-empty")).toHaveTextContent("无计划股数");
		});
	});

	describe("SharedZeroCashAxis", () => {
		it("aligns every row to the exact same zeroX pixel coordinate and distinguishes shortfall vs available cash", () => {
			const onRemove = vi.fn();
			const { container } = render(
				<SharedZeroCashAxis
					rows={[
						{
							id: "row-full",
							label: "移除 700 股余量",
							cashAfter: -2310,
							cashDelta: -42000,
							isShortfall: true,
							canRemove: true,
							actionLabel: "试算移除余量",
							onAction: onRemove,
						},
						{
							id: "row-rem",
							label: "固定 300 股 · 移除 400 股余量",
							cashAfter: 29760,
							cashDelta: -24000,
							isShortfall: false,
							canRemove: true,
							fixedConfirmedShares: 300,
							removableShares: 400,
						},
						{
							id: "row-fixed",
							label: "700 股全部已确认",
							cashAfter: 53760,
							cashDelta: 0,
							isShortfall: false,
							canRemove: false,
							fixedConfirmedShares: 700,
							removableShares: 0,
						},
					]}
				/>,
			);

			const zeroLines = [...container.querySelectorAll("[data-zero-x]")];
			expect(zeroLines).toHaveLength(3);
			const zeroXs = new Set(zeroLines.map((el) => el.getAttribute("data-zero-x")));
			expect(zeroXs.size).toBe(1);

			// Negative bar sits strictly left of zeroX; positive bar sits strictly right of zeroX.
			const zeroX = Number(zeroLines[0]?.getAttribute("data-zero-x"));
			const negBar = container.querySelector('[data-axis-bar="row-full"]');
			const posBar = container.querySelector('[data-axis-bar="row-rem"]');
			expect(Number(negBar?.getAttribute("x"))).toBeLessThan(zeroX);
			expect(Number(posBar?.getAttribute("x"))).toBeGreaterThanOrEqual(zeroX);

			expect(screen.getByText(/缺口 ¥2,310/)).toBeInTheDocument();
			expect(screen.getByText(/可用 ¥29,760/)).toBeInTheDocument();
			expect(screen.getByText(/无可移除余量/)).toBeInTheDocument();

			fireEvent.click(screen.getByRole("button", { name: /试算移除余量.*移除 700/ }));
			expect(onRemove).toHaveBeenCalledTimes(1);
		});

		it("keeps cents, true zero and booked shares distinct from an unbooked confirmation", () => {
			render(
				<SharedZeroCashAxis
					rows={[
						{
							id: "done",
							label: "已登记",
							cashAfter: 0,
							canRemove: false,
							fixedConfirmedShares: 0,
							removableShares: 0,
						},
						{ id: "tiny", label: "一分", cashAfter: -0.01 },
					]}
				/>,
			);
			expect(screen.getByTestId("shared-zero-row-done")).not.toHaveTextContent("全部已确认");
			expect(screen.getByTestId("shared-zero-row-tiny")).toHaveTextContent("缺口 ¥0.01");
		});
		it("renders empty message when no rows exist", () => {
			render(<SharedZeroCashAxis rows={[]} />);
			expect(screen.getByText(/暂无可比较/)).toBeInTheDocument();
		});
	});

	describe("RankCrossingPlot (PF-4 fix)", () => {
		it("locks K1=10 and K2=30 x-coordinates across rows, renders directional micro-arrows on crossings, and keeps non-crossing rows quiet", () => {
			const { container } = render(
				<div>
					<RankCrossingLegend k1={10} k2={30} />
					<RankCrossingPlot instrumentName="贵州茅台" prevRank={18} rank={6} k1={10} k2={30} />
					<RankCrossingPlot instrumentName="宁德时代" prevRank={22} rank={35} k1={10} k2={30} />
					<RankCrossingPlot instrumentName="招商银行" prevRank={5} rank={7} k1={10} k2={30} />
				</div>,
			);

			expect(screen.getByTestId("rank-crossing-legend")).toHaveTextContent("○ 昨日 → ● 今日 · 右移升名");

			const plots = [...container.querySelectorAll('[data-slot="rank-crossing-plot"]')];
			expect(plots).toHaveLength(3);

			// Exact same K1 and K2 x coordinates across all 3 rows regardless of ranks
			const k1Xs = new Set(plots.map((el) => el.getAttribute("data-k1-x")));
			const k2Xs = new Set(plots.map((el) => el.getAttribute("data-k2-x")));
			expect(k1Xs.size).toBe(1);
			expect(k2Xs.size).toBe(1);
			// K1 (#10) sits to the right of K2 (#30) because moving right = rank improvement ("右移升名")
			expect(Number([...k1Xs][0])).toBeGreaterThan(Number([...k2Xs][0]));

			// Row 1: crossed K1 upward (18 -> 6) => directional arrow pointing right
			expect(plots[0]).toHaveAttribute("data-crossing", "entry");
			expect(plots[0]).toHaveAttribute("data-crossing-direction", "right");
			expect(plots[0]?.querySelector('[data-crossing-arrow="right"]')).toBeTruthy();
			expect(plots[0]?.getAttribute("aria-label")).toContain("贵州茅台");
			expect(plots[0]?.getAttribute("aria-label")).toContain("昨日 #18");
			expect(plots[0]?.getAttribute("aria-label")).toContain("今日 #6");

			// Row 2: crossed K2 downward (22 -> 35) => directional arrow pointing left
			expect(plots[1]).toHaveAttribute("data-crossing", "exit");
			expect(plots[1]).toHaveAttribute("data-crossing-direction", "left");
			expect(plots[1]?.querySelector('[data-crossing-arrow="left"]')).toBeTruthy();

			// Row 3: non-crossing (5 -> 7) => quiet dot, no directional arrow
			expect(plots[2]).toHaveAttribute("data-crossing", "none");
			expect(plots[2]?.querySelector("[data-crossing-arrow]")).toBeNull();
		});
	});

	describe("PriceRuler", () => {
		it("positions stop, entry, spot, and target proportionally and includes R:R in aria-label", () => {
			const { container } = render(<PriceRuler stopPrice={90} entryPrice={100} spotPrice={105} targetPrice={120} />);
			const svg = screen.getByRole("img", { name: /止损 90\.00/ });
			expect(svg.getAttribute("aria-label")).toContain("入场 100.00");
			expect(svg.getAttribute("aria-label")).toContain("现价 105.00");
			expect(svg.getAttribute("aria-label")).toContain("目标 120.00");
			expect(svg.getAttribute("aria-label")).toContain("2.0R");

			const xStop = Number(container.querySelector('[data-price-mark="stop"]')?.getAttribute("data-x"));
			const xEntry = Number(container.querySelector('[data-price-mark="entry"]')?.getAttribute("data-x"));
			const xSpot = Number(container.querySelector('[data-price-mark="spot"]')?.getAttribute("data-x"));
			const xTarget = Number(container.querySelector('[data-price-mark="target"]')?.getAttribute("data-x"));
			expect(xStop).toBeLessThan(xEntry);
			expect(xEntry).toBeLessThan(xSpot);
			expect(xSpot).toBeLessThan(xTarget);
		});

		it("renders honest empty copy when no price levels are set", () => {
			render(<PriceRuler />);
			expect(screen.getByTestId("price-ruler-empty")).toHaveTextContent("未设价位标尺");
		});
	});
});

it("keeps stopped shares distinct from newly available shares after undo", () => {
	const { container } = render(
		<ShareConservationScale plannedShares={700} bookedShares={0} confirmedPendingShares={0} stoppedShares={400} />,
	);
	expect(container).toHaveTextContent("已停 400 股");
	expect(container).toHaveTextContent("仍可安排 300 股");
	expect(container.querySelectorAll('[data-segment-kind="stopped"]')).toHaveLength(4);
});
