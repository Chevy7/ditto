import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { AuctionPrecheckBadge, IntradayTcaCard, LiveMarketPulseBar, OrderBookDepthLadder } from "./index";

describe("OrderBookDepthLadder", () => {
	it("renders 5-level bid/ask depth ladder with spread, OBI_5, and triggers warning when ratio > 25% or spread > 30bps", () => {
		render(
			<OrderBookDepthLadder
				buyLevels={[
					{ price: 10.0, volume_shares: 1000, amount_cny: 10_000 },
					{ price: 9.99, volume_shares: 1500, amount_cny: 14_985 },
					{ price: 9.98, volume_shares: 2000, amount_cny: 19_960 },
					{ price: 9.97, volume_shares: 2500, amount_cny: 24_925 },
					{ price: 9.96, volume_shares: 3000, amount_cny: 29_880 },
				]}
				sellLevels={[
					{ price: 10.04, volume_shares: 1200, amount_cny: 12_048 },
					{ price: 10.05, volume_shares: 1000, amount_cny: 10_050 },
					{ price: 10.06, volume_shares: 1000, amount_cny: 10_060 },
					{ price: 10.07, volume_shares: 1000, amount_cny: 10_070 },
					{ price: 10.08, volume_shares: 1000, amount_cny: 10_080 },
				]}
				spreadBps={39.9}
				obi5={0.312}
				sameSideDepth5Cny={52_308}
				plannedOrderCny={18_000}
				orderToDepthRatio={0.344}
				side="buy"
			/>,
		);

		expect(screen.getByTestId("order-book-depth-ladder")).toBeInTheDocument();
		expect(screen.getAllByText(/39\.9 bps/).length).toBeGreaterThanOrEqual(1);
		expect(screen.getByText(/\+0\.31/)).toBeInTheDocument();
		expect(screen.getAllByText(/34\.4%/).length).toBeGreaterThanOrEqual(1);
		const warning = screen.getByTestId("order-book-liquidity-warning");
		expect(warning).toHaveTextContent(/拆单|限价/);
		expect(warning).toHaveTextContent(/30 bps/);
	});

	it("renders compact sell-side ladder with negative OBI, zero warnings, and null optional metrics", () => {
		render(
			<OrderBookDepthLadder
				buyLevels={[{ price: 10.0, volume_shares: 1_500_000, amount_cny: 150_000_000 }]}
				sellLevels={[{ price: 10.01, volume_shares: 500, amount_cny: 5_005 }]}
				spreadBps={null}
				obi5={-0.18}
				sameSideDepth5Cny={null}
				plannedOrderCny={null}
				orderToDepthRatio={null}
				side="sell"
				compact
			/>,
		);
		expect(screen.getByTestId("order-book-depth-ladder")).toBeInTheDocument();
		expect(screen.queryByTestId("order-book-liquidity-warning")).not.toBeInTheDocument();
		expect(screen.getByText(/−0\.18|-0\.18/)).toBeInTheDocument();
	});
});

describe("AuctionPrecheckBadge", () => {
	it("renders all 4 verdict tiers with Gap_ATR, auction vol ratio, 09:20->09:25 trend, and halt block flags", () => {
		const { rerender } = render(
			<AuctionPrecheckBadge
				verdict="executable"
				gapAtr={0.18}
				gapPct={0.42}
				auctionVolRatio={1.15}
				auctionTrend="flat"
			/>,
		);
		expect(screen.getByTestId("auction-precheck-badge")).toHaveTextContent("可执行");
		expect(screen.getByText(/0\.18 ATR/)).toBeInTheDocument();

		rerender(
			<AuctionPrecheckBadge
				verdict="chase_warning"
				gapAtr={1.74}
				gapPct={4.85}
				auctionVolRatio={2.9}
				auctionTrend="rising"
				auctionPriceChangePct={1.45}
			/>,
		);
		expect(screen.getByTestId("auction-precheck-badge")).toHaveTextContent("追高警示");
		expect(screen.getByText(/09:20→09:25/)).toBeInTheDocument();

		rerender(
			<AuctionPrecheckBadge verdict="tight_liquidity" gapAtr={0.4} auctionVolRatio={0.6} auctionTrend="falling" />,
		);
		expect(screen.getByTestId("auction-precheck-badge")).toHaveTextContent("流动性偏紧");

		rerender(
			<AuctionPrecheckBadge
				verdict="halted_or_limit_blocked"
				isSuspended
				isSt
				isOneWordLimit
				isLimitUpBlocked
				isLimitDownBlocked
				compact
				reasons={["临时停牌拦截"]}
			/>,
		);
		expect(screen.getByTestId("auction-precheck-badge")).toHaveTextContent("停牌/一字拦截");
		expect(screen.getByTestId("auction-precheck-badge")).toHaveTextContent("ST");
	});
});

