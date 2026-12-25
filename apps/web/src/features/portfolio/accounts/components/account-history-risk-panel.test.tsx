import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { AccountRisk } from "../../api/account-models";
import { AccountHistoryRiskPanel } from "./account-history-risk-panel";

function segment(overrides?: Partial<AccountRisk["segments"][number]>): AccountRisk["segments"][number] {
	return {
		segment_id: 0,
		start_date: "2026-03-02",
		end_date: "2026-03-05",
		point_count: 4,
		chain_point_count: 4,
		return_count: 3,
		annualized_volatility: "1.3971",
		max_drawdown: "-0.05",
		max_drawdown_peak_date: "2026-03-03",
		max_drawdown_trough_date: "2026-03-04",
		window_return: "0.155",
		...overrides,
	};
}

describe("AccountHistoryRiskPanel（票 777）", () => {
	it("renders computed metrics from the server payload", () => {
		render(
			<AccountHistoryRiskPanel
				risk={{
					risk_policy_version: "account-history-risk-v1",
					point_count: 4,
					valued_point_count: 4,
					gap_day_count: 0,
					gap_day_ratio: "0",
					segment_count: 1,
					window_twr: "0.155",
					window_twr_reason: null,
					segments: [segment()],
				}}
			/>,
		);

		expect(screen.getByTestId("account-risk-window-twr")).toHaveTextContent("+15.50%");
		expect(screen.getByTestId("account-risk-drawdown")).toHaveTextContent("-5.00%");
		expect(screen.getByTestId("account-risk-drawdown")).toHaveTextContent("2026-03-03");
		expect(screen.getByTestId("account-risk-drawdown")).toHaveTextContent("2026-03-04");
		expect(screen.getByTestId("account-risk-volatility")).toHaveTextContent("139.71%");
		expect(screen.queryByTestId("account-risk-gap-note")).not.toBeInTheDocument();
		expect(screen.queryByTestId("account-risk-insufficient-note")).not.toBeInTheDocument();
	});

	it("labels estimation gaps prominently instead of smoothing them away", () => {
		render(
			<AccountHistoryRiskPanel
				risk={{
					risk_policy_version: "account-history-risk-v1",
					point_count: 5,
					valued_point_count: 3,
					gap_day_count: 2,
					gap_day_ratio: "0.4",
					segment_count: 2,
					window_twr: null,
					window_twr_reason: "segmented_window",
					segments: [
						segment({ segment_id: 0, return_count: 1, annualized_volatility: null }),
						segment({
							segment_id: 1,
							point_count: 1,
							chain_point_count: 1,
							return_count: 0,
							annualized_volatility: null,
							max_drawdown: null,
							max_drawdown_peak_date: null,
							max_drawdown_trough_date: null,
							window_return: null,
						}),
					],
				}}
			/>,
		);

		const note = screen.getByTestId("account-risk-gap-note");
		expect(note).toHaveTextContent("估值缺口 2 天");
		expect(note).toHaveTextContent("40.0%");
		expect(screen.getByTestId("account-risk-window-twr")).toHaveTextContent("不可计算");
		expect(screen.getByTestId("account-risk-window-twr")).toHaveTextContent("窗口被分段");
		// 多段窗口按段展示：两张分段卡各自给出可计算性。
		expect(screen.getByTestId("account-risk-segment-0")).toBeInTheDocument();
		expect(screen.getByTestId("account-risk-segment-1")).toHaveTextContent("不可计算");
	});

	it("reports an insufficient series as not computable instead of zero", () => {
		render(
			<AccountHistoryRiskPanel
				risk={{
					risk_policy_version: "account-history-risk-v1",
					point_count: 1,
					valued_point_count: 1,
					gap_day_count: 0,
					gap_day_ratio: "0",
					segment_count: 1,
					window_twr: null,
					window_twr_reason: "return_unknown",
					segments: [
						segment({
							point_count: 1,
							chain_point_count: 1,
							return_count: 0,
							annualized_volatility: null,
							max_drawdown: null,
							max_drawdown_peak_date: null,
							max_drawdown_trough_date: null,
							window_return: null,
						}),
					],
				}}
			/>,
		);

		expect(screen.getByTestId("account-risk-volatility")).toHaveTextContent("不可计算");
		expect(screen.getByTestId("account-risk-drawdown")).toHaveTextContent("不可计算");
		expect(screen.getByTestId("account-risk-insufficient-note")).toHaveTextContent("序列不足");
		expect(screen.getByTestId("account-risk-insufficient-note")).toHaveTextContent("不以 0 冒充");
		// 单点段与资金流时点无关：中断原因不得误归因到资金流时点（票 777 对抗轴 F3）。
		expect(screen.getByTestId("account-risk-window-twr")).toHaveTextContent("该段没有可链接的日收益");
		expect(screen.getByTestId("account-risk-window-twr")).not.toHaveTextContent("资金流时点未知");
	});

	it("discloses chain coverage when a segment breaks mid-window", () => {
		render(
			<AccountHistoryRiskPanel
				risk={{
					risk_policy_version: "account-history-risk-v1",
					point_count: 4,
					valued_point_count: 4,
					gap_day_count: 0,
					gap_day_ratio: "0",
					segment_count: 1,
					window_twr: null,
					window_twr_reason: "return_unknown",
					segments: [
						segment({
							point_count: 4,
							chain_point_count: 2,
							return_count: 2,
							max_drawdown: "-0.05",
							window_return: null,
						}),
					],
				}}
			/>,
		);

		// 断链段：回撤只算首个连续已知链，覆盖范围必须披露（票 777 对抗轴 F2）。
		expect(screen.getByTestId("account-risk-drawdown")).toHaveTextContent("仅覆盖断链前 2/4 点");
		expect(screen.getByTestId("account-risk-window-twr")).toHaveTextContent("资金流时点未知");
	});
});
