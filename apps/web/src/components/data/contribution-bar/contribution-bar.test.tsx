import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ContributionBar } from "./index";

describe("ContributionBar", () => {
	it("extends positive contributions rightward using Market Up semantic color, never blue", () => {
		render(<ContributionBar value={300} maxAbsValue={400} label="甲股贡献" />);
		const bar = screen.getByTestId("contribution-bar-fill");
		expect(bar).toHaveAttribute("data-direction", "positive");
		expect(bar.style.width).toBe("37.5%");
		expect(bar.style.left).toBe("50%");
		expect(bar.className).toContain("bg-(--chart-series-up)");
	});

	it("extends negative contributions leftward using Market Down semantic color", () => {
		render(<ContributionBar value={-100} maxAbsValue={200} label="乙股贡献" />);
		const bar = screen.getByTestId("contribution-bar-fill");
		expect(bar).toHaveAttribute("data-direction", "negative");
		expect(bar.style.width).toBe("25%");
		expect(bar.style.right).toBe("50%");
		expect(bar.className).toContain("bg-(--chart-series-down)");
	});

	it("renders zero center axis without fill when value is zero or maxAbsValue is zero", () => {
		render(<ContributionBar value={0} maxAbsValue={100} label="平盘" />);
		expect(screen.getByTestId("contribution-bar-axis")).toBeInTheDocument();
		expect(screen.queryByTestId("contribution-bar-fill")).toBeNull();
	});
});