describe("IntradayTcaCard", () => {
	it("renders dual-caliber VWAP Alpha with Bootstrap 95% CI, T+0 MAE/MFE, 5 buckets, 3-part breakdown, N<20 warning, coverage & orthogonality note", async () => {
		const user = userEvent.setup();
		const onSelectTrade = vi.fn();
		render(
			<IntradayTcaCard
				onSelectTrade={onSelectTrade}
				tca={{
					account_id: "manual-a",
					start_date: "2026-10-01",
					end_date: "2026-10-16",
					total_trades: 14,
					with_executed_at_count: 11,
					missing_executed_at_count: 3,
					executed_at_coverage_ratio: 11 / 14,
					vwap_sample_count: 14,
					insufficient_sample_warning: true,
					insufficient_sample_message: "样本不足（N=14 < 20），仅供个案复核",
					equal_weighted_vs_vwap_bps: 14.2,
					equal_weighted_net_excess_bps: 8.6,
					equal_weighted_vs_vwap_ci95: {
						point_estimate: 14.2,
						lower: -3.5,
						upper: 31.8,
						sample_size: 14,
					},
					value_weighted_vs_vwap_bps: 18.5,
					value_weighted_net_excess_bps: 12.9,
					value_weighted_vs_vwap_ci95: {
						point_estimate: 18.5,
						lower: 1.2,
						upper: 36.4,
						sample_size: 14,
					},
					avg_overnight_gap_bps: -22.4,
					avg_timing_vs_open_bps: 9.8,
					avg_t0_lockin_mae_rate: -0.0115,
					avg_t0_lockin_mae_r: -0.24,
					avg_t0_lockin_mfe_rate: 0.0192,
					avg_t0_lockin_mfe_r: 0.41,
					t0_lockin_sample_count: 11,
					total_price_diff_cny: 1240,
					total_fees_cny: 310,
					total_net_excess_cny: 930,
					orthogonality_note: "日内 TCA 与四腿执行 Alpha 瀑布不可直接相加。",
					time_buckets: [
						{
							bucket_key: "open_30m",
							label: "开盘 09:30–10:00",
							trade_count: 4,
							equal_weighted_vs_vwap_bps: -8.5,
							value_weighted_vs_vwap_bps: -5.2,
							vs_vwap_ci95: { point_estimate: -8.5, lower: -26, upper: 9.4, sample_size: 4 },
							win_rate: 0.5,
							expectancy_r: 0.15,
							avg_t0_lockin_mae_r: -0.35,
							insufficient_sample_warning: true,
						},
					],
					trades: [
						{
							trade_id: "trade-1",
							instrument_id: 1,
							ticker: "600519.SH",
							name: "贵州茅台",
							side: "buy",
							trade_date: "2026-10-14",
							executed_at: "10:15:20",
							has_exact_timestamp: true,
							session_bucket: "morning_mid",
							fill_price: 1510,
							day_vwap: 1514.5,
							vwap_caliber: "tick_exact",
							timing_vs_vwap_bps: 29.7,
							price_diff_cny: 450,
							fees_cny: 45.3,
							net_excess_cny: 404.7,
							t0_lockin_mae_r: -0.18,
							t0_lockin_mfe_r: 0.45,
							fill_va_position: "inside_va",
						},
					],
				}}
			/>,
		);

		const card = screen.getByTestId("intraday-tca-card");
		expect(card).not.toHaveTextContent(/真实.*VWAP/);
		expect(card).toHaveTextContent("VWAP 样本 14/14");
		expect(screen.getByTestId("tca-trade-row-trade-1")).toHaveTextContent("分笔估算");
		expect(screen.getByTestId("intraday-tca-sample-warning")).toHaveTextContent("仅供个案复核");
		expect(screen.getByTestId("intraday-tca-orthogonality-note")).toHaveTextContent("不可直接相加");
		expect(screen.getByText(/11\/14 笔含成交时刻/)).toBeInTheDocument();
		expect(screen.getByText(/\+18\.5 bps/)).toBeInTheDocument();
		expect(screen.getByText(/\+14\.2 bps/)).toBeInTheDocument();
		expect(screen.getByText(/95% CI \[1\.2, 36\.4\]/)).toBeInTheDocument();
		expect(screen.getByText(/开盘 09:30–10:00/)).toBeInTheDocument();

		const opener = screen.getByRole("button", { name: /600519\.SH/ });
		await user.click(opener);
		expect(onSelectTrade).toHaveBeenCalledWith("trade-1", opener);
	});

	it("renders sufficient-sample negative TCA with missing timestamps, non-clickable trade row, and all VA positions", () => {
		render(
			<IntradayTcaCard
				tca={{
					account_id: "manual-a",
					start_date: "2026-10-01",
					end_date: "2026-10-16",
					total_trades: 25,
					with_executed_at_count: 20,
					missing_executed_at_count: 5,
					executed_at_coverage_ratio: 0.8,
					vwap_sample_count: 24,
					insufficient_sample_warning: false,
					insufficient_sample_message: null,
					equal_weighted_vs_vwap_bps: -6.4,
					equal_weighted_net_excess_bps: -10.1,
					equal_weighted_vs_vwap_ci95: null,
					value_weighted_vs_vwap_bps: null,
					value_weighted_net_excess_bps: null,
					value_weighted_vs_vwap_ci95: null,
					avg_overnight_gap_bps: 12.0,
					avg_timing_vs_open_bps: null,
					avg_t0_lockin_mae_rate: null,
					avg_t0_lockin_mae_r: null,
					avg_t0_lockin_mfe_rate: null,
					avg_t0_lockin_mfe_r: null,
					t0_lockin_sample_count: 0,
					total_price_diff_cny: -320,
					total_fees_cny: 180,
					total_net_excess_cny: -500,
					orthogonality_note: "正交说明",
					time_buckets: [
						{
							bucket_key: "close_30m",
							label: "尾盘 14:30–15:00",
							trade_count: 22,
							equal_weighted_vs_vwap_bps: 5.0,
							value_weighted_vs_vwap_bps: 4.0,
							vs_vwap_ci95: null,
							win_rate: null,
							expectancy_r: null,
							avg_t0_lockin_mae_r: null,
							insufficient_sample_warning: false,
						},
					],
					trades: [
						{
							trade_id: "trade-2",
							instrument_id: 2,
							ticker: "000001.SZ",
							name: "平安银行",
							side: "sell",
							trade_date: "2026-10-15",
							executed_at: null,
							has_exact_timestamp: false,
							session_bucket: "close_30m",
							fill_price: 11.2,
							day_vwap: null,
							vwap_caliber: "unavailable",
							timing_vs_vwap_bps: null,
							price_diff_cny: null,
							fees_cny: 15,
							net_excess_cny: null,
							t0_lockin_mae_r: null,
							t0_lockin_mfe_r: null,
							fill_va_position: "below_val",
						},
						{
							trade_id: "trade-etf",
							instrument_id: 3,
							ticker: "510300.SH",
							name: "沪深300ETF",
							side: "buy",
							trade_date: "2026-10-15",
							executed_at: "14:50:00",
							has_exact_timestamp: true,
							session_bucket: "close_1430_1500",
							fill_price: 3.978,
							day_vwap: 3.9794,
							vwap_caliber: "bar_5m_typical",
							fees_cny: 5,
							fill_va_position: "unavailable",
						},
					],
				}}
			/>,
		);
		expect(screen.queryByTestId("intraday-tca-sample-warning")).not.toBeInTheDocument();
		expect(screen.getByText(/000001\.SZ/)).toBeInTheDocument();
		expect(screen.getByTestId("intraday-tca-card")).toHaveTextContent("VWAP 样本 24/25");
		const missing = screen.getByTestId("tca-trade-row-trade-2");
		expect(missing).toHaveTextContent("2026-10-15 缺失");
		expect(missing).toHaveTextContent("11.20 / — 无可用基准");
		expect(missing).toHaveTextContent("无法估算");
		expect(screen.getByRole("region", { name: "日内执行 TCA 分析" })).toBeInTheDocument();
		expect(screen.getByTestId("tca-trade-row-trade-etf")).toHaveTextContent("3.978 / 3.9794 5 分钟典型价估算");
	});

	it("does not report zero excess or fees when no trade has a VWAP benchmark", () => {
		render(
			<IntradayTcaCard
				tca={{
					account_id: "manual-a",
					start_date: "2026-10-01",
					end_date: "2026-10-16",
					total_trades: 20,
					with_executed_at_count: 20,
					missing_executed_at_count: 0,
					executed_at_coverage_ratio: 1,
					vwap_sample_count: 0,
					insufficient_sample_warning: true,
					t0_lockin_sample_count: 0,
					total_price_diff_cny: 0,
					total_fees_cny: 0,
					total_net_excess_cny: 0,
					orthogonality_note: "仅供比较",
					time_buckets: [
						{
							bucket_key: "morning_1000_1130",
							label: "10:00-11:30 上午盘",
							trade_count: 20,
							value_weighted_vs_vwap_bps: null,
							equal_weighted_vs_vwap_bps: null,
							insufficient_sample_warning: false,
						},
					],
				}}
			/>,
		);
		const card = screen.getByTestId("intraday-tca-card");
		expect(card).toHaveTextContent("VWAP 样本 0/20");
		expect(card).toHaveTextContent("无法汇总费后超额");
		expect(card).not.toHaveTextContent("¥0.00");
		expect(screen.getByTestId("intraday-tca-sample-warning")).toHaveTextContent("N=0");
		const row = screen.getByRole("row", { name: /上午盘/ });
		expect(row.querySelector("rect")).toBeNull();
		expect(within(row).getByRole("cell", { name: "20" })).toBeVisible();
		expect(within(row).getByRole("cell", { name: "无可用基准" })).toBeVisible();
		expect(screen.getByRole("table")).toHaveTextContent("按成交时刻分组，无 VWAP 基准的成交也计入笔数");
		expect(screen.getByRole("columnheader", { name: "等权 Bootstrap 95% CI" })).toBeVisible();
	});

	it("keeps zero VWAP differences neutral and draws each signed difference on its own side of the axis", () => {
		const bucket = { trade_count: 2, insufficient_sample_warning: true };
		render(
			<IntradayTcaCard
				tca={{
					account_id: "manual-a",
					start_date: "2026-10-01",
					end_date: "2026-10-16",
					total_trades: 8,
					with_executed_at_count: 8,
					missing_executed_at_count: 0,
					executed_at_coverage_ratio: 1,
					vwap_sample_count: 8,
					insufficient_sample_warning: true,
					t0_lockin_sample_count: 0,
					total_price_diff_cny: 0,
					total_fees_cny: 8,
					total_net_excess_cny: -8,
					orthogonality_note: "仅供比较",
					time_buckets: [
						{ ...bucket, bucket_key: "auction_0925", label: "集合竞价", trade_count: 0 },
						{
							...bucket,
							bucket_key: "open_0930_1000",
							label: "开盘",
							value_weighted_vs_vwap_bps: 0,
							equal_weighted_vs_vwap_bps: 5,
						},
						{
							...bucket,
							bucket_key: "morning_1000_1130",
							label: "上午盘",
							value_weighted_vs_vwap_bps: 10,
							equal_weighted_vs_vwap_bps: -4,
						},
						{
							...bucket,
							bucket_key: "afternoon_1300_1430",
							label: "午盘",
							value_weighted_vs_vwap_bps: -0.1,
							equal_weighted_vs_vwap_bps: 3,
						},
						{
							...bucket,
							bucket_key: "close_1430_1500",
							label: "尾盘",
							value_weighted_vs_vwap_bps: null,
							equal_weighted_vs_vwap_bps: -5,
						},
					],
				}}
			/>,
		);
		const row = (name: RegExp) => screen.getByRole("row", { name });
		expect(row(/集合竞价/).querySelector("rect")).toBeNull();
		const flat = row(/开盘/);
		expect(flat.querySelector("rect")).toBeNull();
		expect(flat).toHaveTextContent("0.0 bps");
		expect(flat).toHaveTextContent("+5.0 bps");
		expect(flat).toHaveTextContent("持平");
		const positive = row(/上午盘/).querySelector("rect");
		expect(positive).toHaveAttribute("x", "50");
		expect(positive).toHaveAttribute("width", "48");
		const negative = row(/^午盘/).querySelector("rect");
		expect(negative).toHaveAttribute("x", "48.5");
		expect(negative).toHaveAttribute("width", "1.5");
		expect(row(/尾盘/).querySelector("rect")).toHaveAttribute("x", "26");
	});
});

