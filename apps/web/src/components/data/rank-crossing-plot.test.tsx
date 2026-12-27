import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AuctionPrecheckBadge } from "./auction-precheck-badge";
import { RankCrossingPlot } from "./rank-crossing-plot";

describe("RankCrossingPlot & AuctionPrecheckBadge regressions (PF-4 / N2-1)", () => {
	it("does not infer entry from a first run without a comparison", () => {
		render(<RankCrossingPlot rank={4} prevRank={null} k1={10} />);
		const plot = screen.getByTestId("rank-crossing-plot");
		expect(plot).toHaveAttribute("data-crossing", "none");
		expect(plot).toHaveAccessibleName(/前次名次未知/);
		expect(plot.parentElement).toHaveTextContent("前次未知 → 4");
		expect(plot.parentElement).not.toHaveTextContent("进入前");
	});
	it("locks K1/K2 vertical guide x-coordinates across rows even when rank or prevRank exceeds 50", () => {
		render(
			<div>
				<RankCrossingPlot rank={8} prevRank={22} k1={10} k2={30} maxRank={50} instrumentName="常态标的" />
				<RankCrossingPlot rank={6} prevRank={78} k1={10} k2={30} maxRank={50} instrumentName="新进黑马" />
				<RankCrossingPlot rank={64} prevRank={18} k1={10} k2={30} maxRank={50} instrumentName="跌出标的" />
			</div>,
		);

		const plots = screen.getAllByTestId("rank-crossing-plot");
		expect(plots).toHaveLength(3);
		const k1Xs = plots.map((el) => el.getAttribute("data-k1-x"));
		const k2Xs = plots.map((el) => el.getAttribute("data-k2-x"));
		expect(new Set(k1Xs).size).toBe(1);
		expect(new Set(k2Xs).size).toBe(1);
	});

	it("scales ratio gapPct and auctionPriceChangePct by 100 in AuctionPrecheckBadge", () => {
		render(
			<AuctionPrecheckBadge
				verdict="chase_warning"
				gapAtr={1.85}
				gapPct={0.0325}
				auctionVolRatio={2.4}
				auctionTrend="rising"
				auctionPriceChangePct={0.0145}
				reasons={["Gap_ATR > 1.5"]}
			/>,
		);

		const badge = screen.getByTestId("auction-precheck-badge");
		expect(badge).toHaveTextContent("+3.25%");
		expect(badge).toHaveTextContent("+1.45%");
		expect(badge).not.toHaveTextContent("+0.03%");
		expect(badge).not.toHaveTextContent("+0.01%");
	});
});