describe("LiveMarketPulseBar", () => {
	it("auto-hides completely when inactive or short_circuited and displays live pulse bar during session", () => {
		const { container, rerender } = render(<LiveMarketPulseBar isActive={false} pulse={null} />);
		expect(container).toBeEmptyDOMElement();

		rerender(
			<LiveMarketPulseBar
				isActive
				pulse={{
					market_session: "HISTORICAL",
					short_circuited: true,
					fetched_at: "2026-10-16T10:15:00+08:00",
				}}
			/>,
		);
		expect(container).toBeEmptyDOMElement();

		rerender(
			<LiveMarketPulseBar
				isActive
				isFetching
				pulse={{
					market_session: "LIVE",
					short_circuited: false,
					fetched_at: "2026-10-16T10:15:00+08:00",
					up_count: 3420,
					down_count: 1520,
					neutral_count: 180,
					suspended_count: 24,
					limit_up_count: 68,
					limit_down_count: 7,
					total_amount_cny: 812_400_000_000,
					up_ratio: 0.6649,
				}}
			/>,
		);
		expect(screen.getByTestId("live-market-pulse-bar")).toBeInTheDocument();
		expect(screen.getByTestId("live-pulse-reference-badge")).toHaveTextContent("盘中实时参考");
		expect(screen.getByText(/3420/)).toBeInTheDocument();
		expect(screen.getByText(/8124亿/)).toBeInTheDocument();

		rerender(
			<LiveMarketPulseBar
				isActive
				pulse={{
					market_session: "PRE_OPEN",
					short_circuited: false,
					fetched_at: "2026-10-16T09:22:00+08:00",
					degraded_reason: "备源降级",
					up_count: 1000,
					down_count: 2500,
					neutral_count: 500,
					suspended_count: 10,
					limit_up_count: 12,
					limit_down_count: 18,
					total_amount_cny: 1_250_000_000_000,
					up_ratio: 0.25,
				}}
			/>,
		);
		expect(screen.getByText(/12500亿/)).toBeInTheDocument();
		expect(screen.getByText(/盘前集合竞价/)).toBeInTheDocument();
	});
});
